"""榜单海报：深色底，三列各用自己的主色，前三发光描边。"""
from __future__ import annotations

import datetime
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from backend.lib import config
from backend.rank import names_db


WATERMARK = "B站 忆灬曾经的过去"
WHITE = (255, 255, 255)
MUTED = (143, 155, 196)
COLUMN_ACCENTS = ((176, 108, 255), (76, 201, 255), (255, 95, 158))  # 番剧紫、男角色蓝、女角色粉
TITLE_STOPS = [(0, COLUMN_ACCENTS[2]), (0.5, COLUMN_ACCENTS[0]), (1, COLUMN_ACCENTS[1])]
POSTER_W = 1560
COL_W, COL_X0, COL_GAP = 476, 34, 18
LIST_TOP, TOP3_H, ROW_H, ROW_GAP, TOP3_SEP = 470, 170, 148, 14, 26
# 前三的光强，按名次 1 > 2 > 3
TOP3_FILL_ALPHA = (34, 22, 14)
TOP3_BORDER = (4, 3, 2)
TOP3_BLUR = (16, 10, 6)
TOP3_GLOW_ALPHA = (240, 150, 80)
TOP3_NUM_SIZE = (78, 70, 64)
TOP3_NUM_BLUR = (16, 11, 7)
TOP3_NUM_ALPHA = (230, 160, 100)
TOP3_NUM_LIGHT = (0.55, 0.35, 0.15)

from backend.lib.db import APP_DIR as FONT_DIR
_font_cache: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}
_SYSTEM_FONT_DIRS = (
    FONT_DIR,
    r"C:\Windows\Fonts",
    "/usr/share/fonts/opentype/noto",
    "/usr/share/fonts/truetype/wqy",
    "/usr/share/fonts",
)


def _font(size: int, bold: bool = False):
    key = (size, bold)
    if key not in _font_cache:
        loaded = None
        names = ("msyhbd.ttc", "msyh.ttc", "NotoSansCJK-Bold.ttc", "wqy-zenhei.ttc") if bold else (
            "msyh.ttc", "NotoSansCJK-Regular.ttc", "wqy-zenhei.ttc"
        )
        for directory in _SYSTEM_FONT_DIRS:
            for name in names:
                try:
                    loaded = ImageFont.truetype(os.path.join(directory, name), size)
                    break
                except OSError:
                    continue
            if loaded is not None:
                break
        _font_cache[key] = loaded or ImageFont.load_default()
    return _font_cache[key]


def _fit(draw, text: str, font, width: float) -> str:
    """超宽就截断加省略号。"""
    if draw.textlength(text, font=font) <= width:
        return text
    for i in range(len(text) - 1, 0, -1):
        cut = text[:i] + "…"
        if draw.textlength(cut, font=font) <= width:
            return cut
    return "…"


def _place(draw, text: str, font, small, width: float) -> tuple[str, object]:
    """默认字号放得下就用默认。放不下就换小一档，小一档仍放不下再省略。"""
    if draw.textlength(text, font=font) <= width:
        return text, font
    return _fit(draw, text, small, width), small


def _lerp(c1, c2, t: float) -> tuple:
    return tuple(int(a + (b - a) * t) for a, b in zip(c1, c2))


def _hgrad(size: tuple[int, int], stops) -> Image.Image:
    """横向多色渐变。stops: [(位置 0~1, (r, g, b)), ...]"""
    w, h = size
    line = Image.new("RGB", (w, 1))
    px = line.load()
    for x in range(w):
        t = x / max(w - 1, 1)
        for (t1, c1), (t2, c2) in zip(stops, stops[1:]):
            if t1 <= t <= t2:
                px[x, 0] = _lerp(c1, c2, (t - t1) / max(t2 - t1, 1e-6))
                break
    return line.resize((w, h))


def _vgrad(size: tuple[int, int], top, bottom) -> Image.Image:
    w, h = size
    col = Image.new("RGB", (1, h))
    px = col.load()
    for y in range(h):
        px[0, y] = _lerp(top, bottom, y / max(h - 1, 1))
    return col.resize((w, h))


