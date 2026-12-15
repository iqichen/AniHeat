"""离线升级 v2 双库。CLI 默认在新目录生成副本，--in-place 才修改输入文件。

调用 upgrade_databases 会直接升级传入的两个文件。升级和重排期间请停止其他写入。
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import tempfile
import unicodedata
from contextlib import closing
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.db_v2.schema import (
    ANIME_DB, INDEX_DB, FACT_CHILDREN, INDEX_CHILDREN, IDENTITY_SCHEMA,
    MODEL_COLUMNS, child_key, quote, ro_uri,
)


RULES = {
    "publisher": (
        "KADOKAWA", "Kodansha", "Shueisha", "Shogakukan", "Square Enix",
        "Futabasha", "Hakusensha", "Houbunsha", "角川", "講談社", "集英社",
        "小学館", "双葉社", "白泉社", "芳文社",
    ),
    "investor": (
        "Aniplex", "Toho", "Toho Animation", "Pony Canyon", "Bandai Namco",
        "Bandai Namco Filmworks", "Bandai Namco Entertainment", "Good Smile",
        "Good Smile Company", "Movic", "King Records", "Lantis", "Avex",
        "Avex Pictures", "Twin Engine", "Egg Firm", "Dentsu", "Yostar", "Cygames",
    ),
    "broadcaster": (
        "TOKYO MX", "BS11", "AT-X", "Fuji TV", "MBS", "Mainichi Broadcasting System",
        "TBS", "TV Tokyo", "Nippon Television", "Nippon Television Network", "NHK",
    ),
    "streaming": ("Crunchyroll", "Netflix", "AbemaTV", "Abema", "bilibili", "Disney+"),
}


def _normalize(name):
    return re.sub(r"[\s._-]+", "", unicodedata.normalize("NFKC", name or "").casefold())


CATEGORIES = {_normalize(name): group for group, names in RULES.items() for name in names}
ORDER = """CASE WHEN start_date IS NULL OR start_date='' THEN 1 ELSE 0 END,
           start_date ASC, bgm_id ASC"""


def _columns(con, db, table):
    return {r[1]: r for r in con.execute(f"PRAGMA {db}.table_info({quote(table)})")}


def _upgrade_parent(con):
    cols = _columns(con, "main", "anime")
    if "anime_id" not in cols:
        # 保留部署时额外添加的列、约束、索引和触发器。
        ddl, = con.execute("SELECT sql FROM main.sqlite_master WHERE type='table' "
                           "AND name='anime'").fetchone()
        tail, count = re.subn(
            r'(?<!\w)(?:"bgm_id"|`bgm_id`|\[bgm_id\]|bgm_id)\s+INTEGER\s+'
            r'(?:NOT\s+NULL\s+)?PRIMARY\s+KEY(?:\s+AUTOINCREMENT)?(?:\s+NOT\s+NULL)?',
            'bgm_id INTEGER UNIQUE', ddl[ddl.index("(") + 1:], count=1, flags=re.I)
        if not count:
            raise ValueError("未识别 v2 anime.bgm_id 主键")
        objects = con.execute("SELECT sql FROM main.sqlite_master WHERE tbl_name='anime' "
                              "AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
        con.execute("CREATE TABLE main.anime_new (anime_id INTEGER PRIMARY KEY, " + tail)
        names = ", ".join(map(quote, cols))
        con.execute(f"INSERT INTO main.anime_new(anime_id, {names}) "
                    f"SELECT row_number() OVER (ORDER BY {ORDER}), {names} FROM main.anime")
        con.execute("DROP TABLE main.anime")
        con.execute("ALTER TABLE main.anime_new RENAME TO anime")
        for sql, in objects:
            con.execute(sql)
    elif not cols["anime_id"][5]:
        raise ValueError("anime_id 不是主键")
    for name, definition in {"mal_id": "INTEGER", "anilist_id": "INTEGER", **MODEL_COLUMNS}.items():
        if name not in cols:
            con.execute(f"ALTER TABLE main.anime ADD COLUMN {name} {definition}")


def _classify(con):
    cols = _columns(con, "main", "producer")
    if "category" not in cols:
        con.execute("ALTER TABLE main.producer ADD COLUMN category TEXT")
    con.create_function("category_for", 1, lambda name: CATEGORIES.get(_normalize(name)))
    fallback = ", category_for(name_jp)" if "name_jp" in cols else ""
    con.execute(f"""UPDATE main.producer SET category=coalesce(category_for(name){fallback}, 'other')
                    WHERE category IS NULL OR trim(category)=''""")


def _children(con):
    for db, tables in (("main", FACT_CHILDREN), ("hist", INDEX_CHILDREN)):
        for table in tables:
            cols = _columns(con, db, table)
            full = f"{db}.{table}"
            if not cols:
                raise ValueError(f"缺少 v2 表 {full}")
            if "anime_id" not in cols:
                con.execute(f"ALTER TABLE {full} ADD COLUMN anime_id {child_key(db == 'hist')}")
            con.execute(f"CREATE INDEX IF NOT EXISTS {db}.ix_{table}_anime_id ON {table}(anime_id)")
            # 某些榜单把关联番剧列加上了前缀。
            keys = [k for k in cols if k.endswith("_bgm_id") and k != "sequel_bgm_id"]
            key = "bgm_id" if "bgm_id" in cols else keys[0] if len(keys) == 1 else None
            if key:
                con.execute(f"""UPDATE {full} AS c SET anime_id=(
                    SELECT a.anime_id FROM main.anime a WHERE a.bgm_id=c.{quote(key)})
                    WHERE c.anime_id IS NULL""")
            yield full, key


def _check_links(con, children):
    for full, key in children:
        mismatch = (f"OR (c.{quote(key)} IS NOT NULL AND c.{quote(key)} IS NOT a.bgm_id)"
                    if key else "")
        if con.execute(f"""SELECT 1 FROM {full} c LEFT JOIN main.anime a USING(anime_id)
                            WHERE a.anime_id IS NULL {mismatch} LIMIT 1""").fetchone():
            raise sqlite3.IntegrityError(f"{full} 存在孤儿或 ID 不一致")


def _renumber(con, children):
    # 先保存旧主键映射，避免新旧编号碰撞。无 bgm_id 的记录也能同步。
    con.execute("CREATE TEMP TABLE numbering(old INTEGER PRIMARY KEY, new INTEGER UNIQUE)")
    con.execute(f"""INSERT INTO numbering
                    SELECT anime_id, row_number() OVER (ORDER BY {ORDER}, anime_id)
                    FROM main.anime""")
    if con.execute("SELECT 1 FROM numbering WHERE old<=0").fetchone():
        raise ValueError("重排要求 anime_id 为正整数")
    for table in ["main.anime", *(full for full, _ in children)]:
        con.execute(f"""UPDATE {table} SET anime_id=-(SELECT new FROM numbering
                        WHERE old=anime_id)""")
        con.execute(f"UPDATE {table} SET anime_id=-anime_id")


def _migrate(con, renumber):
    _upgrade_parent(con)
    _classify(con)
    con.execute(IDENTITY_SCHEMA.format(prefix="hist."))
    children = list(_children(con))
    _check_links(con, children)
    if renumber:
        _renumber(con, children)
        _check_links(con, children)
    con.execute("DELETE FROM hist.anime_identity")
    con.execute("INSERT INTO hist.anime_identity(anime_id,bgm_id) "
                "SELECT anime_id,bgm_id FROM main.anime")
    for db in ("main", "hist"):
        for check, expected in (("foreign_key_check", None), ("integrity_check", ("ok",))):
            row = con.execute(f"PRAGMA {db}.{check}").fetchone()
            if row != expected:
                raise sqlite3.IntegrityError(f"{db}.{check}: {row}")


def upgrade_databases(anime_db, index_db, *, renumber=False):
    """对指定文件原地执行一次 SQLite 双库原子事务。"""
    anime, index = (Path(p).resolve(strict=True) for p in (anime_db, index_db))
    if anime.samefile(index):
        raise ValueError("请指定两个不同的数据库")
    with closing(sqlite3.connect(anime.as_uri() + "?mode=rw", uri=True,
                                 isolation_level=None, timeout=30)) as con:
        con.execute("ATTACH DATABASE ? AS hist", (index.as_uri() + "?mode=rw",))
        # WAL 无法保证附加库间的崩溃原子性，切回回滚日志以使用 super-journal。
        modes = {db: con.execute(f"PRAGMA {db}.journal_mode").fetchone()[0]
                 for db in ("main", "hist")}
        try:
            for db in modes:
                if con.execute(f"PRAGMA {db}.wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise sqlite3.OperationalError(f"{db} WAL checkpoint busy")
                if con.execute(f"PRAGMA {db}.journal_mode=DELETE").fetchone()[0] != "delete":
                    raise sqlite3.OperationalError(f"{db} 无法切换回滚日志")
                con.execute(f"PRAGMA {db}.synchronous=FULL")
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("PRAGMA legacy_alter_table=ON")
            with con:
                con.execute("BEGIN IMMEDIATE")
                _migrate(con, renumber)
        finally:
            for db, mode in modes.items():
                if mode != "delete":
                    con.execute(f"PRAGMA {db}.journal_mode={mode}").fetchone()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anime-db", type=Path, default=ANIME_DB)
    parser.add_argument("--index-db", type=Path, default=INDEX_DB)
    parser.add_argument("--in-place", action="store_true")
    parser.add_argument("--renumber", action="store_true")
    args = parser.parse_args(argv)
    paths = (args.anime_db, args.index_db)
    if not args.in_place:
        folder = Path(tempfile.mkdtemp(prefix="anime-upgrade-", dir=args.anime_db.resolve().parent))
        copies = (folder / "anime.db", folder / "heat_index.db")
        for src, dst in zip(paths, copies):
            with closing(sqlite3.connect(ro_uri(src), uri=True)) as source, \
                    closing(sqlite3.connect(dst)) as target:
                source.backup(target)
        paths = copies
    upgrade_databases(*paths, renumber=args.renumber)
    print(*paths, sep="\n")


if __name__ == "__main__":
    main()
