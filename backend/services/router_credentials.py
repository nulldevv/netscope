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
        }
    except InvalidToken as exc:
        raise ValueError("Re-enter the router credentials. The saved values could not be decrypted.") from exc
