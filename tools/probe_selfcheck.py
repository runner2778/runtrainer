"""「更多」全功能自检 UI 探针：随机形象矩阵、男女/赤手、日记/路线/装备/换算/成就/设置/仪表盘。"""
import json, os, shutil, sys, tempfile, time
sys.stdout.reconfigure(encoding="utf-8")
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
REAL_DIR = Path(os.environ.get("APPDATA", "")) / "RunTrainer"
TMP = Path(tempfile.mkdtemp(prefix="runtrainer_selfcheck_"))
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
window = webview.create_window("selfcheck", url, js_api=Api(), width=1280, height=900)
out = {}

def js(expr): return window.evaluate_js(expr)
def settle(sec): time.sleep(sec)
def wait_flag(flag, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = js(f"JSON.stringify(window.{flag} || null)")
            val = json.loads(r) if r else None
            if val and val.get("done"):
                return val
        except Exception:
            pass
        time.sleep(0.3)
    return {"done": False, "error": "timeout"}

def run_probe():
    try:
        settle(3)
        js("window.__scErrs = []; window.addEventListener('error', (e) => window.__scErrs.push('[' + (window.__stage||'') + '] ' + String(e.message || e) + ' | ' + (e.filename || '') + ':' + (e.lineno || '') + ' | ' + ((e.error && e.error.stack) || '').toString().slice(0, 400))); window.addEventListener('unhandledrejection', (e) => window.__scErrs.push('[' + (window.__stage||'') + '] REJECT ' + String(e.reason) + ' | ' + ((e.reason && e.reason.stack) || '').toString().slice(0, 400)));")
        js("location.hash = '#/more'"); settle(3)
        js("""(() => {
          window.__matrix = {done:false};
          (async () => {
            const errors = []; let n = 0;
            try {
              const mod = await import(new URL('js/pixel_runner.js', location.href).href);
              const exps = ['smile','happy','laugh','focus','cool','wink','surprised','shocked','sleepy','determined','serious','sad','angry','blush','deadpan','smirk','star'];
              const hairs = ['short','buzz','medium','long','ponytail','bun','mohawk','bald','afro','curly','twintails','braids','spiky','side_part','undercut'];
              const tops = ['singlet','tank','tshirt','crop','long_sleeve','jacket','hoodie','shirtless','sports_bra'];
              const styles = ['none','elite','kipchoge','ekiden','national','trail','night','winter','summer','retro','street','champion','suit','track_club','hero','focus_mode','nike_elite','adidas_classic','asics_stable','on_cloud','lining_red','xtep_champ','brooks_retro','hoka_cloud','salomon_trail','mizuno_wave','nb_heritage','puma_speed'];
              const outfits = [null,'christmas','spring','newyear','birthday','halloween','midautumn','dragonboat','nationalday','valentine','qixi','lantern','children','teacher','double11'];
              const moods = ['normal','energetic','radiant','tired','dark_circles'];
              for (const gender of ['male','female']) for (const exp of exps) for (const hair of hairs) for (const top of tops) {
                n++;
                try {
                  const cells = mod.runnerCells({ gender, expression: exp, hair_style: hair, top_type: top,
                    style_pack: styles[n % styles.length], outfit: outfits[n % outfits.length], mood: moods[n % moods.length],
                    bib: n % 3 !== 0, style: n });
                  if (!cells || !cells.length) errors.push('empty:' + gender + '/' + exp + '/' + hair + '/' + top);
                  for (const c of cells) { if (c.length !== 5 || c.some((v) => typeof v === 'number' && !isFinite(v)) || c[2] <= 0 || c[3] <= 0) { errors.push('badcell:' + gender + '/' + exp + '/' + hair + '/' + top); break; } }
                } catch (e) { errors.push('throw:' + gender + '/' + exp + '/' + hair + '/' + top + ':' + (e && e.message)); }
              }
              // 随机 300 组任意组合（含全部新字段）
              const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
              for (let i = 0; i < 300; i++) {
                n++;
                try {
                  const p = { gender: pick(['male','female']), skin: pick(['#fde0c8','#8d5524']), body: pick(['slim','normal','athletic','strong','stocky']),
                    hair_style: pick(hairs), hair_color: pick(['#1f2937','#f8fafc','#dc2626']), expression: pick(exps),
                    top_type: pick(tops), top_color: pick(['#e03131','#2563eb']), bib: Math.random() < .5,
                    bottom_type: pick(['shorts','split_shorts','half_tights','tights','pants','skirt']), bottom_color: pick(['#1f2937','#f8fafc']),
                    socks: pick(['white','black','red','striped','none']), shoes_type: pick(['carbon','daily','trail','track','racing']),
                    shoes_color: pick(['#22d3ee','#facc15']), shoes_accent: pick(['#f8fafc','#111827']),
                    watch: pick(['garmin','none']), watch_color: pick(['#0ea5e9','#ef4444']), headwear: pick(['none','cap','visor','beanie','headband']),
                    headwear_color: pick(['#111827','#f8fafc']), glasses_type: pick(['none','round','sunglasses','sports']), earphones: pick(['none','earbuds','headphones']),
                    beard: pick(['none','stubble','mustache','goatee','full']), neckwear: pick(['none','buff','scarf']), neckwear_color: pick(['#e03131']),
                    arm_sleeves: pick(['none','white','black','top','neon']), armband: Math.random() < .4, hydration_vest: Math.random() < .4,
                    running_belt: Math.random() < .4, gloves: Math.random() < .4, knee_band: Math.random() < .4, reflective_vest: Math.random() < .4,
                    headlamp: Math.random() < .4, sash: Math.random() < .4, sash_color: '#facc15', cape: Math.random() < .4, cape_color: '#111827',
                    tattoo: Math.random() < .4, freckles: Math.random() < .4, kenya_bracelet: Math.random() < .4,
                    style_pack: pick(styles), mood: pick(moods), outfit: pick(outfits) };
                  const cells = mod.runnerCells(p);
                  if (!cells || !cells.length) errors.push('rand-empty:' + i);
                } catch (e) { errors.push('rand-throw:' + i + ':' + (e && e.message)); }
              }
              window.__matrix = { done: true, total: n, errCount: errors.length, errors: errors.slice(0, 15) };
            } catch (e) { window.__matrix = { done: true, total: n, errCount: 1, errors: [String(e && e.stack || e)] }; }
          })();
          return 1;
        })()""")
        js("window.__stage='matrix'")
        out["matrix"] = wait_flag("__matrix", 30)
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('id'); return 1; })()")
        settle(2)
        js("window.__stage='random'")
        # 随机造型点击 60 次 + 检查渲染
        out["random_click"] = json.loads(js("""JSON.stringify((() => {
          const d = Alpine.$data(document.querySelector('#page-more'));
          let err = null;
          try { for (let i = 0; i < 60; i++) d.randomPixel(); } catch (e) { err = String(e && e.stack || e); }
          return {err, pack: d.ident.pixel.style_pack};
        })())"""))
        settle(0.8)
        out["random_svg_rects"] = js("document.querySelectorAll('#page-more .more-pixel-stage .more-pixel-svg rect').length")
        # 女性赤膊=运动内衣：对比男女同参数颜色数量
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.ident.pixel.gender = 'female'; d.ident.pixel.top_type = 'shirtless'; d.ident.pixel.top_color = '#ff00aa'; d.ident.pixel.bib = false; return 1; })()")
        settle(0.6)
        out["female_bra_check"] = json.loads(js("""JSON.stringify((() => {
          const svg = document.querySelector('#page-more .more-pixel-stage .more-pixel-svg').innerHTML;
          return {hasBra: svg.includes('#ff00aa'), rects: (svg.match(/<rect/g) || []).length};
        })())"""))
        out["gender_toggle"] = json.loads(js("""JSON.stringify((() => {
          const d = Alpine.$data(document.querySelector('#page-more'));
          d.ident.pixel.gender = 'female'; d.ident.pixel.hair_style = 'short'; d.ident.pixel.top_type = 'shirtless';
          d.onGenderChange();
          return {hair: d.ident.pixel.hair_style, top: d.ident.pixel.top_type};
        })())"""))
        # 保存身份并重新读取确认字段持久化
        out["identity_save"] = json.loads(js("""(() => {
          const d = Alpine.$data(document.querySelector('#page-more'));
          d.ident.pixel.style_pack = 'nike_elite'; d.ident.pixel.expression = 'laugh'; d.ident.pixel.shirtless_marker = 1;
          return JSON.stringify({hasSave: typeof d.saveIdentity === 'function'});
        })()"""))
        js("(() => { Alpine.$data(document.querySelector('#page-more')).saveIdentity(true); return 1; })()")
        settle(1.2)
        out["identity_after_save"] = json.loads(js("""JSON.stringify((() => {
          const d = Alpine.$data(document.querySelector('#page-more'));
          return {style: d.ident.pixel.style_pack, expr: d.ident.pixel.expression, gender: d.ident.pixel.gender, top: d.ident.pixel.top_type};
        })())"""))
        js("window.__stage='diary'")
        # 日记：新建、保存、列表、编辑、删除（删除确认用临时覆盖 confirm 返回 true）
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('diary'); return 1; })()"); settle(1.2)
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openDiary(); d.diaryForm.title='自检日记'; d.diaryForm.content='这是自检内容'; d.diaryForm.rating=4; d.saveDiary(); return 1; })()")
        settle(1.2)
        out["diary_saved"] = js("Alpine.$data(document.querySelector('#page-more')).diaries.some(d => d.title === '自检日记')")
        out["diary_has_activity_opts"] = js("Alpine.$data(document.querySelector('#page-more')).opts.activities.length")
        js("window.confirm = () => true; (() => { const d = Alpine.$data(document.querySelector('#page-more')); const x = d.diaries.find(x => x.title === '自检日记'); d.removeDiary(x); return 1; })()")
        settle(1.0)
        out["diary_deleted"] = js("!Alpine.$data(document.querySelector('#page-more')).diaries.some(d => d.title === '自检日记')")
        js("window.__stage='route'")
        # 路线：文字路书新增、写日记跳转、删除
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('route'); return 1; })()"); settle(1.0)
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openRouteForm(); d.routeForm.name='自检路线'; d.routeForm.distance_km=6.5; d.routeForm.description='自检'; d.saveRoute(); return 1; })()")
        settle(1.2)
        out["route_added"] = js("Alpine.$data(document.querySelector('#page-more')).routes.some(r => r.name === '自检路线')")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); const r = d.routes.find(x => x.name === '自检路线'); d.diaryWithRoute(r); return 1; })()")
        settle(1.2)
        out["route_to_diary"] = json.loads(js("""JSON.stringify((() => { const d = Alpine.$data(document.querySelector('#page-more')); return {tab: d.tab, route_id: d.diaryForm && d.diaryForm.route_id}; })())"""))
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.diaryForm=null; d.tab='route'; const r = d.routes.find(x => x.name === '自检路线'); d.removeRoute(r); return 1; })()")
        settle(1.0)
        out["route_deleted"] = js("!Alpine.$data(document.querySelector('#page-more')).routes.some(r => r.name === '自检路线')")
        js("window.__stage='gear'")
        # 装备：新增、关联第一条活动、删除
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('gear'); return 1; })()"); settle(1.2)
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openGear(); d.gearForm.name='自检跑鞋'; d.gearForm.initial_km=10; d.saveGear(); return 1; })()")
        settle(1.2)
        out["gear_added"] = js("Alpine.$data(document.querySelector('#page-more')).gear.some(g => g.name === '自检跑鞋')")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); const g = d.gear.find(x => x.name === '自检跑鞋'); const a = d.gearActs[0]; d.assignGear(a, 'gear_id', String(g.id)); return 1; })()")
        settle(1.0)
        out["gear_assigned"] = js("Alpine.$data(document.querySelector('#page-more')).gearActs.some(a => a.gear_id)")
        js("window.confirm = () => true; (() => { const d = Alpine.$data(document.querySelector('#page-more')); const g = d.gear.find(x => x.name === '自检跑鞋'); d.removeGear(g); return 1; })()")
        settle(1.0)
        out["gear_deleted"] = js("!Alpine.$data(document.querySelector('#page-more')).gear.some(g => g.name === '自检跑鞋')")
        js("window.__stage='pace'")
        # 配速换算三种模式
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('pace'); return 1; })()"); settle(1.2)
        out["pace_race"] = json.loads(js("""JSON.stringify((() => { const r = Alpine.$data(document.querySelector('#page-more')).paceResult; return r ? {pace: r.pace_text, s400: r.splits['400m'].text} : null; })())"""))
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.paceMode='treadmill'; d.paceForm.mode='treadmill'; d.paceForm.speedKmh=12; d.runPace(); return 1; })()")
        settle(0.8)
        out["pace_treadmill"] = js("(Alpine.$data(document.querySelector('#page-more')).paceResult||{}).pace_text")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.paceForm.mode='pace_to_treadmill'; d.paceForm.paceText='4:12'; d.runPace(); return 1; })()")
        settle(0.8)
        out["pace_to_speed"] = js("(Alpine.$data(document.querySelector('#page-more')).paceResult||{}).speed_kmh")
        js("window.__stage='ach'")
        # 成就交互：详情、搜索、PB 筛选
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.switchTab('ach'); return 1; })()"); settle(1.3)
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.openAch(d.ach.achievements[0]); return 1; })()"); settle(0.5)
        out["ach_modal_open"] = js("!!document.querySelector('#page-more .more-ach-modal')")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.achDetail=null; d.achQuery='5000m'; d.achShowAll=true; d.renderAchView(); return 1; })()"); settle(0.5)
        out["ach_search_count"] = js("document.querySelectorAll('#page-more .more-ach-card').length")
        out["pb_rows_initial"] = js("document.querySelectorAll('#page-more .more-pb-row').length")
        js("(() => { const d = Alpine.$data(document.querySelector('#page-more')); d.pbFilter = d.pbDistanceFilters()[0].key; return 1; })()"); settle(0.4)
        out["pb_rows_filtered"] = js("document.querySelectorAll('#page-more .more-pb-row').length")
        # 天气：位置与坐标
        out["weather"] = json.loads(js("""JSON.stringify((() => { const d = Alpine.$data(document.querySelector('#page-more')); return {loc: d.overview.weather_location, city: d.locCity, weather: d.weather ? {city: d.weather.city, descr: d.weather.descr, temp: d.weather.temp} : null, days: d.overview.weather_days}; })())"""))
        js("window.__stage='dash'")
        # 仪表盘 & 设置头像
        js("location.hash = '#/dashboard'"); settle(3)
        out["dash"] = json.loads(js("""JSON.stringify((() => { const card = document.querySelector('#page-dashboard .dash-runner-card'); return {cls: card ? card.className : '', rects: document.querySelectorAll('#page-dashboard .dash-runner-svg .more-pixel-svg rect').length, text: card ? card.textContent.slice(0,60) : ''}; })())"""))
        js("location.hash = '#/settings'"); settle(2.5)
        out["settings"] = json.loads(js("""JSON.stringify((() => { return {avatarRects: document.querySelectorAll('#page-settings .profile-avatar-box .more-pixel-svg rect').length, birthday: !!document.querySelector('#page-settings input[placeholder=\"MM-DD\"]')}; })())"""))
        out["js_errors"] = json.loads(js("JSON.stringify(window.__scErrs || [])"))
        out["ok"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = repr(e)
    finally:
        try: window.destroy()
        except Exception: pass
        print("SELFCHECK " + json.dumps(out, ensure_ascii=False, indent=2), flush=True)


webview.start(func=run_probe)
