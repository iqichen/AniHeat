"""一次性影子迁移。源库仅以 mode=ro 打开，目标必须是新文件。"""
from __future__ import annotations

import argparse
import json
import os
from contextlib import ExitStack
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.heat_index.schema import DEFAULT_INDEX_DB
from backend.lib import db, timeutil
from .schema import (ANIME_DB, INDEX_DB, columns, connection, open_anime,
                     open_compat_ro, open_index, quote)

RULES = {"tuning": "tuning.json", "settled": "settled.json", "ip_order": "ip_order_lists.json"}
KEYS = {
    "ip": "ip_id", "anime": "bgm_id", "character": "bgm_char_id",
    "appearance": "bgm_char_id,bgm_id", "deleted_link": "bgm_char_id,bgm_id",
    "model_train": "bgm_id",
}
HISTORY = {
    "season_board": "board_id", "season_anime_rank": "board_id,rank",
    "season_char_rank": "board_id,gender,rank", "curve_snapshot": "as_of,model_version,bgm_id",
}
BGMS = ("bgm_score", "bgm_votes")
MALS = ("mal_score", "mal_members")
IP_METRICS = ("bili_heat", "pixiv_illusts")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _insert(con, table, values):
    names = ",".join(map(quote, values))
    params = ",".join("?" for _ in values)
    con.execute(f"INSERT INTO {quote(table)} ({names}) VALUES ({params})", tuple(values.values()))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"规则 JSON 重复键 {key!r}")
        result[key] = value
    return result


def export_rules(con, namespace):
    """按原顺序导出当前版本的 JSON 对象，包括顶层说明。"""
    return {k: json.loads(v) for k, v in con.execute(
        "SELECT rule_key,payload FROM rule_entry WHERE namespace=? AND is_current=1 "
        "ORDER BY sort_order,rule_key", (namespace,))}


def _payloads(raw, doc):
    """完整解析并检查重复键后，保留各段原始文本、转义和数值精度。"""
    decoder = json.JSONDecoder()
    pos = raw.index("{") + 1
    for key in doc:
        while raw[pos] in " \r\n\t,":
            pos += 1
        _, end = decoder.raw_decode(raw, pos)
        pos = raw.index(":", end) + 1
        while raw[pos] in " \r\n\t":
            pos += 1
        _, end = decoder.raw_decode(raw, pos)
        yield key, raw[pos:end]
        pos = end


def _rules(con, folder, stamp):
    for ns, filename in RULES.items():
        raw = (folder / filename).read_bytes().decode("utf-8-sig")
        doc = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(doc, dict):
            raise ValueError(f"{filename} 顶层应为对象")
        for pos, (key, payload) in enumerate(_payloads(raw, doc)):
            value = doc[key]
            desc = value.get("说明") if isinstance(value, dict) else None
            if desc is not None and not isinstance(desc, str):
                desc = _json(desc)
            con.execute("""INSERT INTO rule_entry
                (namespace,rule_key,revision,payload,description,sort_order,updated_at,updated_by)
                VALUES (?,?,1,?,?,?,?, 'migration')""", (ns, key, payload, desc, pos, stamp))
        if _json(export_rules(con, ns)) != _json(doc):
            raise ValueError(f"{filename} 导出不一致")
        print(f"[规则] {filename} {len(doc)} 段，顺序及内容一致")


def _snapshot(hist, table, owner, source, fields, row, stamp):
    # 零值是观测值；全部缺失时没有观测。
    if all(row.get(k) is None for k in fields):
        return
    is_ip = owner == "ip_id"
    captured = (row.get("heat_updated_at") if is_ip else None) or row.get("updated_at") or stamp
    data = {owner: row[owner], "source": source, "captured_at": captured,
            "quality": "legacy", "batch_id": stamp}
    data.update({k: row.get(k) for k in fields})
    if is_ip:
        data["pixiv_query"] = row.get("pixiv_query")
    _insert(hist, table, data)


def _remember(dst, table, key, names, extras):
    if extras or table == "model_train":
        values = {str(i): extras[k] for i, k in enumerate(names) if k in extras}
        dst.execute("INSERT INTO legacy_row VALUES (?,?,?)", (table, key, _json(values)))


