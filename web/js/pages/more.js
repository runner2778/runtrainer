import { tryCall } from '../api.js';
import { runnerSvg as runnerSvgPx, runnerCells as runnerCellsPx, routeSvg as routeSvgPx } from '../pixel_runner.js';

const ICON_BITS = {
  mountain: [".#.......","..#......",".###.....",".#.#.....","#...#....","#.###....","#....#...","#.....#..","#########"],
  bolt:     ["....##...","...##....","..##.....",".#####...","...##....","..##.....",".##......","##.......","#........"],
  road:     ["##.....##","##.....##","..##.##..","..##.##..",".##...##.",".##...##.","##.....##","##.....##","##########"],
  calendar: ["#########",".#.....#.","#########","#..#..#.#","#..#..#.#","#########","#..#..#.#","#..#..#.#","#########"],
  clock:    ["..#####..",".#.....#.","#...#...#","#...#...#","#..###..#","#.......#",".#.....#.","..#####..","........."],
  flame:    ["....#....","...##....","..###.#..",".#####.#.",".######..","########.","########.","########.",".######.."],
  sunrise:  ["....#....","...###...","..#####..",".........",".#.....#.",".#.....#.","#.......#","#########","#########"],
  sunset:   [".........",".#.....#.",".#.....#.","#.......#","#########","..#####..","....#....","...###...","..#####.."],
  moon:     ["...###...","..##.....",".##......",".##......",".##......",".##......",".##......","..##.....","...###..."],
  gift:     ["..#...#..","..#####..","#########","..#...#..","#########","..#...#..","..#...#..","..#...#..","..#####.."],
  rain:     ["..#####..",".#######.","#########",".........",".#...#...","#...#....",".#...#...","#...#....",".#...#..."],
  snow:     ["....#....","#...#...#",".#..#..#.","..##.##..","#########","..##.##..",".#..#..#.","#...#...#","....#...."],
  sun:      ["#...#...#",".#.....#.","..#####..","..#####..","##.###.##","..#####..","..#####..",".#.....#.","#...#...#"],
  wind:     ["#######..",".......#.","#######..",".........",".#######.","#.......#",".........",".#######.","........."],
  cards:    ["..####...",".#....#..",".######..","#..#...#.","#..#...#.","#..#...#.",".######..","..#..#...","..####..."],
  spark:    ["....#....","....#....","..#####..","##.###.##","..#####..","....#....","....#....","...###...","....#...."],
  map:      ["#########","#...#...#","#...###.#","#.....#.#","#..###..#","#..#....#","#..#####.","#.......#","#########"],
  book:     ["#######..","#.....#..","#.###.#..","#.....#..","#.###.#..","#.....#..","#.###.#..","#.....#..","#######.."],
  share:    ["....#....","...###...","..#####..","....#....","....#....","#...#...#","##..#..##","#...#...#",".#######."],
  shoe:     [".........",".####....","##..##...","#....#...","#....###.","########.","########.","#.#.#.#.#","........."],
  calc:     ["#########","#...#...#","#########","#.......#","#####...#","#.......#","#####...#","#.......#","#########"],
  id:       ["#########","#.......#","#..###..#","#.......#","#.......#",".######..","..#....#.","..#....#.",".#######."],
  medal:    ["..#####..",".##...##.",".#..#..#.",".##...##.","..#####..","...###...","....#....","...###...","..#####.."],
  star:     ["....#....","...###...","#########",".#######.","..#####..",".###.###.","###...###","#.......#","........."],
};

const TIER_META = {
  bronze:   { label: '青铜', bg: '#8a4b23', dark: '#4b230e', light: '#d08a4e', metal: '#ffd7a8' },
  silver:   { label: '白银', bg: '#64748b', dark: '#334155', light: '#cbd5e1', metal: '#f1f5f9' },
  gold:     { label: '黄金', bg: '#a16207', dark: '#57340a', light: '#facc15', metal: '#fef08a' },
  platinum: { label: '铂金', bg: '#0e7490', dark: '#164e63', light: '#67e8f9', metal: '#e0fbff' },
  diamond:  { label: '钻石', bg: '#6d28d9', dark: '#3b0764', light: '#c4b5fd', metal: '#f5f3ff' },
};

function badgeSvg(a) {
  const unlocked = !!a.unlocked;
  const tm = TIER_META[a.tier] || TIER_META.bronze;
  const bits = ICON_BITS[a.icon] || ICON_BITS.star;
  const rects = [];
  const W = 16, H = 16;
  const base = unlocked ? tm.light : '#4b5563';
  const dark = unlocked ? tm.dark : '#1f2937';
  const metal = unlocked ? tm.metal : '#9ca3af';
  const inner = unlocked ? tm.bg : '#374151';
  const cell = (x, y, c) => rects.push(`<rect x="${x}" y="${y}" width="1" height="1" fill="${c}"/>`);
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const corner = (x < 2 && y < 2) || (x > 13 && y < 2) || (x < 2 && y > 13) || (x > 13 && y > 13);
      if (corner) continue;
      const edge = x === 0 || y === 0 || x === W - 1 || y === H - 1;
      const bevel = !edge && (x === 1 || y === 1) && x < 9 && y < 9;
      const shade = !edge && (x === W - 2 || y === H - 2) && !bevel;
      if (edge) cell(x, y, dark);
      else if (bevel) cell(x, y, base);
      else if (shade) cell(x, y, base);
      else if (x >= 2 && x <= 13 && y >= 2 && y <= 13) cell(x, y, inner);
    }
  }
  // inner frame highlight
  for (let i = 2; i <= 13; i++) { cell(i, 2, base); cell(2, i, base); }
  // icon pixels (9x9) centered at (3.5,3.5) → offset 3..11
  for (let r = 0; r < bits.length; r++) {
    for (let c = 0; c < bits[r].length; c++) {
      if (bits[r][c] === '#') cell(3 + c, 3 + r, metal);
    }
  }
  // sparkles
  cell(13, 2, metal); cell(2, 13, metal);
  return `<svg class="more-badge-svg${unlocked ? '' : ' locked'}" viewBox="0 0 ${W} ${H}" shape-rendering="crispEdges" aria-hidden="true">${rects.join('')}</svg>`;
}

// ---------- 像素跑者 ----------
const BODY_DEF = {
  slim: { tw: 9, lw: 2 },
  normal: { tw: 11, lw: 3 },
  strong: { tw: 13, lw: 4 },
};

function runnerCells(p) {
  const cells = [];
  const add = (x, y, w, h, c) => { if (w > 0 && h > 0 && c) cells.push([x, y, w, h, c]); };
  const px = Object.assign({
    gender: 'male', skin: '#f2c9a0', body: 'normal', top_type: 'singlet', top_color: '#e03131',
    bottom_type: 'shorts', bottom_color: '#1f2937', shoes_type: 'carbon', shoes_color: '#22d3ee',
    expression: 'smile', watch: 'garmin', kenya_bracelet: false, cap: false, glasses: false, socks: 'white',
  }, p || {});
  const bd = BODY_DEF[px.body] || BODY_DEF.normal;
  const tw = bd.tw;
  const cx = 16;
  const topY = 14, bottomY = 27;
  const x0 = cx - Math.floor(tw / 2), x1 = x0 + tw;
  const female = px.gender === 'female';
  // 腿
  const legColor = px.bottom_type === 'tights' || px.bottom_type === 'pants' ? px.bottom_color : px.skin;
  const bw = tw - 1, bx0 = cx - Math.floor(bw / 2);
  add(bx0, 27, bw, (px.bottom_type === 'shorts' ? 6 : 13), px.bottom_color);
  if (px.bottom_type === 'shorts') {
    add(bx0 + 1, 33, 3, 8, px.skin); add(bx0 + bw - 4, 33, 3, 8, px.skin);
  } else if (px.bottom_type === 'tights') {
    add(bx0 + 1, 27, 3, 13, px.bottom_color); add(bx0 + bw - 4, 27, 3, 13, px.bottom_color);
  } else { // pants
    add(bx0 + 1, 27, 3, 13, px.bottom_color); add(bx0 + bw - 4, 27, 3, 13, px.bottom_color);
    add(bx0 + 1, 39, 3, 1, px.bottom_color); add(bx0 + bw - 4, 39, 3, 1, px.bottom_color);
  }
  // 袜子 + 鞋
  const sockC = px.socks === 'black' ? '#111827' : (px.socks === 'red' ? px.top_color : '#f8fafc');
  add(bx0 + 1, 40, 3, 2, sockC); add(bx0 + bw - 4, 40, 3, 2, sockC);
  const soleC = px.shoes_type === 'trail' ? '#44403c' : '#ffffff';
  add(bx0 - 1, 42, 5, 4, px.shoes_color); add(bx0 + bw - 4, 42, 5, 4, px.shoes_color);
  add(bx0 - 1, 46, 5, 1, soleC); add(bx0 + bw - 4, 46, 5, 1, soleC);
  if (px.shoes_type === 'carbon') {
    add(bx0, 44, 4, 1, '#f8fafc'); add(bx0 + bw - 3, 44, 4, 1, '#f8fafc');
  } else if (px.shoes_type === 'track') {
    add(bx0, 45, 4, 1, '#fde047'); add(bx0 + bw - 3, 45, 4, 1, '#fde047');
  } else if (px.shoes_type === 'trail') {
    add(bx0 - 1, 46, 1, 2, soleC); add(bx0 + 1, 46, 1, 2, soleC); add(bx0 + 3, 46, 1, 2, soleC);
    add(bx0 + bw - 4, 46, 1, 2, soleC); add(bx0 + bw - 2, 46, 1, 2, soleC);
  }
  // 躯干 / 上衣
  const skin = px.skin;
  const topC = px.top_color;
  if (px.top_type === 'singlet') {
    // 背心：肩膀露肤 + 衣身
    add(x0, topY, tw, 13, topC);
    add(x0 - 1, topY, 1, 4, skin); add(x1, topY, 1, 4, skin);
    add(x0 - 2, topY + 3, 2, 8, skin); add(x1, topY + 3, 2, 8, skin);
  } else {
    add(x0, topY, tw, 13, topC);
  }
  if (px.top_type === 'long_sleeve' || px.top_type === 'jacket') {
    add(x0 - 2, topY + 1, 2, 12, topC); add(x1, topY + 1, 2, 12, topC);
    if (px.top_type === 'jacket') add(cx, topY, 1, 13, '#94a3b8');
  } else if (px.top_type === 'tshirt') {
    add(x0 - 2, topY + 1, 2, 4, topC); add(x1, topY + 1, 2, 4, topC);
    add(x0 - 2, topY + 5, 2, 6, skin); add(x1, topY + 5, 2, 6, skin);
  }
  // 号码布
  add(cx - 3, topY + 4, 6, 5, '#f8fafc');
  add(cx - 2, topY + 5, 1, 1, '#ef4444'); add(cx, topY + 5, 1, 1, '#ef4444'); add(cx + 2, topY + 5, 1, 1, '#ef4444');
  add(cx - 2, topY + 7, 5, 1, '#94a3b8');
  // 手腕手表 / 肯尼亚手环
  const wristY = topY + 11;
  if (px.watch !== 'none') {
    const wc = px.watch === 'garmin' ? '#0ea5e9' : px.watch === 'coros' ? '#f97316' : '#111827';
    add(x1 + (px.top_type === 'singlet' ? 1 : 0), wristY, 2, 2, '#111827');
    add(x1 + (px.top_type === 'singlet' ? 1 : 0), wristY, 2, 1, wc);
  }
  if (px.kenya_bracelet) {
    const kx = x0 - 2;
    add(kx, wristY, 2, 3, '#111827');
    add(kx, wristY, 2, 1, '#dc2626');
    add(kx, wristY + 1, 2, 1, '#16a34a');
    add(kx, wristY + 2, 2, 1, '#f8fafc');
  }
  // 脖子 + 头
  add(cx - 2, 12, 4, 2, skin);
  const headX = cx - 5, headY = 4, headW = 10, headH = 9;
  add(headX, headY, headW, headH, skin);
  // 头发
  const hairC = female ? '#3b2416' : '#1f2937';
  add(headX, headY - 1, headW, 2, hairC);
  add(headX - 1, headY, 1, female ? 9 : 3, hairC);
  add(headX + headW, headY, 1, female ? 9 : 3, hairC);
  if (female) add(headX - 1, headY + 8, 3, 3, hairC);
  if (px.cap) { add(headX, headY - 1, headW, 2, topC); add(headX + headW, headY, 4, 1, topC); }
  // 眼睛 + 表情
  const eyeC = '#1f2937';
  const ey = headY + 3;
  add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey, 2, 1, eyeC);
  if (px.expression === 'happy') {
    add(headX + 2, ey - 1, 2, 1, eyeC); add(headX + 6, ey - 1, 2, 1, eyeC);
  } else if (px.expression === 'focus') {
    add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey, 2, 1, eyeC);
    add(headX + 2, ey - 1, 2, 1, hairC); add(headX + 6, ey - 1, 2, 1, hairC);
  }
  const my = headY + 6;
  if (px.expression === 'smile' || px.expression === 'happy') {
    add(headX + 3, my, 1, 1, '#9f1239'); add(headX + 4, my + 1, 2, 1, '#9f1239'); add(headX + 6, my, 1, 1, '#9f1239');
  } else if (px.expression === 'cool') {
    add(headX + 3, my + 1, 4, 1, '#111827');
  } else { // focus
    add(headX + 3, my + 1, 4, 1, '#9f1239');
  }
  if (px.glasses) {
    add(headX + 1, ey - 1, 3, 3, '#0f172a'); add(headX + 6, ey - 1, 3, 3, '#0f172a');
    add(headX + 4, ey, 2, 1, '#94a3b8');
  }
  // 脸颊
  add(headX + 1, my, 1, 1, '#fda4af'); add(headX + 8, my, 1, 1, '#fda4af');
  return cells;
}

