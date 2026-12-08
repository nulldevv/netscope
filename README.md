# NetScope

NetScope is a local-first network monitoring service with a FastAPI backend, SQLite persistence, adapter-based protocol support, a WebSocket channel, and a dark responsive dashboard.

## Run locally

```powershell
cd netscope
python -m pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn backend.main:app --reload
```

Open `http://127.0.0.1:8000`. The default local bearer token is `netscope-local-token`, which can be changed in `.env`.

## Run with Docker

```powershell
docker compose up --build
```

## Data model and adapters

ICMP collects reachability, latency and packet loss. Compatible Xiaomi firmware supplies router uptime, WAN connection state, LAN interface enablement, WAN byte counters, and device traffic. NetScope calculates WAN speeds from consecutive counters and uses the firmware's reported per-device rates. Unsupported or missing metrics appear as N/A. SNMP, SSH and the generic HTTP API are placeholders in this build.

Dashboard, Devices and Traffic share a period selector for all stored history or the last 30, 15, 5 or 1 minute. Volume totals count valid counter increases between samples inside the period. A missing measurement or counter reset leaves a gap in the total. NetScope starts device history at the first collection with the updated adapter.

For a saved Xiaomi router, open **Routers → Edit**, select **Xiaomi MiWiFi** or **Auto detect**, and enter the password used on the router's local administration page. Use **Test connection** to check the entered password, then **Save router** to enable monitoring. Login uses the firmware's password challenge automatically. Polling uses the local web interface over HTTP. Telnet is unnecessary.

**Тест скорости** measures download, upload, HTTPS latency and jitter from the browser to the public HOSTKEY LibreSpeed server in Moscow. Measurements run on demand and transfer up to 128 MiB using generated test data. Leaving the page or selecting **Отменить** stops the active measurement.

The **Speedtest by Ookla** option opens the official Speedtest.net site in a new tab. To use an embedded test, enter the HTTPS URL of a Speedtest Custom test you manage and authorize this NetScope address in its Embedded Test URLs.

Run NetScope on localhost and set a private `SECRET_KEY` before saving router credentials on a fresh installation. It derives the encryption key for the stored credentials. If you change it later, re-enter the saved router passwords.

## Test

```powershell
pytest -q
```
