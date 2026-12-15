"""事实库、历史库及连接级 v1 兼容视图。"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from backend.heat_index.schema import SCHEMA as HEAT_SCHEMA
from backend.lib.db import DATA_DIR

ANIME_DB = Path(DATA_DIR) / "anime_v2.db"
INDEX_DB = Path(DATA_DIR) / "heat_index_v2.db"

_LEGACY_ANIME_SCHEMA = """
CREATE TABLE IF NOT EXISTS ip (
    ip_id TEXT PRIMARY KEY NOT NULL, name_cn TEXT NOT NULL, name_jp TEXT,
    aliases TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(aliases)),
    source_type TEXT, pixiv_query TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS anime (
    bgm_id INTEGER PRIMARY KEY, ip_id TEXT NOT NULL REFERENCES ip(ip_id),
    ip_order INTEGER, mal_id INTEGER, anilist_id INTEGER,
    name_cn TEXT, name_jp TEXT, name_en TEXT, cover_url TEXT,
    season TEXT, start_date TEXT, end_date TEXT,
    episodes INTEGER CHECK(episodes IS NULL OR episodes > 0),
    type TEXT, airing_status TEXT, studio TEXT,
    tags TEXT CHECK(tags IS NULL OR json_valid(tags)),
    streaming TEXT CHECK(streaming IS NULL OR json_valid(streaming)),
    anime_drive TEXT CHECK(anime_drive IS NULL OR anime_drive IN ('C','B','A','S','SS')),
    source_type_override TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_anime_order ON anime(ip_id, ip_order);
CREATE INDEX IF NOT EXISTS ix_anime_season ON anime(season, start_date);
CREATE INDEX IF NOT EXISTS ix_anime_mal ON anime(mal_id);
CREATE INDEX IF NOT EXISTS ix_anime_anilist ON anime(anilist_id);
CREATE TABLE IF NOT EXISTS character (
    bgm_char_id INTEGER PRIMARY KEY, ip_id TEXT NOT NULL REFERENCES ip(ip_id),
    name_cn TEXT, name_jp TEXT, aliases TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(aliases)),
    gender TEXT, avatar_url TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_character_ip ON character(ip_id);
CREATE TABLE IF NOT EXISTS appearance (
    bgm_char_id INTEGER NOT NULL REFERENCES character(bgm_char_id),
    bgm_id INTEGER NOT NULL REFERENCES anime(bgm_id), role TEXT NOT NULL,
    PRIMARY KEY(bgm_char_id, bgm_id)
);
CREATE INDEX IF NOT EXISTS ix_appearance_anime ON appearance(bgm_id);
CREATE TABLE IF NOT EXISTS deleted_link (
    bgm_char_id INTEGER NOT NULL, bgm_id INTEGER NOT NULL, deleted_at TEXT, reason TEXT,
    PRIMARY KEY(bgm_char_id, bgm_id)
);
CREATE TABLE IF NOT EXISTS producer (
    producer_id INTEGER PRIMARY KEY, mal_producer_id INTEGER UNIQUE,
    name TEXT NOT NULL, name_jp TEXT, aliases TEXT CHECK(aliases IS NULL OR json_valid(aliases))
);
CREATE TABLE IF NOT EXISTS anime_producer (
    bgm_id INTEGER NOT NULL REFERENCES anime(bgm_id),
    producer_id INTEGER NOT NULL REFERENCES producer(producer_id),
    role TEXT NOT NULL DEFAULT 'producer' CHECK(role IN ('producer','committee','lead_investor','licensor')),
    source TEXT NOT NULL, evidence_url TEXT, captured_at TEXT NOT NULL,
    PRIMARY KEY(bgm_id, producer_id, role)
);
CREATE INDEX IF NOT EXISTS ix_producer_anime ON anime_producer(producer_id, bgm_id);
CREATE TABLE IF NOT EXISTS source_work (
    source_id INTEGER PRIMARY KEY, anilist_id INTEGER UNIQUE, title TEXT NOT NULL,
    source_type TEXT NOT NULL, status TEXT,
    volumes INTEGER CHECK(volumes IS NULL OR volumes >= 0),
    chapters INTEGER CHECK(chapters IS NULL OR chapters >= 0),
    evidence_url TEXT, verified_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS anime_source (
    bgm_id INTEGER NOT NULL REFERENCES anime(bgm_id),
    source_id INTEGER NOT NULL REFERENCES source_work(source_id),
    is_primary INTEGER NOT NULL DEFAULT 1 CHECK(is_primary IN (0,1)),
    adapted_volume REAL CHECK(adapted_volume IS NULL OR adapted_volume >= 0),
    adapted_chapter INTEGER CHECK(adapted_chapter IS NULL OR adapted_chapter >= 0),
    adaptation_note TEXT, evidence_url TEXT, verified_at TEXT NOT NULL,
    PRIMARY KEY(bgm_id, source_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_anime_primary_source ON anime_source(bgm_id) WHERE is_primary = 1;
CREATE TABLE IF NOT EXISTS sequel_label (
    bgm_id INTEGER PRIMARY KEY REFERENCES anime(bgm_id),
    status TEXT NOT NULL CHECK(status IN ('sequel','announced','unannounced','completed','excluded')),
    s2_announce_date TEXT, sequel_bgm_id INTEGER REFERENCES anime(bgm_id),
    announce_kind TEXT, evidence_url TEXT, published_at TEXT, verified_at TEXT,
    exclusion_reason TEXT, note TEXT, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sequel_status ON sequel_label(status, s2_announce_date);
CREATE TABLE IF NOT EXISTS rule_entry (
    namespace TEXT NOT NULL CHECK(namespace IN ('tuning','settled','ip_order')),
    rule_key TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL CHECK(json_valid(payload)),
    description TEXT, sort_order INTEGER NOT NULL DEFAULT 0,
    is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    updated_at TEXT NOT NULL, updated_by TEXT, PRIMARY KEY(namespace, rule_key, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_rule_current ON rule_entry(namespace, rule_key) WHERE is_current = 1;
CREATE TABLE IF NOT EXISTS migration_conflict (
    conflict_id INTEGER PRIMARY KEY, entity_key TEXT NOT NULL, field_name TEXT NOT NULL,
    value_master TEXT, value_training TEXT, chosen_value TEXT, resolution TEXT, resolved_at TEXT
);
-- 记录旧列顺序、训练集成员以及不能从规范化字段还原的值（包括显式 NULL）。
CREATE TABLE IF NOT EXISTS legacy_layout (
    entity TEXT PRIMARY KEY, columns_json TEXT NOT NULL CHECK(json_valid(columns_json))
);
CREATE TABLE IF NOT EXISTS legacy_row (
    entity TEXT NOT NULL REFERENCES legacy_layout(entity), entity_key TEXT NOT NULL,
    extras TEXT NOT NULL CHECK(json_valid(extras)), PRIMARY KEY(entity, entity_key)
);
"""

_LEGACY_INDEX_SCHEMA = HEAT_SCHEMA + """
CREATE TABLE IF NOT EXISTS anime_metric_snapshot (
    bgm_id INTEGER NOT NULL, captured_at TEXT NOT NULL, source TEXT NOT NULL,
    mal_score REAL, mal_members INTEGER, mal_favorites INTEGER,
    bgm_score REAL, bgm_votes INTEGER, bgm_wish INTEGER, bgm_doing INTEGER,
    bgm_collect INTEGER, bgm_on_hold INTEGER, bgm_dropped INTEGER,
    anilist_popularity INTEGER, anilist_favourites INTEGER,
    jp_x_followers INTEGER, jp_x_mentions_7d INTEGER, jp_bd_sales INTEGER, jp_stream_rank INTEGER,
    period_start TEXT, period_end TEXT, published_at TEXT, evidence_url TEXT,
    quality TEXT NOT NULL, batch_id TEXT, UNIQUE(bgm_id, source, captured_at)
);
CREATE INDEX IF NOT EXISTS ix_metric_time ON anime_metric_snapshot(bgm_id, captured_at DESC);
CREATE TABLE IF NOT EXISTS ip_metric_snapshot (
    ip_id TEXT NOT NULL, captured_at TEXT NOT NULL, source TEXT NOT NULL,
    bili_heat INTEGER, pixiv_illusts INTEGER, pixiv_query TEXT,
    quality TEXT NOT NULL, batch_id TEXT, UNIQUE(ip_id, source, captured_at)
);
CREATE INDEX IF NOT EXISTS ix_ip_time ON ip_metric_snapshot(ip_id, captured_at DESC);
CREATE TABLE IF NOT EXISTS anime_feature_snapshot (
    bgm_id INTEGER NOT NULL, captured_at TEXT NOT NULL, ip_id TEXT, ip_order INTEGER,
    start_date TEXT, end_date TEXT, episodes INTEGER, type TEXT, studio TEXT,
    producers TEXT, tags TEXT, streaming TEXT, source_type TEXT, anime_drive TEXT,
    feature_hash TEXT, quality TEXT NOT NULL, batch_id TEXT, PRIMARY KEY(bgm_id, captured_at)
);
CREATE TABLE IF NOT EXISTS source_snapshot (
    bgm_id INTEGER NOT NULL, source_id INTEGER NOT NULL, captured_at TEXT NOT NULL,
    source_status TEXT, source_volumes INTEGER, source_chapters INTEGER,
    adapted_volume REAL, adapted_chapter INTEGER, evidence_url TEXT, published_at TEXT,
    quality TEXT NOT NULL, batch_id TEXT, PRIMARY KEY(bgm_id, source_id, captured_at)
);
"""


FACT_CHILDREN = ("appearance", "anime_producer", "anime_source", "sequel_label")
INDEX_CHILDREN = ("season_anime_rank", "season_char_rank", "anime_metric_snapshot",
                  "anime_feature_snapshot", "source_snapshot", "curve_snapshot")

# anime_id 是本地主键。三个外部 ID 均可空，旧写入端仍可只填写 bgm_id。
# is_split_cour 标记分割放送或连播企划，broadcast_slot 保存待补全的播出档期/规格。
MODEL_COLUMNS = {
    "is_split_cour": "INTEGER DEFAULT 0 CHECK(is_split_cour IN (0,1))",
    "broadcast_slot": "TEXT",
}
# producer.category: publisher / investor / broadcaster / streaming / other
# SQLite 外键不能跨文件。历史库用本地映射约束非空 anime_id，升级时同步并跨库校验。
IDENTITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS {prefix}anime_identity (
    anime_id INTEGER PRIMARY KEY, bgm_id INTEGER UNIQUE
);
"""


def child_key(history):
    parent = "anime_identity" if history else "anime"
    return f"INTEGER REFERENCES {parent}(anime_id) ON UPDATE CASCADE"


def _with_keys(sql, tables, history):
    for table in tables:
        pattern = rf'(CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?{table}["`\]]?\s*\()'
        sql, count = re.subn(pattern, rf"\g<1>\n    anime_id {child_key(history)},",
                             sql, flags=re.I)
        if count:
            sql += f"\nCREATE INDEX IF NOT EXISTS ix_{table}_anime_id ON {table}(anime_id);"
    return sql


ANIME_V2_SCHEMA = _with_keys(
    _LEGACY_ANIME_SCHEMA.replace("bgm_id INTEGER PRIMARY KEY, ip_id",
                                 "anime_id INTEGER PRIMARY KEY, bgm_id INTEGER UNIQUE, ip_id")
    .replace("source_type_override TEXT,", "source_type_override TEXT, " +
             ", ".join(f"{k} {v}" for k, v in MODEL_COLUMNS.items()) + ",")
    .replace("producer_id INTEGER PRIMARY KEY,", "producer_id INTEGER PRIMARY KEY, category TEXT,"),
    FACT_CHILDREN, False)
INDEX_V2_SCHEMA = IDENTITY_SCHEMA.format(prefix="") + _with_keys(_LEGACY_INDEX_SCHEMA, INDEX_CHILDREN, True)


def ro_uri(path):
    return Path(path).resolve().as_uri() + "?mode=ro"


@contextmanager
def connection(path, *, readonly=False):
    with closing(sqlite3.connect(ro_uri(path) if readonly else path, uri=readonly)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            con.execute("PRAGMA journal_mode=WAL")
        with con:
            yield con


@contextmanager
def _write(path, schema, legacy, tables):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connection(path) as con:
        # 旧库由 upgrade_pk 在双库事务内升级，避免单独打开时提前建新索引。
        old = any(cols and "anime_id" not in cols for cols in
                  (columns(con, table) for table in tables))
        con.executescript(legacy if old else schema)
        yield con


def open_anime(path=ANIME_DB):
    return _write(path, ANIME_V2_SCHEMA, _LEGACY_ANIME_SCHEMA, ("anime", *FACT_CHILDREN))


def open_index(path=INDEX_DB):
    return _write(path, INDEX_V2_SCHEMA, _LEGACY_INDEX_SCHEMA, INDEX_CHILDREN)


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def columns(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({quote(table)})")]


def _latest(field, ip=False):
    table, key, owner = ("ip_metric_snapshot", "ip_id", "i") if ip else (
        "anime_metric_snapshot", "bgm_id", "a")
    return (f"(SELECT {field} FROM hist.{table} m WHERE m.{key}={owner}.{key} "
            f"AND {field} IS NOT NULL ORDER BY captured_at DESC, source LIMIT 1)")


_DEFAULT_TRAIN = """bgm_id ip_id mal_id start_date end_date s2_announce_date anime_drive
bili_heat pixiv_illusts mal_score mal_members source_type studio streaming tags status""".split()


def _views(con):
    con.execute(f"""CREATE TEMP VIEW ip_compat AS SELECT i.*,
        {_latest('bili_heat', True)} AS bili_heat, {_latest('pixiv_illusts', True)} AS pixiv_illusts,
        (SELECT captured_at FROM hist.ip_metric_snapshot m WHERE m.ip_id=i.ip_id
         AND bili_heat IS NOT NULL ORDER BY captured_at DESC LIMIT 1) AS heat_updated_at
        FROM main.ip i""")
    con.execute(f"""CREATE TEMP VIEW anime_compat AS SELECT a.*,
        {_latest('bgm_score')} AS bgm_score, {_latest('bgm_votes')} AS bgm_votes,
        {_latest('mal_score')} AS mal_score, {_latest('mal_members')} AS mal_members,
        coalesce(a.source_type_override,i.source_type) AS source_type,
        i.bili_heat, i.pixiv_illusts FROM main.anime a JOIN ip_compat i USING(ip_id)""")
    fields = {k: 'a.' + quote(k) for k in columns(con, 'anime_compat')}
    fields.update({k: 's.' + quote(k) for k in columns(con, 'sequel_label')
                   if k not in ('bgm_id', 'anime_id')})
    names = [r[0] for r in con.execute(
        "SELECT j.value FROM legacy_layout l, json_each(l.columns_json) j "
        "WHERE l.entity='model_train' ORDER BY j.key")] or _DEFAULT_TRAIN
    projections = []
    for n, name in enumerate(names):
        # 按列号存储差异，避免将旧列名直接拼进 JSON 路径。
        path = f'$."{n}"'
        projections.append(
            f"CASE WHEN json_type(r.extras,'{path}') IS NOT NULL "
            f"THEN json_extract(r.extras,'{path}') ELSE {fields.get(name, 'NULL')} END AS {quote(name)}")
    con.execute(f"""CREATE TEMP VIEW model_train AS SELECT {', '.join(projections)}
        FROM anime_compat a LEFT JOIN main.sequel_label s USING(bgm_id)
        LEFT JOIN main.legacy_row r ON r.entity='model_train' AND r.entity_key=CAST(a.bgm_id AS TEXT)
        WHERE s.bgm_id IS NOT NULL OR r.entity_key IS NOT NULL""")


@contextmanager
def open_compat_ro(anime_db=ANIME_DB, index_db=INDEX_DB):
    with connection(anime_db, readonly=True) as con:
        con.execute("ATTACH DATABASE ? AS hist", (ro_uri(index_db),))
        _views(con)
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        yield con
