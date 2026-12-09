"""Keep the local NetScope service running under Windows Task Scheduler."""

import http.client
import json
import logging
import signal
import socket
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Event
from time import monotonic


ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
PORT = 8000
CHECK_SECONDS = 5
STARTUP_GRACE = 45
MAX_MISSES = 4
LOG_SIZE = 5 * 1024 * 1024
logger = logging.getLogger("netscope-supervisor")


def port_in_use() -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=2):
            return True
    except OSError:
        return False


def server_healthy() -> bool:
    connection = http.client.HTTPConnection(HOST, PORT, timeout=3)
    try:
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        if response.status != 200:
            return False
        return json.loads(response.read(256)) == {"service": "netscope", "healthy": True}
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def supervise(stopped: Event, server_log: Path) -> None:
    port_reported = False
    while not stopped.is_set():
        if port_in_use():
            if not port_reported:
                logger.info("Port %s already has a listener. Waiting without starting another process.", PORT)
                port_reported = True
            stopped.wait(CHECK_SECONDS)
            continue
        port_reported = False
        if server_log.exists() and server_log.stat().st_size > LOG_SIZE:
            server_log.replace(server_log.with_suffix(".log.1"))
        with server_log.open("ab", buffering=0) as output:
            child = subprocess.Popen((
                sys.executable, "-X", "utf8", "-m", "uvicorn", "backend.main:app",
                "--host", HOST, "--port", str(PORT), "--no-access-log",
            ), cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW)
        logger.info("Started NetScope, PID %s", child.pid)
        deadline = monotonic() + STARTUP_GRACE
        misses = 0
        try:
            while child.poll() is None and not stopped.wait(CHECK_SECONDS):
                if monotonic() < deadline:
                    continue
                misses = 0 if server_healthy() else misses + 1
                if misses >= MAX_MISSES:
                    logger.warning("NetScope did not answer health checks. Restarting PID %s.", child.pid)
                    break
        finally:
            if child.poll() is None:
                child.terminate()
            code = child.wait()
            logger.info("NetScope PID %s exited with code %s", child.pid, code)
        stopped.wait(CHECK_SECONDS)


def main() -> None:
    directory = ROOT / "data"
    directory.mkdir(exist_ok=True)
    handler = RotatingFileHandler(directory / "netscope-supervisor.log", maxBytes=LOG_SIZE, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    stopped = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stopped.set())
    supervise(stopped, directory / "netscope-server.log")


if __name__ == "__main__":
    main()