function runnerSvg(p, cls = '') {
  const cells = runnerCells(p).map(([x, y, w, h, c]) =>
    `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${c}"/>`).join('');
  return `<svg class="more-pixel-svg ${cls}" viewBox="0 0 32 48" shape-rendering="crispEdges" aria-hidden="true">${cells}</svg>`;
}

function routeSvg(points, cls = '') {
  const pts = (points || []).map((pt) => Array.isArray(pt) ? pt : [pt.x, pt.y]);
  if (pts.length < 2) return '';
  const d = pts.map((pt, i) => `${i ? 'L' : 'M'}${(pt[0] * 100).toFixed(1)} ${(pt[1] * 100).toFixed(1)}`).join(' ');
  const s = pts[0], e = pts[pts.length - 1];
  return `<svg class="more-route-svg ${cls}" viewBox="0 0 100 100" preserveAspectRatio="none">` +
    `<defs><linearGradient id="rg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="currentColor" stop-opacity=".55"/><stop offset="1" stop-color="currentColor"/></linearGradient></defs>` +
    `<path d="${d}" fill="none" stroke="url(#rg)" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>` +
    `<circle cx="${(s[0] * 100).toFixed(1)}" cy="${(s[1] * 100).toFixed(1)}" r="3.4" fill="#22c55e"/>` +
    `<circle cx="${(e[0] * 100).toFixed(1)}" cy="${(e[1] * 100).toFixed(1)}" r="3.4" fill="#ef4444"/></svg>`;
}

function compressImage(file, maxSide = 1400, quality = 0.82) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('读取图片失败'));
    reader.onload = () => {
      const img = new Image();
      img.onerror = () => resolve(reader.result);
      img.onload = () => {
        let w = img.naturalWidth || img.width, h = img.naturalHeight || img.height;
        const scale = Math.min(1, maxSide / Math.max(w, h));
        w = Math.max(1, Math.round(w * scale)); h = Math.max(1, Math.round(h * scale));
        const cv = document.createElement('canvas'); cv.width = w; cv.height = h;
        const ctx = cv.getContext('2d'); ctx.drawImage(img, 0, 0, w, h);
        try { resolve(cv.toDataURL('image/jpeg', quality)); } catch (e) { resolve(reader.result); }
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(file);
  });
}

