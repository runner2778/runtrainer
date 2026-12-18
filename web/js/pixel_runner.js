// 像素跑者：仪表盘主体 / 个人信息头像 / 成就徽章 / 路线 SVG（纯函数，无副作用）
export const TIER_META = {
  bronze:   { label: '青铜', bg: '#8a4b23', dark: '#4b230e', light: '#d08a4e', metal: '#ffd7a8' },
  silver:   { label: '白银', bg: '#64748b', dark: '#334155', light: '#cbd5e1', metal: '#f1f5f9' },
  gold:     { label: '黄金', bg: '#a16207', dark: '#57340a', light: '#facc15', metal: '#fef08a' },
  platinum: { label: '铂金', bg: '#0e7490', dark: '#164e63', light: '#67e8f9', metal: '#e0fbff' },
  diamond:  { label: '钻石', bg: '#6d28d9', dark: '#3b0764', light: '#c4b5fd', metal: '#f5f3ff' },
};

export const ICON_BITS = {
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
  id:       ["#########","#.......#","#..###..#","#.......#","#.......#",".######..","..#....#.","..#....#.","..#######."],
  medal:    ["..#####..",".##...##.",".#..#..#.",".##...##.","..#####..","...###...","....#....","...###...","..#####.."],
  star:     ["....#....","...###...","#########",".#######.","..#####..",".###.###.","###...###","#.......#","........."],
};

export function badgeSvg(a) {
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
  for (let i = 2; i <= 13; i++) { cell(i, 2, base); cell(2, i, base); }
  for (let r = 0; r < bits.length; r++) {
    for (let c = 0; c < bits[r].length; c++) {
      if (bits[r][c] === '#') cell(3 + c, 3 + r, metal);
    }
  }
  cell(13, 2, metal); cell(2, 13, metal);
  return `<svg class="more-badge-svg${unlocked ? '' : ' locked'}" viewBox="0 0 ${W} ${H}" shape-rendering="crispEdges" aria-hidden="true">${rects.join('')}</svg>`;
}

const BODY_DEF = {
  slim: { tw: 9, lw: 2 },
  normal: { tw: 11, lw: 3 },
  strong: { tw: 13, lw: 4 },
};

