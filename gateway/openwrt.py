"""Export an OpenWrt setup for a standard LAN with explicit IPv4 clients."""


def export_setup(path, listen_ip, password, devices):
    network = {
        "netscope_l2tp": {"": "interface", "proto": "l2tp", "server": listen_ip, "username": "netscope",
                          "password": password, "defaultroute": "0", "ipv6": "0", "peerdns": "0",
                          "checkup_interval": "20"},
        "netscope_route": {"": "route", "interface": "netscope_l2tp", "target": "0.0.0.0/0",
                           "gateway": "10.203.170.1", "table": "64201"},
    }
    for ip in devices:
        name = ip.replace(".", "_")
        match = {"": "rule", "in": "lan", "src": f"{ip}/32"}
        network[f"netscope_via_{name}"] = {**match, "priority": "10500", "lookup": "64201"}
        network[f"netscope_stop_{name}"] = {**match, "priority": "10501", "action": "prohibit"}
    firewall = {
        "netscope_l2tp": {"": "zone", "name": "netscope_l2tp", "network": "netscope_l2tp",
                          "input": "REJECT", "output": "ACCEPT", "forward": "REJECT", "masq": "1", "mtu_fix": "1"},
        "netscope_forward": {"": "forwarding", "src": "lan", "dest": "netscope_l2tp"},
    }
    commands = []
    for package, sections in (("network", network), ("firewall", firewall)):
        for name, settings in sections.items():
            for option, value in settings.items():
                target = f"{package}.{name}.{option}" if option else f"{package}.{name}"
                commands.append(f"set {target}='{value}'")

    script = """#!/bin/sh
set -eu
umask 077
if [ ! -x /lib/netifd/proto/l2tp.sh ]; then
    echo 'Install xl2tpd from System > Software first.' >&2
    exit 1
fi
if ! uci -q get network.lan >/dev/null; then
    echo 'A standard OpenWrt lan interface is required.' >&2
    exit 1
fi
if [ -n "$(uci changes network)$(uci changes firewall)" ]; then
    echo 'Apply or revert your pending network and firewall changes first.' >&2
    exit 1
fi
if ! uci batch <<'NETSCOPE_CONFIG'
""" + "\n".join(commands) + """
NETSCOPE_CONFIG
then
    uci revert network
    uci revert firewall
    exit 1
fi
uci commit network
uci commit firewall
/etc/init.d/network reload
/etc/init.d/firewall reload
ifup netscope_l2tp
echo 'OpenWrt L2TP configured. Check ifstatus netscope_l2tp after the tunnel starts.'
"""
    path.parent.mkdir(exist_ok=True)
    path.write_text(script, encoding="utf-8", newline="\n")
