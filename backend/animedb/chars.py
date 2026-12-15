"""角色库维护：加角色、挂/摘出场、改官名、增删别名、删角色、查看。代替手写 SQL。

库表：character（bgm_char_id、ip_id、name_jp、name_cn、gender、aliases、updated_at）、
appearance（bgm_char_id、bgm_id、role）、deleted_link（删除记录，见下）。跑榜角色池只读 appearance 里的主角/配角（rank.names_db.lead_cast）。

删除记录 deleted_link（bgm_char_id、bgm_id、reason、created_at）：delete / unlink 自动记，bgm_id=0 表示整个角色删了。
import-leads 不会挂回记录里的角色/出场；link、add 手动挂时会清掉对应记录（人工决定优先）。

- 写操作前自动备份 anime.db 到 data/backups/（只留最新 5 份；连着跑多条命令时设同一个 FJ_BACKUP_BATCH，整批只备份一次）；加 --dry-run 只打印要改什么，不备份不写库。
- 不造数据：Bangumi 没给的值（中文名、性别）必须用参数显式给，否则报错退出。
- updated_at 用北京时间（…+08:00）。测试时用 FJ_ANIME_DB 指向库副本。

用法（python3 -m backend.animedb.chars <子命令> -h 看每条的参数）：
  show --char 59728                     看一个角色（含出场）
  show --anime 159335                   看一部番挂的角色
  add 59728 --anime 159335 [--role 配角] [--name-cn 风间] [--alias 风间彻 ...] [--ip bgm:159335] [--gender male]
                                        从 Bangumi（先读 cache/bgm_api/character/）建角色；--role 给了就顺手挂出场
  add 900000001 --manual --name-cn 无根生 --gender male --anime 507819 --role 配角
                                        Bangumi 没页面、B站有实打实热度的角色手工建（id ≥ 900000000）
  import-leads 354190 ... [--existing-only]
                                        按 Bangumi 挂主角：只补没挂的，已挂的不动，删除记录里的跳过；
                                        新角色从 Bangumi 建（--existing-only 只挂已在库的角色）；add_entries --yes 自动调
  link 59728 159335 195185 ... --role 配角   挂出场（可一次多部；已挂则改身份）
  unlink 59728 159335 ...               摘出场（可一次多部）
  rename 59728 风间 [--keep-old]   改官名，旧名默认不留；--keep-old 才进别名
  alias-add 59728 风间彻 ...             加别名
  alias-rm 59728 风间彻 ...              删别名
  delete 59728 ...                      删角色，连同全部出场（可一次多个）

每次调用整批校验通过后只备份一次再写；任何一条出错整批不写。
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from backend.animedb.bgm_common import API, Bgm, backup, connect, now_iso

ROLES = ("主角", "配角", "客串", "闲角")
GENDERS = ("male", "female")
MANUAL_CID_MIN = 900_000_000   # 手工角色（Bangumi 没页面）的 id 号段


class Abort(Exception):
    pass


def _aliases(raw) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [str(raw).strip()] if str(raw).strip() else []
    if isinstance(data, str):
        data = [data]
    return [str(a).strip() for a in data if str(a).strip()]


def _dump(aliases: list[str]) -> str | None:
    return json.dumps(aliases, ensure_ascii=False, separators=(",", ":")) if aliases else None


def _char(con, cid: int):
    row = con.execute("select * from character where bgm_char_id=?", (cid,)).fetchone()
    if not row:
        raise Abort(f"库里没有角色 {cid}")
    return row


def _anime(con, bid: int):
    row = con.execute("select bgm_id, ip_id, name_cn, name_jp from anime where bgm_id=?", (bid,)).fetchone()
    if not row:
        raise Abort(f"库里没有番剧 {bid}")
    return row


def _bgm_character(cid: int) -> dict:
    """Bangumi 角色：{name_jp, name_cn, gender}。取不到的值为 None。"""
    data = Bgm().get("character", cid, f"{API}/characters/{cid}")
    if not data:
        raise Abort(f"Bangumi 上没有角色 {cid}")
    name_cn = None
    for item in data.get("infobox") or []:
        if item.get("key") == "简体中文名" and isinstance(item.get("value"), str) and item["value"].strip():
            name_cn = item["value"].strip()
            break
    gender = data.get("gender") if data.get("gender") in GENDERS else None
    return {"name_jp": (data.get("name") or "").strip() or None, "name_cn": name_cn, "gender": gender}


def _fmt_char(con, row) -> list[str]:
    out = [f"{row['bgm_char_id']}  {row['name_cn'] or ''}（{row['name_jp'] or ''}） {row['gender'] or '未标性别'}  "
           f"IP={row['ip_id']}  别名={_aliases(row['aliases'])}  更新={row['updated_at']}"]
    for bid, role, title in con.execute(
            "select a.bgm_id, a.role, n.name_cn from appearance a left join anime n using(bgm_id) "
            "where a.bgm_char_id=? order by n.start_date", (row["bgm_char_id"],)):
        out.append(f"  出场 {bid} {title or '（库里没有这部番）'}：{role}")
    return out


def cmd_show(con, a) -> list[str]:
    if a.char:
        return _fmt_char(con, _char(con, a.char))
    an = _anime(con, a.anime)
    out = [f"{an['bgm_id']} {an['name_cn'] or an['name_jp']}  IP={an['ip_id']}"]
    for r in con.execute("select c.bgm_char_id, c.name_cn, c.name_jp, c.gender, c.aliases, a.role from appearance a "
                         "left join character c using(bgm_char_id) where a.bgm_id=? order by a.role, c.bgm_char_id",
                         (a.anime,)):
        out.append(f"  {r['role']} {r['bgm_char_id']} {r['name_cn'] or r['name_jp'] or '（库里没有这个角色）'} "
                   f"{r['gender'] or '未标性别'} 别名={_aliases(r['aliases'])}")
    return out


def cmd_add(con, a) -> list[str]:
    if con.execute("select 1 from character where bgm_char_id=?", (a.cid,)).fetchone():
        raise Abort(f"角色 {a.cid} 已在库里，用 rename / alias-add / link 改")
    an = _anime(con, a.anime) if a.anime else None
    ip = a.ip or (an["ip_id"] if an else None)
    if not ip:
        raise Abort("没有 IP：给 --anime（取那部番的 ip_id）或 --ip")
    if not con.execute("select 1 from ip where ip_id=?", (ip,)).fetchone():
        raise Abort(f"库里没有 IP {ip}")
    if a.role and not an:
        raise Abort("--role 要和 --anime 一起给")
    if a.manual:
        # Bangumi 没页面但 B站有实打实热度的角色手工建：id 用 MANUAL_CID_MIN 起的号段，官名、性别必须给
        if a.cid < MANUAL_CID_MIN:
            raise Abort(f"--manual 的 id 要 ≥ {MANUAL_CID_MIN}（和 Bangumi 角色 id 分开）")
        if not (a.name_cn and a.gender):
            raise Abort("--manual 必须给 --name-cn 和 --gender")
        bgm = {"name_jp": None, "name_cn": None, "gender": None}
    else:
        bgm = _bgm_character(a.cid)
    name_cn = a.name_cn or bgm["name_cn"]
    gender = a.gender or bgm["gender"]
    if not name_cn:
        raise Abort(f"Bangumi 没有 {a.cid} 的中文名（日文名 {bgm['name_jp']}），请用 --name-cn 给")
    if not gender:
        raise Abort(f"Bangumi 没标 {a.cid} 的性别，请用 --gender male/female 给")
    aliases = [x for x in dict.fromkeys(s.strip() for s in a.alias or []) if x and x != name_cn]
    if a.name_cn and bgm["name_cn"] and bgm["name_cn"] != a.name_cn and a.keep_bgm_name:
        aliases.append(bgm["name_cn"])
    aliases = list(dict.fromkeys(aliases))
    con.execute("insert into character(bgm_char_id, ip_id, name_jp, name_cn, gender, aliases, updated_at) "
                "values(?,?,?,?,?,?,?)", (a.cid, ip, bgm["name_jp"], name_cn, gender, _dump(aliases), now_iso()))
    out = [f"新增角色 {a.cid} {name_cn}（{bgm['name_jp']}） {gender} IP={ip} 别名={aliases}"]
    if a.role:
        clear_deleted(con, a.cid, a.anime)
        con.execute("insert into appearance(bgm_char_id, bgm_id, role) values(?,?,?)", (a.cid, a.anime, a.role))
        out.append(f"挂出场 {a.anime} {an['name_cn']}：{a.role}")
    return out


_KANA = re.compile(r"[\u3040-\u30ff]")


DELETED_DDL = ("create table if not exists deleted_link(bgm_char_id integer not null, bgm_id integer not null, "
               "reason text, created_at text, primary key(bgm_char_id, bgm_id))")


def ensure_deleted_table(con) -> None:
    con.execute(DELETED_DDL)


def record_deleted(con, cid: int, bid: int, reason: str) -> None:
    """记删除：bid=0 表示整个角色。import-leads 以后不会挂回。"""
    ensure_deleted_table(con)
    con.execute("insert or replace into deleted_link(bgm_char_id, bgm_id, reason, created_at) values(?,?,?,?)",
                (cid, bid, reason, now_iso()))


def clear_deleted(con, cid: int, bid: int) -> None:
    """手动 link / add 时清掉这一对和整角色的删除记录。"""
    ensure_deleted_table(con)
    con.execute("delete from deleted_link where bgm_char_id=? and bgm_id in (?, 0)", (cid, bid))


def is_deleted(con, cid: int, bid: int) -> bool:
    ensure_deleted_table(con)
    return con.execute("select 1 from deleted_link where bgm_char_id=? and bgm_id in (?, 0)", (cid, bid)).fetchone() is not None


def import_leads(con, bids, existing_only: bool = False) -> list[str]:
    """按 Bangumi 只挂标「主角」的角色：配角不挂。
    已有出场的番也照样补：只补没挂的主角，已挂的（任何身份）不动；删除记录（deleted_link）里的不挂回。
    已在库的角色直接挂主角；新角色从 Bangumi 建（Bangumi 没中文名、但主名不含假名的——国产游戏常见——主名就是中文名），
    existing_only 时不建新角色。Bangumi 没标性别的跳过并列出来（不造数据，要加用 add --gender）。"""
    bgm, out = Bgm(), []
    for bid in dict.fromkeys(bids):
        an = _anime(con, bid)
        have = {r[0] for r in con.execute("select bgm_char_id from appearance where bgm_id=?", (bid,))}
        for ch in bgm.characters(bid):
            if ch.get("relation") != "主角":
                continue
            cid = int(ch["id"])
            if cid in have:
                continue
            if is_deleted(con, cid, bid):
                out.append(f"跳过 {cid} {ch.get('name')}（{an['name_cn']}）：在删除记录里")
                continue
            if con.execute("select 1 from character where bgm_char_id=?", (cid,)).fetchone():
                out += _link_one(con, cid, bid, "主角")
                continue
            if existing_only:
                continue
            info = _bgm_character(cid)
            name_cn = info["name_cn"] or (info["name_jp"] if info["name_jp"] and not _KANA.search(info["name_jp"]) else None)
            if not (name_cn and info["gender"]):
                out.append(f"跳过 {cid} {info['name_jp']}（{an['name_cn']}）：Bangumi 没{'中文名' if not name_cn else '标性别'}，要加用 add 手动给")
                continue
            con.execute("insert into character(bgm_char_id, ip_id, name_jp, name_cn, gender, aliases, updated_at) "
                        "values(?,?,?,?,?,?,?)", (cid, an["ip_id"], info["name_jp"], name_cn, info["gender"], None, now_iso()))
            con.execute("insert into appearance(bgm_char_id, bgm_id, role) values(?,?,?)", (cid, bid, "主角"))
            out.append(f"新增主角 {cid} {name_cn} {info['gender']} → {bid} {an['name_cn']}")
    return out


def cmd_import_leads(con, a) -> list[str]:
    return import_leads(con, a.bids, existing_only=a.existing_only)


def cmd_link(con, a) -> list[str]:
    out: list[str] = []
    for bid in dict.fromkeys(a.bids):
        clear_deleted(con, a.cid, bid)
        out += _link_one(con, a.cid, bid, a.role)
    return out


def _link_one(con, cid: int, bid: int, role: str) -> list[str]:
    a = argparse.Namespace(cid=cid, bid=bid, role=role)
    ch, an = _char(con, a.cid), _anime(con, a.bid)
    old = con.execute("select role from appearance where bgm_char_id=? and bgm_id=?", (a.cid, a.bid)).fetchone()
    if old and old["role"] == a.role:
        return [f"{ch['name_cn']} 已经以{a.role}挂在 {an['name_cn']}，没改"]
    con.execute("insert or replace into appearance(bgm_char_id, bgm_id, role) values(?,?,?)", (a.cid, a.bid, a.role))
    if old:
        return [f"{ch['name_cn']} 在 {an['name_cn']} 的身份：{old['role']} → {a.role}"]
    return [f"挂出场 {ch['name_cn']} → {a.bid} {an['name_cn']}：{a.role}"]


def cmd_unlink(con, a) -> list[str]:
    out: list[str] = []
    for bid in dict.fromkeys(a.bids):
        out += _unlink_one(con, argparse.Namespace(cid=a.cid, bid=bid))
    return out


def _unlink_one(con, a) -> list[str]:
    ch = _char(con, a.cid)
    n = con.execute("delete from appearance where bgm_char_id=? and bgm_id=?", (a.cid, a.bid)).rowcount
    if not n:
        raise Abort(f"{ch['name_cn']} 没挂在 {a.bid}")
    record_deleted(con, a.cid, a.bid, "unlink")
    left = con.execute("select count(*) from appearance where bgm_char_id=?", (a.cid,)).fetchone()[0]
    return [f"摘出场 {ch['name_cn']} ← {a.bid}；剩 {left} 条出场" + ("（没有出场了，要删角色用 delete）" if not left else "")]


def _touch(con, cid, **fields):
    sets = ", ".join(f"{k}=?" for k in fields) + ", updated_at=?"
    con.execute(f"update character set {sets} where bgm_char_id=?", (*fields.values(), now_iso(), cid))


def cmd_rename(con, a) -> list[str]:
    ch = _char(con, a.cid)
    old, new = ch["name_cn"] or "", a.name.strip()
    if not new or new == old:
        raise Abort("新官名为空或和原来一样")
    aliases = [x for x in _aliases(ch["aliases"]) if x != new]
    if old and a.keep_old and old not in aliases:
        aliases.append(old)
    _touch(con, a.cid, name_cn=new, aliases=_dump(aliases))
    return [f"改官名 {a.cid}：{old} → {new}；别名={aliases}"]


def cmd_alias(con, a, add: bool) -> list[str]:
    ch = _char(con, a.cid)
    aliases = _aliases(ch["aliases"])
    for raw in a.names:
        s = raw.strip()
        if add:
            if s == ch["name_cn"]:
                raise Abort(f"{s} 是官名，不能当别名")
            if s and s not in aliases:
                aliases.append(s)
        else:
            if s not in aliases:
                raise Abort(f"{ch['name_cn']} 没有别名 {s}")
            aliases.remove(s)
    _touch(con, a.cid, aliases=_dump(aliases))
    return [f"{ch['name_cn']} 别名 → {aliases}"]


def cmd_delete(con, a) -> list[str]:
    out: list[str] = []
    for cid in dict.fromkeys(a.cids):
        out += _delete_one(con, argparse.Namespace(cid=cid))
    return out


def _delete_one(con, a) -> list[str]:
    ch = _char(con, a.cid)
    out = _fmt_char(con, ch)
    n = con.execute("delete from appearance where bgm_char_id=?", (a.cid,)).rowcount
    con.execute("delete from character where bgm_char_id=?", (a.cid,))
    record_deleted(con, a.cid, 0, f"delete {ch['name_cn'] or ch['name_jp'] or ''}")
    return ["删除角色（连同出场 %d 条）：" % n, *out]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python3 -m backend.animedb.chars", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="只打印要改什么，不备份、不写库")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="查看角色或番剧的角色")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--char", type=int, help="角色 bgm_char_id")
    g.add_argument("--anime", type=int, help="番剧 bgm_id")
    s = sub.add_parser("add", help="从 Bangumi 新建角色")
    s.add_argument("cid", type=int, help="Bangumi 角色 id")
    s.add_argument("--anime", type=int, help="所属番剧 bgm_id：默认取它的 ip_id；配 --role 时顺手挂出场")
    s.add_argument("--ip", help="直接指定 ip_id（覆盖 --anime 的）")
    s.add_argument("--role", choices=ROLES, help="挂到 --anime 的身份")
    s.add_argument("--name-cn", help="官名（覆盖 Bangumi 中文名；Bangumi 没中文名时必填）")
    s.add_argument("--keep-bgm-name", action="store_true", help="--name-cn 覆盖时把 Bangumi 中文名留作别名")
    s.add_argument("--gender", choices=GENDERS, help="性别（Bangumi 没标时必填）")
    s.add_argument("--alias", nargs="*", help="别名")
    s.add_argument("--manual", action="store_true",
                   help=f"Bangumi 没页面的角色手工建（id ≥ {MANUAL_CID_MIN}，--name-cn、--gender 必填）")
    for name, h in (("link", "挂出场（已挂则改身份）"), ("unlink", "摘出场")):
        s = sub.add_parser(name, help=h)
        s.add_argument("cid", type=int, help="角色 bgm_char_id")
        s.add_argument("bids", type=int, nargs="+", help="番剧 bgm_id，可一次给多个")
        if name == "link":
            s.add_argument("--role", choices=ROLES, required=True, help="身份；跑榜只认主角/配角")
    s = sub.add_parser("import-leads", help="按 Bangumi 补挂主角（已挂的不动，删除记录里的跳过）")
    s.add_argument("bids", type=int, nargs="+", help="番剧 bgm_id")
    s.add_argument("--existing-only", action="store_true", help="只挂已在库的角色，不从 Bangumi 建新角色")
    s = sub.add_parser("rename", help="改官名，旧名默认不留作别名（--keep-old 保留）")
    s.add_argument("cid", type=int)
    s.add_argument("name", help="新官名")
    s.add_argument("--keep-old", action="store_true", help="旧名留作别名")
    s.add_argument("--drop-old", action="store_true", help=argparse.SUPPRESS)  # 旧参数，现在就是默认
    for name, h in (("alias-add", "加别名"), ("alias-rm", "删别名")):
        s = sub.add_parser(name, help=h)
        s.add_argument("cid", type=int)
        s.add_argument("names", nargs="+")
    s = sub.add_parser("delete", help="删角色，连同全部出场；可一次给多个")
    s.add_argument("cids", type=int, nargs="+")
    return p


def main(argv=None) -> int:
    a = build_parser().parse_args(argv)
    fn = {"show": cmd_show, "add": cmd_add, "link": cmd_link, "unlink": cmd_unlink, "rename": cmd_rename,
          "alias-add": lambda c, x: cmd_alias(c, x, True), "alias-rm": lambda c, x: cmd_alias(c, x, False),
          "delete": cmd_delete, "import-leads": cmd_import_leads}[a.cmd]
    con = connect()
    try:
        if a.cmd == "show":
            print("\n".join(fn(con, a)))
            return 0
        lines = fn(con, a)
        if a.dry_run:
            con.rollback()
            print("\n".join(["[dry-run 未写库]", *lines]))
            return 0
        con.rollback()   # 先校验通过再备份，然后真正写
        print(f"已备份：{backup('chars_' + a.cmd.replace('-', '_'))}")
        lines = fn(con, a)
        con.commit()
        print("\n".join(lines))
        return 0
    except Abort as e:
        con.rollback()
        print(f"[错误] {e}", file=sys.stderr)
        return 1
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