export function runnerCells(p) {
  const cells = [];
  const add = (x, y, w, h, c) => { if (w > 0 && h > 0 && c) cells.push([x, y, w, h, c]); };
  const px = Object.assign({
    gender: 'male', skin: '#f2c9a0', body: 'normal',
    hair_style: 'short', hair_color: '#1f2937', expression: 'smile',
    top_type: 'singlet', top_color: '#e03131', bib: true,
    bottom_type: 'shorts', bottom_color: '#1f2937',
    socks: 'white', shoes_type: 'carbon', shoes_color: '#22d3ee', shoes_accent: '#f8fafc',
    watch: 'garmin', headwear: 'none', headwear_color: '#111827',
    glasses_type: 'none', earphones: 'none', beard: 'none',
    neckwear: 'none', neckwear_color: '#e03131',
    armband: false, hydration_vest: false, running_belt: false, gloves: false, knee_band: false,
    kenya_bracelet: false, cap: false, glasses: false, mood: 'normal', outfit: null,
  }, p || {});
  const mood = px.mood || 'normal';
  const outfit = px.outfit || null;
  const BODIES = {
    slim: { tw: 9 }, normal: { tw: 11 }, athletic: { tw: 12 }, strong: { tw: 13 }, stocky: { tw: 13 },
  };
  const bd = BODIES[px.body] || BODIES.normal;
  const tw = bd.tw;
  const cx = 16;
  const topY = 14;
  const x0 = cx - Math.floor(tw / 2), x1 = x0 + tw;
  const female = px.gender === 'female';
  const skin = px.skin || '#f2c9a0';
  const topC = px.top_color || '#e03131';
  const bottomC = px.bottom_color || '#1f2937';
  const hairC = px.hair_color || (female ? '#3b2416' : '#1f2937');
  const hairStyle = px.hair_style || 'short';
  const topType = px.top_type || 'singlet';
  const bottomType = px.bottom_type || 'shorts';
  const sockType = px.socks === 'none' ? 'none' : (px.socks || 'white');
  const shoesType = px.shoes_type || 'carbon';
  const shoesAccent = px.shoes_accent || '#f8fafc';
  const headwear = (px.headwear && px.headwear !== 'none') ? px.headwear : (px.cap ? 'cap' : 'none');
  const headwearC = px.headwear_color || px.top_color || '#111827';
  const glassesType = (px.glasses_type && px.glasses_type !== 'none') ? px.glasses_type : (px.glasses ? 'round' : 'none');
  const armsUp = mood === 'energetic' || mood === 'radiant';

  // ---------- 腿 / 下装 ----------
  const bw = tw - 1, bx0 = cx - Math.floor(bw / 2);
  if (bottomType === 'skirt') {
    add(bx0 - 1, 27, bw + 2, 4, bottomC);
    add(bx0, 31, bw, 3, bottomC);
    add(bx0 + 1, 34, 3, 7, skin); add(bx0 + bw - 4, 34, 3, 7, skin);
  } else if (bottomType === 'shorts' || bottomType === 'split_shorts') {
    add(bx0, 27, bw, 6, bottomC);
    if (bottomType === 'split_shorts') {
      add(bx0, 31, 1, 3, bottomC); add(bx0 + bw - 1, 31, 1, 3, bottomC);
    }
    add(bx0 + 1, 33, 3, 8, skin); add(bx0 + bw - 4, 33, 3, 8, skin);
  } else if (bottomType === 'half_tights') {
    add(bx0, 27, bw, 8, bottomC);
    add(bx0 + 1, 27, 3, 8, bottomC); add(bx0 + bw - 4, 27, 3, 8, bottomC);
    add(bx0 + 1, 35, 3, 6, skin); add(bx0 + bw - 4, 35, 3, 6, skin);
  } else if (bottomType === 'tights') {
    add(bx0, 27, bw, 13, bottomC);
    add(bx0 + 1, 27, 3, 13, bottomC); add(bx0 + bw - 4, 27, 3, 13, bottomC);
  } else { // pants
    add(bx0, 27, bw, 13, bottomC);
    add(bx0 + 1, 27, 3, 13, bottomC); add(bx0 + bw - 4, 27, 3, 13, bottomC);
    add(bx0 + 1, 39, 3, 1, bottomC); add(bx0 + bw - 4, 39, 3, 1, bottomC);
  }
  // 膝盖带 / 护膝
  if (px.knee_band) {
    add(bx0 + 1, 35, 3, 2, '#111827'); add(bx0 + bw - 4, 35, 3, 2, '#111827');
  }
  // ---------- 袜子 + 鞋 ----------
  if (sockType !== 'none') {
    const sockC = sockType === 'black' ? '#111827' : (sockType === 'red' ? topC : '#f8fafc');
    if (sockType === 'striped') {
      add(bx0 + 1, 40, 3, 1, '#f8fafc'); add(bx0 + 1, 41, 3, 1, topC);
      add(bx0 + bw - 4, 40, 3, 1, '#f8fafc'); add(bx0 + bw - 4, 41, 3, 1, topC);
    } else {
      add(bx0 + 1, 40, 3, 2, sockC); add(bx0 + bw - 4, 40, 3, 2, sockC);
    }
  }
  const soleC = shoesType === 'trail' ? '#44403c' : '#ffffff';
  const shoeW = shoesType === 'track' ? 4 : 5;
  add(bx0 - 1, 42, shoeW + 1, 4, px.shoes_color);
  add(bx0 + bw - 4, 42, shoeW + 1, 4, px.shoes_color);
  add(bx0 - 1, 46, shoeW + 1, 1, soleC); add(bx0 + bw - 4, 46, shoeW + 1, 1, soleC);
  if (shoesType === 'carbon') {
    add(bx0, 44, 4, 1, shoesAccent); add(bx0 + bw - 3, 44, 4, 1, shoesAccent);
    add(bx0, 46, 5, 1, '#111827');
  } else if (shoesType === 'track') {
    add(bx0, 45, 4, 1, '#fde047'); add(bx0 + bw - 3, 45, 4, 1, '#fde047');
  } else if (shoesType === 'trail') {
    add(bx0 - 1, 46, 1, 2, soleC); add(bx0 + 1, 46, 1, 2, soleC); add(bx0 + 3, 46, 1, 2, soleC);
    add(bx0 + bw - 4, 46, 1, 2, soleC); add(bx0 + bw - 2, 46, 1, 2, soleC);
    add(bx0, 43, 1, 2, shoesAccent); add(bx0 + bw - 3, 43, 1, 2, shoesAccent);
  } else if (shoesType === 'racing') {
    add(bx0, 44, 4, 1, shoesAccent); add(bx0 + bw - 3, 44, 4, 1, shoesAccent);
  } else { // daily
    add(bx0, 45, 4, 1, shoesAccent); add(bx0 + bw - 3, 45, 4, 1, shoesAccent);
  }

  // ---------- 躯干 / 上装 + 手臂 ----------
  const crop = topType === 'crop';
  const torsoH = crop ? 9 : 13;
  if (topType === 'singlet' || topType === 'tank') {
    add(x0, topY, tw, torsoH, topC);
    if (!armsUp) {
      add(x0 - 1, topY, 1, topType === 'tank' ? 4 : 3, topC);
      add(x1, topY, 1, topType === 'tank' ? 4 : 3, topC);
      add(x0 - 1, topY + 3, 1, 1, skin); add(x1, topY + 3, 1, 1, skin);
      add(x0 - 2, topY + 3, 2, 8, skin); add(x1, topY + 3, 2, 8, skin);
    }
    if (crop) add(x0, topY + 9, tw, 4, skin);
  } else {
    add(x0, topY, tw, torsoH, topC);
    if (crop) add(x0, topY + 9, tw, 4, skin);
  }
  if (topType === 'hoodie') {
    // 连帽衫：帽子堆在颈后 + 兜帽抽绳 + 大口袋
    add(x0 - 2, topY - 2, tw + 4, 3, topC);
    add(x0 + 2, topY + 2, 1, 5, '#f8fafc'); add(x1 - 3, topY + 2, 1, 5, '#f8fafc');
    add(x0 + 2, topY + 8, tw - 4, 4, '#00000022');
    add(x0 + 3, topY + 9, tw - 6, 1, topC);
  }
  if (armsUp) {
    const armC = (topType === 'long_sleeve' || topType === 'jacket' || topType === 'tshirt' || topType === 'hoodie') ? topC : skin;
    const upTop = (topType === 'long_sleeve' || topType === 'jacket' || topType === 'hoodie') ? 5 : 7;
    add(x0 - 2, upTop, 2, topY + 2 - upTop, armC);
    add(x1, upTop, 2, topY + 2 - upTop, armC);
    const handC = px.gloves ? (px.headwear_color || '#111827') : skin;
    add(x0 - 2, upTop - 2, 2, 2, handC); add(x1, upTop - 2, 2, 2, handC);
    if (topType === 'tshirt' || topType === 'hoodie') {
      add(x0 - 2, topY - 2, 2, 3, topC); add(x1, topY - 2, 2, 3, topC);
    }
  } else if (topType === 'long_sleeve' || topType === 'jacket' || topType === 'hoodie') {
    add(x0 - 2, topY + 1, 2, 12, topC); add(x1, topY + 1, 2, 12, topC);
    if (topType === 'jacket') add(cx, topY, 1, 13, '#94a3b8');
    if (topType === 'hoodie') add(cx, topY, 1, 13, '#ffffff55');
    const handC = px.gloves ? (px.headwear_color || '#111827') : skin;
    add(x0 - 2, topY + 13, 2, 1, handC); add(x1, topY + 13, 2, 1, handC);
  } else if (topType === 'tshirt') {
    add(x0 - 2, topY + 1, 2, 4, topC); add(x1, topY + 1, 2, 4, topC);
    const handC = px.gloves ? (px.headwear_color || '#111827') : skin;
    add(x0 - 2, topY + 5, 2, 6, skin); add(x1, topY + 5, 2, 6, skin);
    add(x0 - 2, topY + 11, 2, 1, handC); add(x1, topY + 11, 2, 1, handC);
  } else if (!armsUp) {
    const handC = px.gloves ? (px.headwear_color || '#111827') : skin;
    add(x0 - 2, topY + 11, 2, 1, handC); add(x1, topY + 11, 2, 1, handC);
  }
  // 号码布（可关闭）
  if (px.bib !== false) {
    add(cx - 3, topY + 4, 6, 5, '#f8fafc');
    add(cx - 2, topY + 5, 1, 1, '#ef4444'); add(cx, topY + 5, 1, 1, '#ef4444'); add(cx + 2, topY + 5, 1, 1, '#ef4444');
    add(cx - 2, topY + 7, 5, 1, '#94a3b8');
  }
  // 越野水袋背心 / 路跑腰包 / 手机臂包
  if (px.hydration_vest) {
    add(x0, topY, 2, 12, '#334155'); add(x1 - 2, topY, 2, 12, '#334155');
    add(x0 + 2, topY + 6, tw - 4, 1, '#475569');
    add(x0 - 1, topY + 3, 1, 4, '#f97316'); // 软水壶
    add(x1, topY + 3, 1, 4, '#f97316');
    add(x0, topY + 10, 3, 2, '#1e293b'); add(x1 - 3, topY + 10, 3, 2, '#1e293b');
  }
  if (px.running_belt) {
    add(x0, 25, tw, 2, '#111827');
    add(cx - 3, 25, 2, 2, '#ef4444'); add(cx + 1, 25, 2, 2, '#22c55e');
  }
  if (px.armband && !armsUp) {
    add(x1, topY + 2, 2, 3, '#111827'); add(x1, topY + 2, 2, 1, '#f97316');
  }
  // 手腕手表 / 肯尼亚手环
  const wristY = topY + 11;
  if (px.watch !== 'none' && !armsUp) {
    const wc = px.watch === 'garmin' ? '#0ea5e9' : px.watch === 'coros' ? '#f97316' : px.watch === 'apple' ? '#e5e7eb' : px.watch === 'polar' ? '#ef4444' : px.watch === 'suunto' ? '#22c55e' : '#111827';
    add(x1 + (topType === 'singlet' || topType === 'tank' ? 1 : 0), wristY, 2, 2, '#111827');
    add(x1 + (topType === 'singlet' || topType === 'tank' ? 1 : 0), wristY, 2, 1, wc);
  } else if (px.watch !== 'none' && armsUp) {
    const wc = px.watch === 'garmin' ? '#0ea5e9' : px.watch === 'coros' ? '#f97316' : '#e5e7eb';
    add(x1, 10, 2, 1, '#111827'); add(x1, 10, 2, 1, wc);
  }
  if (px.kenya_bracelet) {
    const kx = x0 - 2;
    if (armsUp) {
      add(kx, 9, 2, 2, '#dc2626'); add(kx, 11, 2, 1, '#16a34a'); add(kx, 12, 2, 1, '#f8fafc');
    } else {
      add(kx, wristY, 2, 3, '#111827');
      add(kx, wristY, 2, 1, '#dc2626'); add(kx, wristY + 1, 2, 1, '#16a34a'); add(kx, wristY + 2, 2, 1, '#f8fafc');
    }
  }
  // 颈套 / 围巾
  if (px.neckwear === 'buff') {
    add(cx - 3, 11, 6, 3, px.neckwear_color || '#e03131');
    add(cx - 3, 12, 6, 1, '#ffffff44');
  } else if (px.neckwear === 'scarf') {
    add(cx - 5, 11, 10, 3, px.neckwear_color || '#e03131');
    add(cx + 2, 13, 2, 5, px.neckwear_color || '#e03131');
    add(cx - 5, 12, 10, 1, '#fde047');
  }

  // ---------- 脖子 + 头 ----------
  add(cx - 2, 12, 4, 2, skin);
  const headX = cx - 5, headY = 4, headW = 10, headH = 9;
  add(headX, headY, headW, headH, skin);
  // 后发（长发 / 马尾 / 丸子头）
  if (hairStyle === 'long') add(headX - 2, headY, 2, 12, hairC), add(headX + headW, headY, 2, 12, hairC), add(headX - 1, headY + 8, 3, 4, hairC);
  if (hairStyle === 'ponytail') { add(headX - 2, headY + 1, 2, 7, hairC); add(headX - 3, headY + 5, 2, 4, hairC); }
  if (hairStyle === 'bun') add(headX + 3, headY - 4, 4, 3, hairC);
  // 发顶
  if (hairStyle === 'bald') {
    add(headX + 1, headY, 1, 1, hairC); add(headX + headW - 2, headY, 1, 1, hairC);
  } else if (hairStyle === 'buzz') {
    add(headX, headY - 1, headW, 1, hairC); add(headX, headY, 1, 1, hairC); add(headX + headW - 1, headY, 1, 1, hairC);
  } else if (hairStyle === 'mohawk') {
    add(headX + 3, headY - 3, 4, 3, hairC); add(headX + 2, headY - 1, 6, 1, hairC);
  } else if (hairStyle === 'medium') {
    add(headX, headY - 1, headW, 2, hairC); add(headX - 1, headY, 1, 6, hairC); add(headX + headW, headY, 1, 6, hairC);
  } else if (hairStyle === 'long' || hairStyle === 'ponytail' || hairStyle === 'bun') {
    add(headX, headY - 1, headW, 2, hairC); add(headX - 1, headY, 1, 4, hairC); add(headX + headW, headY, 1, 4, hairC);
  } else { // short
    add(headX, headY - 1, headW, 2, hairC); add(headX - 1, headY, 1, 3, hairC); add(headX + headW, headY, 1, 3, hairC);
  }
  // 眉毛
  const browY = headY + 2;
  add(headX + 2, browY, 2, 1, hairC); add(headX + 6, browY, 2, 1, hairC);

  // ---------- 表情 / 身体状态动作 ----------
  const eyeC = '#1f2937';
  const ey = headY + 3;
  const my = headY + 6;
  if (mood === 'dark_circles') {
    add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey, 2, 1, eyeC);
    add(headX + 1, ey + 2, 3, 1, '#64748b'); add(headX + 6, ey + 2, 3, 1, '#64748b');
    add(headX + 4, my + 1, 2, 2, '#9f1239');
    add(4, 6, 1, 1, '#94a3b8'); add(5, 5, 1, 1, '#94a3b8'); add(6, 4, 1, 1, '#94a3b8'); add(7, 4, 2, 1, '#94a3b8');
  } else if (mood === 'tired') {
    add(headX + 2, ey + 1, 2, 1, eyeC); add(headX + 6, ey + 1, 2, 1, eyeC);
    add(headX + 3, my, 4, 1, '#9f1239'); add(headX + 3, my + 1, 1, 1, '#9f1239'); add(headX + 6, my + 1, 1, 1, '#9f1239');
    add(headX + headW + 1, headY + 2, 1, 2, '#38bdf8'); add(headX + headW + 2, headY + 4, 1, 1, '#0ea5e9');
    add(6, 20, 1, 2, '#38bdf8');
  } else if (mood === 'radiant') {
    add(headX + 2, ey - 1, 2, 2, '#fde047'); add(headX + 6, ey - 1, 2, 2, '#fde047');
    add(headX + 2, ey, 1, 1, '#1f2937'); add(headX + 7, ey, 1, 1, '#1f2937');
    add(headX + 3, my, 1, 1, '#9f1239'); add(headX + 4, my + 1, 2, 1, '#9f1239'); add(headX + 6, my, 1, 1, '#9f1239');
    add(headX + 1, my, 1, 1, '#fda4af'); add(headX + 8, my, 1, 1, '#fda4af');
    [[2,8,'#fde047'],[28,6,'#f472b6'],[3,30,'#38bdf8'],[29,28,'#fde047'],[1,20,'#f97316'],[30,18,'#22c55e'],[7,2,'#f472b6'],[24,2,'#38bdf8']].forEach(([x,y,c]) => add(x,y,2,2,c));
    add(cx - 2, topY + 9, 4, 1, '#facc15'); add(cx - 1, topY + 10, 2, 2, '#facc15');
  } else if (mood === 'energetic') {
    add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey, 2, 1, eyeC);
    add(headX + 2, ey, 1, 1, '#ffffff'); add(headX + 6, ey, 1, 1, '#ffffff');
    add(headX + 3, my, 1, 1, '#9f1239'); add(headX + 4, my + 1, 2, 1, '#9f1239'); add(headX + 6, my, 1, 1, '#9f1239');
    add(headX + 1, my, 1, 1, '#fda4af'); add(headX + 8, my, 1, 1, '#fda4af');
    [[2,9,'#fde047'],[28,7,'#fde047'],[4,24,'#22c55e'],[27,23,'#38bdf8']].forEach(([x,y,c]) => add(x,y,2,2,c));
  } else {
    // 平平无奇：使用自定义表情（支持更多表情）
    const expr = px.expression || 'smile';
    if (expr === 'wink') {
      add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey + 1, 2, 1, eyeC);
      add(headX + 3, my, 1, 1, '#9f1239'); add(headX + 4, my + 1, 2, 1, '#9f1239'); add(headX + 6, my, 1, 1, '#9f1239');
    } else if (expr === 'surprised') {
      add(headX + 2, ey - 1, 2, 2, eyeC); add(headX + 6, ey - 1, 2, 2, eyeC);
      add(headX + 4, my, 2, 2, '#9f1239');
    } else if (expr === 'sleepy') {
      add(headX + 2, ey + 1, 2, 1, eyeC); add(headX + 6, ey + 1, 2, 1, eyeC);
      add(headX + 4, my + 1, 2, 1, '#9f1239');
    } else if (expr === 'determined') {
      add(headX + 1, browY, 3, 1, hairC); add(headX + 6, browY, 3, 1, hairC);
      add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey, 2, 1, eyeC);
      add(headX + 3, my + 1, 4, 1, '#9f1239');
    } else {
      add(headX + 2, ey, 2, 1, eyeC); add(headX + 6, ey, 2, 1, eyeC);
      if (expr === 'happy') {
        add(headX + 2, ey - 1, 2, 1, eyeC); add(headX + 6, ey - 1, 2, 1, eyeC);
      } else if (expr === 'focus') {
        add(headX + 2, ey - 1, 2, 1, hairC); add(headX + 6, ey - 1, 2, 1, hairC);
      }
      if (expr === 'smile' || expr === 'happy') {
        add(headX + 3, my, 1, 1, '#9f1239'); add(headX + 4, my + 1, 2, 1, '#9f1239'); add(headX + 6, my, 1, 1, '#9f1239');
      } else if (expr === 'cool') {
        add(headX + 3, my + 1, 4, 1, '#111827');
      } else {
        add(headX + 3, my + 1, 4, 1, '#9f1239');
      }
      add(headX + 1, my, 1, 1, '#fda4af'); add(headX + 8, my, 1, 1, '#fda4af');
    }
  }
  // 胡须
  if (px.beard === 'stubble') {
    [2, 4, 5, 7, 8].forEach((dx) => add(headX + dx, my + 1, 1, 1, '#4b5563'));
  } else if (px.beard === 'mustache') {
    add(headX + 3, my - 1, 4, 1, '#374151');
  } else if (px.beard === 'goatee') {
    add(headX + 3, my - 1, 4, 1, '#374151'); add(headX + 4, my + 2, 2, 2, '#374151');
  } else if (px.beard === 'full') {
    add(headX + 1, my, 8, 2, '#374151'); add(headX + 2, my + 2, 6, 1, '#374151');
    add(headX + 4, my, 2, 1, '#9f1239');
  }
  // 眼镜类型
  if (glassesType === 'round') {
    add(headX + 1, ey - 1, 3, 3, '#0f172a'); add(headX + 6, ey - 1, 3, 3, '#0f172a');
    add(headX + 4, ey, 2, 1, '#94a3b8');
    add(headX + 2, ey, 1, 1, skin); add(headX + 7, ey, 1, 1, skin);
  } else if (glassesType === 'sunglasses') {
    add(headX + 1, ey - 1, 3, 2, '#111827'); add(headX + 6, ey - 1, 3, 2, '#111827');
    add(headX + 4, ey, 2, 1, '#111827');
  } else if (glassesType === 'sports') {
    add(headX, ey - 1, headW, 2, '#0ea5e9'); add(headX + 1, ey, 3, 1, '#111827'); add(headX + 6, ey, 3, 1, '#111827');
    add(headX + 4, ey, 2, 1, '#e2e8f0');
    add(headX - 1, ey - 1, 1, 1, '#111827'); add(headX + headW, ey - 1, 1, 1, '#111827');
  }
  // 耳机 / 头戴耳机
  if (px.earphones === 'earbuds') {
    add(headX - 1, ey, 1, 1, '#f8fafc'); add(headX + headW, ey, 1, 1, '#f8fafc');
  } else if (px.earphones === 'headphones') {
    add(headX, headY - 2, headW, 1, '#111827');
    add(headX - 2, headY, 2, 5, '#111827'); add(headX + headW, headY, 2, 5, '#111827');
    add(headX - 2, headY + 1, 1, 3, '#ef4444'); add(headX + headW + 1, headY + 1, 1, 3, '#ef4444');
  }
  // 头饰：帽子 / 空顶帽 / 针织帽 / 发带（节日装扮可覆盖）
  if (headwear === 'cap') {
    add(headX, headY - 1, headW, 2, headwearC); add(headX + headW, headY, 4, 1, headwearC);
    add(headX + 3, headY - 2, 3, 1, headwearC);
  } else if (headwear === 'visor') {
    add(headX, headY - 1, headW, 1, headwearC); add(headX + headW, headY - 1, 4, 1, headwearC);
  } else if (headwear === 'beanie') {
    add(headX, headY - 2, headW, 3, headwearC); add(headX, headY - 1, headW, 1, '#ffffff44');
    add(headX + 3, headY - 4, 4, 2, headwearC); add(headX + 4, headY - 5, 2, 1, '#f8fafc');
  } else if (headwear === 'headband') {
    add(headX, headY, headW, 1, headwearC);
  }

  // ---------- 节日 / 生日装扮（叠加在动作与表情之上，不覆盖动作） ----------
  if (outfit === 'christmas') {
    add(headX - 1, headY - 3, headW + 1, 2, '#dc2626');
    add(headX + 2, headY - 5, headW - 3, 2, '#dc2626');
    add(headX + headW - 2, headY - 6, 2, 2, '#f8fafc');
    add(headX - 1, headY - 1, headW + 2, 1, '#f8fafc');
    add(cx - 5, 13, 10, 2, '#dc2626'); add(cx + 1, 14, 2, 2, '#f8fafc');
  } else if (outfit === 'spring' || outfit === 'newyear') {
    add(cx, topY, 1, 12, '#facc15');
    add(cx - 2, topY + 2, 1, 1, '#fef08a'); add(cx - 2, topY + 5, 1, 1, '#fef08a'); add(cx - 2, topY + 8, 1, 1, '#fef08a');
    add(x0, topY + 12, tw, 1, '#facc15');
    add(26, 8, 1, 4, '#facc15');
    add(24, 12, 5, 4, '#dc2626'); add(25, 13, 3, 2, '#fbbf24');
    add(26, 16, 1, 2, '#facc15');
    if (outfit === 'newyear') {
      add(headX - 1, headY - 2, headW + 2, 1, '#facc15');
      add(25, 7, 1, 1, '#fde047'); add(30, 10, 1, 1, '#f472b6');
    }
  } else if (outfit === 'birthday') {
    add(headX + 3, headY - 4, 4, 1, '#f472b6'); add(headX + 4, headY - 3, 3, 1, '#fde047'); add(headX + 4, headY - 2, 2, 1, '#38bdf8');
    add(headX + 4, headY - 1, 2, 1, '#f472b6');
    add(2, 9, 3, 3, '#f472b6'); add(3, 12, 1, 3, '#94a3b8');
    add(24, 38, 7, 3, '#fef3c7'); add(24, 41, 7, 2, '#f9a8d4'); add(25, 43, 5, 1, '#fde68a');
    add(27, 36, 1, 2, '#38bdf8'); add(27, 35, 1, 1, '#facc15');
    add(3, 39, 3, 4, '#fbbf24'); add(4, 39, 1, 1, '#f472b6'); add(4, 41, 1, 1, '#22c55e'); // 彩蛋
    [[6,4,'#f472b6'],[27,4,'#38bdf8'],[1,22,'#fde047'],[30,26,'#22c55e']].forEach(([x,y,c]) => add(x,y,2,2,c));
  } else if (outfit === 'halloween') {
    add(headX + 1, headY - 3, 8, 2, '#f97316'); add(headX + 3, headY - 4, 4, 1, '#f97316');
    add(headX + 2, headY - 2, 1, 1, '#1f2937'); add(headX + 7, headY - 2, 1, 1, '#1f2937');
    add(x0 - 2, topY, 3, 12, '#312e81'); add(x1 - 1, topY, 3, 12, '#312e81');
    add(27, 22, 4, 4, '#f97316'); add(28, 23, 1, 1, '#1f2937'); add(30, 23, 1, 1, '#1f2937');
  } else if (outfit === 'midautumn') {
    add(2, 4, 4, 4, '#fde68a'); add(1, 5, 6, 2, '#fde68a');
    add(25, 38, 6, 3, '#d97706'); add(26, 37, 4, 1, '#fbbf24'); add(26, 41, 4, 1, '#92400e');
    add(headX + 2, headY - 2, 2, 3, '#f8fafc'); add(headX + 6, headY - 2, 2, 3, '#f8fafc');
  } else if (outfit === 'dragonboat') {
    add(25, 38, 4, 2, '#16a34a'); add(26, 36, 2, 2, '#16a34a'); add(25, 40, 4, 2, '#166534');
    add(cx - 4, topY + 2, 2, 1, '#ef4444'); add(cx - 4, topY + 4, 2, 1, '#eab308'); add(cx - 4, topY + 6, 2, 1, '#22c55e');
    add(cx + 2, topY + 2, 2, 1, '#3b82f6'); add(cx + 2, topY + 4, 2, 1, '#f8fafc');
  } else if (outfit === 'nationalday') {
    add(x1 + 2, 8, 1, 22, '#f8fafc');
    add(x1 + 3, 8, 7, 5, '#dc2626');
    add(x1 + 4, 9, 1, 1, '#fde047'); add(x1 + 6, 10, 1, 1, '#fde047'); add(x1 + 8, 9, 1, 1, '#fde047');
    add(cx - 4, 13, 8, 1, '#dc2626');
  } else if (outfit === 'valentine' || outfit === 'qixi') {
    const heart = [[5,8,'#f472b6'],[4,9,'#f472b6'],[6,9,'#f472b6'],[3,10,'#f472b6'],[4,10,'#f472b6'],[5,10,'#f472b6'],[6,10,'#f472b6'],[7,10,'#f472b6'],[4,11,'#f472b6'],[5,11,'#f472b6'],[6,11,'#f472b6'],[5,12,'#f472b6']];
    heart.forEach(([x,y,c]) => add(x,y,1,1,c));
    add(headX - 1, headY - 2, headW + 2, 1, '#f472b6');
    if (outfit === 'qixi') { add(28, 6, 1, 1, '#fde047'); add(2, 20, 1, 1, '#fde047'); }
  } else if (outfit) {
    add(headX - 1, headY - 2, headW + 2, 1, '#facc15');
    add(26, 10, 2, 2, '#f472b6');
  }
  return cells;
}

export function runnerSvg(p, cls = '') {
  const cells = runnerCells(p).map(([x, y, w, h, c]) =>
    `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${c}"/>`).join('');
  return `<svg class="more-pixel-svg ${cls}" viewBox="0 0 32 48" shape-rendering="crispEdges" aria-hidden="true">${cells}</svg>`;
}

export function routeSvg(points, cls = '') {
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
