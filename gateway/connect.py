"""Set up the NetScope gateway in WSL and connect a supported router."""

import argparse
import asyncio
import base64
import ipaddress
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .run import read_profile


ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ROUTERS = {
    "miwifi": "VPN → Добавить сервис → L2TP",
    "tp-link": "ER605 / SafeStream: VPN → L2TP → L2TP Client. IPSec Encryption: Unencrypted.",
    "d-link": "DSR: VPN → L2TP VPN → Client, затем Status → Active VPNs → Connect.",
    "openwrt": "LuCI → Network → Interfaces → Add new interface → L2TP. Нужен пакет xl2tpd.",
    "generic": "Откройте VPN-клиент роутера и добавьте профиль обычного L2TP.",
}


def encoded_ps(code):
    return base64.b64encode(("$ErrorActionPreference = 'Stop'; " + code).encode("utf-16-le")).decode("ascii")


def powershell(code):
    return subprocess.run(("powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded_ps(code)),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
                          creationflags=NO_WINDOW).stdout.decode("ascii").strip()


def gateway_mac(address):
    return powershell(f"""
        $nic = Get-NetIPAddress -AddressFamily IPv4 -IPAddress '{address}'
        (Get-NetAdapter -InterfaceIndex $nic.InterfaceIndex).MacAddress
    """).replace("-", ":").upper()


def ensure_firewall(listen_ip, router_ip):
    matches = f"""
        $rule = Get-NetFirewallHyperVRule -Name NetScopeL2TP -ErrorAction SilentlyContinue
        $same = $rule -and $rule.Enabled -eq 'True' -and $rule.Action -eq 'Allow' `
            -and $rule.Direction -eq 'Inbound' -and $rule.Protocol -eq 'UDP' `
            -and @($rule.LocalPorts).Count -eq 1 -and $rule.LocalPorts -contains '1701' `
            -and @($rule.LocalAddresses).Count -eq 1 -and $rule.LocalAddresses -contains '{listen_ip}' `
            -and @($rule.RemoteAddresses).Count -eq 1 -and $rule.RemoteAddresses -contains '{router_ip}' `
            -and $rule.VMCreatorId.Trim('{{','}}') -eq '40E0AC32-46A5-438A-A0B2-2B479E8F2E90'
    """
    if powershell(matches + "if ($same) { 'ready' }") == "ready":
        return
    print("Подтвердите запрос Windows для правила L2TP.", flush=True)
    admin_code = encoded_ps(matches + f"""
        if ($same) {{ exit 0 }}
        if ($rule) {{ throw 'Existing NetScopeL2TP rule has a different configuration.' }}
        New-NetFirewallHyperVRule -Name NetScopeL2TP -DisplayName 'NetScope L2TP' `
            -VMCreatorId '{{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}}' `
            -Direction Inbound -Action Allow -Protocol UDP -LocalPorts 1701 `
            -LocalAddresses '{listen_ip}' -RemoteAddresses '{router_ip}' | Out-Null
    """)
    try:
        powershell(f"""
            $p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -PassThru -WindowStyle Hidden `
                -ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{admin_code}'
            exit $p.ExitCode
        """)
    except subprocess.CalledProcessError:
        raise ValueError("Windows не разрешила создать правило L2TP. Проверьте права и существующее правило NetScopeL2TP.") from None
    if powershell(matches + "if ($same) { 'ready' }") != "ready":
        raise ValueError("Не удалось подтвердить правило Windows для роутера.")


def wsl_command(distro, *command):
    return ("wsl.exe", "-d", distro, "-u", "root", "--cd", str(ROOT), "--", *command)


def wsl_output(distro, *command):
    return subprocess.run(wsl_command(distro, *command), check=True, timeout=25,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          creationflags=NO_WINDOW).stdout.decode("utf-8").strip()


def status(distro, profile):
    return json.loads(wsl_output(distro, "python3", "gateway/run.py", "--status", profile))


def start_gateway(distro, profile, listen_ip, router_ip, restart=False, prepared=False):
    if wsl_output(distro, "wslinfo", "--networking-mode") != "mirrored":
        raise ValueError("В WSL нужен режим mirrored. Инструкция есть в разделе VPN-шлюза README.")
    addresses = json.loads(wsl_output(distro, "ip", "-j", "-4", "address", "show"))
    if not any(ip.get("local") == listen_ip for link in addresses for ip in link.get("addr_info", [])):
        raise ValueError("IP компьютера из профиля не найден в WSL. Проверьте адрес LAN.")
    if not prepared:
        subprocess.run(wsl_command(distro, "python3", "gateway/prepare.py"), check=True, timeout=600,
                       creationflags=NO_WINDOW)
        ensure_firewall(listen_ip, router_ip)
    if restart:
        wsl_output(distro, "python3", "gateway/run.py", "--stop", profile)
    if status(distro, profile)["running"]:
        return None
    if wsl_output(distro, "ss", "-Hlun", "sport = :1701"):
        raise ValueError("UDP 1701 занят. Остановите прежний экземпляр шлюза и повторите запуск.")

    log_path = ROOT / "data" / "vpn-gateway.log"
    log_path.parent.mkdir(exist_ok=True)
    with log_path.open("ab") as log:
        process = subprocess.Popen(wsl_command(distro, "python3", "gateway/run.py", profile),
                                   stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   creationflags=NO_WINDOW)
    for _ in range(30):
        if process.poll() is not None:
            break
        if status(distro, profile)["running"]:
            print("Шлюз L2TP запущен.", flush=True)
            return process
        time.sleep(0.5)
    raise ValueError(f"Шлюз не подтвердил запуск. Журнал {log_path}")


async def connect_router(distro, profile, listen_ip, router_ip, password, devices):
    from .miwifi import device_mac, open_miwifi

    mac = device_mac(gateway_mac(listen_ip))
    devices = {device_mac(value) for value in devices}
    adapter = open_miwifi(router_ip)
    try:
        result = await adapter.connect()
        if not result.supported:
            raise ValueError(result.reason)
        identifier = await adapter.configure(listen_ip, password, mac, devices)
        for attempt in range(30):
            gateway = status(distro, profile)
            if not gateway["running"]:
                raise ValueError("Шлюз остановился. Проверьте data/vpn-gateway.log.")
            if gateway["connected"] and await adapter.vpn_connected(identifier):
                print("MiWiFi подключён. Шлюз подтвердил активную PPP-сессию.")
                return
            if attempt == 8 and not gateway["connected"]:
                await adapter.retry_connection(identifier)
            await asyncio.sleep(2)
        raise ValueError("MiWiFi не подтвердил подключение. Шлюз продолжает работать, проверьте VPN в админке.")
    finally:
        await adapter.disconnect()


def select_profile(profile):
    if profile is None:
        choices = sorted(ROOT.glob("netscope-vpn*.json"))
        if len(choices) != 1:
            raise ValueError("Положите JSON из NetScope в папку проекта и укажите его через --profile.")
        profile = choices[0]
    path = (ROOT / profile).resolve(strict=True)
    if not path.is_relative_to(ROOT):
        raise ValueError("Профиль должен находиться в папке проекта NetScope.")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="путь до VPN-профиля относительно папки проекта")
    parser.add_argument("--router", choices=ROUTERS, default="miwifi")
    parser.add_argument("--distro", default="Ubuntu", help="дистрибутив WSL 2")
    parser.add_argument("--restart", action="store_true", help="перезапустить шлюз после изменения текущего профиля")
    parser.add_argument("--device", action="append", default=[], help="MAC для MiWiFi или IPv4 для OpenWrt, можно повторять")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Этот запуск рассчитан на Windows с WSL 2.")
    if args.device and args.router not in ("miwifi", "openwrt"):
        parser.error("--device применяется для MiWiFi и OpenWrt.")
    try:
        profile = select_profile(args.profile)
        listen_ip, router_ip, password, _ = read_profile(profile)
        relative = profile.relative_to(ROOT).as_posix()
        if args.router == "openwrt" and args.device:
            targets = sorted({str(ipaddress.IPv4Address(ip)) for ip in args.device})
            if {listen_ip, router_ip}.intersection(targets):
                raise ValueError("Не добавляйте адрес роутера или ПК-шлюза в список устройств OpenWrt.")
        else:
            targets = []
        start_gateway(args.distro, relative, listen_ip, router_ip, restart=args.restart)
        if args.router == "miwifi":
            asyncio.run(connect_router(args.distro, relative, listen_ip, router_ip, password, args.device))
        elif targets:
            from .openwrt import export_setup

            path = ROOT / "data" / "netscope-openwrt.sh"
            export_setup(path, listen_ip, password, targets)
            print(f"Скрипт настройки OpenWrt готов: {path}")
        else:
            print(ROUTERS[args.router])
            print(f"Сервер {listen_ip}, пользователь netscope, пароль в поле password файла {profile.name}.")
            print("Выберите устройства в маршрутизации VPN и оставьте ПК-шлюз на прямом подключении.")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"NetScope VPN — {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