def _composite_blurred(img: Image.Image, box, radius: int, paint) -> None:
    """只在 box 外扩 3 倍半径的范围里画图层、模糊、叠回去，比整张图模糊快得多。"""
    pad = radius * 3 + 8
    x1, y1 = max(int(box[0]) - pad, 0), max(int(box[1]) - pad, 0)
    x2, y2 = min(int(box[2]) + pad, img.width), min(int(box[3]) + pad, img.height)
    if x2 <= x1 or y2 <= y1:
        return
    layer = Image.new("RGBA", (x2 - x1, y2 - y1), (0, 0, 0, 0))
    paint(ImageDraw.Draw(layer), -x1, -y1)
    img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(radius)), (x1, y1))


def _glow(img: Image.Image, box, color, radius: int, alpha: int) -> None:
    """背景上的一团柔光。"""
    _composite_blurred(
        img, box, radius,
        lambda d, ox, oy: d.ellipse([box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy], fill=color + (alpha,)),
    )


def _trect(img: Image.Image, box, r: int, fill=None, outline=None, width: int = 1) -> None:
    """半透明圆角矩形。直接在 RGBA 上画会覆盖像素，这里先画在小图层上再叠加。"""
    x1, y1, x2, y2 = (int(v) for v in box)
    layer = Image.new("RGBA", (x2 - x1 + 1, y2 - y1 + 1), (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle([0, 0, x2 - x1, y2 - y1], r, fill=fill, outline=outline, width=width)
    img.alpha_composite(layer, (x1, y1))


def _glow_rect(img: Image.Image, box, r: int, color, width: int, radius: int, alpha: int) -> None:
    """发光描边：先画一圈模糊的粗边当光晕，再画实边。"""
    def halo(d, ox, oy):
        d.rounded_rectangle([box[0] + ox, box[1] + oy, box[2] + ox, box[3] + oy], r,
                            outline=color + (alpha,), width=width + 4)
    _composite_blurred(img, box, radius, halo)
    _trect(img, box, r, outline=color + (230,), width=width)


def _glow_text(img: Image.Image, xy, text: str, font, color, radius: int, alpha: int, fill) -> None:
    """发光文字（居中对齐）。"""
    d = ImageDraw.Draw(img)
    box = d.textbbox(xy, text, font=font, anchor="mm", stroke_width=3)
    _composite_blurred(
        img, box, radius,
        lambda ld, ox, oy: ld.text((xy[0] + ox, xy[1] + oy), text, font=font, fill=color + (alpha,),
                                   anchor="mm", stroke_width=3, stroke_fill=color + (alpha,)),
    )
    ImageDraw.Draw(img).text(xy, text, font=font, fill=fill, anchor="mm")


def _gradient_text(img: Image.Image, xy, text: str, font, stops) -> None:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).text(xy, text, font=font, fill=255, anchor="mm")
    box = mask.getbbox()
    if box:
        img.paste(_hgrad((box[2] - box[0], box[3] - box[1]), stops), box[:2], mask.crop(box))


def _watermark(img: Image.Image, color, alpha: int, size: int = 150, angle: int = 28, gap: int = 520) -> None:
    """淡淡的大号斜排水印，铺满整张图。"""
    w, h = img.size
    font = _font(size, True)
    tile_w = int(ImageDraw.Draw(img).textlength(WATERMARK, font=font)) + 260
    big = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    for row, y in enumerate(range(0, h * 2, gap)):
        off = (tile_w // 2) * (row % 2)
        for x in range(-tile_w, w * 2, tile_w):
            d.text((x + off, y), WATERMARK, font=font, fill=color + (alpha,))
    big = big.rotate(angle, resample=Image.BICUBIC)
    img.alpha_composite(big.crop((w // 2, h // 2, w // 2 + w, h // 2 + h)))


def _bar(img: Image.Image, x: int, y: int, full: int, ratio: float, c1, c2, h: int) -> None:
    """热度条：浅色底槽 + 渐变条。"""
    _trect(img, [x, y, x + full, y + h], h // 2, fill=(255, 255, 255, 25))
    bw = int(full * max(0.0, min(1.0, ratio)))
    if bw > h:
        mask = Image.new("L", (bw, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, bw - 1, h - 1], h // 2, fill=255)
        img.paste(_hgrad((bw, h), [(0, c1), (1, c2)]), (x, y), mask)


def _row_text(d, x: int, y: int, tx: int, name: str, sub: str, score_text: str,
              f_name, f_name_small, f_sub, f_sub_small, f_score, c_name, c_sub, c_score, line2: int) -> None:
    """第一行名字占满整行；第二行左边《番名》，右边原始热度数字。放不下就各降一档字号。"""
    right = x + COL_W - 20
    width = right - tx
    score_w = int(d.textlength(score_text, font=f_score))
    name_text, name_font = _place(d, name, f_name, f_name_small, width)
    name_top = y + 14
    if name_font is not f_name:
        # 小号仍按大字的下沿摆，避免和下面的热度数字空出一截
        name_top += d.textbbox((0, 0), "国", font=f_name)[3] - d.textbbox((0, 0), "国", font=name_font)[3]
    d.text((tx, name_top), name_text, font=name_font, fill=c_name)
    if sub:
        sub_text, sub_font = _place(d, f"《{sub}》", f_sub, f_sub_small, width - score_w - 16)
        d.text((tx, y + line2), sub_text, font=sub_font, fill=c_sub, anchor="lm")
    d.text((right, y + line2), score_text, font=f_score, fill=c_score, anchor="rm")


BAN_COLOR = (255, 184, 107)


def _ban_badge(img: Image.Image, x: int, cy: int, label: str) -> None:
    """番剧列第二行左边的小胶囊。文案是 names_db.ban_label。cy 是第二行的中线。"""
    font = _font(24, True)
    d = ImageDraw.Draw(img)
    w = int(d.textlength(label, font=font)) + 28
    _trect(img, [x, cy - 17, x + w, cy + 17], 17, fill=BAN_COLOR + (34,), outline=BAN_COLOR + (120,), width=2)
    ImageDraw.Draw(img).text((x + w // 2, cy), label, font=font, fill=BAN_COLOR, anchor="mm")


def _display_row(item) -> tuple[str, str, int]:
    """(展示名, 番名, 热度)。番名是目录名。角色名在 rows_to_board 里已按分隔符切开。"""
    name, info = item
    anime = info.get("anime")
    if anime:
        return name, anime, int(info["score"])
    return name, "", int(info["score"])


def draw_dashboard(
    top_animes,
    top_males,
    top_females,
    gen_time: datetime.datetime,
    chart_title: str | None = None,
    kicker: str = f"{config.SITE_NAME}  {config.SITE_URL}",
    kicker_at: tuple[int, int] | None = None,
    kicker_size: int = 30,
) -> Image.Image:
    """三列榜单图。条形图以第三名为满格，前三都是满的。"""
    rank_n = config.DASHBOARD_RANK_COUNT
    top3 = min(3, rank_n)
    height = LIST_TOP + top3 * (TOP3_H + ROW_GAP) + TOP3_SEP + max(rank_n - 3, 0) * (ROW_H + ROW_GAP) + 130
    width = POSTER_W
    img = _vgrad((width, height), (16, 19, 40), (11, 13, 28)).convert("RGBA")
    purple, blue, pink = COLUMN_ACCENTS
    _glow(img, (-200, -260, 700, 520), pink, 120, 120)
    _glow(img, (width - 700, -200, width + 200, 560), blue, 120, 100)
    _glow(img, (width // 2 - 400, height - 500, width // 2 + 400, height + 200), purple, 140, 70)
    _watermark(img, WHITE, 14)

    d = ImageDraw.Draw(img)
    d.text(kicker_at or (width // 2, 70), kicker, font=_font(kicker_size, True), fill=MUTED, anchor="mm")
    _gradient_text(img, (width // 2, 170), chart_title or "bilibili 一周新番热度榜", _font(96, True), TITLE_STOPS)
    d.text((width // 2, 262), f"截至 {gen_time.strftime('%m-%d %H:%M')}",
           font=_font(32), fill=(198, 205, 234), anchor="mm")

    columns = (("综合番剧", top_animes, purple), ("男性角色", top_males, blue), ("女性角色", top_females, pink))
    f_name_big, f_name_big_small = _font(50, True), _font(32, True)
    f_name, f_name_small = _font(46, True), _font(30, True)
    f_sub, f_sub_small = _font(26), _font(18)
    f_score_big, f_score = _font(32, True), _font(30, True)
    for ci, (head, rows, accent) in enumerate(columns):
        x = COL_X0 + ci * (COL_W + COL_GAP)
        light = _lerp(accent, WHITE, 0.45)
        _trect(img, [x, 330, x + COL_W, 420], 24, fill=accent + (235,))
        ImageDraw.Draw(img).text((x + COL_W // 2, 375), f"{head} TOP {rank_n}", font=_font(42, True), fill=WHITE, anchor="mm")
        items = [_display_row(item) for item in list(rows)[:rank_n]]
        bans = [names_db.ban_label(names_db.ban_status_by_name(n)) if ci == 0 else "" for n, _, _ in items]
        scores = [score for _, _, score in items]
        base = (scores[2] if len(scores) >= 3 else max(scores, default=1)) or 1
        y = LIST_TOP
        for i, (name, sub, score) in enumerate(items):
            ratio = score / base
            score_text = "—" if (score <= 0 and bans[i]) else f"{score:,}"   # 搜索词屏蔽占榜尾，没有热度
            if i < 3:
                box = [x, y, x + COL_W, y + TOP3_H]
                tx = x + 104
                _trect(img, box, 24, fill=accent + (TOP3_FILL_ALPHA[i],))
                _glow_rect(img, box, 24, accent, TOP3_BORDER[i], TOP3_BLUR[i], TOP3_GLOW_ALPHA[i])
                _glow_text(img, (x + 52, y + TOP3_H // 2 - 4), str(i + 1), _font(TOP3_NUM_SIZE[i], True), accent,
                           TOP3_NUM_BLUR[i], TOP3_NUM_ALPHA[i], _lerp(accent, WHITE, TOP3_NUM_LIGHT[i]))
                _row_text(ImageDraw.Draw(img), x, y + 2, tx, name, sub, score_text,
                          f_name_big, f_name_big_small, f_sub, f_sub_small, f_score_big,
                          WHITE, (190, 198, 226), light, 98)
                if bans[i]:
                    _ban_badge(img, tx, y + 2 + 98, bans[i])
                _bar(img, tx, y + TOP3_H - 36, x + COL_W - 20 - tx, ratio, accent, light, 12)
                y += TOP3_H + ROW_GAP + (TOP3_SEP if i == 2 else 0)
            else:
                _trect(img, [x, y, x + COL_W, y + ROW_H], 22, fill=(255, 255, 255, 18), outline=(255, 255, 255, 30), width=2)
                d = ImageDraw.Draw(img)
                d.text((x + 48, y + ROW_H // 2), str(i + 1), font=_font(44, True), fill=MUTED, anchor="mm")
                tx = x + 96
                _row_text(d, x, y, tx, name, sub, score_text,
                          f_name, f_name_small, f_sub, f_sub_small, f_score,
                          (240, 243, 252), MUTED, accent, 90)
                if bans[i]:
                    _ban_badge(img, tx, y + 90, bans[i])
                _bar(img, tx, y + ROW_H - 30, x + COL_W - 20 - tx, ratio, accent, WHITE, 10)
                y += ROW_H + ROW_GAP

    ImageDraw.Draw(img).text((width // 2, height - 60), WATERMARK, font=_font(30), fill=MUTED, anchor="mm")
    return img.convert("RGB")
