#!/usr/bin/env python3
"""Run a LAN-only L2TP server whose PPP traffic is routed into sing-box."""

import argparse
import errno
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path

if __package__:
    from .routing import add_split_routing, routing_domains
else:
    from routing import add_split_routing, routing_domains


PPP = "netscope-ppp"
TUN = "netscope-tun"
PPP_LOCAL = "10.203.170.1"
PPP_PEER = "10.203.170.2"
ROUTE_TABLE = "64201"
RULE_PRIORITY = "10170"
FIREWALL = "netscope_vpn"
STATE = Path("/run/netscope-vpn.json")
LAN_NETWORKS = tuple(ipaddress.IPv4Network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def read_profile(path):
    profile = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(profile, dict) or profile.get("version") != 1:
        raise ValueError("Use the JSON profile downloaded from NetScope's VPN page.")
    listen_ip = ipaddress.IPv4Address(profile.get("listen_ip"))
    router_ip = ipaddress.IPv4Address(profile.get("router_ip"))
    local_addresses = all(any(ip in network for network in LAN_NETWORKS) for ip in (listen_ip, router_ip))
    if listen_ip == router_ip or not local_addresses:
        raise ValueError("The gateway and router must have distinct private IPv4 addresses.")
    password = profile.get("password")
    if not isinstance(password, str) or not re.fullmatch(r"[0-9a-f]{24}", password):
        raise ValueError("The generated L2TP password is missing or invalid.")
    outbound = profile.get("vless")
    if not isinstance(outbound, dict) or outbound.get("type") != "vless" or outbound.get("tag") != "vless":
        raise ValueError("The profile must contain a VLESS outbound.")
    if outbound.keys() - {"type", "tag", "server", "server_port", "uuid", "transport", "tls", "flow", "packet_encoding"}:
        raise ValueError("Unexpected VLESS outbound settings.")
    tls = outbound.get("tls")
    if not isinstance(tls, dict) or tls.get("enabled") is not True or tls.get("insecure"):
        raise ValueError("Use a VLESS profile with TLS certificate validation or REALITY.")
    routing_domains(profile.get("routing"))
    return str(listen_ip), str(router_ip), password, outbound


def write_configs(directory, listen_ip, password, outbound, direct_domains=(), direct_interface=None):
    ppp_dir = directory / "ppp"
    ppp_dir.mkdir(mode=0o700)
    (ppp_dir / "chap-secrets").write_text(f'netscope netscope {password} {PPP_PEER}\n')
    (ppp_dir / "netscope-options").write_text(f"""auth
require-chap
name netscope
ifname {PPP}
noipv6
nodefaultroute
mtu 1400
mru 1400
nobsdcomp
nodeflate
lcp-echo-interval 15
lcp-echo-failure 4
ms-dns 1.1.1.1
ms-dns 9.9.9.9
""")
    (ppp_dir / "ip-pre-up").write_text(f"""#!/bin/sh
if [ "$1" = "{PPP}" ]; then
    printf '1\\n' > /proc/sys/net/ipv4/conf/{PPP}/forwarding
fi
""")
    (ppp_dir / "ip-pre-up").chmod(0o700)
    l2tp_config = directory / "xl2tpd.conf"
    l2tp_config.write_text(f"""[global]
listen-addr = {listen_ip}
port = 1701
force userspace = yes

[lns default]
local ip = {PPP_LOCAL}
ip range = {PPP_PEER}-{PPP_PEER}
require authentication = yes
require chap = yes
refuse pap = yes
length bit = yes
pppoptfile = /etc/ppp/netscope-options
""")
    sing_config = directory / "sing-box.json"
    config = {
        "log": {"level": "warn"},
        "dns": {"servers": [{"type": "local", "tag": "system-dns"}]},
        "inbounds": [{
            "type": "tun", "interface_name": TUN, "address": ["198.18.170.1/30"],
            "mtu": 1400, "stack": "gvisor", "auto_route": False,
        }],
        "outbounds": [outbound],
        "route": {"final": "vless", "default_domain_resolver": "system-dns"},
    }
    if direct_domains:
        add_split_routing(config, direct_domains, direct_interface)
    sing_config.write_text(json.dumps(config))
    return ppp_dir, l2tp_config, sing_config


def firewall_rules(listen_ip, router_ip, lan_interface):
    return f"""create table inet {FIREWALL}
add chain inet {FIREWALL} input {{ type filter hook input priority -10; policy accept; }}
add rule inet {FIREWALL} input iifname "{PPP}" drop
add rule inet {FIREWALL} input ip daddr {listen_ip} udp dport 1701 iifname != {json.dumps(lan_interface)} drop
add rule inet {FIREWALL} input ip daddr {listen_ip} udp dport 1701 ip saddr != {router_ip} drop
add chain inet {FIREWALL} forward {{ type filter hook forward priority -10; policy accept; }}
add rule inet {FIREWALL} forward iifname "{PPP}" oifname "{TUN}" ip saddr {PPP_PEER} accept
add rule inet {FIREWALL} forward iifname "{PPP}" counter drop
add rule inet {FIREWALL} forward iifname "{TUN}" oifname "{PPP}" ip daddr {PPP_PEER} accept
add rule inet {FIREWALL} forward oifname "{PPP}" drop
"""


def stop_process(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def start_process(stack, *args):
    process = subprocess.Popen(args, start_new_session=True)
    stack.callback(stop_process, process)
    return process


def check_prerequisites(listen_ip, router_ip):
    for command in ("ip", "nft", "sing-box", "xl2tpd", "pppd", "unshare", "mount"):
        if not shutil.which(command):
            raise ValueError(f"Install the gateway dependency {command}. See the NetScope README.")
    for device in ("/dev/ppp", "/dev/net/tun"):
        if not Path(device).exists():
            raise ValueError(f"The Linux kernel has no {device} device.")
    interfaces = {name for _, name in socket.if_nameindex()}
    if PPP in interfaces or TUN in interfaces:
        raise ValueError("A NetScope gateway interface already exists.")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind((listen_ip, 1701))
    route_output = run("ip", "-j", "-4", "route", "get", router_ip, "from", listen_ip, capture_output=True)
    route = json.loads(route_output.stdout)[0]
    if "gateway" in route or route.get("dev") == "lo":
        raise ValueError("The router must be reachable directly on the gateway's LAN interface.")
    rules = json.loads(run("ip", "-j", "rule", "show", capture_output=True).stdout)
    if any(rule.get("priority") == int(RULE_PRIORITY) for rule in rules):
        raise ValueError(f"Routing rule priority {RULE_PRIORITY} is already in use.")
    routes = subprocess.run(("ip", "-j", "route", "show", "table", ROUTE_TABLE), text=True, capture_output=True)
    if routes.returncode == 0 and json.loads(routes.stdout):
        raise ValueError(f"Routing table {ROUTE_TABLE} is already in use.")
    return route["dev"]


def gateway_instance(profile):
    try:
        status = json.loads(STATE.read_text())
        pid = int(status["pid"])
        process = Path(f"/proc/{pid}")
        cwd = process.joinpath("cwd").resolve(strict=True)
        args = [os.fsdecode(arg) for arg in process.joinpath("cmdline").read_bytes().split(b"\0") if arg]
        if (len(args) >= 3 and (cwd / args[-2]).resolve() == Path(__file__).resolve()
                and (cwd / args[-1]).resolve() == profile.resolve()):
            return status
    except (OSError, ValueError, KeyError):
        pass
    return None


def stop_gateway(profile):
    instance = gateway_instance(profile)
    if instance is None:
        return
    try:
        os.kill(instance["pid"], signal.SIGTERM)
    except ProcessLookupError:
        return
    for _ in range(60):
        current = gateway_instance(profile)
        if current is None or current["pid"] != instance["pid"]:
            return
        time.sleep(0.2)
    raise ValueError("The previous NetScope gateway did not stop.")


def gateway_status(profile):
    instance = gateway_instance(profile)
    running = instance is not None and instance["fingerprint"] == hashlib.sha256(profile.read_bytes()).hexdigest() and (
        Path(f"/sys/class/net/{TUN}").exists()
    )
    connected = False
    if running and Path(f"/sys/class/net/{PPP}").exists():
        result = subprocess.run(("ip", "-j", "-4", "address", "show", "dev", PPP),
                                capture_output=True, text=True)
        if result.returncode == 0:
            connected = any(address.get("peer", address.get("address")) == PPP_PEER
                            for link in json.loads(result.stdout) for address in link.get("addr_info", []))
    return {"running": running, "connected": connected}


def check_config(profile):
    listen_ip, _, password, outbound = read_profile(profile)
    with tempfile.TemporaryDirectory(prefix="netscope-vpn-check-") as temporary:
        _, _, config = write_configs(Path(temporary), listen_ip, password, outbound)
        probe_config = json.loads(config.read_text())
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        probe_config["inbounds"] = [{"type": "mixed", "listen": "127.0.0.1", "listen_port": port}]
        config.write_text(json.dumps(probe_config))
        with ExitStack() as stack:
            process = start_process(stack, "sing-box", "run", "-c", str(config))
            for _ in range(30):
                if process.poll() is not None:
                    raise ValueError("The VPN profile could not start.")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise ValueError("The VPN probe did not start.")
            connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=8)
            stack.callback(connection.close)
            connection.set_tunnel("www.cloudflare.com", 443)
            connection.request("GET", "/cdn-cgi/trace")
            if connection.getresponse().status != 200:
                raise ValueError("The VPN region did not pass the HTTPS check.")


def run_gateway(profile):
    import fcntl

    fingerprint = hashlib.sha256(profile.read_bytes()).hexdigest()
    listen_ip, router_ip, password, outbound = read_profile(profile)
    direct_domains = routing_domains(json.loads(profile.read_text(encoding="utf-8-sig")).get("routing"))
    stopped = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopped.set())

    with ExitStack() as stack:
        lock = stack.enter_context(open("/run/lock/netscope-vpn.lock", "a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lan_interface = check_prerequisites(listen_ip, router_ip)
        direct_interface = None
        if direct_domains:
            routes = json.loads(run("ip", "-j", "-4", "route", "show", "table", "main", "default", capture_output=True).stdout)
            defaults = [route for route in routes if route.get("dev") and route["dev"] not in (PPP, TUN)]
            direct_interface = min(defaults, key=lambda route: route.get("metric", 0))["dev"] if defaults else None
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="netscope-vpn-", dir="/run")))
        ppp_dir, l2tp_config, sing_config = write_configs(directory, listen_ip, password, outbound, direct_domains, direct_interface)
        run("sing-box", "check", "-c", str(sing_config))

        run("nft", "-f", "-", input=firewall_rules(listen_ip, router_ip, lan_interface))
        stack.callback(run, "nft", "delete", "table", "inet", FIREWALL)
        sing_box = start_process(stack, "sing-box", "run", "-c", str(sing_config))
        tun_forwarding = Path(f"/proc/sys/net/ipv4/conf/{TUN}/forwarding")
        for _ in range(50):
            if stopped.is_set():
                return
            if sing_box.poll() is not None:
                raise ValueError("sing-box stopped during startup.")
            if tun_forwarding.exists():
                link = json.loads(run("ip", "-j", "link", "show", "dev", TUN, capture_output=True).stdout)[0]
                if "UP" in link["flags"]:
                    break
            stopped.wait(0.1)
        else:
            raise ValueError("sing-box did not create its TUN interface.")
        tun_forwarding.write_text("1\n")
        tun_forwarding.with_name("rp_filter").write_text("2\n")

        route_args = ("default", "dev", TUN, "table", ROUTE_TABLE)
        run("ip", "-4", "route", "add", *route_args)
        # The kernel may already have removed the route if the TUN interface went away.
        stack.callback(subprocess.run, ("ip", "-4", "route", "del", *route_args), stderr=subprocess.DEVNULL)
        rule_args = ("pref", RULE_PRIORITY, "iif", PPP, "lookup", ROUTE_TABLE)
        run("ip", "-4", "rule", "add", *rule_args)
        stack.callback(run, "ip", "-4", "rule", "del", *rule_args)

        # Mount private PPP options and credentials for this xl2tpd process tree only.
        l2tp = start_process(
            stack, "unshare", "--mount", "--propagation", "private", "--",
            "/bin/sh", "-c", 'mount --bind "$1" /etc/ppp || exit; shift; exec "$@"',
            "sh", str(ppp_dir), shutil.which("xl2tpd"), "-D", "-c", str(l2tp_config),
            "-p", str(directory / "xl2tpd.pid"), "-C", str(directory / "control"),
        )
        if stopped.wait(0.5):
            return
        if l2tp.poll() is not None:
            raise ValueError("xl2tpd stopped during startup.")
        state = directory / "state.json"
        state.write_text(json.dumps({"pid": os.getpid(), "fingerprint": fingerprint}))
        state.replace(STATE)
        stack.callback(STATE.unlink, missing_ok=True)
        print(f"L2TP listening on {listen_ip}:1701 for {router_ip}. Waiting for the router. Ctrl+C to stop.", flush=True)
        while not stopped.wait(0.5):
            if l2tp.poll() is not None or sing_box.poll() is not None:
                raise ValueError("A gateway process stopped. The L2TP gateway has been shut down.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, help="the netscope-vpn.json profile from the web panel")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--status", action="store_true", help="print readiness and PPP status for this profile")
    actions.add_argument("--stop", action="store_true", help="stop the gateway started with this profile path")
    actions.add_argument("--check", action="store_true", help="validate the profile without stopping the gateway")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, "Launch the gateway as root via sudo or WSL.\n")
    os.umask(0o077)
    try:
        if args.status:
            print(json.dumps(gateway_status(args.profile)))
        elif args.stop:
            stop_gateway(args.profile)
        elif args.check:
            check_config(args.profile)
        else:
            run_gateway(args.profile)
    except json.JSONDecodeError:
        parser.exit(1, "Gateway error: the profile is not valid JSON.\n")
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            parser.exit(1, "Gateway error: UDP port 1701 is already in use.\n")
        if error.errno == errno.EADDRNOTAVAIL:
            parser.exit(1, "Gateway error: the LAN IP is not assigned to Linux. Use mirrored networking in WSL.\n")
        if isinstance(error, BlockingIOError):
            parser.exit(1, "Gateway error: another NetScope gateway is already running.\n")
        parser.exit(1, f"Gateway error: {error}\n")
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Gateway error: {error}\n")


if __name__ == "__main__":
    main()