def _normalize(con, data):
    for name in ("tags", "streaming", "aliases"):
        value = data.get(name)
        if value is None:
            if name == "aliases" and name in data:
                data[name] = "[]"
        elif not con.execute("SELECT json_valid(?)", (value,)).fetchone()[0]:
            data[name] = _json(value)
    if data.get("episodes") is not None and int(data["episodes"] or 0) <= 0:
        data["episodes"] = None
    if data.get("anime_drive") not in (None, "C", "B", "A", "S", "SS"):
        data["anime_drive"] = None


def _entities(src, dst, hist, stamp):
    layout = {}
    for table in KEYS:
        names = columns(src, table)
        if not names:
            raise ValueError(f"源库缺表 {table}")
        layout[table] = names
        dst.execute("INSERT INTO legacy_layout VALUES (?,?)", (table, _json(names)))

    label_fields = columns(dst, "sequel_label")
    for table, key in KEYS.items():
        if table == "model_train":
            continue
        target = columns(dst, table)
        for record in src.execute(f"SELECT * FROM {table}"):
            old = dict(record)
            data = {k: old[k] for k in target if k in old}
            if "updated_at" in target:
                data["updated_at"] = old.get("updated_at") or stamp
            moved = ()
            if table == "ip":
                moved = IP_METRICS
                _snapshot(hist, "ip_metric_snapshot", "ip_id", "legacy", moved, old, stamp)
            if table == "anime":
                moved = BGMS
                _snapshot(hist, "anime_metric_snapshot", "bgm_id", "bgm", moved, old, stamp)
                train = src.execute("SELECT * FROM model_train WHERE bgm_id=?", (old["bgm_id"],)).fetchone()
                if train:
                    training = dict(train)
                    for k in target:
                        if data.get(k) is None and k in training:
                            data[k] = training[k]
                    ip = dst.execute("SELECT source_type FROM ip WHERE ip_id=?", (data["ip_id"],)).fetchone()
                    source_type = old.get("source_type") or training.get("source_type")
                    if source_type is not None and ip and source_type != ip[0]:
                        data["source_type_override"] = data.get("source_type_override") or source_type
            _normalize(dst, data)
            _insert(dst, table, data)
            extras = {k: v for k, v in old.items() if k not in moved and (k not in data or data[k] != v)}
            ids = [old[k] for k in key.split(",")]
            _remember(dst, table, str(ids[0]) if len(ids) == 1 else _json(ids), layout[table], extras)

    conflicts = 0
    for record in src.execute("SELECT * FROM model_train"):
        row = dict(record)
        bid = row["bgm_id"]
        master = src.execute("SELECT * FROM anime WHERE bgm_id=?", (bid,)).fetchone()
        if master is None:
            raise ValueError(f"model_train.bgm_id={bid} 缺少 anime 主记录")
        master = dict(master)
        fact = dict(dst.execute("SELECT * FROM anime WHERE bgm_id=?", (bid,)).fetchone())
        ip = dict(src.execute("SELECT * FROM ip WHERE ip_id=?", (fact["ip_id"],)).fetchone())
        _snapshot(hist, "anime_metric_snapshot", "bgm_id", "mal", MALS, row, stamp)
        label = {k: row[k] for k in label_fields if k in row}
        if label.get("status") is not None:
            label["updated_at"] = label.get("updated_at") or stamp
            _insert(dst, "sequel_label", label)
        else:
            label = {}
        # 主表非空优先。IP 热度可能因训练时间不同而与当前值不同。
        chosen = {**fact, **{k: label.get(k) for k in label_fields if k != "bgm_id"},
                  **{k: master.get(k) for k in BGMS},
                  **{k: row.get(k) for k in MALS}, **{k: ip.get(k) for k in IP_METRICS}}
        chosen["source_type"] = (fact["source_type_override"] if fact["source_type_override"] is not None
                                 else ip.get("source_type"))
        extras = {}
        for k, value in row.items():
            if k not in chosen or value != chosen[k]:
                extras[k] = value
            origin = master if k in master else ip if k in (*IP_METRICS, "source_type") else {}
            if k in origin and origin[k] != value:
                pick = chosen.get(k, origin[k])
                resolution = "master" if pick == origin[k] else "training" if pick == value else "normalized"
                dst.execute("""INSERT INTO migration_conflict
                    (entity_key,field_name,value_master,value_training,chosen_value,resolution,resolved_at)
                    VALUES (?,?,?,?,?,?,?)""", (str(bid), k, origin[k], value, pick, resolution, stamp))
                conflicts += 1
        _remember(dst, "model_train", str(bid), layout["model_train"], extras)
    if dst.execute("SELECT count(*) FROM migration_conflict").fetchone()[0] != conflicts:
        raise ValueError("冲突审计条数不一致")
    print(f"[冲突] {conflicts} 项，原值及选择结果已记录")