const HTML = `
<div class="more-page">
  <div class="flex mb8" style="flex-wrap:wrap;gap:10px;align-items:center">
    <h2 style="margin:0">更多 · 跑者小天地</h2>
    <span class="muted small">成就 · 日记 · 路线 · 装备 · 换算 · 跑者名片</span>
    <div class="spacer"></div>
    <div class="more-weather-chip" x-show="weather" x-text="weatherText()"></div>
    <button class="btn small" @click="refreshWeather(false, false)" :disabled="weatherBusy" x-text="weatherBusy ? '同步天气中…' : '🌦 刷新天气'"></button>
  </div>

  <div class="more-tabs">
    <button class="more-tab" :class="{active: tab==='ach'}" @click="switchTab('ach')">🏅 成就</button>
    <button class="more-tab" :class="{active: tab==='diary'}" @click="switchTab('diary')">📔 跑者日记</button>
    <button class="more-tab" :class="{active: tab==='route'}" @click="switchTab('route')">🗺 路线</button>
    <button class="more-tab" :class="{active: tab==='gear'}" @click="switchTab('gear')">👟 装备</button>
    <button class="more-tab" :class="{active: tab==='pace'}" @click="switchTab('pace')">🧮 配速换算</button>
    <button class="more-tab" :class="{active: tab==='id'}" @click="switchTab('id')">🎽 跑者名片</button>
  </div>

  <!-- 天气条 -->
  <div class="card more-weather-card">
    <div class="flex" style="flex-wrap:wrap;gap:10px;align-items:center">
      <span class="more-weather-ico" x-text="weatherEmoji()"></span>
      <div style="flex:1;min-width:200px">
        <div x-show="weather">
          <b x-text="weather ? (weather.city + ' · ' + (weather.descr || '')) : ''"></b>
          <span class="muted small" x-text="weather ? (' 气温 ' + fmtT(weather.temp) + '℃' + (weather.tmax!=null ? ('（' + fmtT(weather.tmin) + '~' + fmtT(weather.tmax) + '℃）') : '') + (weather.wind!=null ? (' · 风 ' + weather.wind + 'km/h') : '')) : ''"></span>
        </div>
        <div class="muted small" x-show="!weather">天气尚未同步：点「刷新天气」拉取本地天气并写入缓存（无网络时会静默失败）</div>
      </div>
      <div class="flex" style="gap:4px">
        <input type="text" x-model="locCity" placeholder="城市（如 杭州）" style="width:110px" @keydown.enter="saveLocation()">
        <button class="btn small" @click="saveLocation()" :disabled="weatherBusy">设地点</button>
        <span class="muted small" x-show="overview.weather_location" x-text="'（' + Number(overview.weather_location.lat).toFixed(2) + ', ' + Number(overview.weather_location.lon).toFixed(2) + '）'"></span>
        <span class="muted small" x-text="overview.weather_days ? ('已缓存 ' + overview.weather_days + ' 天') : ''"></span>
      </div>
    </div>
  </div>

  <!-- ============ 成就 ============ -->
  <template x-if="tab==='ach'">
    <div>
      <div class="card">
        <div class="flex" style="flex-wrap:wrap;gap:10px;align-items:center">
          <div class="hero"><span class="big" x-text="ach ? ach.unlocked_count : '—'"></span><span class="unit"> / <span x-text="ach ? ach.total : ''"></span> 已解锁</span></div>
          <div class="spacer"></div>
          <input type="text" x-model="achQuery" @input="renderAchView()" placeholder="搜索成就名称 / 条件…" style="width:190px">
          <button class="btn small" @click="loadAch(true)" :disabled="achBusy" x-text="achBusy ? '结算中…' : '🔄 重新结算成就'"></button>
        </div>
        <div class="more-cat-chips mt8">
          <button class="more-chip" :class="{active: achCat==='全部'}" @click="achCat='全部'; renderAchView()">全部</button>
          <template x-for="c in (ach ? ach.categories : [])" :key="c.name">
            <button class="more-chip" :class="{active: achCat===c.name}" @click="achCat=c.name; renderAchView()" x-text="c.name + ' ' + c.unlocked + '/' + c.total"></button>
          </template>
        </div>
        <div class="flex mt8" style="gap:12px;flex-wrap:wrap;align-items:center">
          <label class="more-check"><input type="checkbox" x-model="achShowAll" @change="renderAchView()"> 显示未解锁</label>
          <span class="muted small">共 <b x-text="ach ? ach.total : 0"></b> 个成就 · 9 大系列多等级 · <b>点任意徽章可查看达成条件、详情与当前进度</b></span>
        </div>
      </div>

      <div class="grid cols-2">
        <div class="card">
          <h3>🏅 成就徽章墙</h3>
          <template x-for="fam in (ach ? achFamilies : [])" :key="fam.family + fam.cat">
            <div class="more-ach-family">
              <div class="flex mb8" style="gap:6px">
                <b x-text="fam.family"></b>
                <span class="badge soft" x-text="fam.unlocked + '/' + fam.items.length"></span>
              </div>
              <div class="more-badge-grid">
                <template x-for="a in (fam.items || [])" :key="a.id">
                  <div class="more-ach-card" :class="[a.tier, {locked: !a.unlocked}]" @click="openAch(a)" :title="'点击查看详情：' + a.name">
                    <div class="more-badge-wrap" x-html="badgeSvg(a)"></div>
                    <div class="more-ach-name" x-text="a.name"></div>
                    <div class="more-ach-sub" x-text="tierLabel(a.tier) + (a.unlocked ? ' · 已达成' : ' · 未达成')"></div>
                  </div>
                </template>
              </div>
            </div>
          </template>
          <div class="muted" x-show="ach && !achFamilies.length">当前筛选下没有成就（试试清空搜索或勾选「显示未解锁」）</div>
        </div>

        <div>
          <div class="card">
            <div class="flex mb8" style="flex-wrap:wrap;gap:6px;align-items:center">
              <h3 style="margin:0">🃏 PB 收藏卡 <span class="muted small" x-text="'（共 ' + (ach ? ach.pb_cards.length : 0) + ' 张）'"></span></h3>
              <div class="spacer"></div>
              <button class="btn small" x-show="ach && ach.pb_cards.length > 12" @click="pbShowAll = !pbShowAll" x-text="pbShowAll ? '收起' : '展开全部'"></button>
            </div>
            <div class="more-pb-best mb8">
              <template x-for="(b, k) in (ach ? ach.pb_best : {})" :key="k">
                <div class="more-pb-best-item"><span class="muted" x-text="b.label"></span><b x-text="b.best_text || '—'"></b></div>
              </template>
            </div>
            <div class="more-cat-chips mb8">
              <button class="more-chip" :class="{active: pbFilter==='all'}" @click="pbFilter='all'">全部距离</button>
              <template x-for="d in pbDistanceFilters()" :key="d.key">
                <button class="more-chip" :class="{active: pbFilter===d.key}" @click="pbFilter=d.key" x-text="d.label + ' (' + d.count + ')'"></button>
              </template>
            </div>
            <div class="more-pb-list">
              <template x-for="c in pbFiltered()" :key="c.id">
                <div class="more-pb-row" :class="c.tier" @click="openPb(c)">
                  <span class="more-pb-tag" x-text="c.distance_label"></span>
                  <b class="more-pb-rowtime" x-text="fmtPaceOrTime(c.time_s)"></b>
                  <span class="more-pb-rowms" x-text="c.milestone || ''"></span>
                  <span class="more-pb-rowdate" x-text="c.achieved_date"></span>
                  <span class="more-pb-prev" x-text="c.prev_time_s ? ('前 ' + fmtPaceOrTime(c.prev_time_s)) : '首个记录'"></span>
                </div>
              </template>
            </div>
            <div class="muted small" x-show="ach && !pbFiltered().length">该距离暂无 PB 卡；导入/同步跑步记录后再点重新结算。</div>
          </div>
          <div class="card">
            <h3>ℹ️ 说明</h3>
            <p class="muted small" style="line-height:1.7;margin:0">
              成就覆盖「登峰之路」各距离多等级、累计/单次里程、速度、连续打卡与时段、节日、天气、PB 卡收藏、一赛多破、路线、日记、装备与身份小工具，共 <b x-text="ach ? ach.total : 0"></b> 项。<br>
              每破一次 PB 生成一张新卡并永久保留；同一次跑步同时刷新多个距离 PB 时会分别记卡。点 PB 卡片可查看该次突破详情。
            </p>
          </div>
        </div>
      </div>

      <template x-if="achDetail">
        <div class="modal-mask" @click.self="achDetail=null">
          <div class="modal more-ach-modal">
            <div class="flex" style="gap:16px;align-items:center">
              <div class="more-ach-bigbadge" x-html="badgeSvg(achDetail)"></div>
              <div style="flex:1;min-width:0">
                <h3 style="margin:0 0 4px" x-text="achDetail.name"></h3>
                <div class="flex" style="gap:6px;flex-wrap:wrap">
                  <span class="badge soft" x-text="achDetail.family"></span>
                  <span class="badge soft" x-text="achDetail.category"></span>
                  <span class="badge" :class="achDetail.unlocked ? 'more-badge-on' : 'soft'" x-text="tierLabel(achDetail.tier) + ' · ' + (achDetail.unlocked ? '已达成' : '未达成')"></span>
                </div>
              </div>
            </div>
            <div class="more-ach-detail">
              <div class="more-ach-line"><span class="muted">达成条件</span><b x-text="achDetail.condition || achDetail.desc"></b></div>
              <div class="more-ach-line"><span class="muted">当前状况</span><span x-text="achDetail.current_text || '—'"></span></div>
              <div class="more-ach-line"><span class="muted">目标</span><span x-text="achDetail.target_text || '—'"></span></div>
              <div class="more-ach-line"><span class="muted">进度</span><span style="flex:1"><span class="more-progress" style="display:block"><span :style="'display:block;height:100%;background:var(--accent);border-radius:999px;width:' + Math.min(100, achDetail.progress || 0) + '%'"></span></span></span><b x-text="(achDetail.progress || 0) + '%'"></b></div>
              <div class="more-ach-line" x-show="achDetail.unlocked && achDetail.unlocked_at"><span class="muted">解锁时间</span><span x-text="fmtUnlockTime(achDetail.unlocked_at)"></span></div>
              <p class="muted small" style="margin:8px 0 0" x-text="achDetail.desc"></p>
            </div>
            <div class="flex mt8" style="justify-content:flex-end"><button class="btn" @click="achDetail=null">关闭</button></div>
          </div>
        </div>
      </template>
      <template x-if="pbDetail">
        <div class="modal-mask" @click.self="pbDetail=null">
          <div class="modal">
            <h3>🃏 PB 收藏卡详情</h3>
            <div class="more-ach-detail">
              <div class="more-ach-line"><span class="muted">距离</span><b x-text="pbDetail.distance_label"></b></div>
              <div class="more-ach-line"><span class="muted">成绩</span><b x-text="fmtPaceOrTime(pbDetail.time_s)"></b></div>
              <div class="more-ach-line"><span class="muted">达级</span><span x-text="pbDetail.milestone || '—'"></span></div>
              <div class="more-ach-line"><span class="muted">活动</span><span x-text="(pbDetail.achieved_date || '') + ' · ' + (pbDetail.activity_name || '')"></span></div>
              <div class="more-ach-line"><span class="muted">此前最佳</span><span x-text="pbDetail.prev_time_s ? fmtPaceOrTime(pbDetail.prev_time_s) : '首个记录'"></span></div>
              <div class="more-ach-line"><span class="muted">卡号</span><span x-text="'#' + pbDetail.id"></span></div>
            </div>
            <div class="flex mt8" style="justify-content:flex-end"><button class="btn" @click="pbDetail=null">关闭</button></div>
          </div>
        </div>
      </template>
    </div>
  </template>

  <!-- ============ 日记 ============ -->
  <template x-if="tab==='diary'">
    <div>
      <div class="flex mb8">
        <span class="muted small">共 <b x-text="diaries.length"></b> 篇 · 选择任意跑步记录写日记，可插背景图与路线</span>
        <div class="spacer"></div>
        <button class="btn primary" @click="openDiary()">✍️ 写日记</button>
      </div>
      <div class="more-diary-grid">
        <template x-for="d in (diaries || [])" :key="d.id">
          <div class="more-diary-card" :class="{'has-bg': !!d.bg_image}" :style="d.bg_image ? ('background-image:linear-gradient(rgba(10,10,14,.55),rgba(10,10,14,.7)),url(&quot;' + d.bg_image + '&quot;)') : ''">
            <div class="more-diary-head">
              <b x-text="d.title || '训练日记'"></b>
              <span class="badge soft" x-text="d.entry_date || ''"></span>
            </div>
            <div class="muted small" x-show="d.activity_name" x-text="'🏃 ' + (d.activity_name || '') + (d.activity_distance_m ? (' · ' + (d.activity_distance_m/1000).toFixed(2) + ' km') : '')"></div>
            <div class="more-diary-wea" x-show="d.weather_json">
              <span x-text="d.weather_json ? (weatherEmojiByCode(d.weather_json.code) + ' ' + (d.weather_json.descr || '') + ' ' + fmtT(d.weather_json.tmax) + '℃') : ''"></span>
            </div>
            <p class="more-diary-content" x-text="d.content"></p>
            <div class="flex" style="gap:4px" x-show="d.route_points && d.route_points.length">
              <div class="more-diary-route" x-html="routeSvg(d.route_points)"></div>
              <span class="muted small" x-text="d.route_name || '跑步路线'"></span>
            </div>
            <div class="flex" style="gap:4px" x-show="d.tags && d.tags.length">
              <template x-for="t in (Array.isArray(d.tags) ? d.tags : [])" :key="t"><span class="badge soft" x-text="'#' + t"></span></template>
            </div>
            <div class="more-diary-foot">
              <span class="more-stars-view" x-text="'★'.repeat(d.rating || 0) + '☆'.repeat(5 - (d.rating || 0))"></span>
              <span class="spacer"></span>
              <button class="btn small" @click="shareDiary(d)">分享</button>
              <button class="btn small" @click="openDiary(d)">编辑</button>
              <button class="btn small" @click="removeDiary(d)">删除</button>
            </div>
          </div>
        </template>
        <div class="muted" x-show="!diaries.length">还没有日记，点右上角「写日记」记录一次跑步吧。</div>
      </div>

      <template x-if="diaryForm">
        <div class="modal-mask" @click.self="diaryForm=null">
          <div class="modal wide more-modal">
            <h3 x-text="diaryForm.id ? '编辑日记' : '写跑者日记'"></h3>
            <div class="grid cols-2" style="gap:10px">
              <div class="form-row">
                <label>关联跑步记录（可不选）</label>
                <select x-model="diaryForm.activity_id" @change="onDiaryActivity()">
                  <option value="">不关联活动</option>
                  <template x-for="a in (opts.activities || [])" :key="a.id">
                    <option :value="String(a.id)" x-text="a.date + ' · ' + a.name + ' · ' + (a.distance_m ? (a.distance_m/1000).toFixed(2) + 'km' : '')"></option>
                  </template>
                </select>
              </div>
              <div class="form-row">
                <label>日期</label>
                <input type="date" x-model="diaryForm.entry_date">
              </div>
              <div class="form-row">
                <label>标题</label>
                <input type="text" x-model="diaryForm.title" placeholder="给这次跑步起个名字">
              </div>
              <div class="form-row">
                <label>自我评价（1–5 星）</label>
                <div class="more-star-pick">
                  <template x-for="n in 5" :key="n"><button class="btn small" :class="{primary: diaryForm && diaryForm.rating == n}" @click="diaryForm && (diaryForm.rating = n)" x-text="n + '★'"></button></template>
                </div>
              </div>
            </div>
            <div class="form-row">
              <label>日记正文</label>
              <textarea rows="5" x-model="diaryForm.content" placeholder="今天的感受、配速体感、天气、补给、跑鞋脚感…"></textarea>
            </div>
            <div class="grid cols-2" style="gap:10px">
              <div class="form-row">
                <label>背景图片（可选）</label>
                <div class="flex">
                  <input type="file" accept="image/*" @change="pickDiaryBg($event)">
                  <button class="btn small" x-show="diaryForm.bg_image" @click="diaryForm.bg_image=''">清除</button>
                </div>
                <div class="more-bg-preview" x-show="diaryForm.bg_image" :style="'background-image:url(&quot;' + (diaryForm.bg_image || '') + '&quot;)'"></div>
              </div>
              <div class="form-row">
                <label>插入跑步路线</label>
                <select x-model="diaryForm.route_id">
                  <option value="">不插入路线</option>
                  <template x-for="r in (opts.routes || [])" :key="r.id">
                    <option :value="String(r.id)" x-text="'🗺 ' + r.name + ' · ' + (r.distance_m/1000).toFixed(1) + 'km' + ((r.points && r.points.length) ? '（GPX）' : '（文字路书）')"></option>
                  </template>
                </select>
              </div>
              <div class="form-row">
                <label>本次跑鞋（可选）</label>
                <select x-model="diaryForm.gear_id">
                  <option value="">不关联跑鞋</option>
                  <template x-for="g in (opts.gear || [])" :key="g.id"><option :value="String(g.id)" x-text="g.name + (g.brand ? (' · ' + g.brand) : '')"></option></template>
                </select>
              </div>
              <div class="form-row">
                <label>标签（逗号/空格分隔）</label>
                <input type="text" x-model="diaryForm.tagsText" placeholder="晨跑, 雨天, 恢复跑">
              </div>
              <div class="form-row">
                <label>跑鞋感受（1–5，可选）</label>
                <input type="number" min="1" max="5" x-model="diaryForm.gear_feel" placeholder="脚感评分">
              </div>
              <div class="form-row">
                <label>跑鞋备注（可选）</label>
                <input type="text" x-model="diaryForm.gear_note" placeholder="回弹、包裹、抓地…">
              </div>
            </div>
            <div class="flex" style="justify-content:flex-end">
              <button class="btn" @click="diaryForm=null">取消</button>
              <button class="btn primary" @click="saveDiary()" :disabled="diaryBusy" x-text="diaryBusy ? '保存中…' : '保存日记'"></button>
            </div>
          </div>
        </div>
      </template>
    </div>
  </template>

  <!-- ============ 路线 ============ -->
  <template x-if="tab==='route'">
    <div>
      <div class="grid cols-2">
        <div class="card">
          <div class="flex mb8">
            <h3 style="margin:0">🗺 我的路线</h3>
            <span class="muted small" x-text="'共 ' + routes.length + ' 条（只显示你添加的真实路线）'"></span>
            <div class="spacer"></div>
            <button class="btn small primary" @click="openRouteForm()">＋ 添加路线</button>
          </div>
          <div class="more-route-grid" x-show="routes.length">
            <template x-for="r in (routes || [])" :key="r.id">
              <div class="more-route-card">
                <div class="more-route-map">
                  <template x-if="r.points && r.points.length"><div x-html="routeSvg(r.points)"></div></template>
                  <template x-if="!r.points || !r.points.length"><div class="more-route-lock" title="文字路书（无轨迹）">📝</div></template>
                </div>
                <div class="more-route-info">
                  <div class="flex"><b x-text="r.name"></b><span class="badge soft" x-text="(r.distance_m/1000).toFixed(1) + ' km'"></span>
                    <span class="spacer"></span><span class="badge soft" x-text="(r.points && r.points.length) ? 'GPX 轨迹' : '文字路书'"></span></div>
                  <div class="muted small" x-text="r.description || ''"></div>
                  <div class="flex mt8" style="gap:4px">
                    <button class="btn small" @click="diaryWithRoute(r)">写日记</button>
                    <button class="btn small" @click="removeRoute(r)">删除</button>
                  </div>
                </div>
              </div>
            </template>
          </div>
          <div class="muted" x-show="!routes.length">还没有自己的路线。点右上角「添加路线」上传 GPX 轨迹，或只写路线名称+距离+说明作为文字路书。</div>
        </div>
        <div class="card">
          <h3>路线说明</h3>
          <p class="muted small" style="line-height:1.7">
            这里只展示<strong>你自己添加的路线</strong>，不再有虚构的预置路线。<br>
            · 有 GPX 轨迹文件 → 导入后自动解析距离并绘制真实轨迹；<br>
            · 没有 GPX → 也可以只填名称、距离和路况说明，保存为文字路书（不伪造地图）。<br>
            · 日记里可插入你的路线；添加到一定数量会解锁「我的路线」成就。
          </p>
        </div>
      </div>

      <template x-if="routeForm">
        <div class="modal-mask" @click.self="routeForm=null">
          <div class="modal wide">
            <h3>添加自己的路线</h3>
            <div class="grid cols-2" style="gap:10px">
              <div class="form-row"><label>路线名称 *</label><input type="text" x-model="routeForm.name" placeholder="如 西湖环线"></div>
              <div class="form-row"><label>距离（km，上传 GPX 时可留空自动计算）</label><input type="number" step="0.1" x-model="routeForm.distance_km"></div>
              <div class="form-row" style="grid-column:span 2"><label>上传 GPX 轨迹文件（可选，推荐）</label><input type="file" accept=".gpx,.xml,text/xml" @change="pickGpx($event)"></div>
            </div>
            <div class="form-row"><label>路况 / 补给 / 说明</label><input type="text" x-model="routeForm.description" placeholder="路面、爬升、补水点、注意事项"></div>
            <div class="muted small" x-show="routeForm.gpx_name" x-text="'已读取 GPX：' + routeForm.gpx_name"></div>
            <div class="flex mt8" style="justify-content:flex-end">
              <button class="btn" @click="routeForm=null">取消</button>
              <button class="btn primary" @click="saveRoute()" :disabled="routeBusy" x-text="routeBusy ? '保存中…' : '保存路线'"></button>
            </div>
          </div>
        </div>
      </template>
    </div>
  </template>

  <!-- ============ 装备 ============ -->
  <template x-if="tab==='gear'">
    <div>
      <div class="flex mb8">
        <span class="muted small">跑鞋档案 · 累计里程 · 脚感记录</span>
        <div class="spacer"></div>
        <button class="btn primary" @click="openGear()">＋ 添加跑鞋</button>
      </div>
      <div class="more-gear-grid">
        <template x-for="g in (gear || [])" :key="g.id">
          <div class="card more-gear-card">
            <div class="more-gear-head">
              <div class="more-gear-img" :style="g.image ? ('background-image:url(&quot;' + g.image + '&quot;)') : ''">
                <span x-show="!g.image">👟</span>
              </div>
              <div style="flex:1;min-width:0">
                <div class="flex"><b x-text="g.name"></b><span class="badge soft" x-text="gearKindLabel(g.kind)"></span>
                  <span class="badge" x-show="g.retired">已退役</span></div>
                <div class="muted small" x-text="[g.brand, g.model].filter(Boolean).join(' · ') || '未填品牌型号'"></div>
                <div class="more-gear-km"><b x-text="fmt1(g.total_km)"></b> km <span class="muted small">（初始 <span x-text="fmt1(g.initial_km)"></span> + 已跑 <span x-text="fmt1(g.used_km)"></span>）</span></div>
                <div class="more-progress"><div :style="'width:' + Math.min(100, (g.total_km || 0) / 800 * 100) + '%'"></div></div>
                <div class="muted small"><span x-text="(g.used_count || 0) + ' 次关联'"></span> <span x-show="g.avg_feel">· 平均脚感 <b x-text="fmt1(g.avg_feel)"></b>/5</span></div>
              </div>
            </div>
            <p class="muted small" x-show="g.notes" x-text="g.notes"></p>
            <div class="flex" style="gap:4px">
              <button class="btn small" @click="openGear(g)">编辑</button>
              <button class="btn small" @click="removeGear(g)">删除</button>
            </div>
          </div>
        </template>
        <div class="muted" x-show="!gear.length">鞋柜空空：添加你的第一双跑鞋，开始积累跑步历程。</div>
      </div>

      <div class="card mt16">
        <h3>🔗 给跑步记录关联跑鞋 / 脚感</h3>
        <table>
          <thead><tr><th>日期</th><th>活动</th><th class="num">距离</th><th>跑鞋</th><th>脚感</th><th>备注</th></tr></thead>
          <tbody>
            <template x-for="a in (gearActs || [])" :key="a.id">
              <tr>
                <td x-text="a.date"></td>
                <td x-text="a.name"></td>
                <td class="num" x-text="a.distance_m ? (a.distance_m/1000).toFixed(2)+'km' : '—'"></td>
                <td><select :value="a.gear_id || ''" @change="assignGear(a, 'gear_id', $event.target.value)">
                  <option value="">未关联</option>
                  <template x-for="g in (gear || [])" :key="g.id"><option :value="String(g.id)" x-text="g.name"></option></template>
                </select></td>
                <td><select :value="a.feel || ''" @change="assignGear(a, 'feel', $event.target.value)">
                  <option value="">—</option><template x-for="n in 5" :key="n"><option :value="String(n)" x-text="n + '★'"></option></template>
                </select></td>
                <td><input type="text" :value="a.note || ''" placeholder="回弹/包裹…" style="width:120px" @change="assignGear(a, 'note', $event.target.value)"></td>
              </tr>
            </template>
          </tbody>
        </table>
        <div class="muted small" x-show="!gearActs.length">暂无跑步记录</div>
      </div>

      <template x-if="gearForm">
        <div class="modal-mask" @click.self="gearForm=null">
          <div class="modal wide">
            <h3 x-text="gearForm.id ? '编辑跑鞋' : '添加跑鞋'"></h3>
            <div class="grid cols-2" style="gap:10px">
              <div class="form-row"><label>名称 *</label><input type="text" x-model="gearForm.name" placeholder="如 飞影 PB 5.0"></div>
              <div class="form-row"><label>品牌</label><input type="text" x-model="gearForm.brand"></div>
              <div class="form-row"><label>型号</label><input type="text" x-model="gearForm.model"></div>
              <div class="form-row"><label>类型</label><select x-model="gearForm.kind">
                <option value="daily">日常慢跑</option><option value="tempo">节奏/训练</option><option value="race">比赛碳板</option>
                <option value="trail">越野</option><option value="treadmill">跑步机</option><option value="track">场地/钉鞋</option></select></div>
              <div class="form-row"><label>购买日期</label><input type="date" x-model="gearForm.purchase_date"></div>
              <div class="form-row"><label>价格（元）</label><input type="number" x-model="gearForm.price"></div>
              <div class="form-row"><label>购买前已跑里程（km）</label><input type="number" step="0.1" x-model="gearForm.initial_km"></div>
              <div class="form-row"><label>颜色</label><input type="text" x-model="gearForm.color" placeholder="如 荧光绿"></div>
              <div class="form-row"><label>跑鞋图片</label><input type="file" accept="image/*" @change="pickGearImage($event)"></div>
              <div class="form-row"><label>状态</label><label class="more-check"><input type="checkbox" x-model="gearForm.retired"> 已退役</label></div>
            </div>
            <div class="more-gear-preview" x-show="gearForm.image" :style="'background-image:url(&quot;' + (gearForm.image || '') + '&quot;)'"></div>
            <div class="form-row"><label>跑鞋感受 / 备注</label><textarea rows="2" x-model="gearForm.notes" placeholder="脚感、回弹、耐磨、适合什么课…"></textarea></div>
            <div class="flex" style="justify-content:flex-end">
              <button class="btn" @click="gearForm=null">取消</button>
              <button class="btn primary" @click="saveGear()" :disabled="gearBusy" x-text="gearBusy ? '保存中…' : '保存跑鞋'"></button>
            </div>
          </div>
        </div>
      </template>
    </div>
  </template>

  <!-- ============ 配速换算 ============ -->
  <template x-if="tab==='pace'">
    <div>
      <div class="grid cols-2">
        <div class="card">
          <h3>🧮 成绩 / 配速换算</h3>
          <div class="more-mode-row">
            <button class="more-chip" :class="{active: paceMode==='race'}" @click="paceMode='race'; paceResult=null">总成绩 → 配速</button>
            <button class="more-chip" :class="{active: paceMode==='split'}" @click="paceMode='split'; paceResult=null">分段成绩 → 配速</button>
            <button class="more-chip" :class="{active: paceMode==='treadmill'}" @click="paceMode='treadmill'; paceResult=null">跑步机时速 ↔ 配速</button>
          </div>
          <template x-if="paceMode==='race'">
            <div>
              <div class="form-row"><label>比赛 / 跑步距离</label>
                <select x-model="paceForm.distanceKey" @change="onPaceDist()">
                  <option value="400">400 m</option><option value="1000">1 km</option><option value="5000">5 km</option>
                  <option value="10000">10 km</option><option value="21097.5">半程马拉松 21.0975 km</option>
                  <option value="42195">全程马拉松 42.195 km</option><option value="custom">自定义（km）</option>
                </select>
              </div>
              <div class="form-row" x-show="paceForm.distanceKey==='custom'"><label>距离（km）</label><input type="number" step="0.01" x-model="paceForm.customKm"></div>
              <div class="form-row"><label>用时（如 2:40:00 / 1:17:00 / 17:40）</label><input type="text" x-model="paceForm.time" placeholder="2:40:00" @keydown.enter="runPace()"></div>
              <button class="btn primary" @click="runPace()">换算</button>
            </div>
          </template>
          <template x-if="paceMode==='split'">
            <div>
              <div class="form-row"><label>分段距离</label>
                <select x-model="paceForm.splitKey">
                  <option value="400">400 m</option><option value="1000">1 km</option><option value="5000">5 km</option><option value="custom">自定义（m）</option>
                </select>
              </div>
              <div class="form-row" x-show="paceForm.splitKey==='custom'"><label>距离（m）</label><input type="number" x-model="paceForm.customM"></div>
              <div class="form-row"><label>用时（如 1:31 / 3:48 / 18:58）</label><input type="text" x-model="paceForm.time" @keydown.enter="runPace()"></div>
              <button class="btn primary" @click="runPace()">换算</button>
            </div>
          </template>
          <template x-if="paceMode==='treadmill'">
            <div>
              <div class="grid cols-2" style="gap:8px">
                <div>
                  <div class="form-row"><label>跑步机时速（km/h）→ 配速</label><input type="number" step="0.1" x-model="paceForm.speedKmh" @keydown.enter="runPace()"></div>
                  <button class="btn small" @click="paceForm.mode='treadmill'; runPace()">时速换算</button>
                </div>
                <div>
                  <div class="form-row"><label>每公里配速（m:ss）→ 时速</label><input type="text" x-model="paceForm.paceText" placeholder="4:12" @keydown.enter="paceForm.mode='pace_to_treadmill'; runPace()"></div>
                  <button class="btn small" @click="paceForm.mode='pace_to_treadmill'; runPace()">配速换算</button>
                </div>
              </div>
            </div>
          </template>
          <template x-if="paceResult">
            <div class="more-pace-result mt16">
              <div class="hero"><span class="big" x-text="paceResult.pace_text"></span><span class="unit"> /km</span>
                <span class="badge soft" x-text="'时速 ' + paceResult.speed_kmh + ' km/h'"></span></div>
              <div class="more-splits">
                <template x-for="(v, k) in ((paceResult && paceResult.splits) || {})" :key="k">
                  <div class="more-split"><div class="muted small" x-text="k"></div><b x-text="v.text"></b></div>
                </template>
              </div>
            </div>
          </template>
          <p class="muted small mt8" x-show="paceMode==='treadmill'">参考：跑步机常见时速</p>
          <table x-show="paceMode==='treadmill'" class="mt8">
            <thead><tr><th>时速 km/h</th><th class="num">配速 /km</th><th class="num">400m</th><th class="num">1km</th><th class="num">5km</th></tr></thead>
            <tbody><template x-for="r in ((overview.pace_presets && overview.pace_presets.treadmill_ref) || [])" :key="r.speed_kmh">
              <tr :class="{cur: Math.abs(Number(paceForm.speedKmh) - r.speed_kmh) < 0.05}">
                <td class="num" x-text="r.speed_kmh"></td><td class="num" x-text="r.pace_text"></td>
                <td class="num" x-text="r.splits['400m'].text"></td><td class="num" x-text="r.splits['1000m'].text"></td><td class="num" x-text="r.splits['5000m'].text"></td>
              </tr></template></tbody>
          </table>
        </div>
        <div class="card">
          <h3>📌 换算说明</h3>
          <p class="muted small" style="line-height:1.8">
            例：全马 2 小时 40 分 → 平均配速 <b>3:48 /km</b>，时速 <b>15.83 km/h</b>，每 400m 约 <b>1:31</b>、1km <b>3:48</b>、5km <b>18:58</b>。<br>
            分段换算按匀速模型近似（实际比赛会受起跑、坡度、掉速影响）；跑步机时速 = 3600 ÷ 每公里秒数。<br>
            换算过一次就会解锁成就「配速换算师」。
          </p>
        </div>
      </div>
    </div>
  </template>

  <!-- ============ 跑者名片 / 头像 ============ -->
  <template x-if="tab==='id'">
    <div>
      <div class="more-id-grid">
        <div class="card">
          <h3>🎽 我的跑者身份名片</h3>
          <div class="more-id-card">
            <div class="more-id-avatar">
              <template x-if="ident.avatar_image">
                <img :src="ident.avatar_image" alt="自定义头像">
              </template>
              <template x-if="!ident.avatar_image">
                <div x-html="runnerSvg(ident.pixel, 'more-pixel-big')"></div>
              </template>
            </div>
            <div class="more-id-info">
              <div class="more-id-name" x-text="ident.nickname || (overview.identity && overview.identity.nickname) || '无名跑者'"></div>
              <div class="muted" x-text="ident.motto"></div>
              <div class="badge soft mt8" x-text="ident.club || '跑算组'"></div>
              <div class="more-id-chips mt8">
                <template x-for="(b, k) in (ach ? ach.pb_best : {})" :key="k">
                  <span class="more-id-chip" x-show="b.best_text" x-text="b.label + ' ' + (b.best_text || '')"></span>
                </template>
              </div>
              <div class="muted small mt8">已解锁 <b x-text="ach ? ach.unlocked_count : (overview.achievements_unlocked || 0)"></b> 个成就 · <b x-text="overview.pb_card_count || 0"></b> 张 PB 卡</div>
            </div>
          </div>
          <div class="flex mt8" style="gap:6px;flex-wrap:wrap">
            <button class="btn primary" @click="saveIdentity(true)">保存跑者配置</button>
            <button class="btn" @click="makeRunnerCard()">🖼️ 生成身份名片图片</button>
            <button class="btn" @click="openCropFromFile()">📷 上传自定义头像并裁剪</button>
          </div>
          <div class="grid cols-2 mt8" style="gap:10px">
            <div class="form-row"><label>昵称</label><input type="text" x-model="ident.nickname" placeholder="跑者昵称"></div>
            <div class="form-row"><label>跑团 / 俱乐部</label><input type="text" x-model="ident.club"></div>
            <div class="form-row" style="grid-column:span 2"><label>签名 / 座右铭</label><input type="text" x-model="ident.motto"></div>
          </div>
          <div class="muted small mt8" x-show="ident.avatar_image">自定义头像已设置（可在下方重新上传裁剪，或点「使用像素跑者」切回） <button class="btn small" @click="ident.avatar_image=''">使用像素跑者</button></div>
        </div>

        <div class="card">
          <div class="flex mb8"><h3 style="margin:0">定义你的跑者形象</h3><div class="spacer"></div>
            <button class="btn small" @click="randomPixel()">🎲 随机造型</button></div>
          <div class="more-pixel-stage">
            <div x-html="runnerSvg(ident.pixel, 'more-pixel-big')"></div>
            <span class="muted small">实时预览自定义形象（与仪表盘状态分开）· 仪表盘会在此形象上叠加今日健康动作 / 节日装扮</span>
          </div>
          <div class="more-pixel-controls">
            <div class="form-row"><label>性别</label><select x-model="ident.pixel.gender" @change="onGenderChange()"><option value="male">男</option><option value="female">女</option></select></div>
            <div class="form-row"><label>体型</label><select x-model="ident.pixel.body"><option value="slim">偏瘦</option><option value="normal">标准</option><option value="athletic">精瘦有肌肉</option><option value="strong">强壮</option><option value="stocky">敦实</option></select></div>
            <div class="form-row" style="grid-column:span 2"><label>肤色（点色块或自定义）</label><div class="flex" style="gap:6px;align-items:center">
              <div class="more-swatches">
                <template x-for="c in ['#fde0c8','#f2c9a0','#e8b98a','#d99e6a','#b97a4b','#8d5524','#5c3317','#3b2416']" :key="c">
                  <button class="more-swatch" :style="'background:' + c" :class="{active: ident.pixel.skin===c}" @click="ident.pixel.skin=c"></button>
                </template>
              </div>
              <input type="color" x-model="ident.pixel.skin" style="width:44px;height:28px;padding:1px">
            </div></div>
            <div class="form-row"><label>表情（平平无奇/待机时生效，状态动作优先）</label><select x-model="ident.pixel.expression">
              <option value="smile">微笑</option><option value="happy">开心</option><option value="focus">专注</option><option value="cool">酷</option>
              <option value="wink">眨眼</option><option value="surprised">惊讶</option><option value="shocked">震惊</option><option value="sleepy">困倦</option><option value="determined">坚定</option>
              <option value="serious">严肃</option><option value="laugh">大笑</option><option value="star">星星眼</option><option value="sad">难过</option><option value="angry">生气</option>
              <option value="blush">害羞脸红</option><option value="deadpan">面无表情</option><option value="smirk">坏笑</option></select></div>
            <div class="form-row"><label>发型</label><select x-model="ident.pixel.hair_style">
              <option value="short">短发</option><option value="buzz">寸头</option><option value="medium">中长发</option><option value="long">长发</option>
              <option value="ponytail">马尾</option><option value="bun">丸子头</option><option value="mohawk">莫西干</option><option value="bald">光头</option>
              <option value="afro">爆炸头</option><option value="curly">卷发</option><option value="twintails">双马尾</option><option value="braids">脏辫</option>
              <option value="spiky">刺猬头</option><option value="side_part">偏分</option><option value="undercut">铲青</option></select></div>
            <div class="form-row"><label>发色</label><input type="color" x-model="ident.pixel.hair_color"></div>
            <div class="form-row"><label>挑染范围</label><select x-model="ident.pixel.hair_highlight">
              <option value="none">不挑染</option><option value="all">全部挑染</option>
              <option value="left">偏左挑染</option><option value="right">偏右挑染</option></select></div>
            <div class="form-row"><label>挑染颜色</label><input type="color" x-model="ident.pixel.hair_highlight_color"></div>
            <div class="form-row"><label>胡须</label><select x-model="ident.pixel.beard">
              <option value="none">无</option><option value="stubble">胡茬</option><option value="mustache">八字胡</option><option value="goatee">山羊胡</option><option value="full">络腮胡</option></select></div>
            <div class="form-row"><label>眼镜</label><select x-model="ident.pixel.glasses_type">
              <option value="none">不戴</option><option value="round">圆框眼镜</option><option value="sunglasses">墨镜</option><option value="sports">运动防风镜</option></select></div>
            <div class="form-row"><label>耳机</label><select x-model="ident.pixel.earphones">
              <option value="none">不戴</option><option value="earbuds">入耳式耳机</option><option value="headphones">头戴式耳机</option></select></div>
            <div class="form-row"><label>头饰</label><select x-model="ident.pixel.headwear">
              <option value="none">不戴</option><option value="cap">鸭舌帽</option><option value="visor">空顶帽</option><option value="beanie">针织帽</option><option value="headband">运动发带</option></select></div>
            <div class="form-row"><label>头饰 / 手套颜色</label><input type="color" x-model="ident.pixel.headwear_color"></div>
            <div class="form-row"><label>上衣类型</label><select x-model="ident.pixel.top_type">
              <option value="singlet">比赛背心</option><option value="tank">无袖背心</option><option value="tshirt">短袖 T 恤</option><option value="crop">短款上衣</option>
              <option value="long_sleeve">长袖</option><option value="jacket">外套</option><option value="hoodie">连帽衫</option>
              <option value="shirtless">赤膊（男性只穿短裤；女性自动运动内衣+短裤）</option><option value="sports_bra">运动内衣 / 运动背心</option></select></div>
            <div class="form-row"><label>上衣颜色</label><input type="color" x-model="ident.pixel.top_color"></div>
            <div class="form-row"><label>下装类型</label><select x-model="ident.pixel.bottom_type">
              <option value="shorts">运动短裤</option><option value="split_shorts">开叉短裤</option><option value="half_tights">七分紧身裤</option>
              <option value="tights">紧身长裤</option><option value="pants">运动长裤</option><option value="skirt">运动短裙</option></select></div>
            <div class="form-row"><label>下装颜色</label><input type="color" x-model="ident.pixel.bottom_color"></div>
            <div class="form-row"><label>袜子</label><select x-model="ident.pixel.socks">
              <option value="white">白色</option><option value="black">黑色</option><option value="red">同主色</option><option value="striped">条纹</option><option value="none">不穿/隐形袜</option></select></div>
            <div class="form-row"><label>鞋型</label><select x-model="ident.pixel.shoes_type">
              <option value="carbon">碳板竞速</option><option value="daily">日常缓震</option><option value="trail">越野</option><option value="track">场地钉鞋</option><option value="racing">竞速薄底</option></select></div>
            <div class="form-row"><label>鞋子主色</label><input type="color" x-model="ident.pixel.shoes_color"></div>
            <div class="form-row"><label>鞋子侧条 / 细节色</label><input type="color" x-model="ident.pixel.shoes_accent"></div>
            <div class="form-row" style="grid-column:span 2"><label>鞋面侧面图案 DIY（放大画板，两只鞋镜像显示）</label>
              <div class="flex" style="align-items:center;gap:8px">
                <button class="btn small" @click="openShoeDiy()">👟 放大 DIY 鞋面图案</button>
                <button class="btn small" x-show="hasShoePattern()" @click="clearShoePattern()">清除图案</button>
                <span class="muted small" x-text="hasShoePattern() ? '已应用自定义侧面图案' : '未绘制自定义图案（使用默认侧条）'"></span>
              </div></div>
            <div class="form-row"><label>手表</label><select x-model="ident.pixel.watch">
              <option value="garmin">戴手表</option><option value="none">不戴</option></select></div>
            <div class="form-row"><label>手表颜色</label><input type="color" x-model="ident.pixel.watch_color"></div>
            <div class="form-row"><label>运动风格 / 精英装扮（自定义形象，可与节日装扮叠加）</label><select x-model="ident.pixel.style_pack">
              <option value="none">无</option><option value="elite">精英竞速（金边+白臂套+运动眼镜）</option>
              <option value="kipchoge">基普乔格风（白发带+橙黄条纹+肯尼亚腕带）</option>
              <option value="ekiden">箱根驿传（斜挎接力带+白发带）</option>
              <option value="national">国家队（红金战袍+国旗标）</option>
              <option value="trail">越野跑者（水袋背心+软水壶）</option>
              <option value="night">夜跑反光（荧光条+头灯）</option>
              <option value="winter">冬训套装（蓝围巾+针织帽+手套）</option>
              <option value="summer">夏日清凉（头带+黄色腕带）</option>
              <option value="retro">复古田径（红白发带+条纹袜）</option>
              <option value="street">街头跑者（连帽+墨镜）</option>
              <option value="champion">冠军领奖（金冠+金牌+彩带）</option>
              <option value="suit">正装绅士（领结+领带）</option>
              <option value="track_club">田径队（队服条纹+队长袖标）</option>
              <option value="hero">英雄（金披肩+胸徽）</option>
              <option value="focus_mode">专注跑者（深色头带+青色胸线）</option>
              <option value="nike_elite">荧光竞速（灵感：Nike 精英黑绿）</option>
              <option value="adidas_classic">三条杠经典（灵感：Adidas 黑白红）</option>
              <option value="asics_stable">稳定支撑蓝（灵感：Asics 蓝白）</option>
              <option value="on_cloud">极简云白（灵感：On 白黑）</option>
              <option value="lining_red">国潮红黄（灵感：李宁国家队）</option>
              <option value="xtep_champ">冠军粉金（灵感：特步冠军装）</option>
              <option value="brooks_retro">蓝黄复古（灵感：Brooks 复古）</option>
              <option value="hoka_cloud">厚底云朵（灵感：HOKA 粉青）</option>
              <option value="salomon_trail">红黑越野（灵感：Salomon 越野）</option>
              <option value="mizuno_wave">蓝白波浪（灵感：Mizuno 竞速）</option>
              <option value="nb_heritage">藏青复古红（灵感：NB 经典）</option>
              <option value="puma_speed">红黑黄竞速（灵感：Puma 飞人）</option>
              </select></div>
            <div class="form-row"><label>自选节日装扮（仪表盘无节日时使用；节日当天自动换装）</label><select x-model="ident.pixel.outfit_pref">
              <option value="none">无</option><option value="christmas">圣诞装扮</option><option value="spring">春节喜庆装</option>
              <option value="newyear">元旦新年装</option><option value="birthday">生日限定装扮</option><option value="halloween">万圣搞怪装</option>
              <option value="midautumn">中秋团圆装</option><option value="dragonboat">端午安康装</option><option value="nationalday">国庆红装</option>
              <option value="valentine">情人节浪漫装</option><option value="qixi">七夕浪漫装</option><option value="lantern">元宵灯会装</option>
              <option value="children">六一童心装</option><option value="teacher">教师节感恩装</option><option value="double11">双十一耐力装</option></select></div>
            <div class="form-row"><label>臂套</label><select x-model="ident.pixel.arm_sleeves">
              <option value="none">不戴</option><option value="white">白色</option><option value="black">黑色</option><option value="top">同主色</option><option value="neon">荧光</option></select></div>
            <div class="form-row"><label>绶带颜色</label><input type="color" x-model="ident.pixel.sash_color"></div>
            <div class="form-row"><label>披风颜色</label><input type="color" x-model="ident.pixel.cape_color"></div>
            <div class="form-row"><label>颈部配饰</label><select x-model="ident.pixel.neckwear">
              <option value="none">不戴</option><option value="buff">运动颈套</option><option value="scarf">围巾</option></select></div>
            <div class="form-row"><label>颈套 / 围巾颜色</label><input type="color" x-model="ident.pixel.neckwear_color"></div>
            <div class="form-row" style="grid-column:span 2"><label>配饰与装备（点亮即生效）</label><div class="flex" style="gap:12px;flex-wrap:wrap">
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.bib"> 号码布</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.kenya_bracelet"> 肯尼亚手环</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.armband"> 手机臂包</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.hydration_vest"> 越野水袋背心</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.running_belt"> 路跑腰包</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.gloves"> 手套</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.knee_band"> 护膝 / 膝带</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.reflective_vest"> 反光背心</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.headlamp"> 头灯</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.sash"> 接力绶带</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.cape"> 披风</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.tattoo"> 纹身</label>
              <label class="more-check"><input type="checkbox" x-model="ident.pixel.freckles"> 雀斑</label>
            </div></div>
            <div class="form-row"><label>头灯颜色（勾选「头灯」后生效）</label><input type="color" x-model="ident.pixel.headlamp_color"></div>
          </div>
        </div>
      </div>

      <div class="card mt16">
        <div class="flex mb8" style="flex-wrap:wrap;gap:8px">
          <h3 style="margin:0">💾 固定装扮方案（3 个槽位）</h3>
          <span class="muted small">把当前像素装扮保存为固定方案，避免装扮丢失、可一键切换；保存槽位不会改变当前装扮，只有点「应用此方案」才会替换并保存。</span>
        </div>
        <div class="more-slot-grid">
          <template x-for="s in (outfitSlots || [])" :key="s.slot">
            <div class="more-slot-card" :class="{filled: !!s.pixel}">
              <div class="flex" style="justify-content:space-between">
                <b x-text="'槽位 ' + s.slot"></b>
                <span class="badge soft" x-text="s.pixel ? '已保存' : '空'"></span>
              </div>
              <input type="text" x-model="s.name" maxlength="30" placeholder="方案名称" style="margin:5px 0">
              <div class="muted small" x-text="s.saved_at ? ('保存于 ' + fmtUnlockTime(s.saved_at)) : '尚未保存装扮'"></div>
              <div class="flex mt8" style="gap:4px;flex-wrap:wrap">
                <button class="btn small primary" @click="saveSlot(s)" x-text="s.pixel ? '用当前覆盖' : '保存当前到这里'"></button>
                <button class="btn small" x-show="s.pixel" @click="applySlot(s)">应用此方案</button>
                <button class="btn small" x-show="s.pixel" @click="clearSlot(s)">清空</button>
              </div>
            </div>
          </template>
        </div>
      </div>

      <template x-if="cropSrc">
        <div class="modal-mask" @click.self="cropSrc=null">
          <div class="modal">
            <h3>裁剪自定义头像</h3>
            <div class="more-crop-wrap">
              <img class="more-crop-preview" :src="cropPreview" alt="裁剪预览">
            </div>
            <div class="form-row"><label>缩放（<span x-text="Number(cropZoom).toFixed(2)"></span>×）</label><input type="range" min="1" max="4" step="0.01" x-model.number="cropZoom" @input="updateCrop()"></div>
            <div class="form-row"><label>横向位置</label><input type="range" min="0" max="1" step="0.01" x-model.number="cropX" @input="updateCrop()"></div>
            <div class="form-row"><label>纵向位置</label><input type="range" min="0" max="1" step="0.01" x-model.number="cropY" @input="updateCrop()"></div>
            <div class="flex" style="justify-content:flex-end">
              <button class="btn" @click="cropSrc=null">取消</button>
              <button class="btn primary" @click="saveCrop()">保存头像</button>
            </div>
          </div>
        </div>
      </template>
      <input type="file" id="more-avatar-file" accept="image/*" style="display:none" @change="onAvatarFile($event)">
    </div>
  </template>

  <template x-if="shoeDiy">
    <div class="modal-mask" @click.self="shoeDiy=null">
      <div class="modal">
        <h3>👟 放大绘制鞋面侧面图案（6×4 像素）</h3>
        <p class="muted small" style="margin-top:0">点击格子涂色；两只鞋子会镜像显示该侧面图案。绘制完成后点「应用到形象」，再点「保存跑者配置」保存。</p>
        <div class="shoe-diy-tools">
          <div class="flex" style="gap:6px;flex-wrap:wrap;align-items:center">
            <template x-for="c in ['#f8fafc','#111827','#ef4444','#facc15','#22c55e','#0ea5e9','#a855f7','#f472b6','#f97316']" :key="c">
              <button class="shoe-diy-swatch" :style="'background:' + c" :class="{active: !shoeDiyEraser && shoeDiyColor.toLowerCase()===c.toLowerCase()}" @click="shoeDiyColor=c; shoeDiyEraser=false"></button>
            </template>
            <input type="color" x-model="shoeDiyColor" @input="shoeDiyEraser=false" style="width:42px;height:28px;padding:1px">
            <button class="btn small" :class="{primary: shoeDiyEraser}" @click="shoeDiyEraser=!shoeDiyEraser" x-text="shoeDiyEraser ? '橡皮擦：开' : '橡皮擦'"></button>
            <button class="btn small" @click="clearShoeDiy()">清空</button>
          </div>
        </div>
        <div class="shoe-diy-grid">
          <template x-for="(col, idx) in shoeDiy" :key="idx">
            <button class="shoe-diy-cell" :style="col ? ('background:' + col) : ''" @click="paintShoeCell(idx)" :title="'第 ' + (Math.floor(idx/6)+1) + ' 行第 ' + (idx%6+1) + ' 列'"></button>
          </template>
        </div>
        <div class="flex mt8" style="justify-content:flex-end">
          <button class="btn" @click="shoeDiy=null">取消</button>
          <button class="btn primary" @click="saveShoeDiy()">应用到形象</button>
        </div>
      </div>
    </div>
  </template>

  <div id="more-toast" class="more-inline-toast" x-show="inlineToast" x-text="inlineToast"></div>
</div>
`;

