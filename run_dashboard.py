"""راه‌انداز سرور: دروازهٔ بافی جلو، داشبورد بلک‌برد پشت، موتور بلک‌برد همیشه روشن.

- داشبورد بلک‌برد روی 127.0.0.1:20091 (فقط داخلی)
- AngryBird روی 20089 (پورت عمومی) و همه‌چیز را با دروازهٔ «باز شو بافی» رد می‌کند
- bb_engine.py موتور کاغذی را می‌چرخاند و snapshot واقعی را به /ingest می‌فرستد

اگر انگری‌برد بمیرد، داشبورد و موتور زنده می‌مانند و برعکس.
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
PUBLIC_PORT = os.environ.get("PORT", "20089")
INTERNAL_PORT = "20091"
INTERNAL_URL = f"http://127.0.0.1:{INTERNAL_PORT}"


def spawn(script: str, env_extra: dict):
    path = os.path.join(ROOT, script)
    if not os.path.exists(path):
        print(f"[boot] missing {script}", flush=True)
        return None
    env = dict(os.environ)
    env.pop("PORT", None)
    env.update(env_extra)
    print(f"[boot] starting {script} -> {env_extra}", flush=True)
    return subprocess.Popen([sys.executable, path], cwd=ROOT, env=env)


def start_gate():
    return spawn("angrybird_main.py", {"ANGRYBIRD_PORT": PUBLIC_PORT, "PROXY_TO": INTERNAL_URL})


def start_engine():
    return spawn("bb_engine.py", {
        "INGEST_URL": f"http://127.0.0.1:{PUBLIC_PORT}/ingest",
        "PROXY_TO": INTERNAL_URL,
    })


dashboard = spawn("run_dashboard_orig.py", {"PORT": INTERNAL_PORT})
gate = start_gate()
engine = start_engine()

if not dashboard and not gate:
    sys.exit(1)

while True:
    if dashboard is not None:
        code = dashboard.poll()
        if code is not None:
            print(f"[boot] dashboard exited {code}", flush=True)
            break
    if gate is not None and gate.poll() is not None:
        print("[boot] gate exited; restarting it", flush=True)
        gate = start_gate()
    if engine is not None and engine.poll() is not None:
        print("[boot] engine exited; restarting it", flush=True)
        engine = start_engine()
    time.sleep(3)
sys.exit(1)
