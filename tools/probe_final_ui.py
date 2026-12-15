"""决赛 UI 验证：数据源切换 / 佳明 Personal API 面板 / 高驰连接面板 / 自定义 AI 面板。

在真实数据库的临时副本上启动真实 pywebview 窗口并操作 DOM（不改动 %APPDATA% 真库）。
用法：.venv\\Scripts\\python tools\\probe_final_ui.py
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))

REAL_DIR = Path(os.environ.get("APPDATA", "")) / "RunTrainer"
TMP = Path(tempfile.mkdtemp(prefix="runtrainer_probe_"))
# config.DATA_DIR = RUNTRAINER_DATA_DIR / "RunTrainer"
PROBE_DATA = TMP / "RunTrainer"
PROBE_DATA.mkdir(parents=True, exist_ok=True)
for suffix in ("", "-wal", "-shm"):
    src = REAL_DIR / f"runtrainer.db{suffix}"
    if src.exists():
        shutil.copy2(src, PROBE_DATA / f"runtrainer.db{suffix}")
if (PROBE_DATA / "runtrainer.db").exists():
    con = sqlite3.connect(PROBE_DATA / "runtrainer.db")
    con.execute("INSERT OR REPLACE INTO settings(key, value, updated_at) "
                "VALUES('data_source', 'coros', '2026-12-15T00:00:00+00:00')")
    con.commit()
    con.close()
os.environ["RUNTRAINER_DATA_DIR"] = str(TMP)

import webview  # noqa: E402

from runtrainer.api.bridge import Api  # noqa: E402
from runtrainer.app import _start_web_server  # noqa: E402
from runtrainer.db import database  # noqa: E402

database.migrate()
url = _start_web_server()
window = webview.create_window("probe", url, js_api=Api(), width=1280, height=900)
out = {}


def js(expr):
    return window.evaluate_js(expr)


def settle(sec):
    time.sleep(sec)


def run_probe():
    try:
        settle(4)
        out["boot_text_len"] = js("document.body.textContent.trim().length")
        js("location.hash = '#/settings'")
        settle(2.5)
        text = "document.querySelector('#page-settings').textContent || ''"
        out["settings_initial"] = json.loads(js(
            f"JSON.stringify({{hasSourceTitle: ({text}).includes('运动数据源'),"
            f" hasSelect: document.querySelectorAll('#page-settings select').length,"
            f" corosPanel: ({text}).includes('连接高驰账号'),"
            f" cards: document.querySelectorAll('#page-settings .card').length}})"))
        # 切到佳明 Personal API 面板
        js("(() => { const s = [...document.querySelectorAll('#page-settings select')]"
           ".find(x => [...x.options].some(o => o.value === 'garmin_personal'));"
           " s.value = 'garmin_personal'; s.dispatchEvent(new Event('change')); })()")
        settle(1.0)
        out["personal_panel"] = json.loads(js(
            f"JSON.stringify({{keyInput: ({text}).includes('Garmin Personal API Key'),"
            f" saveBtn: ({text}).includes('保存并测试连接'),"
            f" hint: ({text}).includes('只读'),"
            f" passwordInputs: document.querySelectorAll('#page-settings input[type=password]').length}})"))
        # 切到高驰面板
        js("(() => { const s = [...document.querySelectorAll('#page-settings select')]"
           ".find(x => [...x.options].some(o => o.value === 'coros'));"
           " s.value = 'coros'; s.dispatchEvent(new Event('change')); })()")
        settle(1.0)
        out["coros_panel"] = json.loads(js(
            f"JSON.stringify({{connectBtn: ({text}).includes('连接高驰账号'),"
            f" oauthHint: ({text}).includes('OAuth 2.0')}})"))
        # 切回佳明账号密码
        js("(() => { const s = [...document.querySelectorAll('#page-settings select')]"
           ".find(x => [...x.options].some(o => o.value === 'garmin_account'));"
           " s.value = 'garmin_account'; s.dispatchEvent(new Event('change')); })()")
        settle(0.8)
        out["account_panel"] = json.loads(js(
            f"JSON.stringify({{hasAccount: ({text}).includes('Garmin Connect 账号')}})"))
        # AI 教练：解锁 → 选自定义 → 出现 Base URL 输入
        js("(() => { const b = [...document.querySelectorAll('#page-settings button')]"
           ".find(x => x.textContent.includes('更改配置')); b && b.click(); })()")
        settle(0.8)
        js("(() => { const cards = [...document.querySelectorAll('#page-settings .card')];"
           " const ai = cards.find(c => c.querySelector('h2') && c.querySelector('h2').textContent.includes('AI 教练'));"
           " const s = ai && ai.querySelector('select'); if (!s) return;"
           " s.value = 'custom'; s.dispatchEvent(new Event('change')); })()")
        settle(0.8)
        out["ai_custom_panel"] = json.loads(js(
            "JSON.stringify({hasBaseUrl: document.querySelector('#page-settings').textContent.includes('Base URL'),"
            " placeholders: [...document.querySelectorAll('#page-settings input')].map(x=>x.placeholder).filter(Boolean).slice(0,8)})"))
        js("(() => { const b = [...document.querySelectorAll('#page-settings button')]"
           ".find(x => x.textContent.includes('放弃更改')); b && b.click(); })()")
        settle(0.5)
        # 教练页：本地自适应建议徽标 / AI 复评按钮 / 聊天区渲染
        js("location.hash = '#/coach'")
        settle(3.0)
        out["coach_page"] = json.loads(js(
            "JSON.stringify({textLen: (document.querySelector('#page-coach').textContent||'').length,"
            " hasAdviceTitle: (document.querySelector('#page-coach').textContent||'').includes('今日 AI 教练建议'),"
            " hasAdaptBadge: (document.querySelector('#page-coach').textContent||'').includes('本地自适应规则'),"
            " hasReassessBtn: (document.querySelector('#page-coach').textContent||'').includes('让 AI 教练再评估'),"
            " hasChat: (document.querySelector('#page-coach').textContent||'').includes('教练聊天')})"))
        out["ok"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = repr(e)
    finally:
        print("PROBE_RESULT " + json.dumps(out, ensure_ascii=False), flush=True)
        try:
            window.destroy()
        except Exception:  # noqa: BLE001
            pass


webview.start(func=run_probe)
