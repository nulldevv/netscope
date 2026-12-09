from cryptography.fernet import InvalidToken

from ..models.entities import Router
from ..security.crypto import decrypt_secret


def read_credentials(router: Router) -> dict:
    credentials = router.credentials
    if credentials is None:
        return {}
    try:
        return {
            "username": credentials.username,
            "secret": decrypt_secret(credentials.secret_encrypted),
            "snmp_version": credentials.snmp_version,
            "snmp_community": decrypt_secret(credentials.snmp_community_encrypted),
            "snmp_auth_key": decrypt_secret(credentials.snmp_auth_encrypted),
            "snmp_privacy_key": decrypt_secret(credentials.snmp_privacy_encrypted),
            **(router.snmp_options or {}),
            **(router.openwrt_options or {}),
            **(router.web_options or {}),
        }
    except InvalidToken as exc:
        raise ValueError("Re-enter the router credentials. The saved values could not be decrypted.") from exc
