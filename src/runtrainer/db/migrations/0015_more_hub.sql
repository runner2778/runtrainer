-- 0015 「更多」：成就 / PB 收藏卡 / 跑者日记 / 路线 / 装备 / 天气
CREATE TABLE IF NOT EXISTS diary_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    activity_id INTEGER REFERENCES activities(id) ON DELETE SET NULL,
    entry_date TEXT,
    title TEXT,
    content TEXT,
    bg_image TEXT,
    route_id INTEGER,
    rating INTEGER,
    tags TEXT,
    weather_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT UNIQUE,
    name TEXT NOT NULL,
    distance_m REAL,
    description TEXT,
    points_json TEXT,
    builtin INTEGER NOT NULL DEFAULT 0,
    unlock_rule TEXT,
    unlock_value REAL,
    unlocked_at TEXT,
    source_activity_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gear_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    brand TEXT,
    model TEXT,
    kind TEXT,
    color TEXT,
    image TEXT,
    purchase_date TEXT,
    price REAL,
    initial_km REAL NOT NULL DEFAULT 0,
    retired INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS gear_usage (
    activity_id INTEGER PRIMARY KEY REFERENCES activities(id) ON DELETE CASCADE,
    gear_id INTEGER NOT NULL REFERENCES gear_items(id) ON DELETE CASCADE,
    feel INTEGER,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS achievements (
    id TEXT PRIMARY KEY,
    unlocked_at TEXT,
    tier TEXT,
    progress REAL,
    meta_json TEXT
);

CREATE TABLE IF NOT EXISTS pb_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_key TEXT UNIQUE NOT NULL,
    distance_key TEXT NOT NULL,
    distance_label TEXT NOT NULL,
    distance_m REAL NOT NULL,
    time_s REAL NOT NULL,
    prev_time_s REAL,
    activity_id INTEGER,
    activity_name TEXT,
    achieved_date TEXT,
    tier TEXT,
    milestone TEXT,
    pace_s_km REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pb_cards_distance ON pb_cards(distance_key, time_s);

CREATE TABLE IF NOT EXISTS daily_weather (
    date TEXT PRIMARY KEY,
    tmax REAL,
    tmin REAL,
    tmean REAL,
    precip REAL,
    rain REAL,
    snow REAL,
    wind REAL,
    code INTEGER,
    descr TEXT,
    sunrise TEXT,
    sunset TEXT,
    source TEXT,
    fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS more_events (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);
