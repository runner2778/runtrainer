"""快速诊断仪表盘像素跑者探针（逐步打印）."""
import json, os, shutil, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REAL_DIR = Path(os.environ.get("APPDATA", "")) / "RunTrainer"
TMP = Path(tempfile.mkdtemp(prefix="runtrainer_runner_probe_"))
PROBE_DATA = TMP / "RunTrainer"; PROBE_DATA.mkdir(parents=True, exist_ok=True)
for suffix in ("", "-wal", "-shm"):
    src = REAL_DIR / f"runtrainer.db{suffix}"
    if src.exists():
        shutil.copy2(src, PROBE_DATA / f"runtrainer.db{suffix}")
os.environ["RUNTRAINER_DATA_DIR"] = str(TMP)

import webview  # noqa: E402
from runtrainer.api.bridge import Api  # noqa: E402
from runtrainer.app import _start_web_server  # noqa: E402
from runtrainer.db import database  # noqa: E402

database.migrate()
url = _start_web_server()
window = webview.create_window("probe-runner", url, js_api=Api(), width=1280, height=900)
out = {}


def js(expr): return window.evaluate_js(expr)
def step(msg): print("STEP", msg, flush=True)
def settle(sec): time.sleep(sec)


def run_probe():
    try:
        settle(3); step("boot")
        out["body_len"] = js("document.body.textContent.trim().length")
        js("location.hash = '#/dashboard'")
        settle(4); step("dash")
        out["dash_html_len"] = js("(document.querySelector('#page-dashboard')||{}).innerHTML ? document.querySelector('#page-dashboard').innerHTML.length : -1")
        out["dash_runner_card"] = js("document.querySelectorAll('#page-dashboard .dash-runner-card').length")
        out["dash_svg_rects"] = js("document.querySelectorAll('#page-dashboard .dash-runner-svg .more-pixel-svg rect').length")
        out["dash_text"] = js("((document.querySelector('#page-dashboard .dash-runner-card') || {}).textContent || '').slice(0,160)")
        out["dash_state"] = json.loads(js("JSON.stringify((() => { const dd = Alpine.$data(document.querySelector('#page-dashboard')); const s = dd && dd.d && dd.d.runner; return s ? {mood:s.mood, mood_label:s.mood_label, action:s.action, outfit:s.outfit, outfit_label:s.outfit_label} : null; })())"))
        step("dash state ok")
        js("location.hash = '#/settings'")
        settle(3); step("settings")
        out["settings_avatar_svgs"] = js("document.querySelectorAll('#page-settings .profile-avatar-box .more-pixel-svg').length")
        out["settings_avatar_rects"] = js("document.querySelectorAll('#page-settings .profile-avatar-box .more-pixel-svg rect').length")
        out["settings_birthday_input"] = js("!!document.querySelector('#page-settings input[placeholder=\"MM-DD\"]')")
        out["settings_avatar_text"] = js("((document.querySelector('#page-settings .profile-avatar-row') || {}).textContent || '').slice(0,120)")
        step("settings ok")
        js("location.hash = '#/more'")
        settle(2.5); step("more")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('id'); return 1; })()")
        settle(2); step("more id")
        out["more_pixel_rects"] = js("document.querySelectorAll('#page-more .more-pixel-svg rect').length")
        out["more_heading"] = js("(document.querySelector('#page-more').textContent.includes('定义你的跑者形象'))")
        out["more_controls"] = js("document.querySelectorAll('#page-more .more-pixel-controls .form-row').length")
        out["ok"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = repr(e)
    finally:
        print("PROBE_RESULT " + json.dumps(out, ensure_ascii=False, indent=2), flush=True)
        try: window.destroy()
        except Exception: pass


webview.start(func=run_probe)