export function initMore() {
  window.Alpine.data('morePage', () => ({
    tab: 'ach',
    overview: {},
    weather: null,
    weatherBusy: false,
    locCity: '杭州',
    inlineToast: '',
    _inited: false,
    _toastTimer: 0,

    // achievements
    ach: null,
    achBusy: false,
    achCat: '全部',
    achShowAll: false,
    achFamilies: [],
    achQuery: '',
    achDetail: null,
    pbFilter: 'all',
    pbShowAll: false,
    pbDetail: null,

    // diaries / options
    diaries: [],
    opts: { activities: [], routes: [], gear: [] },
    diaryForm: null,
    diaryBusy: false,

    // routes
    routes: [],
    routeStats: null,
    routeForm: null,
    routeBusy: false,

    // gear
    gear: [],
    gearActs: [],
    gearForm: null,
    gearBusy: false,

    // pace
    paceMode: 'race',
    paceForm: { distanceKey: '42195', customKm: 10, splitKey: '400', customM: 1000, time: '2:40:00', speedKmh: 12, paceText: '', mode: 'race' },
    paceResult: null,

    // identity
    ident: { avatar_image: null, nickname: '', motto: '每一步都算数', club: '跑算组', pixel: {} },
    cropSrc: null, cropPreview: '', cropZoom: 1, cropX: 0.5, cropY: 0.5,
    _cropImg: null,
    shoeDiy: null, shoeDiyColor: '#f8fafc', shoeDiyEraser: false,
    outfitSlots: [],

    shown() { if (!this._inited) { this._inited = true; this.init(); } },
    async init() {
      await this.loadOverview();
      await this.loadAch(false);
    },
    toast(t) {
      this.inlineToast = t;
      clearTimeout(this._toastTimer);
      this._toastTimer = setTimeout(() => { this.inlineToast = ''; }, 3200);
    },
    async loadOverview() {
      const r = await tryCall('more_overview');
      if (!r.ok) { this.toast('读取更多数据失败：' + r.error); return; }
      this.overview = r.data || {};
      this.weather = this.overview.weather || null;
      this.locCity = (this.overview.weather_location || {}).city || '杭州';
      if (this.overview.identity) this.ident = JSON.parse(JSON.stringify(this.overview.identity));
      if (!this.weather && !this._weatherTried) { this._weatherTried = true; this.refreshWeather(true); }
    },
    async refreshWeather(silent = false, forceAll = false) {
      if (this.weatherBusy) return;
      this.weatherBusy = true;
      try {
        // 有活动天气缓存时只刷新当前实况；没有缓存/切城市后走完整补拉
        const needAll = forceAll || !this.overview.weather_days;
        const r = await tryCall('refresh_weather', needAll ? 'all' : 'current', needAll ? false : true);
        if (!r.ok) { if (!silent) this.toast('天气同步失败：' + (r.error || '网络超时')); return; }
        if (r.data && r.data.overview) {
          this.overview = r.data.overview;
          this.weather = this.overview.weather || r.data.current || this.weather;
        } else if (r.data && r.data.current) {
          this.weather = r.data.current;
        }
        if (r.data && r.data.location) this.locCity = r.data.location.city || this.locCity;
        if (!silent) this.toast(needAll && r.data && r.data.fetched ? ('天气已同步：写入 ' + r.data.fetched + ' 天') : '当前天气已刷新');
        await this.loadAch(false);
      } finally { this.weatherBusy = false; }
    },
    async saveLocation() {
      const city = (this.locCity || '').trim();
      if (!city) { this.toast('请先填写城市'); return; }
      this.weatherBusy = true;
      try {
        const r = await tryCall('set_weather_location', city);
        if (!r.ok) { this.toast(r.error || '切换地点失败'); return; }
        const loc = r.data.location || {};
        this.locCity = loc.city || city;
        this.weather = null;
        this.overview.weather_days = 0;
        this.weatherBusy = false;
        this.toast(`地点已设为 ${loc.city}（${Number(loc.lat).toFixed(2)}, ${Number(loc.lon).toFixed(2)}），正在同步当地天气…`);
        await this.refreshWeather(false, true);
      } finally { this.weatherBusy = false; }
    },
    weatherText() {
      if (!this.weather) return '';
      const w = this.weather;
      const bits = [w.city || '', w.descr || ''];
      if (w.temp != null) bits.push(this.fmtT(w.temp) + '℃');
      else if (w.tmax != null) bits.push(this.fmtT(w.tmin) + '~' + this.fmtT(w.tmax) + '℃');
      return bits.filter(Boolean).join(' · ');
    },
    weatherEmoji() { return this.weather ? this.weatherEmojiByCode(this.weather.code) : '🌤'; },
    weatherEmojiByCode(code) {
      const c = Number(code);
      if ([0, 1].includes(c)) return '☀️';
      if ([2, 3].includes(c)) return '☁️';
      if ([45, 48].includes(c)) return '🌫';
      if ([51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82].includes(c)) return '🌧';
      if ([71, 73, 75, 77, 85, 86].includes(c)) return '❄️';
      if ([95, 96, 99].includes(c)) return '⛈';
      return '🌤';
    },
    fmtT(v) { if (v == null || isNaN(Number(v))) return '—'; return Math.round(Number(v) * 10) / 10; },
    fmt1(v) { return v == null || isNaN(Number(v)) ? '0' : Number(v).toFixed(1); },
    fmtPaceOrTime(s) {
      if (s == null) return '—';
      const t = Math.round(Number(s)); const m = Math.floor(t / 60), sec = t % 60;
      if (t >= 3600) { const h = Math.floor(t / 3600); return h + ':' + String(Math.floor((t % 3600) / 60)).padStart(2, '0') + ':' + String(sec).padStart(2, '0'); }
      return m + ':' + String(sec).padStart(2, '0');
    },
    tierLabel(t) { return (TIER_META[t] || TIER_META.bronze).label; },
    badgeSvg(a) { return badgeSvg(a); },
    // 自定义形象与仪表盘状态分开：这里始终展示用户自定义的基础形象（+自选装扮/风格），不带健康状态动作
    runnerMood() { return 'normal'; },
    baseOutfit(p) { const o = p && p.outfit_pref; return o && o !== 'none' ? o : null; },
    runnerOutfit() { return null; },
    runnerSvg(p, cls) {
      const px = p || {};
      return runnerSvgPx(Object.assign({}, px, { mood: 'normal', outfit: this.baseOutfit(px) }), cls);
    },
    routeSvg(points, cls) { return routeSvgPx(points, cls); },

    // ---------- tabs ----------
    async switchTab(t) {
      this.tab = t;
      if (t === 'ach') await this.loadAch(false);
      else if (t === 'diary') await this.loadDiaryTab();
      else if (t === 'route') await this.loadRoutes();
      else if (t === 'gear') await this.loadGear();
      else if (t === 'pace') { if (!this.overview.pace_presets) await this.loadOverview(); this.runPace(); }
      else if (t === 'id') { await this.loadIdentityTab(); }
    },

    // ---------- achievements ----------
    async loadAch(refreshWeather) {
      if (this.achBusy) return this._achPending;
      this.achBusy = true;
      try {
        const r = await tryCall('get_achievements', !!refreshWeather, true);
        if (!r.ok) { this.toast('读取成就失败：' + r.error); return; }
        this.ach = r.data;
        this.renderAchView();
        if (refreshWeather) {
          await this.loadOverview();
          if (r.data.weather_error) this.toast('成就已结算；天气刷新失败，可稍后再试');
        }
        const fresh = (r.data.newly_unlocked || []).length;
        if (fresh) this.toast('🎉 新解锁 ' + fresh + ' 个成就！');
      } finally { this.achBusy = false; }
    },
    openAch(a) { this.achDetail = a; },
    openPb(c) { this.pbDetail = c; },
    fmtUnlockTime(t) { if (!t) return '—'; try { const d = new Date(t); return d.toLocaleString(); } catch (e) { return String(t).slice(0, 16).replace('T', ' '); } },
    pbDistanceFilters() {
      if (!this.ach) return [];
      const map = {};
      for (const c of (this.ach.pb_cards || [])) {
        const k = c.distance_key;
        if (!map[k]) map[k] = { key: k, label: c.distance_label, count: 0 };
        map[k].count++;
      }
      return Object.values(map);
    },
    pbFiltered() {
      if (!this.ach) return [];
      const cards = (this.ach.pb_cards || []).filter((c) => this.pbFilter === 'all' || c.distance_key === this.pbFilter);
      return this.pbShowAll ? cards : cards.slice(0, 12);
    },
    renderAchView() {
      if (!this.ach) { this.achFamilies = []; return; }
      const q = (this.achQuery || '').trim().toLowerCase();
      const items = this.ach.achievements.filter((a) => {
        if (this.achCat !== '全部' && a.category !== this.achCat) return false;
        if (!this.achShowAll && !a.unlocked) return false;
        if (q) {
          const hay = [a.name, a.family, a.desc, a.condition, a.current_text, a.target_text].join(' ').toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      });
      const map = new Map();
      for (const a of items) {
        const key = a.category + '|' + a.family;
        if (!map.has(key)) map.set(key, { family: a.family, cat: a.category, items: [], unlocked: 0 });
        const g = map.get(key); g.items.push(a); if (a.unlocked) g.unlocked++;
      }
      this.achFamilies = Array.from(map.values());
    },

    // ---------- diary ----------
    async loadDiaryTab() {
      const [d, o] = await Promise.all([tryCall('list_diaries'), tryCall('list_diary_options')]);
      if (d.ok) this.diaries = d.data.diaries || [];
      if (o.ok) this.opts = o.data || { activities: [], routes: [], gear: [] };
    },
    openDiary(d, presetActivityId, presetRouteId) {
      if (d && d.id) {
        this.diaryForm = {
          id: d.id, activity_id: d.activity_id ? String(d.activity_id) : '', entry_date: d.entry_date || '',
          title: d.title || '', content: d.content || '', bg_image: d.bg_image || '',
          route_id: d.route_id ? String(d.route_id) : '', rating: d.rating || 0, gear_id: d.gear_id ? String(d.gear_id) : '',
          gear_feel: '', gear_note: '', tagsText: Array.isArray(d.tags) ? d.tags.join(', ') : '',
        };
      } else {
        this.diaryForm = {
          id: null, activity_id: presetActivityId ? String(presetActivityId) : '', entry_date: '',
          title: '', content: '', bg_image: '', route_id: presetRouteId ? String(presetRouteId) : '',
          rating: 0, gear_id: '', gear_feel: '', gear_note: '', tagsText: '',
        };
      }
      if (this.diaryForm.activity_id && !this.diaryForm.entry_date) this.onDiaryActivity();
    },
    onDiaryActivity() {
      if (!this.diaryForm) return;
      const a = this.opts.activities.find((x) => String(x.id) === String(this.diaryForm.activity_id));
      if (a) {
        if (!this.diaryForm.title) this.diaryForm.title = a.name || '';
        if (!this.diaryForm.entry_date) this.diaryForm.entry_date = a.date || '';
      }
    },
    async pickDiaryBg(ev) {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      try { this.diaryForm.bg_image = await compressImage(f, 1400, 0.8); } catch (e) { this.toast('图片读取失败'); }
    },
    async saveDiary() {
      if (!this.diaryForm || this.diaryBusy) return;
      const f = this.diaryForm;
      if (!(f.content || '').trim() && !(f.title || '').trim() && !f.activity_id) { this.toast('至少填写标题或正文'); return; }
      this.diaryBusy = true;
      try {
        const payload = {
          id: f.id || undefined, activity_id: f.activity_id || null, entry_date: f.entry_date || null,
          title: f.title, content: f.content, bg_image: f.bg_image || null,
          route_id: f.route_id || null, rating: f.rating || null, tags: f.tagsText || '',
          gear_id: f.gear_id || null, gear_feel: f.gear_feel || null, gear_note: f.gear_note || null,
        };
        const r = await tryCall('save_diary', payload);
        if (!r.ok) { this.toast('保存失败：' + r.error); return; }
        this.diaryForm = null;
        this.toast('日记已保存');
        await this.loadDiaryTab();
        await this.loadOverview();
      } finally { this.diaryBusy = false; }
    },
    async removeDiary(d) {
      if (!confirm('删除这篇日记？')) return;
      const r = await tryCall('delete_diary', d.id);
      if (!r.ok) { this.toast(r.error); return; }
      this.toast('已删除');
      await this.loadDiaryTab();
    },
    async shareDiary(d) {
      try {
        const cv = document.createElement('canvas'); cv.width = 900; cv.height = 1150;
        const ctx = cv.getContext('2d');
        const g = ctx.createLinearGradient(0, 0, 900, 1150);
        g.addColorStop(0, '#111827'); g.addColorStop(0.55, '#1f2937'); g.addColorStop(1, '#7f1d1d');
        ctx.fillStyle = g; ctx.fillRect(0, 0, 900, 1150);
        ctx.fillStyle = 'rgba(224,49,49,.9)'; ctx.fillRect(60, 60, 12, 110);
        ctx.fillStyle = '#f8fafc'; ctx.font = 'bold 44px "Microsoft YaHei", sans-serif';
        ctx.fillText((d.title || '训练日记').slice(0, 18), 92, 104);
        ctx.font = '24px "Microsoft YaHei", sans-serif'; ctx.fillStyle = '#cbd5e1';
        const sub = [d.entry_date, d.activity_name, d.activity_distance_m ? (d.activity_distance_m / 1000).toFixed(2) + ' km' : '', d.weather_json ? (d.weather_json.descr || '') + ' ' + this.fmtT(d.weather_json.tmax) + '℃' : ''].filter(Boolean).join(' · ');
        ctx.fillText(sub, 92, 152);
        // route svg-ish polyline
        if (d.route_points && d.route_points.length > 1) {
          ctx.strokeStyle = '#22d3ee'; ctx.lineWidth = 10; ctx.lineJoin = 'round'; ctx.lineCap = 'round';
          ctx.beginPath();
          d.route_points.forEach((pt, i) => {
            const x = 520 + (Array.isArray(pt) ? pt[0] : pt.x) * 300;
            const y = 190 + (Array.isArray(pt) ? pt[1] : pt.y) * 300;
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
          });
          ctx.stroke();
          ctx.fillStyle = 'rgba(15,23,42,.45)'; ctx.fillRect(500, 180, 340, 320);
        }
        // content wrap
        ctx.font = '28px "Microsoft YaHei", sans-serif'; ctx.fillStyle = '#f1f5f9';
        const text = (d.content || '').slice(0, 360);
        let y = 560, line = '';
        const lines = [];
        for (const ch of text) {
          if (ch === '\n') { lines.push(line); line = ''; continue; }
          line += ch;
          if (ctx.measureText(line).width > 760) { lines.push(line); line = ''; }
        }
        if (line) lines.push(line);
        for (const ln of lines.slice(0, 12)) { ctx.fillText(ln, 64, y); y += 44; }
        ctx.fillStyle = '#94a3b8'; ctx.font = '24px "Microsoft YaHei", sans-serif';
        const stars = '★'.repeat(d.rating || 0) + '☆'.repeat(5 - (d.rating || 0));
        ctx.fillText(stars + (Array.isArray(d.tags) && d.tags.length ? '   #' + d.tags.join(' #') : ''), 64, 1060);
        ctx.fillStyle = '#f8fafc'; ctx.font = 'bold 26px "Microsoft YaHei", sans-serif';
        ctx.fillText('SuperTrainer · 跑算组 · 跑者日记', 64, 1110);
        const dataUrl = cv.toDataURL('image/png');
        const r = await tryCall('save_share_image', dataUrl, 'diary_' + d.id + '.png');
        if (!r.ok) { this.toast('分享图保存失败：' + r.error); return; }
        this.toast('分享图已保存：' + r.data.path);
        await this.loadOverview();
      } catch (e) { this.toast('分享图生成失败：' + e.message); }
    },

    // ---------- routes ----------
    async loadRoutes() {
      const r = await tryCall('list_routes');
      if (!r.ok) { this.toast('读取路线失败：' + r.error); return; }
      this.routes = r.data.routes || [];
      this.routeStats = r.data.stats || null;
      if ((r.data.newly_unlocked || []).length) this.toast('🗺 新解锁路线：' + r.data.newly_unlocked.join('、'));
    },
    openRouteForm() { this.routeForm = { name: '', distance_km: '', description: '', gpx_text: '', gpx_name: '' }; },
    async pickGpx(ev) {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      try {
        this.routeForm.gpx_text = await f.text();
        this.routeForm.gpx_name = f.name;
      } catch (e) { this.toast('GPX 读取失败'); }
    },
    async saveRoute() {
      if (!this.routeForm || this.routeBusy) return;
      this.routeBusy = true;
      try {
        const f = this.routeForm;
        const payload = { name: f.name, description: f.description,
          gpx_text: f.gpx_text || null,
          distance_m: f.distance_km && !f.gpx_text ? Number(f.distance_km) * 1000 : null };
        const r = await tryCall('save_route', payload);
        if (!r.ok) { this.toast('保存失败：' + r.error); return; }
        this.routeForm = null; this.toast('路线已添加并解锁');
        await this.loadRoutes();
        await this.loadOverview();
      } finally { this.routeBusy = false; }
    },
    async removeRoute(r) {
      if (!confirm('删除路线「' + r.name + '」？')) return;
      const res = await tryCall('delete_route', r.id);
      if (!res.ok) { this.toast(res.error); return; }
      await this.loadRoutes();
    },
    unlockHint(r) {
      if (r.unlock_rule === 'max_single_km') return '解锁条件：单次跑量 ≥ ' + r.unlock_value + ' km';
      if (r.unlock_rule === 'month_km') return '解锁条件：单月跑量 ≥ ' + r.unlock_value + ' km';
      if (r.unlock_rule === 'total_km') return '解锁条件：累计跑量 ≥ ' + r.unlock_value + ' km';
      return '';
    },
    async diaryWithRoute(r) {
      this.tab = 'diary';
      await this.loadDiaryTab();
      this.openDiary(null, null, r.id);
    },

    // ---------- gear ----------
    async loadGear() {
      const [g, a] = await Promise.all([tryCall('list_gear'), tryCall('list_gear_activities', 40)]);
      if (g.ok) this.gear = g.data.gear || [];
      if (a.ok) this.gearActs = a.data.activities || [];
    },
    openGear(g) {
      if (g && g.id) {
        this.gearForm = { id: g.id, name: g.name || '', brand: g.brand || '', model: g.model || '', kind: g.kind || 'daily',
          color: g.color || '', image: g.image || '', purchase_date: g.purchase_date || '', price: (g.price == null ? '' : g.price),
          initial_km: (g.initial_km == null ? 0 : g.initial_km), retired: !!g.retired, notes: g.notes || '' };
      } else {
        this.gearForm = { id: null, name: '', brand: '', model: '', kind: 'daily', color: '', image: '',
          purchase_date: '', price: '', initial_km: 0, retired: false, notes: '' };
      }
    },
    async pickGearImage(ev) {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      try { this.gearForm.image = await compressImage(f, 800, 0.82); } catch (e) { this.toast('图片读取失败'); }
    },
    async saveGear() {
      if (!this.gearForm || this.gearBusy) return;
      if (!(this.gearForm.name || '').trim()) { this.toast('请填写跑鞋名称'); return; }
      this.gearBusy = true;
      try {
        const r = await tryCall('save_gear', this.gearForm);
        if (!r.ok) { this.toast('保存失败：' + r.error); return; }
        this.gearForm = null; this.toast('跑鞋已保存');
        await this.loadGear(); await this.loadOverview();
      } finally { this.gearBusy = false; }
    },
    async removeGear(g) {
      if (!confirm('删除跑鞋「' + g.name + '」？关联的跑步记录不会被删除。')) return;
      const r = await tryCall('delete_gear', g.id);
      if (!r.ok) { this.toast(r.error); return; }
      await this.loadGear();
    },
    async assignGear(a, field, value) {
      const gearId = field === 'gear_id' ? (value || null) : (a.gear_id || null);
      const feel = field === 'feel' ? (value || null) : (a.feel || null);
      const note = field === 'note' ? value : (a.note || '');
      if (field === 'gear_id') a.gear_id = value ? Number(value) : null;
      if (field === 'feel') a.feel = value ? Number(value) : null;
      if (field === 'note') a.note = value;
      if (!gearId && (feel || note)) { this.toast('请先选择跑鞋'); return; }
      const r = await tryCall('assign_gear', a.id, gearId, feel, note);
      if (!r.ok) { this.toast('保存失败：' + r.error); return; }
      await this.loadGear();
    },
    gearKindLabel(k) {
      return ({ daily: '日常慢跑', tempo: '节奏训练', race: '比赛碳板', trail: '越野', treadmill: '跑步机', track: '场地钉鞋' })[k] || '跑鞋';
    },

    // ---------- pace ----------
    onPaceDist() {},
    async runPace() {
      const f = this.paceForm;
      let payload;
      if (this.paceMode === 'race') {
        const dm = f.distanceKey === 'custom' ? Number(f.customKm) * 1000 : Number(f.distanceKey);
        payload = { mode: 'race', distance_m: dm, time: f.time };
      } else if (this.paceMode === 'split') {
        const dm = f.splitKey === 'custom' ? Number(f.customM) : Number(f.splitKey);
        payload = { mode: 'split', distance_m: dm, time: f.time };
      } else {
        payload = f.mode === 'pace_to_treadmill'
          ? { mode: 'pace_to_treadmill', pace: f.paceText }
          : { mode: 'treadmill', speed_kmh: Number(f.speedKmh) };
      }
      const r = await tryCall('pace_convert', payload);
      if (!r.ok) { this.paceResult = null; this.toast('换算失败：' + r.error); return; }
      this.paceResult = r.data;
      await this.loadOverview();
    },

    // ---------- identity ----------
    async loadIdentityTab() {
      const r = await tryCall('get_identity');
      if (r.ok && r.data) this.ident = Object.assign({ pixel: {} }, r.data);
      const sr = await tryCall('get_outfit_slots');
      if (sr.ok && sr.data) this.outfitSlots = sr.data.slots || [];
      if (!this.ach) await this.loadAch(false);
      this.overview.pb_card_count = this.ach ? this.ach.cards_total : (this.overview.pb_card_count || 0);
      this.overview.achievements_unlocked = this.ach ? this.ach.unlocked_count : (this.overview.achievements_unlocked || 0);
    },
    async saveIdentity(silent) {
      const payload = {
        avatar_image: this.ident.avatar_image || null, nickname: this.ident.nickname || '',
        motto: this.ident.motto || '', club: this.ident.club || '', pixel: this.ident.pixel,
      };
      const r = await tryCall('save_identity', payload);
      if (!r.ok) { this.toast('保存失败：' + r.error); return false; }
      this.ident = Object.assign({ pixel: {} }, r.data.identity || this.ident);
      await tryCall('record_more_event', 'pixel_runner');
      if (!silent) this.toast('跑者配置已保存');
      await this.loadOverview();
      await this.loadAch(false);
      return true;
    },
    async saveSlot(slot) {
      if (!slot) return;
      const px = JSON.parse(JSON.stringify(this.ident.pixel || {}));
      const r = await tryCall('save_outfit_slot', slot.slot, slot.name || '', px);
      if (!r.ok) { this.toast('保存方案失败：' + r.error); return; }
      this.outfitSlots = r.data.slots || [];
      this.toast('已保存到槽位 ' + slot.slot + '（当前装扮未改变）');
    },
    async applySlot(slot) {
      if (!slot || !slot.pixel) { this.toast('该槽位还没有保存方案'); return; }
      this.ident.pixel = JSON.parse(JSON.stringify(slot.pixel));
      const ok = await this.saveIdentity(true);
      if (ok) this.toast('已应用「' + (slot.name || ('方案 ' + slot.slot)) + '」并保存');
    },
    async clearSlot(slot) {
      if (!slot) return;
      if (!confirm('清空槽位 ' + slot.slot + ' 保存的方案？（不影响当前装扮）')) return;
      const r = await tryCall('clear_outfit_slot', slot.slot);
      if (!r.ok) { this.toast('清空失败：' + r.error); return; }
      this.outfitSlots = r.data.slots || [];
      this.toast('槽位 ' + slot.slot + ' 已清空');
    },
    onGenderChange() {
      const px = this.ident.pixel;
      if (!px) return;
      if (px.gender === 'female') {
        if (['short', 'buzz', 'mohawk', 'bald', 'undercut', 'spiky'].includes(px.hair_style)) px.hair_style = 'long';
        if (px.top_type === 'shirtless') px.top_type = 'sports_bra';
      } else {
        if (['long', 'ponytail', 'twintails', 'bun', 'braids'].includes(px.hair_style)) px.hair_style = 'short';
        if (px.top_type === 'sports_bra') px.top_type = 'shirtless';
      }
    },
    randomPixel() {
      const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
      const maybe = (p = 0.3) => Math.random() < p;
      this.ident.pixel = Object.assign({}, this.ident.pixel, {
        gender: pick(['male', 'male', 'female']), skin: pick(['#fde0c8', '#f2c9a0', '#e8b98a', '#d99e6a', '#b97a4b', '#8d5524', '#5c3317']),
        body: pick(['slim', 'normal', 'athletic', 'strong', 'stocky']),
        hair_style: pick(['short', 'buzz', 'medium', 'long', 'ponytail', 'bun', 'mohawk', 'bald', 'afro', 'curly', 'twintails', 'braids', 'spiky', 'side_part', 'undercut']),
        hair_color: pick(['#1f2937', '#3b2416', '#7c2d12', '#a16207', '#52525b', '#0f172a', '#dc2626', '#2563eb', '#f8fafc', '#ec4899']),
        hair_highlight: pick(['none', 'none', 'all', 'left', 'right']),
        hair_highlight_color: pick(['#fde047', '#f472b6', '#22d3ee', '#a855f7', '#f97316', '#f8fafc', '#22c55e']),
        expression: pick(['smile', 'happy', 'laugh', 'focus', 'cool', 'wink', 'surprised', 'shocked', 'sleepy', 'determined', 'serious', 'sad', 'angry', 'blush', 'deadpan', 'smirk', 'star']),
        top_type: pick(['singlet', 'tank', 'tshirt', 'crop', 'long_sleeve', 'jacket', 'hoodie', 'shirtless', 'sports_bra']),
        top_color: pick(['#e03131', '#2563eb', '#16a34a', '#f59e0b', '#9333ea', '#0ea5e9', '#f43f5e', '#111827', '#f8fafc', '#14b8a6', '#f97316']),
        bib: maybe(0.8),
        bottom_type: pick(['shorts', 'split_shorts', 'half_tights', 'tights', 'pants', 'skirt']),
        bottom_color: pick(['#1f2937', '#111827', '#1d4ed8', '#7f1d1d', '#065f46', '#3f3f46', '#f8fafc', '#db2777']),
        socks: pick(['white', 'black', 'red', 'striped', 'none']),
        shoes_type: pick(['carbon', 'daily', 'trail', 'track', 'racing']),
        shoes_color: pick(['#22d3ee', '#f43f5e', '#facc15', '#f8fafc', '#22c55e', '#f97316', '#a855f7']),
        shoes_accent: pick(['#f8fafc', '#111827', '#fde047', '#22d3ee', '#f472b6', '#f97316']),
        watch: pick(['garmin', 'garmin', 'none']), watch_color: pick(['#0ea5e9', '#f97316', '#22c55e', '#ef4444', '#facc15', '#f8fafc', '#a855f7', '#111827']),
        headwear: pick(['none', 'none', 'cap', 'visor', 'beanie', 'headband']),
        headwear_color: pick(['#111827', '#e03131', '#2563eb', '#16a34a', '#f59e0b', '#f8fafc', '#ec4899']),
        glasses_type: pick(['none', 'none', 'round', 'sunglasses', 'sports']),
        earphones: pick(['none', 'none', 'earbuds', 'headphones']),
        beard: pick(['none', 'none', 'none', 'stubble', 'mustache', 'goatee', 'full']),
        neckwear: pick(['none', 'none', 'buff', 'scarf']),
        neckwear_color: pick(['#e03131', '#2563eb', '#f8fafc', '#111827', '#f59e0b', '#16a34a']),
        arm_sleeves: pick(['none', 'none', 'white', 'black', 'top', 'neon']),
        armband: maybe(0.35), hydration_vest: maybe(0.25), running_belt: maybe(0.35), gloves: maybe(0.3),
        knee_band: maybe(0.25), reflective_vest: maybe(0.2), headlamp: maybe(0.2), headlamp_color: pick(['#facc15', '#f8fafc', '#22d3ee', '#ef4444', '#22c55e', '#a855f7', '#f97316']), sash: maybe(0.15),
        cape: maybe(0.15), tattoo: maybe(0.2), freckles: maybe(0.25), kenya_bracelet: maybe(0.4),
        sash_color: pick(['#facc15', '#e03131', '#0ea5e9', '#f8fafc', '#22c55e']),
        cape_color: pick(['#111827', '#7f1d1d', '#1d4ed8', '#facc15', '#9333ea']),
        style_pack: pick(['none', 'none', 'elite', 'kipchoge', 'ekiden', 'national', 'trail', 'night', 'winter', 'summer', 'retro', 'street', 'champion', 'suit', 'track_club', 'hero', 'focus_mode', 'nike_elite', 'adidas_classic', 'asics_stable', 'on_cloud', 'lining_red', 'xtep_champ', 'brooks_retro', 'hoka_cloud', 'salomon_trail', 'mizuno_wave', 'nb_heritage', 'puma_speed']),
        outfit_pref: pick(['none', 'none', 'none', 'christmas', 'spring', 'newyear', 'birthday', 'halloween', 'midautumn', 'dragonboat', 'nationalday', 'valentine', 'qixi']),
      });
    },
    hasShoePattern() { return Array.isArray(this.ident.pixel && this.ident.pixel.shoes_pattern) && this.ident.pixel.shoes_pattern.some(Boolean); },
    openShoeDiy() {
      const cur = (this.ident.pixel && Array.isArray(this.ident.pixel.shoes_pattern)) ? this.ident.pixel.shoes_pattern : [];
      this.shoeDiy = Array.from({ length: 24 }, (_, i) => (typeof cur[i] === 'string' && cur[i]) ? cur[i] : '');
      this.shoeDiyColor = '#f8fafc';
      this.shoeDiyEraser = false;
    },
    paintShoeCell(idx) {
      if (!Array.isArray(this.shoeDiy)) return;
      const a = this.shoeDiy.slice();
      a[idx] = this.shoeDiyEraser ? '' : this.shoeDiyColor;
      this.shoeDiy = a;
    },
    clearShoeDiy() { this.shoeDiy = Array(24).fill(''); },
    clearShoePattern() { this.ident.pixel.shoes_pattern = []; this.toast('已清除自定义鞋面图案（记得点「保存跑者配置」）'); },
    saveShoeDiy() {
      const pat = (Array.isArray(this.shoeDiy) ? this.shoeDiy : []).slice(0, 24);
      this.ident.pixel.shoes_pattern = pat.some(Boolean) ? pat : [];
      this.shoeDiy = null;
      this.toast('鞋面图案已应用到形象，点「保存跑者配置」保存');
    },
    openCropFromFile() {
      const el = document.getElementById('more-avatar-file');
      if (el) { el.value = ''; el.click(); }
    },
    async onAvatarFile(ev) {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      try {
        const dataUrl = await compressImage(f, 1600, 0.9);
        const img = new Image();
        await new Promise((res, rej) => { img.onload = res; img.onerror = rej; img.src = dataUrl; });
        this._cropImg = img; this.cropSrc = dataUrl; this.cropZoom = 1; this.cropX = 0.5; this.cropY = 0.5;
        this.updateCrop();
      } catch (e) { this.toast('头像读取失败'); }
    },
    updateCrop() {
      const img = this._cropImg;
      if (!img) return;
      const S = 512;
      const cv = document.createElement('canvas'); cv.width = S; cv.height = S;
      const ctx = cv.getContext('2d');
      const side = Math.min(img.naturalWidth, img.naturalHeight) / this.cropZoom;
      const sx = (img.naturalWidth - side) * this.cropX;
      const sy = (img.naturalHeight - side) * this.cropY;
      ctx.drawImage(img, sx, sy, side, side, 0, 0, S, S);
      this.cropPreview = cv.toDataURL('image/jpeg', 0.88);
    },
    async saveCrop() {
      if (!this.cropPreview) return;
      this.ident.avatar_image = this.cropPreview;
      this.cropSrc = null;
      await this.saveIdentity(true);
      this.toast('自定义头像已保存');
    },
    async makeRunnerCard() {
      await this.saveIdentity(true);
      await tryCall('record_more_event', 'runner_card');
      try {
        const cv = document.createElement('canvas'); cv.width = 1000; cv.height = 620;
        const ctx = cv.getContext('2d');
        const g = ctx.createLinearGradient(0, 0, 1000, 620);
        g.addColorStop(0, '#0f172a'); g.addColorStop(0.6, '#1e293b'); g.addColorStop(1, '#991b1b');
        ctx.fillStyle = g; ctx.fillRect(0, 0, 1000, 620);
        ctx.fillStyle = 'rgba(224,49,49,.9)'; ctx.fillRect(0, 0, 18, 620);
        // left avatar
        if (this.ident.avatar_image) {
          try {
            const im = new Image(); await new Promise((res, rej) => { im.onload = res; im.onerror = rej; im.src = this.ident.avatar_image; });
            ctx.save(); ctx.beginPath(); ctx.roundRect ? ctx.roundRect(70, 90, 340, 340, 24) : ctx.rect(70, 90, 340, 340); ctx.clip();
            ctx.drawImage(im, 70, 90, 340, 340); ctx.restore();
          } catch (e) { /* ignore */ }
        } else {
          const cells = runnerCellsPx(Object.assign({}, this.ident.pixel || {}, { mood: 'normal', outfit: this.baseOutfit(this.ident.pixel) }));
          const sc = 8; const ox = 190, oy = 60;
          for (const [x, y, w, h, c] of cells) { ctx.fillStyle = c; ctx.fillRect(ox + x * sc, oy + y * sc, w * sc, h * sc); }
        }
        // right text
        ctx.fillStyle = '#f8fafc'; ctx.font = 'bold 56px "Microsoft YaHei", sans-serif';
        ctx.fillText((this.ident.nickname || '无名跑者').slice(0, 10), 470, 150);
        ctx.font = '26px "Microsoft YaHei", sans-serif'; ctx.fillStyle = '#cbd5e1';
        ctx.fillText((this.ident.motto || '').slice(0, 24), 470, 200);
        ctx.fillStyle = '#fb7185'; ctx.font = 'bold 24px "Microsoft YaHei", sans-serif';
        ctx.fillText('跑团：' + (this.ident.club || '跑算组'), 470, 248);
        ctx.fillStyle = '#e2e8f0'; ctx.font = '22px "Microsoft YaHei", sans-serif';
        let yy = 310;
        const bests = (this.ach && this.ach.pb_best) || {};
        let line = '';
        for (const k of ['5000m', '10000m', 'half', 'full']) {
          const b = bests[k]; if (b && b.best_text) line += b.label + ' ' + b.best_text + '   ';
          if (line.length > 20) { ctx.fillText(line, 470, yy); yy += 38; line = ''; }
        }
        if (line) ctx.fillText(line, 470, yy);
        ctx.fillStyle = '#94a3b8'; ctx.font = '20px "Microsoft YaHei", sans-serif';
        ctx.fillText('已解锁成就 ' + (this.ach ? this.ach.unlocked_count : 0) + ' / ' + (this.ach ? this.ach.total : 0) + ' · PB 卡 ' + (this.ach ? this.ach.cards_total : 0) + ' 张', 470, 530);
        ctx.fillStyle = '#f8fafc'; ctx.font = 'bold 22px "Microsoft YaHei", sans-serif';
        ctx.fillText('SuperTrainer · 跑者身份名片', 70, 560);
        const dataUrl = cv.toDataURL('image/png');
        const r = await tryCall('save_share_image', dataUrl, 'runner_card_' + Date.now() + '.png');
        if (r.ok) this.toast('身份名片图片已保存：' + r.data.path);
        else this.toast('名片保存失败：' + r.error);
      } catch (e) { this.toast('名片生成失败：' + e.message); }
    },
  }));
  const root = document.getElementById('page-more');
  if (root) root.innerHTML = HTML;
}
