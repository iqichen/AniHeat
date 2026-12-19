"""生成独立的迁移快照，不复制管理员口令、访问记录或代理配置。"""
import argparse
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3

from backend.lib import db, timeutil
from anidb import CATALOG, HEAT, ECHO


def snapshot(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    for source in (CATALOG, CATALOG.with_name("covers.db"), HEAT, ECHO):
        name = source.name
        with db.read_only(source) as src, closing(sqlite3.connect(folder / name)) as dst:
            src.backup(dst, pages=1024)
            dst.execute("PRAGMA journal_mode=DELETE")
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError(f"{name} 完整性检查失败")
            if dst.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError(f"{name} 外键检查失败")
            if source == CATALOG and not db.is_v2(dst):
                raise ValueError("资料版本不匹配")
            if source == ECHO and not dst.execute("SELECT 1 FROM curve_detail LIMIT 1").fetchone():
                raise ValueError("缺少预测详情")
            if source == HEAT:
                if dst.execute("""SELECT 1 FROM ranking_run WHERE is_current=1
                    AND json_type(stats_json,'$.simulated_week') IS NOT NULL LIMIT 1""").fetchone():
                    raise ValueError("当前榜单包含模拟数据")
            if name == "covers.db":
                dst.execute("SELECT count(*) FROM cover_asset").fetchone()
    for source in (db.SETTLED_JSON, db.TUNING_JSON, Path(db.DATA_DIR) / "ip_order_lists.json"):
        shutil.copyfile(source, folder / Path(source).name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(db.CACHE_DIR) / ("snapshot-" + timeutil.stamp()))
    args = parser.parse_args()
    snapshot(args.out)
    print("快照已验证", args.out.resolve())


if __name__ == "__main__":
    main()
