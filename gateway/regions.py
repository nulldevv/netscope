"""Switch between locally configured VLESS outbounds on an existing gateway."""

import asyncio
import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from .connect import ROOT, ROUTERS, connect_router, select_profile, start_gateway, status, wsl_output
from .run import read_profile


CATALOG = ROOT / "data" / "vpn-regions.json"
switch_lock = Lock()


def restore_region_label(label: str) -> str:
    """Recover labels from the old Windows import that decoded UTF-8 as CP1251."""
    try:
        recovered = label.encode("cp1251").decode("utf-8")
    except UnicodeError:
        return label
    return recovered if re.search(r"[А-Яа-яЁё]", recovered) else label


def load_regions():
    try:
        catalog = json.loads(CATALOG.read_text(encoding="utf-8-sig"))
        profile = select_profile(catalog["profile"])
        regions = catalog["regions"]
        router = catalog.get("router", "miwifi")
        distro = catalog.get("distro", "Ubuntu")
        if (router not in ROUTERS or not isinstance(distro, str) or not distro or
                not isinstance(regions, dict) or not 1 <= len(regions) <= 20):
            raise ValueError()
        for code, region in regions.items():
            if (not re.fullmatch(r"[a-z0-9_-]{1,20}", code) or not isinstance(region["label"], str)
                    or not isinstance(region["vless"], dict)):
                raise ValueError()
            region["label"] = restore_region_label(region["label"])
            if not 1 <= len(region["label"]) <= 72:
                raise ValueError()
        return profile, router, distro, regions
    except FileNotFoundError:
        raise ValueError("Добавьте VPN-регионы в локальный файл data/vpn-regions.json.") from None
    except (OSError, KeyError, ValueError, AttributeError, TypeError):
        raise ValueError("Проверьте локальный файл data/vpn-regions.json.") from None


def list_regions():
    profile, _, _, regions = load_regions()
    _, _, _, outbound = read_profile(profile)
    return [(code, entry["label"], entry["vless"] == outbound) for code, entry in regions.items()]


def reconnect(distro, relative, router, listen_ip, router_ip, password):
    start_gateway(distro, relative, listen_ip, router_ip, restart=True, prepared=True)
    if router == "miwifi":
        asyncio.run(connect_router(distro, relative, listen_ip, router_ip, password, ()))
    else:
        for _ in range(24):
            if status(distro, relative)["connected"]:
                return
            time.sleep(2)
        raise ValueError("Роутер не восстановил L2TP-соединение.")


def switch_region(code):
    """Keep LAN credentials and routing, restoring the previous profile if reconnect fails."""
    if os.name != "nt":
        raise ValueError("Переключение региона рассчитано на запущенный шлюз Windows / WSL.")
    with switch_lock:
        profile, router, distro, regions = load_regions()
        if code not in regions:
            raise ValueError("Регион не найден. Откройте /vpn.")
        entry = regions[code]
        previous = profile.read_bytes()
        settings = json.loads(previous.decode("utf-8-sig"))
        listen_ip, router_ip, password, outbound = read_profile(profile)
        if outbound == entry["vless"]:
            return f"Регион уже выбран · {entry['label']}"
        relative = profile.relative_to(ROOT).as_posix()
        if not status(distro, relative)["connected"]:
            raise ValueError("Сначала подключите VPN-шлюз к роутеру.")
        settings["vless"] = entry["vless"]
        with TemporaryDirectory(dir=profile.parent, prefix=".netscope-switch-") as temporary:
            candidate = Path(temporary) / "profile.json"
            backup = candidate.with_name("previous.json")
            candidate.write_text(json.dumps(settings, ensure_ascii=False) + "\n", encoding="utf-8")
            backup.write_bytes(previous)
            try:
                wsl_output(distro, "python3", "gateway/run.py", "--check", candidate.relative_to(ROOT).as_posix())
            except (OSError, subprocess.SubprocessError):
                raise ValueError("Выбранный регион не ответил на проверку VPN. Текущий регион сохранён.") from None
            if profile.read_bytes() != previous:
                raise ValueError("VPN-профиль был изменён. Откройте /vpn и повторите выбор.")
            candidate.replace(profile)
            try:
                reconnect(distro, relative, router, listen_ip, router_ip, password)
            except (OSError, ValueError, subprocess.SubprocessError):
                backup.replace(profile)
                try:
                    reconnect(distro, relative, router, listen_ip, router_ip, password)
                except (OSError, ValueError, subprocess.SubprocessError):
                    raise ValueError("Прежний профиль восстановлен. Проверьте подключение L2TP на роутере.") from None
                raise ValueError("Переключение не удалось. Прежний регион восстановлен.") from None
        return f"VPN подключён · {entry['label']}"
