# -*- coding: utf-8 -*-
"""验证挑染/头灯颜色/鞋面DIY 渲染与交互（真库副本，不写真实库）。"""
import hashlib, json, os, shutil, sqlite3, sys, tempfile, time
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src"))
REAL = Path(os.environ["APPDATA"]) / "RunTrainer"
real_db = REAL / "runtrainer.db"
con = sqlite3.connect(real_db)
row = con.execute("SELECT value FROM more_events WHERE key='identity'").fetchone()
before = hashlib.sha256((row[0] if row else "").encode()).hexdigest()
TMP = Path(tempfile.mkdtemp(prefix="rt_avatar_probe_")); PD = TMP / "RunTrainer"; PD.mkdir(parents=True)
for suf in ("", "-wal", "-shm"):
    src = REAL / f"runtrainer.db{suf}"
    if src.exists(): shutil.copy2(src, PD / f"runtrainer.db{suf}")
os.environ["RUNTRAINER_DATA_DIR"] = str(TMP)
import webview  # noqa: E402
from runtrainer.api.bridge import Api  # noqa: E402
from runtrainer.app import _start_web_server  # noqa: E402
from runtrainer.db import database  # noqa: E402
database.migrate(); url = _start_web_server()
win = webview.create_window("probe-avatar-new", url, js_api=Api(), x=40, y=40, width=1350, height=900)
out = {}
def js(e): return win.evaluate_js(e)
def go():
    try:
        time.sleep(3)
        js("location.hash='#/more'"); time.sleep(3)
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.switchTab('id'); return 1; })()")
        time.sleep(2.5)
        out["controls"] = js("document.querySelector('#page-more').textContent.includes('挑染范围') && document.querySelector('#page-more .more-pixel-controls').textContent.includes('放大 DIY 鞋面图案') && document.querySelector('#page-more').textContent.includes('头灯颜色')")
        out["orig_pixel"] = json.loads(js("JSON.stringify(Alpine.$data(document.querySelector('#page-more')).ident.pixel)"))
        # hair highlight left/right/all
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.ident.pixel.hair_highlight='left'; d.ident.pixel.hair_highlight_color='#00ffaa'; return 1; })()")
        time.sleep(0.5)
        left_svg = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML")
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.ident.pixel.hair_highlight='right'; return 1; })()")
        time.sleep(0.5)
        right_svg = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML")
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.ident.pixel.hair_highlight='all'; return 1; })()")
        time.sleep(0.5)
        all_svg = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML")
        out["hair"] = {"left_has": "#00ffaa" in left_svg, "right_has": "#00ffaa" in right_svg,
                       "all_has": "#00ffaa" in all_svg, "left_ne_right": left_svg != right_svg,
                       "left_ne_all": left_svg != all_svg}
        # headlamp color
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.ident.pixel.headlamp=true; d.ident.pixel.headlamp_color='#ff0044'; return 1; })()")
        time.sleep(0.5)
        lamp_svg = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML")
        out["headlamp"] = {"has_color": "#ff0044" in lamp_svg, "has_beam": "#ff004466" in lamp_svg}
        # shoe DIY
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.openShoeDiy(); return 1; })()")
        time.sleep(0.5)
        out["diy_modal"] = js("document.querySelectorAll('#page-more .shoe-diy-cell').length")
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.shoeDiyColor='#ff00dd'; [0,1,7,8,14,20].forEach(i => d.paintShoeCell(i)); d.saveShoeDiy(); return 1; })()")
        time.sleep(0.6)
        shoe_svg = js("document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML")
        out["shoe"] = {"has_color": "#ff00dd" in shoe_svg, "pattern_len": js("(Alpine.$data(document.querySelector('#page-more')).ident.pixel.shoes_pattern||[]).length"), "diy_closed": js("Alpine.$data(document.querySelector('#page-more')).shoeDiy === null")}
        # 固定装扮方案槽位（3 个）
        out["slot_ui"] = js("document.querySelector('#page-more').textContent.includes('固定装扮方案（3 个槽位）')")
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.outfitSlots[0].name='自检方案'; d.saveSlot(d.outfitSlots[0]); return 1; })()")
        time.sleep(1.2)
        out["slot_saved"] = json.loads(js("""JSON.stringify((() => { const d=Alpine.$data(document.querySelector('#page-more')); const s=d.outfitSlots[0]; return {name:s.name, filled:!!s.pixel, hl:s.pixel && s.pixel.hair_highlight, shoe: !!(s.pixel && s.pixel.shoes_pattern && s.pixel.shoes_pattern.some(Boolean))}; })())"""))
        # 改动当前装扮后应用槽位1，应恢复保存时的装扮
        js("(() => { const d=Alpine.$data(document.querySelector('#page-more')); d.ident.pixel.hair_style='buzz'; d.ident.pixel.hair_highlight='none'; d.applySlot(d.outfitSlots[0]); return 1; })()")
        time.sleep(1.5)
        out["slot_applied"] = json.loads(js("""JSON.stringify((() => { const d=Alpine.$data(document.querySelector('#page-more')); return {hl:d.ident.pixel.hair_highlight, style:d.ident.pixel.hair_style, color:d.ident.pixel.hair_highlight_color}; })())"""))
        js("window.confirm = () => true; (() => { const d=Alpine.$data(document.querySelector('#page-more')); d.clearSlot(d.outfitSlots[0]); return 1; })()")
        time.sleep(1.0)
        out["slot_cleared"] = js("Alpine.$data(document.querySelector('#page-more')).outfitSlots[0].pixel === null")
        out["ok"] = True
    except Exception as e: out["error"] = repr(e)
    finally:
        try: win.destroy()
        except Exception: pass
        con2 = sqlite3.connect(real_db)
        r2 = con2.execute("SELECT value FROM more_events WHERE key='identity'").fetchone()
        after = hashlib.sha256((r2[0] if r2 else "").encode()).hexdigest()
        out["real_identity_unchanged"] = (before == after)
        try:
            con3 = sqlite3.connect(real_db)
            r3 = con3.execute("SELECT value FROM more_events WHERE key='identity:outfit_slots'").fetchone()
            out["real_slots_absent"] = (r3 is None)
        except Exception:
            out["real_slots_absent"] = None
        print("AVATAR_PROBE " + json.dumps(out, ensure_ascii=False), flush=True)
webview.start(func=go)
