"""Install the Linux components used by the Windows gateway launcher."""

import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path


VERSION = "1.14.5"
RELEASES = {
    "x86_64": ("amd64", "ca57e405be6b7dc79a0efa91823a0cc4d81138cbe4a9aacbfd749c65e6fca3b2"),
    "aarch64": ("arm64", "1bd0560b1afd4695fb29a28f86131f8426f6cd3ac5f6e844cafae0ab6f493023"),
}


def install():
    packages = {"ip": "iproute2", "nft": "nftables", "pppd": "ppp", "xl2tpd": "xl2tpd"}
    missing = [package for tool, package in packages.items() if not shutil.which(tool)]
    if missing:
        new_l2tp = "xl2tpd" in missing
        subprocess.run(("apt-get", "update"), check=True)
        if new_l2tp:
            subprocess.run(("systemctl", "mask", "--runtime", "xl2tpd.service"), check=True)
        try:
            subprocess.run(("apt-get", "install", "-y", *missing), check=True,
                           env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
        finally:
            if new_l2tp:
                subprocess.run(("systemctl", "unmask", "--runtime", "xl2tpd.service"), check=True)
        if new_l2tp:
            subprocess.run(("systemctl", "disable", "--now", "xl2tpd.service"), check=True)
    if shutil.which("sing-box"):
        return

    release = RELEASES.get(platform.machine())
    if not release:
        raise ValueError("Install sing-box manually for this CPU architecture.")
    arch, expected_hash = release
    name = f"sing-box-{VERSION}-linux-{arch}"
    url = f"https://github.com/SagerNet/sing-box/releases/download/v{VERSION}/{name}.tar.gz"
    destination = Path("/usr/local/bin")
    with tempfile.TemporaryDirectory(dir=destination, prefix=".netscope-") as directory:
        archive_path = Path(directory) / "download.tar.gz"
        with urllib.request.urlopen(url, timeout=45) as response, archive_path.open("wb") as archive:
            shutil.copyfileobj(response, archive)
        checksum = hashlib.sha256()
        with archive_path.open("rb") as archive:
            for chunk in iter(lambda: archive.read(1024 * 1024), b""):
                checksum.update(chunk)
        if checksum.hexdigest() != expected_hash:
            raise ValueError("The sing-box release did not match its SHA-256 checksum.")
        binary = Path(directory) / "sing-box"
        with tarfile.open(archive_path) as archive, binary.open("wb") as output:
            member = archive.getmember(f"{name}/sing-box")
            if not member.isfile():
                raise ValueError("The sing-box archive does not contain a regular binary.")
            with archive.extractfile(member) as source:
                shutil.copyfileobj(source, output)
        binary.chmod(0o755)
        binary.replace(destination / "sing-box")


if __name__ == "__main__":
    install()
