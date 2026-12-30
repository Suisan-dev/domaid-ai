"""文書の要求の一覧（要求の地図の元データ）。

文書ごとに `corpus/requirements/<文書ID>.json` に置く。AIが下書きし、人がレビューしてコミットするストックで、
どちらの保存先（ファイル・PostgreSQL）でも読むだけにする。

要求ごとの確かめ方の区分（試す・調べる・聞く・基盤の外）はここでは決めない。domaid が、自分の観測の種類と
故障の一覧から決める（domaid の docs/詳細設計/API設計/要求の地図.md）。このモジュールは、データの形を
確かめ、取り込んだ文書の版（SHA-256）と結び付けて返すだけで、モデルは呼ばない。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .corpus import Catalog, IngestRecord

# 文書ID・要求ID・観測の種類・故障の名前の形。パスに使うので、区切りや `..` を含められない形にする。
DOCUMENT_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
IDENTIFIER = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
SNAKE = r"^[a-z][a-z0-9_]{0,63}$"
MAX_REQUIREMENTS = 2000

# 要求の地図で軸ごとの割合を出すための分類（domaid の #362・#367・#368）。値の意味は docs/design.md の「文書の要求の一覧」。
Rasis = Literal["reliability", "availability", "serviceability", "integrity", "security"]
# IPA 共通フレーム2013（JIS X 0160:2012 ベース）のプロセスの大きなまとまり。下位のプロセスまでは分けない。
Process = Literal[
    "agreement", "development", "operation", "maintenance", "disposal", "support", "organization"
]
# V字モデルのテストの段階。operation は運用テスト（受入れ）。
TestLevel = Literal["unit", "integration", "system", "operation"]
# その決まりを負う側（2026-12-30 の方針「開発者がどこまでの責任を負うべきか」）。値の意味は docs/design.md。
# developer（作る人）、operator（動かす人）、organization（使う組織）、platform（利用している基盤の提供者）。
Owner = Literal["developer", "operator", "organization", "platform"]
RASIS: tuple[str, ...] = get_args(Rasis)
OWNERS: tuple[str, ...] = get_args(Owner)
PROCESSES: tuple[str, ...] = get_args(Process)
TEST_LEVELS: tuple[str, ...] = get_args(TestLevel)


class RequirementsError(ValueError):
    """要求の一覧のデータが不正。"""


class Requirement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=IDENTIFIER)
    text: str = Field(min_length=1, max_length=4000)
    # 取り込んだ文書のページ（PDFは1始まりの番号、Markdownはファイル名）。
    page: str = Field(min_length=1, max_length=200)
    # 動かして確かめるときの観測の種類（domaid の ObservationKind の ID）。動かさずに確かめるものは null。
    # domaid の知らない種類も書ける（domaid が「基盤の外」に分ける）。
    observation: str | None = Field(default=None, pattern=SNAKE)
    # 観測に必要な故障（domaid の TrialFault の ID か、domaid にない故障の名前）。要らなければ null。
    needed_fault: str | None = Field(default=None, pattern=SNAKE)
    # observation が null のときだけ書く。code（コードを読む）、declaration（宣言との突き合わせ）、
    # interview（人の申告・文書・体制）。
    confirm_by: Literal["code", "declaration", "interview"] | None = None
    reviewed: bool = False
    # 当たる観点・工程・テストの段階。複数に当たることがあるので配列。分からなければ空。
    rasis: list[Rasis] = Field(default_factory=list, max_length=5)
    processes: list[Process] = Field(default_factory=list, max_length=7)
    test_levels: list[TestLevel] = Field(default_factory=list, max_length=4)
    # 決まりを負う側。分け合うものは複数。人が決めるまでは空（未分類）で、下書きの AI には書かせない。
    owners: list[Owner] = Field(default_factory=list, max_length=4)
    # 下書きで AI が書いた、仕分けの理由（domaid の一覧にない観測の種類・故障を挙げた理由を含む）。人が確かめる手がかり。
    note: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _one_way_to_confirm(self) -> Requirement:
        if self.text.strip() != self.text or not self.text.strip():
            raise ValueError("要求の文の前後に空白を入れないでください")
        if self.observation is None and self.confirm_by is None:
            raise ValueError(f"{self.id}: observation か confirm_by のどちらかが要ります")
        if self.observation is not None and self.confirm_by is not None:
            raise ValueError(f"{self.id}: observation と confirm_by は同時に書けません")
        if self.observation is None and self.needed_fault is not None:
            raise ValueError(f"{self.id}: needed_fault は observation があるときだけ書けます")
        for name, values in (
            ("rasis", self.rasis),
            ("processes", self.processes),
            ("test_levels", self.test_levels),
            ("owners", self.owners),
        ):
            if len(set(values)) != len(values):
                raise ValueError(f"{self.id}: {name} の値が重なっています")
        return self


class RequirementList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    document_id: str
    # 要求を書き出したときに読んだ文書の SHA-256。取り込み直して版が変わったら、古い一覧だと分かるようにする。
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    requirements: list[Requirement] = Field(max_length=MAX_REQUIREMENTS)

    @model_validator(mode="after")
    def _unique_ids(self) -> RequirementList:
        seen: set[str] = set()
        for r in self.requirements:
            if r.id in seen:
                raise ValueError(f"要求のIDが重なっています: {r.id}")
            seen.add(r.id)
        return self


def path_of(corpus: Path, document_id: str) -> Path:
    if not DOCUMENT_ID.match(document_id):
        raise RequirementsError(f"文書IDの形が不正です: {document_id!r}")
    return corpus / "requirements" / f"{document_id}.json"


def load(corpus: Path, document_id: str) -> RequirementList | None:
    """文書の要求の一覧を読む。ファイルが無ければ None。形が不正なら RequirementsError。"""
    path = path_of(corpus, document_id)
    if not path.is_file():
        return None
    try:
        data = RequirementList.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, ValidationError) as error:
        raise RequirementsError(f"{path.name} の形が不正です: {error}") from error
    if data.document_id != document_id:
        raise RequirementsError(f"{path.name} の document_id が {data.document_id!r} です")
    return data


def response(data: RequirementList, catalog: Catalog, record: IngestRecord | None) -> dict[str, Any]:
    """domaid に返す形。出典は照合の候補と同じ `{document, page, sha256}` を含める。"""
    source, document = catalog.find(data.document_id)
    current = record.sha256 if record is not None else None
    return {
        "document_id": document.id,
        "source_id": source.id,
        "document": document.listed_title,
        "version": document.version,
        "domain": source.domain,
        "sha256": data.sha256,
        "current_sha256": current,
        # 一覧を書き出したときの文書と、今取り込んでいる文書の版が違う（取り込んでいない場合も含む）。
        "stale": current != data.sha256,
        "counts": {
            "total": len(data.requirements),
            "reviewed": sum(r.reviewed for r in data.requirements),
        },
        "requirements": [
            {
                "id": r.id,
                "text": r.text,
                "citation": {"document": document.listed_title, "page": r.page, "sha256": data.sha256},
                "observation": r.observation,
                "needed_fault": r.needed_fault,
                "confirm_by": r.confirm_by,
                "reviewed": r.reviewed,
                "rasis": list(r.rasis),
                "processes": list(r.processes),
                "test_levels": list(r.test_levels),
                "owners": list(r.owners),
                "note": r.note,
            }
            for r in data.requirements
        ],
    }


__all__ = ["Requirement", "RequirementList", "RequirementsError", "load", "path_of", "response"]
