"""反馈修复 UI 探针：仪表盘状态、自定义形象、成就详情、路线简化、随机造型。"""
import json, os, shutil, sys, tempfile, time
sys.stdout.reconfigure(encoding="utf-8")
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REAL_DIR = Path(os.environ.get("APPDATA", "")) / "RunTrainer"
TMP = Path(tempfile.mkdtemp(prefix="runtrainer_fb_probe_"))
PROBE_DATA = TMP / "RunTrainer"; PROBE_DATA.mkdir(parents=True, exist_ok=True)
for suffix in ("", "-wal", "-shm"):
    src = REAL_DIR / f"runtrainer.db{suffix}"
    if src.exists(): shutil.copy2(src, PROBE_DATA / f"runtrainer.db{suffix}")
os.environ["RUNTRAINER_DATA_DIR"] = str(TMP)

import webview  # noqa: E402
from runtrainer.api.bridge import Api  # noqa: E402
from runtrainer.app import _start_web_server  # noqa: E402
from runtrainer.db import database  # noqa: E402

database.migrate()
url = _start_web_server()
window = webview.create_window("probe-fb", url, js_api=Api(), width=1280, height=900)
out = {}

def js(expr): return window.evaluate_js(expr)
def settle(sec): time.sleep(sec)
def step(s): print("STEP", s, flush=True)

def run_probe():
    try:
        settle(3)
        js("location.hash = '#/dashboard'"); settle(4)
        out["dash_class"] = js("(document.querySelector('#page-dashboard .dash-runner-card')||{}).className || ''")
        out["dash_emoji"] = js("((document.querySelector('#page-dashboard .dash-mood-emoji')||{}).textContent || '')")
        out["dash_rects"] = js("document.querySelectorAll('#page-dashboard .dash-runner-svg .more-pixel-svg rect').length")
        js("location.hash = '#/more'"); settle(3)
        # 成就详情与数量
        out["ach_total"] = js("Alpine.$data(document.querySelector('#page-more')).ach.total")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.achShowAll = true; d.renderAchView(); return 1; })()")
        settle(0.8)
        out["ach_cards_all"] = js("document.querySelectorAll('#page-more .more-ach-card').length")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openAch(d.ach.achievements[0]); return 1; })()")
        settle(0.6)
        out["ach_modal"] = js("((document.querySelector('#page-more .more-ach-modal')||{}).textContent || '').slice(0,120)")
        out["ach_modal_has"] = js("(document.querySelector('#page-more').textContent.includes('达成条件') && document.querySelector('#page-more').textContent.includes('当前状况'))")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.achDetail=null; return 1; })()")
        out["pb_filters"] = js("Alpine.$data(document.querySelector('#page-more')).pbDistanceFilters().length")
        out["pb_rows"] = js("document.querySelectorAll('#page-more .more-pb-row').length")
        # 路线简化
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('route'); return 1; })()"); settle(1.5)
        out["routes_initial"] = js("Alpine.$data(document.querySelector('#page-more')).routes.length")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openRouteForm(); d.routeForm.name='测试文字路书'; d.routeForm.distance_km=5; d.routeForm.description='测试'; d.saveRoute(); return 1; })()")
        settle(1.5)
        out["routes_after_add"] = js("Alpine.$data(document.querySelector('#page-more')).routes.length")
        # 自定义形象分离 + 表情/发型/风格变化
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('id'); return 1; })()"); settle(2)
        out["heading_ok"] = js("document.querySelector('#page-more').textContent.includes('定义你的跑者形象')")
        out["controls"] = js("document.querySelectorAll('#page-more .more-pixel-controls .form-row').length")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); window.__svg1 = document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML; d.ident.pixel.expression='wink'; return 1; })()")
        settle(0.5)
        out["expr_changed"] = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML !== window.__svg1")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); window.__svg2 = document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML; d.ident.pixel.gender = d.ident.pixel.gender === 'male' ? 'female' : 'male'; return 1; })()")
        settle(0.5)
        out["gender_changed"] = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML !== window.__svg2")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.randomPixel(); return 1; })()")
        settle(0.5)
        out["random_style_pack"] = js("Alpine.$data(document.querySelector('#page-more')).ident.pixel.style_pack")
        out["random_changed"] = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML !== window.__svg2")
        js("location.hash = '#/settings'"); settle(2.5)
        out["settings_avatar_base"] = js("document.querySelectorAll('#page-settings .profile-avatar-box .more-pixel-svg rect').length")
        out["settings_text"] = js("((document.querySelector('#page-settings .profile-avatar-row')||{}).textContent||'').slice(0,80)")
        out["ok"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = repr(e)
    finally:
        try: window.destroy()
        except Exception: pass
        print("PROBE_RESULT " + json.dumps(out, ensure_ascii=False, indent=2), flush=True)


webview.start(func=run_probe)
