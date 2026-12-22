# -*- coding: utf-8 -*-
"""为 AI 通识课程个人作品报告截取真实应用界面（真库副本 + 真实 pywebview 窗口）。"""
import ctypes, ctypes.wintypes as wt, json, os, shutil, sys, tempfile, time
from pathlib import Path
from PIL import ImageGrab
sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REAL_DIR = Path(os.environ.get("APPDATA", "")) / "RunTrainer"
TMP = Path(tempfile.mkdtemp(prefix="runtrainer_shots_"))
PROBE_DATA = TMP / "RunTrainer"; PROBE_DATA.mkdir(parents=True, exist_ok=True)
for suffix in ("", "-wal", "-shm"):
    src = REAL_DIR / f"runtrainer.db{suffix}"
    if src.exists(): shutil.copy2(src, PROBE_DATA / f"runtrainer.db{suffix}")
os.environ["RUNTRAINER_DATA_DIR"] = str(TMP)
OUT = Path(r"C:\Users\27818\Desktop\SuperTrainer_报告截图")
OUT.mkdir(parents=True, exist_ok=True)

import webview  # noqa: E402
from runtrainer.api.bridge import Api  # noqa: E402
from runtrainer.app import _start_web_server  # noqa: E402
from runtrainer.db import database  # noqa: E402

database.migrate()
url = _start_web_server()
TITLE = "SuperTrainerReportShot"
window = webview.create_window(TITLE, url, js_api=Api(), x=60, y=50, width=1400, height=900, on_top=True)

user32 = ctypes.windll.user32

def capture(name):
    time.sleep(0.7)
    hwnd = user32.FindWindowW(None, TITLE)
    # 置顶并激活，避免被其它窗口（如 Word）遮挡
    user32.ShowWindow(hwnd, 5)
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)  # HWND_TOPMOST, NOMOVE|NOSIZE
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    time.sleep(0.7)
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
    path = OUT / name
    img.save(path)
    print("saved", name, img.size, flush=True)

def js(expr):
    return window.evaluate_js(expr)

def wait(sec):
    time.sleep(sec)

def run():
    try:
        wait(4)
        # 关闭任何可能残留的窄屏缩放，确保桌面布局
        js("window.scrollTo(0,0)")
        js("location.hash = '#/dashboard'")
        wait(4)
        capture("01_仪表盘.png")
        # 滚到成绩水平预估卡
        js("""(() => { const els = [...document.querySelectorAll('#page-dashboard h2')];
          const h = els.find(e => e.textContent.includes('成绩水平预估'));
          if (h) { h.scrollIntoView({block:'start'}); window.scrollBy(0, -70); }
          return !!h; })()""")
        wait(1.2)
        capture("02_成绩水平预估.png")
        js("location.hash = '#/vdot'"); wait(2.5)
        js("window.scrollTo(0,0)")
        capture("03_VDOT训练表.png")
        js("location.hash = '#/calendar'"); wait(3)
        js("window.scrollTo(0,0)")
        capture("04_日历课表.png")
        js("location.hash = '#/coach'"); wait(3.5)
        js("window.scrollTo(0,0)")
        capture("05_AI教练.png")
        js("location.hash = '#/more'"); wait(3.5)
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); if (d) { d.achShowAll = true; if (typeof d.renderAchView === 'function') d.renderAchView(); } window.scrollTo(0,0); return 1; })()")
        wait(1.2)
        capture("06_更多_成就与PB卡.png")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); if (d) d.switchTab('id'); window.scrollTo(0,0); return 1; })()")
        wait(2.5)
        capture("07_像素跑者与身份名片.png")
        js("location.hash = '#/health'"); wait(3)
        js("window.scrollTo(0,0)")
        capture("08_健康页.png")
        print("SHOTS_DONE " + json.dumps([p.name for p in sorted(OUT.glob('*.png'))], ensure_ascii=False), flush=True)
    except Exception as e:  # noqa: BLE001
        print("SHOTS_ERROR", repr(e), flush=True)
    finally:
        try: window.destroy()
        except Exception: pass


webview.start(func=run)
