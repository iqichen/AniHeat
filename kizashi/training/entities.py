"""仅生成模型键。保留原始展示名，不按集团前缀合并子公司或厂牌。"""
from __future__ import annotations

import re
import unicodedata


def _clean(value: str) -> str:
    name = unicodedata.normalize("NFKC", value).strip().casefold()
    name = re.sub(r"^(?:株式会社|有限会社|\(株\))\s*", "", name)
    name = re.sub(r"(?:株式会社|有限会社|\(株\)|(?:[\s,]+)(?:co\.?[\s,]*ltd|inc|ltd|corp|corporation)\.?)$", "", name)
    return " ".join(name.split())


def _key(name: str) -> str:
    # 宽松匹配只用于下列白名单，避免把未知短名或缩写碰撞到一起。
    return re.sub(r"[\s.・·‐‑–—−-]", "", name)


def _aliases(groups):
    return {_key(_clean(alias)): canonical
            for canonical, variants in groups.items() for alias in (canonical, *variants)}


_STUDIOS = _aliases({
    "WIT STUDIO": ("ウィットスタジオ",),
    "A-1 Pictures": ("エー・ワン・ピクチャーズ", "A-1 Picture"),
    "J.C.STAFF": ("ジェー・シー・スタッフ",),
    "MAPPA": ("マッパ",),
    "Production I.G": ("プロダクション・アイジー", "プロダクションI.G"),
    "P.A.WORKS": ("ピーエーワークス",),
    "MADHOUSE": ("マッドハウス",),
    "SILVER LINK.": ("シルバーリンク",),
    "OLM": ("オー・エル・エム", "OLM Division 3"),
    "TRIGGER": ("トリガー", "Studio Trigger"),
    "SUNRISE": ("サンライズ", "Bandai Namco Filmworks", "バンダイナムコフィルムワークス"),
    "SUNRISE BEYOND": ("サンライズビヨンド",),
    "BN Pictures": ("Bandai Namco Pictures", "バンダイナムコピクチャーズ"),
    "LIDENFILMS": ("ライデンフィルム", "Liden Film"),
    "Asahi Production": ("旭プロダクション",),
    "Asread": ("アスリード",),
    "Bibury Animation Studios": ("バイブリーアニメーションスタジオ",),
    "Doga Kobo": ("動画工房", "Douga Koubou"),
    "Lay-duce": ("レイ・デュース",),
    "PRA": ("ピー・アール・エー",),
    "SANZIGEN": ("サンジゲン",),
    "Satelight": ("サテライト",),
    "Shirogumi": ("白組",),
    "Studio Pierrot": ("ぴえろ", "スタジオぴえろ", "Pierrot"),
    "Studio Signpost": ("スタジオ サインポスト",),
    "Toei Animation": ("東映アニメーション",),
    "CloverWorks": ("クローバーワークス",),
    "BONES": ("ボンズ",),
    "Yostar Pictures": ("ヨースターピクチャーズ",),
    "E&H production": (),
})

_PRODUCERS = _aliases({
    "KADOKAWA": ("角川", "カドカワ"),
    "Kodansha": ("講談社", "讲谈社", "Koudansha"),
    "Shueisha": ("集英社", "Shuueisha"),
    "Shogakukan": ("小学館", "小学馆", "Shougakukan"),
    "SB Creative": ("SBクリエイティブ",),
    "Square Enix": ("スクウェア・エニックス",),
    "OVERLAP": ("オーバーラップ",),
    "Hobby Japan": ("ホビージャパン",),
    "Micro Magazine Sha": ("Micro Magazine", "マイクロマガジン社"),
    "BS11": ("Nippon BS Broadcasting",),
    "BS Nittele": ("BS Nippon", "BS日テレ"),
    "Yomiuri TV": ("YTV", "読売テレビ"),
    "Animax Broadcast Japan": ("Animax",),
    "Tohokushinsha Film Corporation": ("Touhouku Shinsha", "東北新社"),
    "Kakao piccoma": ("Kakao Japan",),
    "B ZONE": ("Being",),
})


def _normalize(value, aliases):
    name = _clean(value or "")
    return aliases.get(_key(name), name)


def normalize_studio(name: str | None) -> str:
    return _normalize(name, _STUDIOS)


def normalize_studios(value: str | None) -> tuple[str, ...]:
    """合拍按成员去重、排序，保留 E&H、3xCube 以及公司后缀中的逗号。"""
    name = unicodedata.normalize("NFKC", value or "")
    parts = re.split(r"[、/×;+]|,(?!\s*(?:co\.?|ltd|inc|corp)\b)|\s+[xX&]\s+", name, flags=re.I)
    return tuple(sorted({key for part in parts if (key := normalize_studio(part))}))


def normalize_producer(name: str | None) -> str:
    return _normalize(name, _PRODUCERS)


def normalize_producers(members) -> tuple[str, ...]:
    return tuple(sorted({key for name in members if (key := normalize_producer(name))}))
