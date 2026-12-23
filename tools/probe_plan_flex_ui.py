# -*- coding: utf-8 -*-
"""向导灵活度控件与预览体检自检（临时库副本，不写真实库）。"""
import hashlib, json, os, shutil, sqlite3, sys, tempfile, time
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "src"))
REAL = Path(os.environ["APPDATA"]) / "RunTrainer"; real_db = REAL / "runtrainer.db"
TMP = Path(tempfile.mkdtemp(prefix="rt_planflex_probe_")); PD = TMP / "RunTrainer"; PD.mkdir(parents=True)
for suf in ("", "-wal", "-shm"):
    src = REAL / f"runtrainer.db{suf}"
    if src.exists(): shutil.copy2(src, PD / f"runtrainer.db{suf}")
os.environ["RUNTRAINER_DATA_DIR"] = str(TMP)
import webview  # noqa: E402
from runtrainer.api.bridge import Api  # noqa: E402
from runtrainer.app import _start_web_server  # noqa: E402
from runtrainer.db import database  # noqa: E402
database.migrate(); url = _start_web_server()
win = webview.create_window("probe-plan-flex", url, js_api=Api(), x=40, y=40, width=1350, height=900)
out = {}
def js(e): return win.evaluate_js(e)
def go():
    try:
        time.sleep(3.2)
        js("location.hash='#/goal'"); time.sleep(2.8)
        out["controls"] = js("(() => { const t=document.querySelector('#page-goal').textContent; return t.includes('周量递增幅度') && t.includes('减量恢复周节奏') && t.includes('自定义训练日') && t.includes('7 天（每天跑）'); })()")
        js("(() => { const d=Alpine.$data(document.querySelector('#page-goal')); d.form.race_date='2027-03-06'; d.form.distance_m=21097; d.form.base_weekly_km=45; d.form.run_days=5; d.form.long_run_weekday=5; d.form.vdotMode='manual'; d.form.manualVdot=50; d.form.trainingDaysMode='custom'; d.form.trainingDays=[0,2,4,6]; d.form.ramp_pct=0.05; d.form.recovery_every=3; return 1; })()")
        time.sleep(0.3)
        out["params"] = json.loads(js("JSON.stringify((() => { const d=Alpine.$data(document.querySelector('#page-goal')); const p=d.params(); return {td:p.plan.training_days, ramp:p.plan.ramp_pct, rec:p.plan.recovery_every, lr:p.plan.long_run_weekday}; })())"))
        js("(async () => { const d=Alpine.$data(document.querySelector('#page-goal')); await d.next2(); })()")
        time.sleep(4.0)
        out["preview"] = json.loads(js("JSON.stringify((() => { const d=Alpine.$data(document.querySelector('#page-goal')); const p=d.preview; if(!p) return {ok:false, step:d.step, loading:d.loading}; const chk=p.plan_check||{}; const lrs=p.workouts.filter(w=>w.kind==='LR').map(w=>new Date(w.date+'T00:00:00').getDay()); return {ok:true, ramp:chk.ramp_pct, rec:chk.recovery_every, easy:chk.easy_ratio, lrDays:[...new Set(lrs)], maxEasy:chk.max_easy_min, warnings:p.warnings.length}; })())"))
        time.sleep(0.5)
        out["preview_dom"] = js("(() => { const t=document.querySelector('#page-goal').textContent; return t.includes('轻松占比') && t.includes('恢复周') && t.includes('课表预览'); })()")
        out["ok"] = True
    except Exception as e:
        out["error"] = repr(e)
    finally:
        try: win.destroy()
        except Exception: pass
        print("PLAN_FLEX_PROBE " + json.dumps(out, ensure_ascii=False), flush=True)
webview.start(func=go)
