"""只读迁入 V1 双库。运行 python -m backend.db_v2.migrate_to_v2 --help。"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from .v2_schema import init_v2_db, open_v2

DATA = Path(__file__).resolve().parents[2] / "data"
ONGOING = {
    "海贼王", "航海王", "ワンピース", "onepiece",
    "名侦探柯南", "名探偵コナン", "detectiveconan",
    "蜡笔小新", "クレヨンしんちゃん", "crayonshinchan",
}


def normalize(term):
    text = unicodedata.normalize("NFKC", term).casefold()
    return "".join(c for c in text if not c.isspace()
                   and not unicodedata.category(c).startswith("P"))


def ongoing(*names):
    # 整名匹配，避免把剧场版、特别篇等同 IP 条目一起标记。
    return int(any(normalize(name or "") in ONGOING for name in names))


def columns(db, schema, table):
    return [r["name"] for r in db.execute(f"PRAGMA {schema}.table_info({table})")]


def count(db, table):
    return db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def anime_join(fields):
    # 只在没有 BGM 键值时采用本地 ID，防止把失效的 BGM 键指向另一部动画。
    if "bgm_id" not in fields:
        return "a.anime_id = s.anime_id"
    match = "a.bgm_id = s.bgm_id"
    if "anime_id" in fields:
        match += " OR (s.bgm_id IS NULL AND a.anime_id = s.anime_id)"
    return match


def copy_table(db, schema, table):
    """按目标列白名单复制。源表缺少的可选列使用新表默认值。"""
    fields = columns(db, schema, table)
    target = columns(db, "main", table)
    values = {k: f"s.{k}" for k in target if k in fields}
    joins = []
    if table == "anime":
        values.setdefault("anime_id", "s.bgm_id")
        names = [values[k] for k in ("name_cn", "name_jp", "name_en") if k in values]
        detect = f"ongoing({', '.join(names)})"
        values["is_ongoing"] = f"coalesce(s.is_ongoing, {detect})" if "is_ongoing" in fields else detect
        if "is_split_cour" in fields:
            values["is_split_cour"] = "coalesce(s.is_split_cour, 0)"
    elif "anime_id" in target:
        joins.append("JOIN main.anime a ON " + anime_join(fields))
        values["anime_id"] = "a.anime_id"

    if table == "sequel_label" and "sequel_bgm_id" in fields:
        joins.append("LEFT JOIN main.anime sequel ON sequel.bgm_id = s.sequel_bgm_id")
        values["sequel_anime_id"] = "sequel.anime_id"
    if table == "anime_producer":
        joins.append("JOIN main.producer p ON p.producer_id = s.producer_id")
    if table in ("anime_source", "source_snapshot"):
        joins.append("JOIN main.source_work w ON w.source_id = s.source_id")
    if table == "ip_metric_snapshot":
        joins.append("JOIN main.ip i ON i.ip_id = s.ip_id")
    if table == "curve_snapshot" and "ip_id" in fields:
        joins.append("LEFT JOIN main.ip i ON i.ip_id = s.ip_id")
        values["ip_id"] = "i.ip_id"

    db.execute(f"INSERT INTO main.{table} ({', '.join(values)}) "
               f"SELECT {', '.join(values.values())} FROM {schema}.{table} s "
               + " ".join(joins))


def copy_aliases(db):
    total = 0
    for row in db.execute("SELECT ip_id, aliases, updated_at FROM fact.ip ORDER BY ip_id"):
        aliases = json.loads(row["aliases"] or "[]")
        if not isinstance(aliases, list):
            raise ValueError(f"ip.aliases 应为数组，ip_id={row['ip_id']}")
        total += len(aliases)
        for term in aliases:
            if not isinstance(term, str) or not (norm := normalize(term)):
                continue
            db.execute("""
                INSERT INTO alias(entity_type, entity_id, term, term_norm, origin, updated_at)
                VALUES ('ip', ?, ?, ?, 'v1_ref', ?)
                ON CONFLICT(entity_type, entity_id, term_norm, verdict) DO NOTHING
            """, (row["ip_id"], term, norm, row["updated_at"]))
    return total


def copy_boards(db):
    # V1 没有半衰期字段，按项目季榜默认值记录，不重算历史分数。
    db.execute("""
        INSERT INTO ranking_run(run_id, season, period_type, period_key, as_of, half_days,
                                algorithm_version, stats_json, is_current, status,
                                created_at, source_board_id)
        SELECT board_id, season, 'seasonal', season, captured_at, 90.0, 'heat-v1',
               json_object('anime_count', anime_count, 'male_count', male_count,
                           'female_count', female_count, 'source_hash', source_hash,
                           'source_file', source_file),
               is_current, 'frozen', indexed_at, board_id
        FROM hist.season_board
    """)
    for table in ("season_anime_rank", "season_char_rank"):
        character = table == "season_char_rank"
        kind = "'char_' || lower(s.gender)" if character else "'anime'"
        title = "s.char_raw" if character else "s.title_raw"
        identity = "'v1_char:' || s.char_id" if character else "CAST(a.anime_id AS TEXT)"
        match = anime_join(columns(db, "hist", table))
        # 同榜重复 ID 仅第一项使用原标识，其余按 V1 主键中的名次保留。
        db.execute(f"""
            WITH entries AS (
                SELECT s.board_id, {kind} AS kind, {identity} AS entity,
                       a.anime_id, coalesce(i.ip_id, a.ip_id) AS ip_id, {title} AS title,
                       s.rank, s.score, s.season_pct, s.match_status,
                       row_number() OVER (
                           PARTITION BY s.board_id, {kind}, {identity} ORDER BY s.rank
                       ) AS occurrence
                FROM hist.{table} s
                LEFT JOIN main.anime a ON {match}
                LEFT JOIN main.ip i ON i.ip_id = s.ip_id
            )
            INSERT INTO ranking_entry(run_id, entity_type, entity_id, anime_id, ip_id,
                                      title, rank, score, season_pct, flags_json)
            SELECT board_id, kind,
                   CASE WHEN occurrence = 1 AND entity IS NOT NULL THEN entity
                        ELSE 'v1_raw:' || rank END,
                   anime_id, ip_id, title, rank, score, season_pct, json_array(match_status)
            FROM entries
        """)


def transfer(db):
    db.create_function("ongoing", -1, ongoing, deterministic=True)
    db.execute("BEGIN")
    report = []
    for schema, tables in (
        ("fact", ("ip", "anime", "producer", "anime_producer", "source_work",
                  "anime_source", "sequel_label")),
        ("hist", ("video_pool", "anime_metric_snapshot", "ip_metric_snapshot",
                  "source_snapshot", "curve_snapshot")),
    ):
        for table in tables:
            source = f"{schema}.{table}"
            if table == "video_pool" and not columns(db, schema, table):
                # 早期热度库尚未初始化视频池。
                report.append((table, 0, 0, "源表不存在"))
                continue
            before = count(db, source)
            copy_table(db, schema, table)
            after = count(db, f"main.{table}")
            report.append((table, before, after, f"孤儿跳过 {before - after}"))

    aliases = copy_aliases(db)
    report.append(("ip.aliases -> alias", aliases, count(db, "alias"), "规范化去重并过滤空值"))
    for table in ("character", "appearance", "deleted_link"):
        before = count(db, f"fact.{table}") if columns(db, "fact", table) else 0
        report.append((table, before, 0, "按要求不迁移"))
    copy_boards(db)
    for source, target in (
        ("season_board", "ranking_run"),
        ("season_anime_rank", "ranking_entry WHERE entity_type='anime'"),
        ("season_char_rank", "ranking_entry WHERE entity_type IN ('char_m','char_f')"),
    ):
        before, after = count(db, f"hist.{source}"), count(db, target)
        if before != after:
            raise ValueError(f"{source} 历史榜行数不一致 {before} -> {after}")
        report.append((f"{source} -> {target.split()[0]}", before, after, ""))
    for table in ("char_screen", "ranking_top_video"):
        report.append((table, 0, count(db, table), "预留"))
    return report


def check(db):
    errors = db.execute("PRAGMA main.foreign_key_check").fetchmany(5)
    if errors:
        raise ValueError(f"foreign_key_check 失败 {[tuple(r) for r in errors]}")
    result = [r[0] for r in db.execute("PRAGMA main.integrity_check")]
    if result != ["ok"]:
        raise ValueError(f"integrity_check 失败 {result[:5]}")


def migrate(anime_db=DATA / "anime.db", index_db=DATA / "heat_index.db",
            out=DATA / "anime_v2.db", *, overwrite=False):
    sources = [Path(p).resolve(strict=True) for p in (anime_db, index_db)]
    out = Path(out).absolute()
    protected = {*sources, DATA / "anime.db", DATA / "heat_index.db"}
    for path in protected:
        if out.resolve() in {Path(str(path) + ext) for ext in ("", "-wal", "-shm", "-journal")}:
            raise ValueError("输出不能指向源库或源库日志")
    if out.is_symlink() or (out.exists() and any(out.samefile(p) for p in sources)):
        raise ValueError("输出不能指向源库或符号链接")
    if out.exists() and not overwrite:
        raise FileExistsError(f"{out} 已存在，覆盖需指定 --overwrite")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".migrate-") as temp:
        stage = Path(temp) / "anime_v2.db"
        init_v2_db(stage)
        with open_v2(stage) as db:
            for schema, path in zip(("fact", "hist"), sources):
                db.execute(f"ATTACH DATABASE ? AS {schema}", (path.as_uri() + "?mode=ro",))
            report = transfer(db)
            db.commit()
            check(db)
        # 最后一个连接关闭后 WAL 已并回主文件。发布前防止旧日志被新库误用。
        if any(Path(str(out) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise FileExistsError(f"输出库存在日志或共享内存，请先关闭连接并检查 {out}")
        if overwrite:
            os.replace(stage, out)
        else:
            os.link(stage, out)  # 原子创建，避免并发覆盖

    print(f"{'V1 -> V2':<40} {'V1':>9} {'V2':>9}  说明")
    for name, before, after, note in report:
        print(f"{name:<40} {before:>9} {after:>9}  {note}")
    print(f"foreign_key_check: OK  integrity_check: OK\n已生成 {out}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anime-db", type=Path, default=DATA / "anime.db")
    parser.add_argument("--index-db", type=Path, default=DATA / "heat_index.db")
    parser.add_argument("--out", type=Path, default=DATA / "anime_v2.db")
    parser.add_argument("--overwrite", action="store_true", help="校验成功后替换已有输出库")
    args = parser.parse_args()
    try:
        migrate(args.anime_db, args.index_db, args.out, overwrite=args.overwrite)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
