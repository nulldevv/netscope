from fastapi import Header, HTTPException, status

from ..config import get_settings


async def require_token(authorization: str | None = Header(default=None)) -> None:
    expected = get_settings().access_token
    if expected in {"replace-with-a-local-token", "change-me-in-production"}:
        expected = "netscope-local-token"
    if not expected:
        return
    if authorization != f"Bearer {expected}":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Bearer token required")
