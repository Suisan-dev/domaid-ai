"""取り込んだ文書が参照している文書の名前を拾う（Suisan-dev/domaid-ai#53 の段1「参照をたどる」）。

分野の文書を集めるとき、モデルの検索だけに頼らず、既に取り込んだ文書の本文が名前を挙げている文書を
候補の出どころにする。モデルは呼ばない。拾うのは決定的な規則だけで、次の限界がある。

- 鉤括弧（「」・『』）の中にあり、文書の種類を表す語（ガイドライン、基準、指針、法 など）で終わる名前だけを拾う。
  鉤括弧の無い参照、通称（括弧の中に種類の語が無いもの）、章・別冊・別添への参照は拾わない。
- 「法」で終わる名前は法令の候補とする。「方法」「手法」などの語で終わるものは除くが、法令でない名前が残りうる。
  法令かどうかは、法令API で引いたとき（resolve_laws）にだけ確かめる。
- 一覧にあるかは、題名の一致か、10文字以上の題名がもう一方の末尾に一致するかで見る（版の表記と空白の違いは除く）。名前を変えて改定された文書は、一覧に無いと出る。

拾った名前は候補の出どころであり、その文書がその分野で従うべきものか、最新の版かは言えない。
照合に使うには、これまでどおりサーバーが取得して確かめ、人が了承する（collect.py）。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from .corpus import Catalog, Chunk, normalize

LAW_API = "https://laws.e-gov.go.jp/api/2/laws"
MIN_NAME = 4
# 法令は「民法」「医師法」のように短い名前がある。
MIN_LAW_NAME = 2
MAX_NAME = 80
# 一方の題名がもう一方の末尾に一致するとき、同じ文書とみなす短いほうの長さの下限。短い名前の取り違えを避ける。
MIN_CONTAINED = 10
MAX_LAW_LOOKUPS = 50

_GUIDELINE_ENDINGS = (
    "ガイドライン",
    "ガイダンス",
    "ハンドブック",
    "チェックリスト",
    "マニュアル",
    "ガイド",
    "手引書",
    "手引き",
    "手引",
    "基準",
    "指針",
    "標準",
    "規程",
)
_LAW_ENDINGS = ("法律", "施行令", "施行規則", "法")
# 「法」で終わるが法令ではない語。
_NOT_LAW = ("方法", "手法", "用法", "療法", "技法", "作法", "文法", "解法", "製法", "工法", "寸法", "論法")
_NOT_LAW += ("合法", "違法", "不法", "適法", "遵法", "司法", "立法", "魔法", "筆法", "兵法")
# 文書そのものを指す言い方（「本ガイドライン」など）。参照ではない。
_SELF = ("本", "当", "同", "上記", "前記", "この", "その", "各", "当該")
# 題名の後ろに付く版や日付の表記。
_TRAILER = re.compile(
    r"(?:[（(【\[][^（）()【】\[\]]{1,40}[）)】\]]|第[0-9.]+版|[Vv]er\.?[0-9.]+|[0-9]{4}年[0-9]{1,2}月(?:版)?)$"
)
_QUOTED = re.compile(rf"[「『]([^「」『』\n]{{{MIN_LAW_NAME},{MAX_NAME + 40}}})[」』]")

FetchJson = Callable[[str], Any]


@dataclass(frozen=True)
class Citation:
    document_id: str
    page: str


@dataclass
class Reference:
    """参照されている文書の名前。title は本文に最初に出た書き方（和文の間の空白は詰める）。"""

    title: str
    kind: str  # guideline（指針・基準など）か law_candidate（法令の候補）
    citations: list[Citation] = field(default_factory=list)
    # 一覧にある文書なら、その出典の id。
    listed_source_id: str | None = None
    # 法令API で結びつけた法令（resolve_laws を呼んだときだけ）。
    law: dict[str, Any] | None = None
    # 法令API で引いたが結びつけなかった理由（not_found・ambiguous・error）。
    law_note: str | None = None

    @property
    def key(self) -> str:
        return key_of(self.title)

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "kind": self.kind,
            "citations": [{"document_id": c.document_id, "page": c.page} for c in self.citations],
            "listed_source_id": self.listed_source_id,
            "law": self.law,
            "law_note": self.law_note,
        }


def _strip_trailers(text: str) -> str:
    while True:
        stripped = _TRAILER.sub("", text).rstrip(" 　")
        if stripped == text:
            return text
        text = stripped


def key_of(title: str) -> str:
    """題名を比べるための形。全角と半角をそろえ、空白を除き、後ろの版や日付の表記を落とす。"""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", title))
    return _strip_trailers(text).casefold()


def _kind(name: str) -> str | None:
    core = _strip_trailers(re.sub(r"\s+", "", unicodedata.normalize("NFKC", name)))
    if len(core) > MAX_NAME or core.startswith(_SELF):
        return None
    if len(core) >= MIN_NAME and core.endswith(_GUIDELINE_ENDINGS):
        return "guideline"
    if len(core) >= MIN_LAW_NAME and core.endswith(_LAW_ENDINGS) and not core.endswith(_NOT_LAW):
        return "law_candidate"
    return None


def extract(chunks: Iterable[Chunk]) -> list[Reference]:
    """断片から参照されている文書の名前を拾う。同じ名前（key_of が同じ）は1つにまとめる。"""
    found: dict[str, Reference] = {}
    for chunk in chunks:
        # PDF の改行は断片では空白になっている。和文の間の空白を詰めてから拾う。
        text = normalize(chunk.text)
        for match in _QUOTED.finditer(text):
            name = match.group(1).strip()
            kind = _kind(name)
            if kind is None:
                continue
            reference = found.setdefault(key_of(name), Reference(title=name, kind=kind))
            citation = Citation(chunk.document_id, chunk.page)
            if citation not in reference.citations:
                reference.citations.append(citation)
    return sorted(found.values(), key=lambda r: (-len(r.citations), r.title))


def _same(a: str, b: str) -> bool:
    if a == b:
        return True
    # 途中に含まれるだけでは同じ文書としない。「個人情報の保護に関する法律」は、
    # 「個人情報の保護に関する法律についてのガイドライン」とは別の文書である。
    short, long = sorted((a, b), key=len)
    return len(short) >= MIN_CONTAINED and long.endswith(short)


def mark_listed(references: list[Reference], catalog: Catalog) -> list[Reference]:
    """一覧にある文書の題名と一致する参照に、その出典の id を付ける。"""
    names = [(key_of(s.title), s.id) for s in catalog.sources]
    names += [(key_of(d.listed_title), s.id) for s in catalog.sources for d in s.documents]
    for reference in references:
        reference.listed_source_id = next(
            (source_id for name, source_id in names if name and _same(reference.key, name)), None
        )
    return references


def _titles(law: dict[str, Any]) -> set[str]:
    revision = law.get("revision_info") or {}
    names = [revision.get("law_title") or ""]
    names += re.split(r"[,、，]", revision.get("abbrev") or "")
    return {key_of(n) for n in names if n.strip()}


def resolve_law(title: str, fetch_json: FetchJson) -> tuple[dict[str, Any] | None, str | None]:
    """法令名を法令API（Version 2）で引く。正式名か略称が一致する法令がちょうど1つのときだけ結びつける。"""
    query = urlencode({"law_title": _strip_trailers(normalize(title)), "limit": 20})
    try:
        answer = fetch_json(f"{LAW_API}?{query}")
    except Exception as error:  # 取得できない・JSON でない
        return None, f"error: {type(error).__name__}"
    laws = answer.get("laws") if isinstance(answer, dict) else None
    if not isinstance(laws, list):
        return None, "error: unexpected_response"
    wanted = key_of(title)
    hits = [law for law in laws if isinstance(law, dict) and wanted in _titles(law)]
    if not hits:
        return None, "not_found"
    if len(hits) > 1:
        return None, "ambiguous"
    info, revision = hits[0].get("law_info") or {}, hits[0].get("revision_info") or {}
    return {
        "law_id": info.get("law_id"),
        "law_num": info.get("law_num"),
        "law_title": revision.get("law_title"),
        "category": revision.get("category"),
    }, None


def resolve_laws(references: list[Reference], fetch_json: FetchJson, limit: int = MAX_LAW_LOOKUPS) -> int:
    """一覧に無い法令の候補を法令API で引く。引いた件数を返す。上限を超えた分は引かない。"""
    looked = 0
    for reference in references:
        if reference.kind != "law_candidate" or reference.listed_source_id:
            continue
        if looked >= limit:
            reference.law_note = "not_looked_up"
            continue
        looked += 1
        reference.law, reference.law_note = resolve_law(reference.title, fetch_json)
    return looked


def fetch_law_api(url: str) -> Any:
    """法令API だけを呼ぶ取得。ほかの宛先には使わない。"""
    if not url.startswith(f"{LAW_API}?"):
        raise ValueError("法令API 以外の宛先です")
    from .corpus import fetch_url

    return json.loads(fetch_url(url))


def report(references: list[Reference]) -> dict[str, Any]:
    unlisted = [r for r in references if not r.listed_source_id]
    return {
        "limits": (
            "鉤括弧の中にあり、文書の種類を表す語で終わる名前だけを拾った。鉤括弧の無い参照、通称、章や別冊への参照は拾っていない。"
            "一覧にあるかは題名の一致で見た。拾った名前は候補の出どころで、その文書が従うべきものか、最新の版かは確かめていない。"
        ),
        "counts": {
            "references": len(references),
            "listed": len(references) - len(unlisted),
            "unlisted": len(unlisted),
            "laws_resolved": sum(1 for r in references if r.law),
        },
        "references": [r.as_dict() for r in references],
    }