def _history(src, dst):
    for table in HISTORY:
        names = columns(src, table)
        if not set(names).issubset(columns(dst, table)):
            raise ValueError(f"{table} 源表与目标字段不一致")
        dst.executemany(f"INSERT INTO {table} ({','.join(map(quote, names))}) "
                        f"VALUES ({','.join('?' for _ in names)})", src.execute(f"SELECT * FROM {table}"))


def _compare(table, left, right, names):
    counts = [0] * len(names)
    total = 0
    for total, (a, b) in enumerate(zip_longest(left, right), 1):
        if a is None or b is None:
            raise ValueError(f"{table} 行数不一致，第 {total} 行")
        if tuple(a) != tuple(b):
            bad = [k for k, x, y in zip(names, a, b) if x != y]
            raise ValueError(f"{table} 第 {total} 行不一致 {bad}，源键 {a[0]!r}，目标键 {b[0]!r}")
        if table == "model_train":
            for i, value in enumerate(b):
                counts[i] += value is not None
    print(f"[对账] {table} {total} 行，主键集合及核对字段一致")
    if table == "model_train":
        print("[非空] " + " ".join(f"{k}={v}" for k, v in zip(names, counts)))


def _check_entity(src, dst, table, key):
    """按 v1 列序还原，包含被约束规范化的值及 v2 不再直接存储的列。"""
    names = columns(src, table)
    view = table + "_compat" if table in ("ip", "anime") else table
    if len(key.split(",")) == 1:
        join_key = f"CAST(t.{key} AS TEXT)"
    else:
        join_key = "json_array(t.bgm_char_id,t.bgm_id)"
    sql = (f"SELECT t.*,r.extras FROM {view} t LEFT JOIN legacy_row r "
           f"ON r.entity=? AND r.entity_key={join_key} ORDER BY {key}")

    def restored():
        for record in dst.execute(sql, (table,)):
            extras = json.loads(record[-1]) if record[-1] else {}
            yield tuple(extras[str(i)] if str(i) in extras else record[k]
                        for i, k in enumerate(names))

    _compare(table, src.execute(f"SELECT * FROM {table} ORDER BY {key}"), restored(), names)


def _check_metrics(src, hist, table, key, fields, source, stamp):
    def expected():
        for record in src.execute(f"SELECT * FROM {table} ORDER BY {key}"):
            row = dict(record)
            values = [row.get(k) for k in fields]
            if any(v is not None for v in values):
                heat = row.get("heat_updated_at") if table == "ip" else None
                yield (row[key], heat or row.get("updated_at") or stamp, *values, "legacy", stamp)
    target = "ip_metric_snapshot" if table == "ip" else "anime_metric_snapshot"
    select = [key, "captured_at", *fields, "quality", "batch_id"]
    result = hist.execute(f"SELECT {','.join(select)} FROM {target} WHERE source=? ORDER BY {key}", (source,))
    _compare(f"{target}/{source}", expected(), result, select)


