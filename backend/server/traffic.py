"""Anonymous navigation analytics. All day boundaries use Beijing time."""
import hashlib
import secrets
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from backend.lib import db, timeutil


def record(visitor, page, season, bgm_id, source, device):
    visitor = hashlib.sha256(visitor.encode()).hexdigest()
    with closing(db.traffic()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        now = timeutil.now()
        stamp = int(now.timestamp())
        prev = con.execute("""SELECT at, session, source FROM page_view WHERE visitor=?
                            ORDER BY at DESC, id DESC LIMIT 1""", (visitor,)).fetchone()
        if prev and stamp - prev[0] < 1800:
            session, source = prev[1:]
        else:
            session = secrets.token_hex(16)
        con.execute("""INSERT INTO page_view(at,day,visitor,session,page,season,bgm_id,source,device)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (stamp, now.date().isoformat(), visitor, session, page, season, bgm_id, source, device))


def report(start: date, end: date, catalog):
    with closing(db.traffic()) as con:
        con.row_factory = sqlite3.Row
        con.execute("BEGIN")
        first = con.execute("SELECT min(day) FROM page_view").fetchone()[0]
        active = con.execute("SELECT count(DISTINCT visitor) FROM page_view WHERE at>?",
                             (int(timeutil.ts()) - 300,)).fetchone()[0]
        span = (start.isoformat(), end.isoformat())
        selection = " FROM page_view WHERE day BETWEEN ? AND ? "
        counts = "count(*) views, count(DISTINCT visitor) visitors, count(DISTINCT session) sessions"
        total = dict(con.execute("SELECT " + counts + selection, span).fetchone())

        def grouped(key):
            # Keys are fixed expressions below, never supplied by the client.
            return [dict(r) for r in con.execute(
                f"SELECT {key} label, {counts}" + selection +
                f"AND {key} IS NOT NULL GROUP BY {key} ORDER BY views DESC, label", span)]

        bucket = "strftime('%H:00', at, 'unixepoch', '+8 hours')" if start == end else "day"
        days = {r["label"]: r for r in grouped(bucket)}
        seasons, anime = grouped("season"), grouped("bgm_id")
        sources, devices, pages = grouped("source"), grouped("device"), grouped("page")
        recent = [dict(r) for r in con.execute(
            "SELECT at,page,season,bgm_id,device" + selection + "ORDER BY at DESC, id DESC LIMIT 15", span)]
    names = {}
    if anime:
        with db.read_only(catalog) as con:
            ids = [r["label"] for r in anime]
            for i in range(0, len(ids), 500):
                chunk = ids[i:i+500]
                names.update(con.execute(
                    f"SELECT bgm_id,coalesce(nullif(name_cn,''),name_jp) FROM anime WHERE bgm_id IN ({','.join('?' for _ in chunk)})",
                    chunk))
    for row in anime:
        bid = row["label"]
        row.update(bgm_id=bid, label=names.get(bid) or f"番剧 #{bid}")
    for row in recent:
        row.update(title=names.get(row["bgm_id"]),
                   time=timeutil.from_ts(row.pop("at")).strftime("%m-%d %H:%M"))
    trend = []
    if start == end:
        hours = timeutil.now().hour + 1 if start == timeutil.today() else 24
        labels = [f"{h:02}:00" for h in range(hours)]
    else:
        labels = [(start + timedelta(days=i)).isoformat() for i in range((end-start).days + 1)]
    for key in labels:
        trend.append(days.get(key, dict(label=key, views=0, visitors=0, sessions=0)))
    return dict(start=span[0], end=span[1], first=first, active=active, total=total, trend=trend,
                seasons=seasons, anime=anime, sources=sources, devices=devices, pages=pages, recent=recent)
