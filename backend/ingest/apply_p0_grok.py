"""导入 2026-12-16 Grok P0 核查结果。默认在内存副本预演，--apply 才备份并写库。"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.lib import db, timeutil

VERIFIED = "2026-12-16"
REPORTS = Path(db.CACHE_DIR) / "reports"
SEQUELS = {216, 275, 850, 1353, 2220, 2334}
POSITIVE = {"announced", "sequel"}
LABEL_FIELDS = {"anime_id", "action", "real_sequel", "sequel_format",
                "real_s2_announce_date", "reason_cn", "evidence_url"}
VOLUME_FIELDS = {"anime_id", "source_volumes", "adapted_volumes", "adapted_complete",
                 "source_hiatus_or_axed", "evidence_url"}


def unique_keys(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError(f"重复 JSON 字段 {key}")
        row[key] = value
    return row


def load_reports(folder=REPORTS):
    def read(kind, expected):
        path = folder / f"grok_p0_{kind}_results.json"
        rows = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
        if not isinstance(rows, list) or len(rows) != expected:
            raise ValueError(f"{path.name} 应为 {expected} 条记录的数组")
        return rows

    return read("labels", 77), read("vols", 109)


def validate_label(row):
    action = row["action"]
    if action not in ("keep", "fix_date", "mark_sequel", "mark_split_cour"):
        raise ValueError("未知 action")
    if type(row["real_sequel"]) is not bool:
        raise ValueError("real_sequel 须为布尔值")
    if not isinstance(row["reason_cn"], str) or not row["reason_cn"].strip():
        raise ValueError("缺少 reason_cn")
    kind = row["sequel_format"]
    if kind is not None and (not isinstance(kind, str) or not kind.strip()):
        raise ValueError("无效 sequel_format")
    if action == "mark_sequel" and (not row["real_sequel"] or not kind):
        raise ValueError("mark_sequel 须确认 real_sequel=true 和 sequel_format")
    day = row["real_s2_announce_date"]
    if action in ("mark_sequel", "fix_date") or day is not None:
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day or day > VERIFIED:
            raise ValueError(f"无效 real_s2_announce_date {day!r}")


def validate_volume(row):
    av, sv = row["adapted_volumes"], row["source_volumes"]
    if av is not None and (type(av) not in (int, float) or not 0 < av <= 50):
        raise ValueError("adapted_volumes 须在 (0, 50] 内")
    if sv is not None and (type(sv) is not int or not 1 <= sv <= 200):
        raise ValueError("source_volumes 须为 1 到 200 的整数")
    for key in ("adapted_complete", "source_hiatus_or_axed"):
        flag = row[key]
        if flag is not None and (type(flag) is not int or flag not in (0, 1)):
            raise ValueError(f"{key} 须为 0、1 或 null")


def validate(rows, fields, check):
    seen = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.keys() != fields:
            raise ValueError(f"第 {index} 条记录字段不匹配，应为 {sorted(fields)}")
        aid = row["anime_id"]
        if type(aid) is not int or not 0 < aid < 2**63 or aid in seen:
            raise ValueError(f"非法或重复 anime_id={aid!r}")
        seen.add(aid)
        try:
            check(row)
            url = row["evidence_url"]
            if row.get("action") == "keep" and url in (None, ""):
                continue
            if not isinstance(url, str) or any(ch.isspace() for ch in url):
                raise ValueError("无效 evidence_url")
            parts = urlsplit(url)
            if parts.scheme not in ("https", "http") or not parts.hostname:
                raise ValueError("无效 evidence_url")
        except ValueError as exc:
            raise ValueError(f"aid={aid} {exc}") from exc


class Importer:
    def __init__(self, con):
        self.con = con
        self.stamp = timeutil.now().isoformat(timespec="seconds")
        self.counts = Counter()
        self.details = []
        self.warnings = []
        self.pending_sources = defaultdict(list)

    def warn(self, aid, message):
        self.warnings.append(f"warning aid={aid} {message}")

    def update(self, table, old, *, touch=False, **values):
        # 表名、列名只来自下方调用点。时间戳不参与差异判断。
        key = "source_id" if table == "source_work" else "anime_id"
        changes = {k: v for k, v in values.items() if old[k] != v}
        if not changes:
            return
        diff = ", ".join(f"{k}={old[k]!r} -> {v!r}" for k, v in changes.items())
        if touch:
            changes["updated_at"] = self.stamp
        columns = ", ".join(f"{k}=?" for k in changes)
        self.con.execute(f"UPDATE {table} SET {columns} WHERE {key}=?",
                         (*changes.values(), old[key]))
        self.counts[table] += 1
        self.details.append(f"{table} {key}={old[key]} {diff}")

    def anime(self, aid):
        row = self.con.execute("""
            SELECT a.anime_id,a.in_kizashi,a.is_split_cour,a.name_jp,a.name_cn,
                   a.adapted_volumes,a.adapted_complete,a.source_hiatus_or_axed,
                   i.source_type,l.status
            FROM anime a LEFT JOIN ip i USING(ip_id) LEFT JOIN sequel_label l USING(anime_id)
            WHERE a.anime_id=?
        """, (aid,)).fetchone()
        if row is None:
            raise ValueError(f"库内无 anime_id={aid}")
        return row

    def label(self, row):
        aid, action = row["anime_id"], row["action"]
        anime = self.anime(aid)
        if action == "mark_sequel" and anime["in_kizashi"] != 1:
            self.details.append(f"skip aid={aid} in_kizashi!=1")
            return
        if action == "mark_split_cour" or (action == "mark_sequel" and aid == 1596):
            self.update("anime", anime, is_split_cour=1)
            if anime["status"] in POSITIVE:
                self.warn(aid, "分割两季，保留已有正例标签，请复核")
            return
        if action == "mark_sequel" and (anime["is_split_cour"] or aid not in SEQUELS):
            self.details.append(f"skip aid={aid} 分割两季或不在续作白名单")
            return

        old = self.con.execute("SELECT * FROM sequel_label WHERE anime_id=?", (aid,)).fetchone()
        if old is None:
            raise ValueError(f"aid={aid} 缺少 sequel_label")
        url = row["evidence_url"]
        if action == "keep":
            if url:
                self.update("sequel_label", old, verified_at=VERIFIED,
                            evidence_url=old["evidence_url"] or url)
            return
        day = row["real_s2_announce_date"]
        values = dict(s2_announce_date=day, evidence_url=url, verified_at=VERIFIED,
                      note=row["reason_cn"])
        if action == "mark_sequel":
            # 1353 于 2023 年官宣，核查日仍未播出。
            status = "announced" if day >= "2025-01-01" or aid == 1353 else "sequel"
            values.update(status=status, announce_kind=row["sequel_format"])
        self.update("sequel_label", old, touch=True, **values)

    def create_source(self, anime, row):
        aid, sv, url = row["anime_id"], row["source_volumes"], row["evidence_url"]
        title = (anime["name_jp"] or "").strip() or (anime["name_cn"] or "").strip()
        if not title:
            raise ValueError(f"aid={aid} 无可用原作标题")
        sid = self.con.execute("""
            INSERT INTO source_work(title,source_type,volumes,evidence_url,verified_at)
            VALUES(?,?,?,?,?)
        """, (title, anime["source_type"], sv, url, VERIFIED)).lastrowid
        self.con.execute("""
            INSERT INTO anime_source(anime_id,source_id,is_primary,evidence_url,verified_at)
            VALUES(?,?,1,?,?)
        """, (aid, sid, url, VERIFIED))
        self.counts.update(["source_work", "anime_source"])
        self.details.append(f"insert source_work + anime_source aid={aid} source_id={sid} "
                            f"title={title!r} volumes={sv}")

    def volume(self, row):
        aid = row["anime_id"]
        anime = self.anime(aid)
        av, sv = row["adapted_volumes"], row["source_volumes"]
        links = self.con.execute("""
            SELECT w.*,s.is_primary FROM anime_source s JOIN source_work w USING(source_id)
            WHERE s.anime_id=?
        """, (aid,)).fetchall()
        primary = [work for work in links if work["is_primary"] == 1]
        if links and len(primary) != 1:
            self.warn(aid, "主原作关联不唯一或缺失，跳过")
            return
        work = primary[0] if primary else None
        old_sv = work["volumes"] if work else None
        old_av = anime["adapted_volumes"]
        replace = av is not None and (old_av is None or 2339 <= aid <= 2425)

        # 同时约束原始输入和实际保留旧值后的组合。
        final_av = av if replace else old_av
        final_sv = old_sv if old_sv is not None else sv
        for adapted, source in ((av, sv), (final_av, final_sv)):
            if adapted is not None and source is not None and adapted > source + 0.5:
                self.warn(aid, f"卷数冲突 adapted_volumes={adapted} > source_volumes={source} + 0.5，跳过")
                return

        if sv is not None and old_sv is None:
            if work is None:
                self.create_source(anime, row)
            else:
                self.pending_sources[work["source_id"]].append((work, row))
        if replace:
            values = {"adapted_volumes": av}
            complete = row["adapted_complete"]
            if complete == 1 and anime["status"] in POSITIVE:
                self.warn(aid, "已有正例，跳过 adapted_complete=1")
            elif complete is not None:
                values["adapted_complete"] = complete
            if row["source_hiatus_or_axed"] is not None:
                values["source_hiatus_or_axed"] = row["source_hiatus_or_axed"]
            self.update("anime", anime, **values)

    def fill_sources(self):
        # 等同一原作下所有 batch_022 修正完成，再按最终进度检查共享原作。
        for sid, candidates in self.pending_sources.items():
            work, row = candidates[0]
            aid, sv = row["anime_id"], row["source_volumes"]
            if any(other["source_volumes"] != sv for _, other in candidates):
                self.warn(aid, f"source_id={sid} 收到不同原作卷数，跳过原作")
                continue
            conflict = self.con.execute("""
                SELECT a.anime_id FROM anime_source s JOIN anime a USING(anime_id)
                WHERE s.source_id=? AND s.is_primary=1 AND a.adapted_volumes>? LIMIT 1
            """, (sid, sv + 0.5)).fetchone()
            if conflict:
                self.warn(aid, f"共享原作与 aid={conflict[0]} 的改编卷数冲突，跳过原作")
                continue
            self.update("source_work", work, volumes=sv, verified_at=VERIFIED,
                        evidence_url=work["evidence_url"] or row["evidence_url"])


def check_database(con):
    integrity = con.execute("PRAGMA integrity_check").fetchone()
    foreign = con.execute("PRAGMA foreign_key_check").fetchone()
    if integrity[0] != "ok" or foreign:
        raise ValueError(f"integrity_check={integrity[0]} foreign_key_check={tuple(foreign) if foreign else []}")


def backup(path):
    folder = path.parent / "backups"
    folder.mkdir(exist_ok=True)
    dest = folder / "anime_v2_pre_p0_grok_20261216.db"
    if dest.exists():
        dest = dest.with_stem(dest.stem + timeutil.now().strftime("_%Y%m%d_%H%M%S_%f"))
    dest.touch(exist_ok=False)
    # 写连接持有 BEGIN IMMEDIATE，独立只读连接备份同一份提交状态。
    with db.read_only(path) as source, closing(sqlite3.connect(dest)) as target:
        source.backup(target)
        check_database(target)
    print(f"backup={dest}", flush=True)
    return dest


def run(path, labels, volumes, *, apply=False):
    validate(labels, LABEL_FIELDS, validate_label)
    validate(volumes, VOLUME_FIELDS, validate_volume)
    path = Path(path).resolve(strict=True)
    uri = path.as_uri() + "?mode=rw" if apply else ":memory:"
    with closing(sqlite3.connect(uri, uri=True)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        if not apply:
            with db.read_only(path) as source:
                source.backup(con)
        if not db.is_v2(con):
            raise ValueError("需要 AniHeat V2 数据库")
        if apply:
            result = tuple(con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
            if result not in ((0, 0, 0), (0, -1, -1)):  # 非 WAL 库没有待刷入的页
                raise RuntimeError(f"WAL checkpoint 失败 {result}")
        importer = Importer(con)
        with con:
            con.execute("BEGIN IMMEDIATE")
            if apply:
                backup(path)
            for row in labels:
                importer.label(row)
            for row in volumes:
                importer.volume(row)
            importer.fill_sources()
            check_database(con)
        try:
            check_database(con)
        except (sqlite3.Error, ValueError) as exc:
            raise RuntimeError(f"事务已提交，提交后校验失败 {exc}") from exc
        for line in importer.details + importer.warnings:
            print(line)
        mode = "apply" if apply else "dry-run"
        print(f"{mode} db={path} labels={len(labels)} vols={len(volumes)} "
              f"changes={con.total_changes} {dict(importer.counts)} warnings={len(importer.warnings)} "
              "integrity_check=ok foreign_key_check=0")
        return con.total_changes


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true", help="备份并提交变更")
    parser.add_argument("--db", type=Path, default=Path(db.ANIME_DB), help="指定已有的 V2 库")
    args = parser.parse_args(argv)
    try:
        run(args.db, *load_reports(), apply=args.apply)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        parser.exit(1, f"error: {exc}\n")
    return 0


if __name__ == "__main__":
    # Windows 重定向到旧代码页时，日文标题、核查说明也应可输出。
    sys.stdout.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
