import { initActivities } from './pages/activities.js';
import { initCalendar } from './pages/calendar.js';
import { initCoach } from './pages/coach.js';
import { initDashboard } from './pages/dashboard.js';
import { initGoal } from './pages/goal.js';
import { initHealth } from './pages/health.js';
import { initMore } from './pages/more.js';
import { initSettings } from './pages/settings.js';
import { initVdot } from './pages/vdot.js';
import { COLOR_KEYS, normalizeSkin, frameGeometry } from './theme.js';

const PAGES = ['dashboard', 'calendar', 'goal', 'coach', 'activities', 'health', 'vdot', 'more', 'settings'];

// 跨页共享状态放在 Alpine.store：
// 本环境的 WebView2 中，命名 x-data 组件之间不共享父作用域（子组件读不到
// 父组件属性），$store 是唯一可靠的跨组件通道。
function registerStore() {
  const store = {
    page: 'settings',
    theme: localStorage.getItem('runtrainer-theme') || 'dark',
    skins: [],       // 自定义主题皮肤列表（后端 kv 载入）
    activeSkin: '',  // 当前激活皮肤 id（'' = 跟随基础 theme）
    toast: { show: false, text: '' },
    syncBanner: '',
    get effectiveTheme() {
      return this.theme === 'system'
        ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
        : this.theme;
    },
    get currentSkin() {
      return this.skins.find((s) => s.id === this.activeSkin) || null;
    },
    clearCustomTheme() {
      const root = document.documentElement;
      for (const k of COLOR_KEYS) root.style.removeProperty('--' + k);
      root.style.removeProperty('--overlay');
      this.applyBackground(null);
      delete root.dataset.radius;
      delete root.dataset.sidebar;
      delete root.dataset.density;
    },
    // 背景壁纸的几何：cover × zoom + 百分比定位。像素化的 background-size 依赖窗口
    // 尺寸，所以窗口变了要重算（见下面的 resize 监听），否则背景不再铺满。
    applyBackground(skin) {
      this._bgSkin = skin || null;
      const body = document.body;
      const bg = skin && skin.background ? skin.background : '';
      body.style.backgroundImage = bg ? `url("${bg}")` : '';
      const size = skin && skin.bgSize;
      // background-attachment: fixed 的定位区域是视口，所以用视口尺寸（clientWidth
      // 不含滚动条，比 innerWidth 更贴近 CSS 的定位区域）
      const vw = document.documentElement.clientWidth || window.innerWidth;
      const vh = document.documentElement.clientHeight || window.innerHeight;
      const g = (bg && size && size.w > 0 && size.h > 0)
        ? frameGeometry(skin.frame, vw, vh, size.w, size.h)
        : null;
      body.style.backgroundSize = g ? g.backgroundSize : '';
      body.style.backgroundPosition = g ? g.backgroundPosition : '';
    },
    applySkin(skin) {
      const root = document.documentElement;
      root.dataset.theme = skin.mode || 'dark';
      for (const k of COLOR_KEYS) root.style.setProperty('--' + k, skin.colors[k]);
      root.style.setProperty('--overlay', String(skin.overlay ?? 0.82));
      this.applyBackground(skin);
      const l = skin.layout || {};
      root.dataset.radius = l.radius || 'mech';
      root.dataset.sidebar = l.sidebar || 'standard';
      root.dataset.density = l.density || 'normal';
    },
    applyTheme() {
      this.clearCustomTheme();
      if (this.activeSkin && this.currentSkin) {
        this.applySkin(this.currentSkin);
        return;
      }
      document.documentElement.dataset.theme = this.effectiveTheme;
    },
    setTheme(t) {
      this.theme = t;
      localStorage.setItem('runtrainer-theme', t);
      this.activeSkin = '';  // 切回基础模式即退出自定义皮肤
      this.applyTheme();
    },
    setActiveSkin(id) {
      this.activeSkin = id || '';
      this.applyTheme();
    },
    toggleTheme() {
      this.setTheme(this.theme === 'light' ? 'dark' : 'light');
    },
    navigate(p) {
      this.page = PAGES.includes(p) ? p : 'settings';
      location.hash = '#/' + this.page;
    },
    onRoute() {
      const h = location.hash.replace(/^#\//, '') || 'settings';
      this.page = PAGES.includes(h) ? h : 'settings';
      // 通知当前页可见（图表懒初始化 + resize）。30ms：实测 WebView2 里
      // Alpine x-show 的可见性更新可能晚于 setTimeout(0)，0 延迟时
      // 页面容器仍 display:none（健康页图表因此渲染被推迟）
      setTimeout(() => {
        const sec = document.getElementById('page-' + this.page);
        const data = sec && window.Alpine && window.Alpine.$data(sec);
        if (data && typeof data.shown === 'function') data.shown();
      }, 30);
    },
    showToast(text, ms = 2600) {
      this.toast = { show: true, text };
      setTimeout(() => { this.toast = { show: false, text: '' }; }, ms);
    },
  };
  window.Alpine.store('app', store);
  // 注意：Alpine.store 里存的是 reactive 代理，必须用代理做后续变更，
  // 改原始对象不会触发响应式。
  const app = window.Alpine.store('app');
  // 窗口尺寸变了 → cover×zoom 的像素值要重算（拖窗口、最大化、缩放都会走这里）
  let bgRaf = 0;
  window.addEventListener('resize', () => {
    if (!app._bgSkin) return;
    cancelAnimationFrame(bgRaf);
    bgRaf = requestAnimationFrame(() => app.applyBackground(app._bgSkin));
  });
  return app;
}

function registerPages() {
  initDashboard();
  initSettings();
  initActivities();
  initHealth();
  initCalendar();
  initGoal();
  initCoach();
  initVdot();
  initMore();
}

async function loadBackendPrefs(store) {
  // 主题与自定义皮肤以后端设置为准（设置页保存到后端）；无后端值时保持默认暗色
  try {
    const { call } = await import('./api.js');
    const data = await call('get_settings');
    if (!data) { store.applyTheme(); return; }
    store.skins = Array.isArray(data.theme_skins) ? data.theme_skins.map(normalizeSkin) : [];
    if (data.theme) { store.theme = data.theme; localStorage.setItem('runtrainer-theme', data.theme); }
    store.activeSkin = data.active_skin || '';
    store.applyTheme();
  } catch (e) { store.applyTheme(); }
}

// 自动同步：启动时拉一次 + 运行期间每 5 分钟一轮（受设置页开关控制）。
// 成绩预测与心率对照表都是「每次拉取即现算」，所以同步一完成就广播 sync-done
// 让所有页面重绘 —— 这是「数据实时」的唯一触发点。
const AUTO_SYNC_INTERVAL_MS = 300000;
let syncLoopBusy = false;  // 上一轮未结束（如首次全量同步耗时较长）时跳过本轮，避免堆叠

// 当前数据源是否已配置好（佳明账号密码 / 佳明 Personal API Key / 高驰授权）
function watchConfigured(s) {
  if (s.data_source === 'garmin_personal') return !!s.has_garmin_api_key;
  if (s.data_source === 'coros') return !!s.coros_connected;
  return !!s.has_garmin_password;
}

async function runSyncOnce(store, { announce = false, settings = null } = {}) {
  // 整轮同步（含等待）只允许一个：启动同步可能超 120s，周期 tick 撞上来时
  // 直接跳过，避免重复发起 sync_garmin（后端锁只能挡住并发线程，挡不住重复请求）
  if (syncLoopBusy) return;
  syncLoopBusy = true;
  let call;
  try {
    try { ({ call } = await import('./api.js')); } catch (e) { return; }
    const s = settings || await call('get_settings').catch(() => null);
    if (!s || !watchConfigured(s) || s.mock_mode) return;
    const before = (s.sync_states || []).find((x) => x.source === 'garmin') || {};
    if (announce) store.syncBanner = '🔄 正在同步手表数据…';
    const res = await call('sync_garmin').catch(() => null);
    // 后端锁：已有同步在跑，本轮静默跳过（其结果由在跑的那轮负责广播）
    if (res && res.data && res.data.already_running) return;
    // 轮询等待本次同步结束（last_sync_ts 变化 = 本次尝试完成）
    const prevTs = before.last_sync_ts || 0;
    const deadline = Date.now() + 120000;
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 2000));
      let rows;
      try { rows = await call('get_sync_states'); } catch (e) { continue; }
      const row = (rows || []).find((x) => x.source === 'garmin');
      if (!row || (row.last_sync_ts || 0) === prevTs) continue;
      if (announce) {
        const st = (row.meta && row.meta.last_stats) || {};
        if (row.last_error) {
          store.syncBanner = `⚠️ 同步失败：${row.last_error}`;
        } else {
          const parts = [];
          if (st.activities) parts.push(`新增活动 ${st.activities} 条`);
          if (st.health_days) parts.push(`健康数据 ${st.health_days} 天`);
          if (st.health_backfill) parts.push(st.health_backfill);
          if (st.health_error) parts.push(`健康数据本轮未拉到（${st.health_error.slice(0, 40)}）`);
          if (st.plan_rebuilt) parts.push(`课表已按最新 VDOT ${st.plan_vdot} 动态更新`);
          store.syncBanner = `✅ 同步完成${parts.length ? '：' + parts.join('，') : ''}`;
        }
      }
      // 同步结束（可能重建了课表/更新了数据）→ 通知所有页面重绘
      window.dispatchEvent(new Event('sync-done'));
      return;
    }
    // 超时（首次全量同步可能超 120s）：本轮结果未知，但数据层现算无缓存，
    // 重绘无害，且下一轮周期会自然补上 —— 必须广播，否则页面卡在旧数据
    if (announce) store.syncBanner = '⏳ 同步仍在进行中，请稍后在设置页查看';
    window.dispatchEvent(new Event('sync-done'));
  } finally {
    syncLoopBusy = false;
  }
}