def _verify(src, old_hist, anime_path, index_path, stamp):
    with open_compat_ro(anime_path, index_path) as dst, connection(index_path, readonly=True) as hist:
        for name, con in (("anime_v2", dst), ("heat_index_v2", hist)):
            violation = con.execute("PRAGMA main.foreign_key_check").fetchone()
            if violation:
                raise ValueError(f"{name} 外键异常 {tuple(violation)}")
            result = [r[0] for r in con.execute("PRAGMA main.integrity_check")]
            if result != ["ok"]:
                raise ValueError(f"{name} integrity_check {result}")
            print(f"[完整性] {name} foreign_key_check / integrity_check OK")
        for table, key in KEYS.items():
            if table == "model_train":
                if columns(src, table) != columns(dst, table):
                    raise ValueError("model_train 列名或列序不一致")
                sql = "SELECT * FROM model_train ORDER BY bgm_id"
                _compare(table, src.execute(sql), dst.execute(sql), columns(src, table))
            else:
                _check_entity(src, dst, table, key)
        if "status" in columns(src, "model_train"):
            _compare("sequel_label",
                     src.execute("SELECT bgm_id,status FROM model_train WHERE status IS NOT NULL ORDER BY bgm_id"),
                     dst.execute("SELECT bgm_id,status FROM sequel_label ORDER BY bgm_id"),
                     ("bgm_id", "status"))
        for table, key in HISTORY.items():
            names = columns(old_hist, table)
            sql = f"SELECT {','.join(map(quote, names))} FROM {table} ORDER BY {key}"
            _compare(table, old_hist.execute(sql), hist.execute(sql), names)
        _check_metrics(src, hist, "ip", "ip_id", IP_METRICS, "legacy", stamp)
        _check_metrics(src, hist, "anime", "bgm_id", BGMS, "bgm", stamp)
        _check_metrics(src, hist, "model_train", "bgm_id", MALS, "mal", stamp)


def migrate(src_anime=db.ANIME_DB, src_index=DEFAULT_INDEX_DB,
            dst_anime=ANIME_DB, dst_index=INDEX_DB, *, rules_dir=None):
    """规则默认与源 anime.db 同目录。仅发布完整通过对账的新库。"""
    src_anime, src_index, dst_anime, dst_index = (
        Path(p).resolve() for p in (src_anime, src_index, dst_anime, dst_index))
    folder = Path(rules_dir) if rules_dir is not None else src_anime.parent
    targets = (dst_anime, dst_index)
    if dst_anime == dst_index:
        raise ValueError("两个目标库不能同名")
    suffixes = ("", "-wal", "-shm", "-journal")
    protected = {Path(str(p) + suffix) for p in (src_anime, src_index) for suffix in suffixes}
    for path in targets:
        files = {Path(str(path) + suffix) for suffix in suffixes}
        if files & protected or any(p.exists() for p in files):
            raise FileExistsError(f"拒绝覆盖数据库或关联文件 {path}")
        protected.update(files)
    stamp = timeutil.iso()
    with ExitStack() as stack:
        src = stack.enter_context(connection(src_anime, readonly=True))
        old_hist = stack.enter_context(connection(src_index, readonly=True))
        for con in (src, old_hist):
            con.execute("BEGIN")
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        staged = []
        for target in targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = stack.enter_context(TemporaryDirectory(dir=target.parent, prefix=".aniheat-"))
            staged.append(Path(tmp) / target.name)
        with open_anime(staged[0]) as dst, open_index(staged[1]) as hist:
            _rules(dst, folder, stamp)
            _entities(src, dst, hist, stamp)
            _history(old_hist, hist)
        _verify(src, old_hist, *staged, stamp)
        # 连接全部关闭后 WAL 已回写。硬链接在目标已存在时原子失败。
        for path in staged:
            wal = Path(str(path) + "-wal")
            if wal.exists() and wal.stat().st_size:
                raise RuntimeError(f"仍有未回写 WAL {wal}")
        os.link(staged[0], dst_anime)
        try:
            os.link(staged[1], dst_index)
        except BaseException:
            if dst_anime.samefile(staged[0]):
                dst_anime.unlink()
            raise
    print(f"[完成] {dst_anime} 和 {dst_index}")
    return targets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src-anime", default=db.ANIME_DB)
    parser.add_argument("--src-index", default=DEFAULT_INDEX_DB)
    parser.add_argument("--dst-anime", default=ANIME_DB)
    parser.add_argument("--dst-index", default=INDEX_DB)
    parser.add_argument("--rules-dir", help="默认在源 anime.db 同目录读取三份规则")
    migrate(**vars(parser.parse_args()))


if __name__ == "__main__":
    main()
