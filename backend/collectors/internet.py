import asyncio

import httpx


CHECK_URLS = (
    "https://spd-rudp.hostkey.ru/empty",
    "https://speedtest.selectel.ru/10MB",
)


async def internet_reachable() -> bool:
    async with httpx.AsyncClient(timeout=4, follow_redirects=False, trust_env=False) as client:
        async def responds(url: str) -> bool:
            try:
                response = await client.head(url)
                return 200 <= response.status_code < 400
            except httpx.HTTPError:
                return False

        return any(await asyncio.gather(*(responds(url) for url in CHECK_URLS)))
