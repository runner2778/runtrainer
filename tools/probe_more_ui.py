"""「更多」页真机 UI 探针：真实数据库临时副本 + pywebview 启动，操作 DOM 验证渲染与交互。"""
import json, os, shutil, sqlite3, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REAL_DIR = Path(os.environ.get("APPDATA", "")) / "RunTrainer"
TMP = Path(tempfile.mkdtemp(prefix="runtrainer_more_probe_"))
PROBE_DATA = TMP / "RunTrainer"
PROBE_DATA.mkdir(parents=True, exist_ok=True)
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
window = webview.create_window("probe-more", url, js_api=Api(), width=1280, height=900)
out = {}

def js(expr):
    return window.evaluate_js(expr)

def settle(sec):
    time.sleep(sec)

def run_probe():
    try:
        settle(4)
        js("location.hash = '#/more'")
        settle(4)
        out["body_len"] = js("document.body.textContent.trim().length")
        out["nav_more"] = js("document.querySelector('a[href=\"#/more\"]') ? document.querySelector('a[href=\"#/more\"]').textContent : ''")
        out["more_html_len"] = js("document.querySelector('#page-more').innerHTML.length")
        out["text_ach"] = js("document.querySelector('#page-more').textContent.includes('成就')")
        out["badge_svgs"] = js("document.querySelectorAll('#page-more .more-badge-svg').length")
        out["pb_cards"] = js("document.querySelectorAll('#page-more .more-pb-card').length")
        # 成就数据状态
        out["ach_state"] = json.loads(js("""JSON.stringify((() => {
          const d = Alpine.$data(document.querySelector('#page-more'));
          return {total: d.ach ? d.ach.total : 0, unlocked: d.ach ? d.ach.unlocked_count : 0,
                  cats: d.ach ? d.ach.categories.length : 0, cards: d.ach ? d.ach.cards_total : 0,
                  families: d.achFamilies.length};
        })())"""))
        # 日记 tab
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('diary'); return 1; })()")
        settle(2)
        out["diary_tab"] = json.loads(js("""JSON.stringify({text: document.querySelector('#page-more').textContent.includes('写日记'),
          diaries: Alpine.$data(document.querySelector('#page-more')).diaries.length,
          opts: Alpine.$data(document.querySelector('#page-more')).opts.activities.length})"""))
        # 打开日记编辑（不保存）
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openDiary(); return 1; })()")
        settle(0.6)
        out["diary_editor"] = js("document.querySelector('#page-more').textContent.includes('写跑者日记')")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.diaryForm = null; return 1; })()")
        # 路线 tab
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('route'); return 1; })()")
        settle(1.5)
        out["route_tab"] = json.loads(js("""JSON.stringify({routes: document.querySelectorAll('#page-more .more-route-card').length,
          unlocked: Alpine.$data(document.querySelector('#page-more')).routes.filter(r=>r.unlocked).length,
          svgz: document.querySelectorAll('#page-more .more-route-svg').length})"""))
        # 装备 tab
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('gear'); return 1; })()")
        settle(1.5)
        out["gear_tab"] = json.loads(js("""JSON.stringify({acts: document.querySelectorAll('#page-more .more-gear-card').length,
          rows: Alpine.$data(document.querySelector('#page-more')).gearActs.length,
          hasBtn: document.querySelector('#page-more').textContent.includes('添加跑鞋')})"""))
        # 配速 tab + 自动换算
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('pace'); return 1; })()")
        settle(1.5)
        out["pace_tab"] = json.loads(js("""JSON.stringify({result: Alpine.$data(document.querySelector('#page-more')).paceResult,
          text: document.querySelector('#page-more').textContent.includes('3:48'),
          splits: document.querySelector('#page-more').textContent.includes('1:31')})"""))
        # 跑者名片 tab
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('id'); return 1; })()")
        settle(1.5)
        out["id_tab"] = json.loads(js("""JSON.stringify({pixelRects: document.querySelectorAll('#page-more .more-pixel-svg rect').length,
          hasCard: document.querySelector('#page-more').textContent.includes('我的跑者身份名片'),
          controls: document.querySelector('#page-more').textContent.includes('肯尼亚手环')})"""))
        # 截图识别按钮：打开活动页点「截图识别」是否打开表单并弹文件选择（不选文件，仅验证 form 被打开/不静默返回）
        js("location.hash = '#/activities'")
        settle(1.5)
        out["ocr_button"] = js("(() => { const b = [...document.querySelectorAll('#page-activities button')].find(x => x.textContent.includes('截图识别')); return !!b; })()")
    except Exception as e:
        out["error"] = repr(e)
    finally:
        print("PROBE_RESULT " + json.dumps(out, ensure_ascii=False, indent=2), flush=True)
        try:
            window.destroy()
        except Exception:
            pass

webview.start(func=run_probe)

