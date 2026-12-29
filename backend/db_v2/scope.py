"""AniHeat 的收录范围。共享资料、预测和已经发布的原始记录保留原样。"""
from .catalog import bind_catalog, projection


def apply_scope(con, *, ranking_inputs=False):
    v3 = bind_catalog(con, scoped=True)
    # 我的英雄学院正篇及独立建档的外传。按 IP 排除后续新增的作品与角色。
    con.execute("""CREATE TEMP VIEW excluded_ip(ip_id) AS
        VALUES ('bgm:150955'), ('mal_60593')""")
    for table in ("ip", "anime", "character"):
        eligibility = ""
        if ranking_inputs and table != "ip":
            key = "anime_id" if table == "anime" else "char_id"
            eligibility = f"JOIN heat.eligible_{table} USING({key})"
        con.execute(f"""CREATE TEMP VIEW {table} AS
            {projection(table, v3)} {eligibility}
            WHERE item.ip_id IS NULL OR item.ip_id NOT IN excluded_ip""")
    if ranking_inputs:
        return
    # 历史榜不重套今天的白名单或热门标记。隐藏角色不展示，保留原始榜单供核查。
    con.execute("""CREATE TEMP VIEW hidden_character AS
        SELECT char_id FROM character WHERE status='hidden'""")
    # 人工补录只在季榜展示。每季每榜至多一个席位，编号使用 AniDB 主键。
    con.execute("""CREATE TEMP VIEW blocked_slots AS
        WITH picks(season,anime_id,char_id) AS (VALUES
            ('2016-01',23,NULL), ('2016-01',23,11532),
            ('2017-01',253,NULL),
            ('2018-04',529,NULL), ('2018-04',529,11542),
            ('2018-10',681,NULL), ('2018-10',681,11542),
            ('2021-04',1197,NULL), ('2025-07',2241,NULL)
        )
        SELECT r.run_id, CASE c.gender WHEN 'M' THEN 'char_m' WHEN 'F' THEN 'char_f'
                         ELSE 'anime' END AS entity_type,
               CAST(coalesce(p.char_id,p.anime_id) AS TEXT) AS entity_id,
               p.anime_id,p.char_id,a.ip_id,coalesce(c.name_cn,a.name_cn) AS title
        FROM picks p JOIN heat.ranking_run r USING(season)
        JOIN anime a ON a.anime_id=p.anime_id
        LEFT JOIN character c ON c.char_id=p.char_id AND c.ip_id=a.ip_id
        WHERE r.period_type='seasonal' AND r.is_current=1 AND r.status<>'draft'
          AND (p.char_id IS NULL OR (c.gender IN ('M','F') AND p.char_id NOT IN hidden_character))""")
    # 先移走同一实体的原记录，再从第 10 名起顺延，避免同一人重复上榜。
    con.execute("""CREATE TEMP VIEW ranking_entry AS
        WITH slots AS MATERIALIZED (SELECT * FROM blocked_slots),
        entries AS (
            SELECT e.run_id,e.entity_type,e.entity_id,e.anime_id,e.char_id,e.ip_id,e.title,
                   row_number() OVER (PARTITION BY e.run_id,e.entity_type ORDER BY e.rank) AS position,
                   s.run_id IS NOT NULL AS has_slot,e.score,e.season_pct,e.video_count,e.up_count,
                   e.rank_delta,e.score_change_pct,e.flags_json
            FROM heat.ranking_entry e LEFT JOIN slots s USING(run_id,entity_type)
            WHERE (s.run_id IS NULL OR e.entity_id IS NOT s.entity_id)
              AND (e.ip_id IS NULL OR e.ip_id NOT IN excluded_ip)
              AND (e.char_id IS NULL OR e.char_id NOT IN hidden_character)
        )
        SELECT run_id,entity_type,entity_id,anime_id,char_id,ip_id,title,
               position + (has_slot AND position >= 10) AS rank,
               score,season_pct,video_count,up_count,rank_delta,score_change_pct,flags_json
        FROM entries
        UNION ALL
        SELECT run_id,entity_type,entity_id,anime_id,char_id,ip_id,title,
               10,NULL,NULL,NULL,NULL,NULL,NULL,'["BILI_BLOCKED"]' FROM slots""")
    con.execute("""CREATE TEMP VIEW ranking_top_video AS
        SELECT v.* FROM heat.ranking_top_video v
        LEFT JOIN blocked_slots s USING(run_id,entity_type,entity_id)
        WHERE s.run_id IS NULL""")
