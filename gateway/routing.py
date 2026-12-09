import re

# Cyrillic top-level domains delegated in the IANA DNS root zone.
CYRILLIC_ZONES = (
    "москва", "қаз", "католик", "онлайн", "сайт", "срб", "бг", "бел", "орг",
    "дети", "мкд", "ею", "ком", "укр", "мон", "рус", "рф",
)
VPN_DNS = "vpn-dns"


def routing_domains(routing):
    """Return direct suffixes, or an empty tuple for a full-VPN profile."""
    if routing is None:
        return ()
    if not isinstance(routing, dict) or routing.get("mode") not in ("full", "split"):
        raise ValueError("VPN routing mode must be full or split.")
    if routing["mode"] == "full":
        return ()
    extra = routing.get("direct_domains", [])
    if not isinstance(extra, list) or not all(isinstance(name, str) for name in extra):
        raise ValueError("Direct domains must be a list of suffixes.")
    domains = []
    for suffix in ("ru", *CYRILLIC_ZONES, *extra):
        label = suffix.strip().removeprefix(".").removesuffix(".")
        try:
            hostname = label.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise ValueError("Enter domain suffixes without URLs, ports, or wildcards.") from None
        if len(hostname) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                                          for part in hostname.split(".")):
            raise ValueError("Enter domain suffixes without URLs, ports, or wildcards.")
        if re.fullmatch(r"[0-9.]+", hostname):
            raise ValueError("Direct routing accepts domain names, not IP addresses.")
        domains.append(hostname)
    return tuple(dict.fromkeys(domains))


def add_split_routing(config, domains, interface):
    if not interface:
        raise ValueError("Split routing requires an IPv4 uplink with a default route.")
    direct_match = {"domain_suffix": list(domains), "domain_regex": [r"\p{Cyrillic}"]}
    config["outbounds"].append({"type": "direct", "tag": "direct", "bind_interface": interface})
    config["dns"]["servers"].append({"type": "https", "tag": VPN_DNS, "server": "1.1.1.1", "detour": "vless"})
    config["dns"]["final"] = VPN_DNS
    config["dns"]["rules"] = [{**direct_match, "action": "route", "server": "system-dns"}]
    config["route"]["rules"] = [
        {"action": "sniff", "sniffer": ["http", "tls", "quic", "dns"]},
        {"protocol": "dns", "action": "hijack-dns"},
        {**direct_match, "action": "route", "outbound": "direct"},
    ]