async function autoSync(store) {
  // 启动自动同步：已配置真实 Garmin 账号且非 mock 模式时拉一次最新数据
  try { await runSyncOnce(store, { announce: true }); }
  catch (e) { store.syncBanner = ''; }
}

async function periodicSync(store) {
  // 周期自动同步：应用运行期间每 5 分钟一轮，静默进行（不打扰 banner）
  try {
    const { call } = await import('./api.js');
    const s = await call('get_settings').catch(() => null);
    if (!s || !s.auto_sync_enabled || !watchConfigured(s) || s.mock_mode) return;
    await runSyncOnce(store, { announce: false, settings: s });
  } catch (e) { /* 静默：下一轮重试 */ }
}

function boot() {
  // 必须等 pywebview 注入 js_api 后再启动：组件 init() 里的桥调用
  // 在 api 就绪前发起会静默挂起（设置/活动页数据为空的原因）
  if (!window.Alpine || !window.pywebview || !window.pywebview.api) {
    setTimeout(boot, 30);
    return;
  }
  const store = registerStore();
  registerPages();
  store.applyTheme();
  store.onRoute();
  window.addEventListener('hashchange', () => store.onRoute());
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => store.applyTheme());
  // 剪贴板联动：WebView2 默认不放开粘贴，输入框内 Ctrl+V 时经 pywebview
  // 读系统剪贴板回填（复制 apikey 等长串内容可直接粘贴）
  const pasteInto = async (t) => {
    try {
      const { call } = await import('./api.js');
      const data = await call('read_clipboard');
      const text = (data && data.text) || '';
      if (!text) return false;
      const s = t.selectionStart != null ? t.selectionStart : t.value.length;
      const p = t.selectionEnd != null ? t.selectionEnd : t.value.length;
      t.value = t.value.slice(0, s) + text + t.value.slice(p);
      t.dispatchEvent(new Event('input', { bubbles: true }));
      return true;
    } catch (err) { return false; }
  };
  const isEditable = (t) => t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement;
  document.addEventListener('keydown', async (e) => {
    if (!(e.ctrlKey && !e.shiftKey && !e.altKey && (e.key === 'v' || e.key === 'V'))) return;
    if (!isEditable(e.target)) return;
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.read_clipboard) return;
    e.preventDefault();
    await pasteInto(e.target);
  });
  // paste 事件兜底：右键粘贴等非 Ctrl+V 路径；WebView2 若提供 clipboardData
  // 直接取用（微信富文本复制场景），否则退回系统剪贴板
  document.addEventListener('paste', async (e) => {
    if (!isEditable(e.target)) return;
    e.preventDefault();
    let text = '';
    try { text = e.clipboardData ? e.clipboardData.getData('text') : ''; } catch (err) { /* ignore */ }
    if (text) {
      const t = e.target;
      const s = t.selectionStart != null ? t.selectionStart : t.value.length;
      const p = t.selectionEnd != null ? t.selectionEnd : t.value.length;
      t.value = t.value.slice(0, s) + text + t.value.slice(p);
      t.dispatchEvent(new Event('input', { bubbles: true }));
    } else {
      await pasteInto(e.target);
    }
  });
  // 后端数据（水平预估/成绩预估/最佳成绩/课表）都是「每次拉取即现算」——
  // 没有任何缓存，所以陈旧只可能来自「没触发重拉」。数据变动一律广播：
  // 同步完成（可能重建课表/新增活动/自动分析）→ 全部页面刷新；
  // 有 syncRefresh 的页面（仪表盘/训练目标）无视 2s 防双载强制刷新；
  // 其余页面清零 _lastLoad 后再 shown()，保证 2s 内完成的数据变动也被拉取
  const refreshPage = (p) => {
    const sec = document.getElementById('page-' + p);
    const data = sec && window.Alpine && window.Alpine.$data(sec);
    if (!data) return;
    if (typeof data.syncRefresh === 'function') data.syncRefresh();
    else if (typeof data.shown === 'function') {
      if (data._lastLoad) data._lastLoad = 0;
      data.shown();
    }
  };
  window.addEventListener('sync-done', () => PAGES.forEach(refreshPage));
  // 页面内动作（手动导入文件/教练改课生效/打卡完成）也会改课表与能力数据：
  // 当前页已自行刷新（跳过避免双拉），其余数据页全部重拉，切回即新
  window.addEventListener('data-changed', () => {
    const cur = store.page;
    PAGES.forEach((p) => { if (p !== cur) refreshPage(p); });
  });
  window.Alpine.start();
  loadBackendPrefs(store);
  autoSync(store);
  // 应用运行期间每 5 分钟自动同步一轮（受设置页「自动同步」开关控制），
  // 保证成绩预测与心率对照表随新数据自动重绘，无需手动点同步
  setInterval(() => periodicSync(store), AUTO_SYNC_INTERVAL_MS);
}

boot();
