"""AniHeat 的收录范围。共享资料、预测和已经发布的原始记录保留原样。"""

def apply_scope(con, *, ranking_inputs=False):
    # 我的英雄学院正篇及独立建档的外传。按 IP 排除后续新增的作品与角色。
    con.execute("""CREATE TEMP VIEW excluded_ip(ip_id) AS
        VALUES ('bgm:150955'), ('mal_60593')""")
    for table in ("ip", "anime", "character"):
        eligibility = ""
        if ranking_inputs and table != "ip":
            key = "anime_id" if table == "anime" else "char_id"
            eligibility = f"JOIN heat.eligible_{table} USING({key})"
        con.execute(f"""CREATE TEMP VIEW {table} AS
            SELECT item.* FROM main.{table} item {eligibility}
            WHERE item.ip_id IS NULL OR item.ip_id NOT IN excluded_ip""")
    if not ranking_inputs:
        # 在 LIMIT 之前排除旧榜记录，避免展台缺人、跳号或点进已移出的资料页。
        con.execute("""CREATE TEMP VIEW ranking_entry AS
            SELECT run_id,entity_type,entity_id,anime_id,char_id,ip_id,title,
                   row_number() OVER (PARTITION BY run_id,entity_type ORDER BY rank) AS rank,
                   score,season_pct,video_count,up_count,rank_delta,score_change_pct,flags_json
            FROM heat.ranking_entry WHERE ip_id IS NULL OR ip_id NOT IN excluded_ip""")
