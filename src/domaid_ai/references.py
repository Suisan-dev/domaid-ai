"""取り込んだ文書が参照している文書の名前を拾う（Suisan-dev/domaid-ai#53 の段1「参照をたどる」）。

分野の文書を集めるとき、モデルの検索だけに頼らず、既に取り込んだ文書の本文が名前を挙げている文書を
候補の出どころにする。モデルは呼ばない。拾うのは決定的な規則だけで、次の限界がある。

- 鉤括弧（「」・『』）の中にあり、文書の種類を表す語（ガイドライン、基準、指針、法 など）で終わる名前だけを拾う。
  鉤括弧の無い参照、通称（括弧の中に種類の語が無いもの）、章・別冊・別添への参照は拾わない。
- 「法」で終わる名前は法令の候補とする。「方法」「手法」などの語で終わるものは除くが、法令でない名前が残りうる。
  法令かどうかは、法令API で引いたとき（resolve_laws）にだけ確かめる。
- 法令番号（「平成15年法律第57号」の形）は、鉤括弧が無くても拾う。法令API にあるのは法律・政令・勅令・府省令・規則で、
  告示は引けない。
- 本文が「以下「○○」という。」と通称を定めているときは、その文書の中に限り、通称を定義の相手（鉤括弧の中の正式な名前か、
  法令番号）へ寄せる。定義の書き方がこの形でない通称は、別の名前として残る。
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
MAX_LAW_LOOKUPS = 300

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

_NUMERAL = r"[0-9元〇一二三四五六七八九十百千]+"
# 法令番号。発出した機関の名前（「厚生労働省」「個人情報保護委員会」など）が種類の前に付く。
_LAW_NUMBER = re.compile(
    rf"(明治|大正|昭和|平成|令和)\s*({_NUMERAL})\s*年\s*"
    rf"([^\s0-9「」『』（）()、。,.]{{0,30}}?(?:法律|政令|勅令|省令|府令|規則|告示))\s*第\s*({_NUMERAL})\s*号"
)
# 法令API（Version 2）に無い種類。
_NOT_IN_LAW_API = ("告示",)
_NAMING = r"以下[^「」『』。]{0,12}[「『]([^「」『』\n]{1,40})[」』][^「」『』。]{0,12}(?:という|と言う|とする|と略|と呼)"
# 「正式な名前」（…。以下「通称」という。）と、「正式な名前（以下「通称」という。）…」の形。
# 定義は、名前のすぐ後ろの括弧の中にあるものだけを見る。名前と定義の間に置けるのは、閉じた括弧（版や発行元の注記）だけで、
# ほかの文が挟まるときは、後ろの定義は別の文書のものとして扱う。
_PAREN_BODY = r"(?:[^「」『』（）()]|[（(][^「」『』（）()]{0,60}[）)]){0,120}"
_ALIAS_OF_QUOTED = re.compile(
    rf"[「『]([^「」『』\n]{{2,{MAX_NAME + 40}}})[」』]\s*(?:[（(]{_PAREN_BODY}[）)]\s*){{0,3}}[（(]{_PAREN_BODY}?{_NAMING}"
)
_ALIAS_OF_OPEN_QUOTE = re.compile(rf"[「『]([^「」『』（）()\n]{{2,{MAX_NAME + 40}}})[（(]\s*{_NAMING}")
# 正式な名前（平成15年法律第57号。以下「通称」という。）の形。名前は法令番号から法令API で引く。
_ALIAS_OF_NUMBER = re.compile(rf"({_LAW_NUMBER.pattern})[^「」『』（）()]{{0,20}}?{_NAMING}")
_AMENDMENT = re.compile(r"年改正法$")
_KANJI_DIGITS = "〇一二三四五六七八九"

FetchJson = Callable[[str], Any]


@dataclass(frozen=True)
class Citation:
    document_id: str
    page: str


@dataclass
class Reference:
    """参照されている文書の名前。title は本文に最初に出た書き方（和文の間の空白は詰める）。"""

    title: str
    # guideline（指針・基準など）、law_candidate（法令の候補）、law_number（法令番号）
    kind: str
    citations: list[Citation] = field(default_factory=list)
    # 同じ文書を指す別の書き方（本文が定めた通称、法令API で同じ法令と分かった名前）。
    aliases: list[str] = field(default_factory=list)
    # 一覧にある文書なら、その出典の id。
    listed_source_id: str | None = None
    # 法令API で結びつけた法令（resolve_laws を呼んだときだけ）。
    law: dict[str, Any] | None = None
    # 法令API で引いたが結びつけなかった理由（not_found・ambiguous・error）。
    law_note: str | None = None
    # 参照の前後の文に書かれた発行元の名前（推定）。名前ごとに、書かれていた場所（after・before）と回数。
    issuers: dict[str, dict[str, int]] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return key_of(self.title)

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "kind": self.kind,
            "aliases": self.aliases,
            "citations": [{"document_id": c.document_id, "page": c.page} for c in self.citations],
            "listed_source_id": self.listed_source_id,
            "law": self.law,
            "law_note": self.law_note,
            "issuers": [
                {"name": name, "after": where.get("after", 0), "before": where.get("before", 0)}
                for name, where in sorted(self.issuers.items(), key=lambda x: -sum(x[1].values()))
            ],
        }

    def add_issuers(self, names: Iterable[tuple[str, str]]) -> None:
        for name, where in names:
            counts = self.issuers.setdefault(name, {})
            counts[where] = counts.get(where, 0) + 1


# 題名の後ろの「（通則編）」「（システム運用編）」は、版や日付と違い、別の文書（分冊）を表す。
_EDITION = re.compile(r"[（(]([^（）()]{1,20}編)[）)]$")


def _strip_trailers(text: str) -> str:
    """後ろの版や日付の表記を落とす。分冊の表記（…編）は落とさない。"""
    while True:
        if _EDITION.search(text):
            return text
        stripped = _TRAILER.sub("", text).rstrip(" 　")
        if stripped == text:
            return text
        text = stripped


def _squash(title: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", title))


def _split_edition(title: str) -> tuple[str, str | None]:
    """題名を、分冊を除いた本体と、分冊の名前（無ければ None）に分ける。"""
    text = _strip_trailers(_squash(title))
    match = _EDITION.search(text)
    if not match:
        return text, None
    return _strip_trailers(text[: match.start()]), match.group(1)


def key_of(title: str) -> str:
    """題名を比べるための形。全角と半角をそろえ、空白を除き、後ろの版や日付の表記を落とす。分冊の表記は残す。"""
    base, edition = _split_edition(title)
    return (f"{base}({edition})" if edition else base).casefold()


def _kind(name: str) -> str | None:
    core = _split_edition(name)[0]
    if len(core) > MAX_NAME or core.startswith(_SELF):
        return None
    # 種類の語だけの名前（「ガイドライン」「基準」）と、改正法の呼び方（「令和2年改正法」）は文書の名前ではない。
    if core in _GUIDELINE_ENDINGS or core in _LAW_ENDINGS or _AMENDMENT.search(core):
        return None
    if len(core) >= MIN_NAME and core.endswith(_GUIDELINE_ENDINGS):
        return "guideline"
    if len(core) >= MIN_LAW_NAME and core.endswith(_LAW_ENDINGS) and not core.endswith(_NOT_LAW):
        return "law_candidate"
    return None


def _to_int(numeral: str) -> int | None:
    """「57」「五十七」「二〇」「元」を数にする。読めなければ None。"""
    if numeral == "元":
        return 1
    if numeral.isdigit():
        return int(numeral)
    if not any(unit in numeral for unit in "十百千"):
        if all(char in _KANJI_DIGITS for char in numeral):
            return int("".join(str(_KANJI_DIGITS.index(char)) for char in numeral))
        return None
    total, current = 0, 0
    for char in numeral:
        if char in _KANJI_DIGITS:
            current = _KANJI_DIGITS.index(char)
        elif char in "十百千":
            total += (current or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            current = 0
        else:
            return None
    return total + current


def _to_kanji(number: int) -> str:
    """法令番号の書き方（五十七、百二十二、千二十）にする。"""
    if number <= 0 or number >= 10000:
        raise ValueError(number)
    out = ""
    for unit, name in ((1000, "千"), (100, "百"), (10, "十")):
        digit, number = divmod(number, unit)
        if digit:
            out += ("" if digit == 1 else _KANJI_DIGITS[digit]) + name
    return out + (_KANJI_DIGITS[number] if number else "")


def law_number(match: re.Match[str], offset: int = 0) -> str | None:
    """法令番号を法令API の書き方（平成十五年法律第五十七号）にそろえる。読めない数なら None。"""
    era, year, kind, number = (match.group(offset + i) for i in range(1, 5))
    year_value, number_value = _to_int(year), _to_int(number)
    if not year_value or not number_value or year_value >= 10000 or number_value >= 10000:
        return None
    year_text = "元" if year_value == 1 else _to_kanji(year_value)
    return f"{era}{year_text}年{kind}第{_to_kanji(number_value)}号"


def _number_key(number: str) -> str:
    return f"num:{number}"


def _aliases(text: str) -> dict[str, tuple[str, str]]:
    """本文が定めた通称。通称の key から、(定義の相手の種類, 相手) を引く。相手は正式な名前か法令番号。"""
    found: dict[str, tuple[str, str]] = {}
    # 鉤括弧の中の正式な名前を先に見る（名前と法令番号の両方が書かれているときは、名前へ寄せる）。
    for pattern in (_ALIAS_OF_QUOTED, _ALIAS_OF_OPEN_QUOTE):
        for match in pattern.finditer(text):
            full, alias = match.group(1).strip(), match.group(2).strip()
            if key_of(full) != key_of(alias):
                found.setdefault(key_of(alias), ("title", full))
    for match in _ALIAS_OF_NUMBER.finditer(text):
        number = law_number(match, offset=1)
        if number:
            found.setdefault(key_of(match.group(6)), ("number", number))
    return found


# 発行元の名前。組織を表す語で終わる、区切りを含まない語（「厚生労働省」「日本医学会」「独立行政法人情報処理推進機構」）。
_ORG_ENDINGS = (
    "省|庁|内閣府|委員会|機構|学会|協会|連合会|協議会|センター|研究所|審議会|会議|本部|"
    "フォーラム|Forum|Agency|Institute|Commission"
)
_ORG = re.compile(rf"[^\s0-9、。,，・()（）「」『』\[\]:：;；\-‐－―/／]{{1,30}}(?:{_ORG_ENDINGS})")
_ACRONYM = re.compile(r"^[(（]\s*([A-Z][A-Za-z]{1,9})\s*[)）]")
# 数字の直後で切れた名前の頭に残る、日付・版・番号の語（「2月日本医学会」の「月」）。数字の直後のときだけ除く
# （「日本医学会」の「日」は除かない）。元号は位置によらず除く。
_AFTER_DIGIT = re.compile(r"^(?:日付け|付け|年|月|日|版|号)")
_ERA = re.compile(r"^(?:明治|大正|昭和|平成|令和)")
_DIGITS = set("0123456789元")
_KANJI_DATE = re.compile(r"^[元〇一二三四五六七八九十百千]+(?=年|月|日|号)")
# 名前をつなぐ語と助詞で分ける（「…事業者が総務省」の「総務省」だけを残す）。組織名の途中にこれらの字があれば、名前が切れる。
_ORG_SPLIT = re.compile(r"及び|並びに|又は|および|ならびに|[がはをにでとの等も]")
_BEFORE_VERB = re.compile(
    r"(?:が|の|において|にて|により)?(?:策定|作成|公表|定め|発行|(?<!告)(?<!指)(?<!表)示[しす]|取りまとめ|とりまとめ|公開|発出)[^「」『』。]{0,8}$"
)
_AFTER_WINDOW = 80
_BEFORE_WINDOW = 50


def _org_names(text: str) -> list[str]:
    names = []
    for part in _ORG_SPLIT.split(text):
        for match in _ORG.finditer(part):
            name = _ERA.sub("", match.group(0))
            # 漢数字は名前の字に含まれるので、「十七年厚生労働省」のように日付の語の前だけ除く。
            unkanji = _KANJI_DATE.sub("", name)
            before = part[: match.start()].rstrip()
            if unkanji != name or (before and before[-1] in _DIGITS):
                name = _AFTER_DIGIT.sub("", unkanji)
            # 「告示」「通知」などの前で区切られた名前（「厚生労働省告示」の「厚生労働省」）だけを残す。
            if len(name) >= 2 and name not in names and not name.startswith(_SELF):
                names.append(name)
    return names


def issuers_near(text: str, start: int, end: int) -> list[tuple[str, str]]:
    """鉤括弧の名前の前後に書かれた発行元の名前（推定）。(名前, 場所) の組を返す。

    後ろ：閉じた鉤括弧のすぐ後ろの括弧の中（「…」（総務省・経済産業省）、「…」（平成23年2月日本医学会））。
    前：開いた鉤括弧の直前に「…が策定した」「…が公表した」の形で書かれた名前。
    組織を表す語で終わる語だけを拾い、組織の一覧とは照らし合わせない。
    """
    found: list[tuple[str, str]] = []
    after = text[end : end + _AFTER_WINDOW].lstrip()
    acronym = _ACRONYM.match(after)
    if acronym:
        found.append((acronym.group(1), "after"))
    elif after[:1] in "(（":
        close = re.search(r"[)）]", after)
        inside = after[1 : close.start()] if close else after[1:]
        inside = re.split(r"[。]|以下", inside)[0]
        found += [(name, "after") for name in _org_names(inside)]
    before = text[max(0, start - _BEFORE_WINDOW) : start]
    verb = _BEFORE_VERB.search(before)
    if verb:
        head = re.split(r"[。、「」『』]", before[: verb.start()])[-1]
        names = _org_names(head)
        found += [(name, "before") for name in names]
    return found


def extract(chunks: Iterable[Chunk]) -> list[Reference]:
    """断片から参照されている文書の名前と法令番号を拾う。同じ名前（key_of が同じ）は1つにまとめる。

    本文が定めた通称は、その文書の中に限り、定義の相手へ寄せる（別の文書が同じ通称を別の意味で使うことがある）。
    """
    # PDF の改行は断片では空白になっている。和文の間の空白を詰めてから拾う。
    pages = [(chunk, normalize(unicodedata.normalize("NFKC", chunk.text))) for chunk in chunks]
    aliases: dict[str, dict[str, tuple[str, str]]] = {}
    for chunk, text in pages:
        for alias, target in _aliases(text).items():
            aliases.setdefault(chunk.document_id, {}).setdefault(alias, target)

    found: dict[str, Reference] = {}

    def cite(
        key: str,
        title: str,
        kind: str,
        chunk: Chunk,
        alias: str | None = None,
        issuers: list[tuple[str, str]] | None = None,
    ) -> None:
        reference = found.setdefault(key, Reference(title=title, kind=kind))
        reference.add_issuers(issuers or [])
        citation = Citation(chunk.document_id, chunk.page)
        if citation not in reference.citations:
            reference.citations.append(citation)
        if alias and key_of(alias) != reference.key and alias not in reference.aliases:
            reference.aliases.append(alias)

    for chunk, text in pages:
        local = aliases.get(chunk.document_id, {})
        for match in _LAW_NUMBER.finditer(text):
            number = law_number(match)
            if number:
                cite(_number_key(number), number, "law_number", chunk)
        for match in _QUOTED.finditer(text):
            name = match.group(1).strip()
            target = local.get(key_of(name))
            if target and target[0] == "number":
                cite(_number_key(target[1]), target[1], "law_number", chunk, alias=name)
                continue
            near = issuers_near(text, match.start(), match.end())
            if target:
                # 定義の相手が種類の語で終わらない名前（英語の題名など）でも、通称の種類を使って残す。
                kind = _kind(target[1]) or _kind(name)
                if kind:
                    cite(key_of(target[1]), target[1], kind, chunk, alias=name, issuers=near)
                continue
            kind = _kind(name)
            if kind:
                cite(key_of(name), name, kind, chunk, issuers=near)
    return sorted(found.values(), key=lambda r: (-len(r.citations), r.title))


def _same(a: str, b: str) -> bool:
    if a == b:
        return True
    # 途中に含まれるだけでは同じ文書としない。「個人情報の保護に関する法律」は、
    # 「個人情報の保護に関する法律についてのガイドライン」とは別の文書である。
    short, long = sorted((a, b), key=len)
    return len(short) >= MIN_CONTAINED and long.endswith(short)


def mark_listed(references: list[Reference], catalog: Catalog) -> list[Reference]:
    """一覧にある文書の題名と一致する参照に、その出典の id を付ける。

    分冊の表記（…編）が付いた参照は、その出典の題名か文書の題名に同じ分冊の名前があるときだけ、一覧にあるとする。
    「…ガイドライン（外国にある第三者への提供編）」は、通則編だけを一覧に持つ出典とは別の文書である。
    """
    sources = []
    for source in catalog.sources:
        names = [source.title, *(d.listed_title for d in source.documents)]
        bases = {_split_edition(name)[0].casefold() for name in names} - {""}
        sources.append((source.id, bases, _squash(" ".join(names))))
    for reference in references:
        base, edition = _split_edition(reference.title)
        reference.listed_source_id = next(
            (
                source_id
                for source_id, bases, text in sources
                if any(_same(base.casefold(), name) for name in bases)
                and (edition is None or f"{edition}" in text)
            ),
            None,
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
    return _linked(hits[0]), None


def _linked(law: dict[str, Any]) -> dict[str, Any]:
    info, revision = law.get("law_info") or {}, law.get("revision_info") or {}
    return {
        "law_id": info.get("law_id"),
        "law_num": info.get("law_num"),
        "law_title": revision.get("law_title"),
        "category": revision.get("category"),
    }


def resolve_law_number(number: str, fetch_json: FetchJson) -> tuple[dict[str, Any] | None, str | None]:
    """法令番号を法令API で引く。番号が一致する法令がちょうど1つのときだけ結びつける。"""
    if number.rsplit("第", 1)[0].endswith(_NOT_IN_LAW_API):
        return None, "not_in_law_api"
    try:
        answer = fetch_json(f"{LAW_API}?{urlencode({'law_num': number, 'limit': 5})}")
    except Exception as error:  # 取得できない・JSON でない
        return None, f"error: {type(error).__name__}"
    laws = answer.get("laws") if isinstance(answer, dict) else None
    if not isinstance(laws, list):
        return None, "error: unexpected_response"
    hits = [
        law for law in laws if isinstance(law, dict) and (law.get("law_info") or {}).get("law_num") == number
    ]
    if not hits:
        return None, "not_found"
    if len(hits) > 1:
        return None, "ambiguous"
    return _linked(hits[0]), None


def resolve_laws(references: list[Reference], fetch_json: FetchJson, limit: int = MAX_LAW_LOOKUPS) -> int:
    """一覧に無い法令の候補と法令番号を法令API で引く。引いた件数を返す。上限を超えた分は引かない。"""
    looked = 0
    for reference in references:
        if reference.kind not in ("law_candidate", "law_number") or reference.listed_source_id:
            continue
        if reference.kind == "law_number" and reference.title.rsplit("第", 1)[0].endswith(_NOT_IN_LAW_API):
            reference.law_note = "not_in_law_api"
            continue
        if looked >= limit:
            reference.law_note = "not_looked_up"
            continue
        looked += 1
        if reference.kind == "law_number":
            reference.law, reference.law_note = resolve_law_number(reference.title, fetch_json)
        else:
            reference.law, reference.law_note = resolve_law(reference.title, fetch_json)
    return looked


def merge_same_laws(references: list[Reference]) -> list[Reference]:
    """法令API で同じ法令ID に結びついた参照（正式名・略称・法令番号）を1つにまとめる。題名は法令API の正式名にする。"""
    merged: dict[str, Reference] = {}
    out: list[Reference] = []
    for reference in references:
        law_id = (reference.law or {}).get("law_id")
        if not law_id:
            out.append(reference)
            continue
        first = merged.get(law_id)
        if first is None:
            official = reference.law.get("law_title") or reference.title
            names = [reference.title, *reference.aliases]
            first = Reference(
                official, "law_candidate", list(reference.citations), [], None, reference.law, None
            )
            merged[law_id] = first
            out.append(first)
        else:
            names = [reference.title, *reference.aliases]
            first.citations += [c for c in reference.citations if c not in first.citations]
        for name in names:
            if key_of(name) != first.key and name not in first.aliases:
                first.aliases.append(name)
    # 鉤括弧の中に書かれた名前が、法令番号から引いた法令の正式名と同じなら、同じ法令としてまとめる。
    official = {reference.key: reference for reference in merged.values()}
    kept = []
    for reference in out:
        law = official.get(reference.key)
        if law is not None and law is not reference and not reference.law:
            law.citations += [c for c in reference.citations if c not in law.citations]
            law.aliases += [a for a in reference.aliases if key_of(a) != law.key and a not in law.aliases]
            # 一覧にある参照は法令API で引いていない。まとめた先が「一覧に無い」にならないよう、出典の id を引き継ぐ。
            law.listed_source_id = law.listed_source_id or reference.listed_source_id
            continue
        kept.append(reference)
    return sorted(kept, key=lambda r: (-len(r.citations), r.title))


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
