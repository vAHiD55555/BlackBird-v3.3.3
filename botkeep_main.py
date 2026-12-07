"""BotKeep single-process entrypoint.

Starts the BlackBird dashboard HTTP server and the paper-trading engine loop in
the same process (one workload, one process, no supervisor/sidecar). Reads the
HTTP port from PORT / SERVER_PORT / BLACKBIRD_PORT and binds to 0.0.0.0.

Usage:
    BOTKEEP_MODE=1 python botkeep_main.py
"""
from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if " #" in value:
            value = value.split(" #", 1)[0].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv(ROOT / ".env")

# Guard the new mode: existing KataBump deployment is untouched unless this is set.
os.environ.setdefault("BOTKEEP_MODE", "1")

import bb_engine  # noqa: E402
from blackbird.live.config import LiveConfig  # noqa: E402
from blackbird.live.feeds import AutoFeed  # noqa: E402
from blackbird.server import serve as serve_dashboard  # noqa: E402


def _port() -> int:
    for key in ("PORT", "SERVER_PORT", "BLACKBIRD_PORT"):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            try:
                return int(raw)
            except ValueError:
                continue
    return int(os.environ.get("BLACKBIRD_PORT", "8000"))


_STOP = threading.Event()


def _engine_loop() -> None:
    try:
        cfg_obj = LiveConfig.from_env()
        cfg_obj.mode = "paper"
        cfg_obj.ensure_dirs()
        feed = AutoFeed(cfg_obj.feed)
        cycle_seconds = max(15, int(getattr(bb_engine, "CYCLE_SECONDS", 60)))
        print(f"[botkeep] engine start: {cfg_obj.mode} {cfg_obj.symbol} "
              f"cycle={cycle_seconds}s feed={getattr(feed, 'active', '?')}", flush=True)
        while not _STOP.is_set():
            try:
                bb_engine.cycle(cfg_obj, feed)
            except Exception as exc:  # noqa: BLE001
                print(f"[botkeep] engine cycle error: {exc}", flush=True)
            _STOP.wait(cycle_seconds)
    except Exception as exc:  # noqa: BLE001
        print(f"[botkeep] engine loop crashed: {exc}", flush=True)


def main() -> None:
    port = _port()
    host = "0.0.0.0"

    engine_thread = threading.Thread(target=_engine_loop, name="blackbird-engine",
                                    daemon=True)
    engine_thread.start()

    dashboard_thread = threading.Thread(
        target=lambda: serve_dashboard(host=host, port=port),
        name="blackbird-dashboard", daemon=True)
    dashboard_thread.start()

    def _shutdown(signum=None, frame=None):
        print("[botkeep] shutting down", flush=True)
        _STOP.set()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(f"[botkeep] dashboard -> http://{host}:{port}", flush=True)
    try:
        while not _STOP.is_set():
            _STOP.wait(1.0)
    finally:
        _STOP.set()
        engine_thread.join(timeout=10)
        dashboard_thread.join(timeout=10)


if __name__ == "__main__":
    main()
