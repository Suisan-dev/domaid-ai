"""照合に使う文書の一覧（catalog.json）と、取り込んだ断片。

取り込みは公開元（またはローカルのファイル）から行い、取得日・SHA-256・ページを記録する。
版の名称は取り込んだ文書を人が確認して記入し、ここでは推測しない。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

CHUNK_CHARS = 1200
SNAPSHOT = "snapshot.json"
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024


class GitLocation(BaseModel):
    repository: str
    ref: str
    path: str


class Document(BaseModel):
    id: str
    listed_title: str
    url: str | None = None
    git: GitLocation | None = None
    checked_on: str
    version: str | None = None
    fetch_note: str | None = None


class Source(BaseModel):
    id: str
    title: str
    publisher: str
    kind: str
    # 文書が想定する分野（Catalog.domains のキー）。分野を問わない文書は common。
    domain: str
    # 画面で並べる分類（Catalog.groups の id）。
    group: str
    # 照合の候補に入れる条件。推定した特徴（Catalog.traits の id）のどれかが当てはまれば入れる。
    # 分野を問わない文書（common）は空で、常に候補に入る。分野の文書は空にできない。
    applies_when: list[str] = Field(default_factory=list)
    page_url: str | None = None
    license_note: str
    documents: list[Document] = Field(default_factory=list)
    # 人が選んで一覧に載せた文書（curated）か、モデルが挙げた候補を人が了承して足した文書（collected）か。
    origin: Literal["curated", "collected"] = "curated"
    # collected のときの了承の記録（了承した人、日時、候補を挙げたモデルの呼び出し）。
    collected: dict[str, Any] | None = None


class Group(BaseModel):
    id: str
    label: str


class Signals(BaseModel):
    """特徴を推定する決定的な手がかり。

    英数字の語は、語の先頭が一致するものに当てる（fhir は fhir.resources や @medplum/fhirtypes に当たり、
    xfhir には当たらない）。大文字と小文字は区別しない。英数字を含まない語（和文）は、文字列として含むかで当てる。
    """

    model_config = ConfigDict(extra="forbid")

    # 依存関係の定義（package.json など）にある依存の名前。
    packages: list[str] = Field(default_factory=list)
    # ファイルのパス。
    paths: list[str] = Field(default_factory=list)
    # システムの説明の文。
    words: list[str] = Field(default_factory=list)


class Publisher(BaseModel):
    """文書を集めてよい発行元。host はそのホストか下位のホスト（例：go.jp なら www.mhlw.go.jp）に当てる。

    分野ごとの業界団体を一覧に手で書くことはしない（2026-12-11 本人の方針）。最初から置くのは分野を問わない
    発行元（政府機関・標準化団体など）だけで、分野の発行元は洗い出し（設計 https://claude.ai/artifact/YDHbH4dNjZETCNhSXQ4QUp ）
    で見つけ、人が了承したものを足す。

    fetch が manual の発行元（有償・会員向け・利用規約への同意が要る文書など）は、サーバーが取得しない。
    候補として挙げ、人が入手したファイルを取り込む（`domaid-ai ingest <文書ID> --file`）。
    """

    model_config = ConfigDict(extra="forbid")

    host: str = Field(pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
    name: str
    # 官公庁（government）・業界団体（industry）・標準化団体（standards）・学会（academic）・その他（other）。
    kind: Literal["government", "industry", "standards", "academic", "other"] = "other"
    # この発行元を許す特徴（Catalog.traits の id）。空なら分野を問わず許す。
    applies_to: list[str] = Field(default_factory=list)
    fetch: Literal["auto", "manual"] = "auto"
    note: str = ""
    # 洗い出しで見つけて人が了承した発行元の記録（了承した人・日時・根拠・洗い出しの記録）。ストックの発行元は None。
    approval: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _host_is_a_name(self) -> Publisher:
        # IP アドレスと punycode のホストは、似た名前の取り違えや内側への取得を防ぐため許さない。
        labels = self.host.split(".")
        if labels[-1].isdigit() or any(label.startswith("xn--") for label in labels):
            raise ValueError(f"発行元のホストに IP アドレスや punycode は使えません: {self.host}")
        return self

    def matches(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return host == self.host or host.endswith(f".{self.host}")


class Trait(BaseModel):
    """リポジトリの特徴（扱うデータ、使う場所など）。文書を選ぶ条件（Source.applies_when）に使う。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    signals: Signals


class Catalog(BaseModel):
    """照合に使う文書の一覧。分野（domains）と分類（groups）は一覧の側で定め、コードには書かない。

    domaid の画面は、照合の応答に含まれる分類の表示名と順番をそのまま使う。
    """

    schema_version: int
    note: str
    # 分野のキーと表示名。common は分野を問わない文書に使う。
    domains: dict[str, str]
    # 分類。並びは画面に示す順番。
    groups: list[Group]
    # 推定する特徴。分野の文書を選ぶ条件に使う。
    traits: list[Trait] = Field(default_factory=list)
    sources: list[Source]
    # 文書の収集（/v1/sources/propose）で検索・取得を許す発行元。
    publishers: list[Publisher] = Field(default_factory=list)

    @model_validator(mode="after")
    def _references_are_known(self) -> Catalog:
        if "common" not in self.domains:
            raise ValueError("domains には、分野を問わない文書に使う common が必要です")
        group_ids = [g.id for g in self.groups]
        if len(set(group_ids)) != len(group_ids):
            raise ValueError("groups の id が重複しています")
        for source in self.sources:
            if source.domain not in self.domains:
                raise ValueError(f"{source.id} の domain が domains にありません: {source.domain}")
            if source.group not in group_ids:
                raise ValueError(f"{source.id} の group が groups にありません: {source.group}")
        trait_ids = [t.id for t in self.traits]
        if len(set(trait_ids)) != len(trait_ids):
            raise ValueError("traits の id が重複しています")
        for source in self.sources:
            unknown = [t for t in source.applies_when if t not in trait_ids]
            if unknown:
                raise ValueError(f"{source.id} の applies_when が traits にありません: {unknown}")
            # 分野の文書に条件がないと、どのリポジトリでも候補に入り、分野で分けた意味がなくなる。
            if source.domain != "common" and not source.applies_when:
                raise ValueError(f"{source.id} は分野の文書なので applies_when が必要です")
            if source.domain == "common" and source.applies_when:
                raise ValueError(f"{source.id} は分野を問わない文書なので applies_when を付けません")
            if (source.origin == "collected") != (source.collected is not None):
                raise ValueError(f"{source.id} の origin と了承の記録（collected）が合いません")
        source_ids = [s.id for s in self.sources]
        if len(set(source_ids)) != len(source_ids):
            raise ValueError("sources の id が重複しています")
        hosts = [p.host for p in self.publishers]
        if len(set(hosts)) != len(hosts):
            raise ValueError("publishers の host が重複しています")
        for publisher in self.publishers:
            unknown = [t for t in publisher.applies_to if t not in trait_ids]
            if unknown:
                raise ValueError(f"発行元 {publisher.host} の applies_to が traits にありません: {unknown}")
        return self

    def publishers_for(self, trait_id: str | None) -> list[Publisher]:
        """その特徴の文書を集めるときに許す発行元。一覧にない特徴（trait_id が None）は分野を問わない発行元だけ。"""
        return [p for p in self.publishers if not p.applies_to or (trait_id and trait_id in p.applies_to)]

    def applicable(self, source: Source, traits: set[str]) -> bool:
        """推定した特徴で、この出典を照合の候補に入れるか。"""
        return not source.applies_when or bool(traits & set(source.applies_when))

    def domain_label(self, source: Source) -> str:
        return self.domains[source.domain]

    def trait_label(self, trait_id: str) -> str:
        return next(t.label for t in self.traits if t.id == trait_id)

    def group_label(self, source: Source) -> str:
        return next(g.label for g in self.groups if g.id == source.group)

    def find(self, document_id: str) -> tuple[Source, Document]:
        for source in self.sources:
            for document in source.documents:
                if document.id == document_id:
                    return source, document
        raise KeyError(f"一覧にない文書です: {document_id}")


def load_catalog(corpus: Path) -> Catalog:
    return Catalog.model_validate_json((corpus / "catalog.json").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Chunk:
    """文書の一部。id は `文書ID:p{ページ}:{連番}`。page は PDF のページ番号（1始まり）か、Markdownのファイル名。"""

    id: str
    source_id: str
    document_id: str
    page: str
    text: str


@dataclass(frozen=True)
class IngestRecord:
    document_id: str
    source_id: str
    origin: str
    sha256: str
    bytes: int
    fetched_at: str
    pages: int
    chunks: int
    first_lines: str


# 和文（かな・漢字・全角記号）。PDFの文字抽出では、和文の文字の間に空白が入ることがある。
_CJK = "\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef"
_CJK_GAP = re.compile(f"(?<=[{_CJK}])[ \t\u3000]+(?=[{_CJK}])")


def normalize(text: str) -> str:
    """和文の文字どうしの間の空白（改行以外）を詰める。英数字の語の間の空白は残す。"""
    return _CJK_GAP.sub("", text)


def split(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """空白をまとめ、段落の切れ目を優先して size 文字以内に分ける。"""
    text = normalize(text)
    paragraphs = [re.sub(r"[ \t　]+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    parts: list[str] = []
    current = ""
    for paragraph in filter(None, paragraphs):
        paragraph = re.sub(r"\s*\n\s*", " ", paragraph)
        while len(paragraph) > size:
            if current:
                parts.append(current)
                current = ""
            parts.append(paragraph[:size])
            paragraph = paragraph[size:]
        if len(current) + len(paragraph) + 1 > size and current:
            parts.append(current)
            current = ""
        current = f"{current}\n{paragraph}" if current else paragraph
    if current:
        parts.append(current)
    return parts


def pdf_pages(data: bytes) -> list[str]:
    from pypdf import PdfReader

    return [page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages]


class FetchError(OSError):
    """取得の失敗。status は HTTP の状態コード。"""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def fetch_url(url: str) -> bytes:
    # 環境のプロキシと証明書の設定に従う。リダイレクトは公開元の同じ文書への移動に限らないため追わない。
    with httpx.Client(timeout=120, follow_redirects=False, trust_env=True) as client:
        response = client.get(url)
    if response.status_code != 200:
        raise FetchError(f"{url} を取得できません（HTTP {response.status_code}）", response.status_code)
    if len(response.content) > MAX_DOCUMENT_BYTES:
        raise OSError(f"{url} が上限（{MAX_DOCUMENT_BYTES}バイト）を超えます")
    return response.content


def git_markdown(location: GitLocation) -> list[tuple[str, str]]:
    """指定したタグまたはコミット（40桁の16進）の、指定ディレクトリの Markdown を（ファイル名、本文）で返す。"""
    with tempfile.TemporaryDirectory() as directory:
        run = lambda *args: subprocess.run(args, check=True, capture_output=True, timeout=600)  # noqa: E731
        if re.fullmatch(r"[0-9a-f]{40}", location.ref):
            # タグのない取得元は、コミットを指定して固定する。
            run("git", "init", "-q", directory)
            run("git", "-C", directory, "remote", "add", "origin", location.repository)
            run("git", "-C", directory, "sparse-checkout", "set", location.path)
            run(
                "git",
                "-C",
                directory,
                "fetch",
                "-q",
                "--depth",
                "1",
                "--filter=blob:none",
                "origin",
                location.ref,
            )
            run("git", "-C", directory, "checkout", "-q", "FETCH_HEAD")
        else:
            run(
                "git",
                "clone",
                "-q",
                "--depth",
                "1",
                "--branch",
                location.ref,
                "--filter=blob:none",
                "--sparse",
                location.repository,
                directory,
            )
            run("git", "-C", directory, "sparse-checkout", "set", location.path)
        root = Path(directory) / location.path
        return [(p.name, p.read_text(encoding="utf-8")) for p in sorted(root.glob("*.md"))]


def ingest(
    target: Any, document_id: str, file: Path | None = None, fetched: bytes | None = None
) -> IngestRecord:
    """文書を取り込み、保存先（target：Store か、一覧のディレクトリ）に取得記録と断片を保存する。

    fetched は、直前に document.url から取得した本文（収集の了承で、確かめた本文をそのまま取り込むため）。
    """
    from .store import store_of

    store = store_of(target)
    record, chunks = prepare(store.catalog(), document_id, file, fetched)
    store.save_snapshot(record, chunks)
    return record


def prepare(
    catalog: Catalog, document_id: str, file: Path | None = None, fetched: bytes | None = None
) -> tuple[IngestRecord, list[Chunk]]:
    """文書を取得して断片に分け、取得記録を作る（保存はしない）。"""
    source, document = catalog.find(document_id)
    pages: list[tuple[str, str]]
    if fetched is not None and document.url:
        data = fetched
        origin = document.url
        pages = _pages_of(document.url, data)
    elif file is not None:
        data = file.read_bytes()
        origin = f"file:{file.name}（運営者が取得したファイル。取得元: {document.url or document.git}）"
        pages = _pages_of(file.name, data)
    elif document.url:
        data = fetch_url(document.url)
        origin = document.url
        pages = _pages_of(document.url, data)
    elif document.git:
        files = git_markdown(document.git)
        data = json.dumps(files, ensure_ascii=False).encode()
        origin = f"{document.git.repository}@{document.git.ref}:{document.git.path}"
        pages = files
    else:
        raise ValueError(f"取得先のない文書です: {document_id}")
    chunks = [
        Chunk(f"{document.id}:p{page}:{n}", source.id, document.id, page, text)
        for page, page_text in pages
        for n, text in enumerate(split(page_text), start=1)
    ]
    first = next((t for _, t in pages if t.strip()), "")
    record = IngestRecord(
        document_id=document.id,
        source_id=source.id,
        origin=origin,
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
        pages=len(pages),
        chunks=len(chunks),
        first_lines=" ".join(first.split())[:300],
    )
    return record, chunks


def write_snapshot(corpus: Path, record: IngestRecord, chunks: list[Chunk]) -> None:
    """取得記録と断片を一つのファイルにまとめ、一時ファイルから置き換える（ファイルに保存するとき）。

    読む側は、取得記録と断片が別の版になった状態を見ない。ここまでで失敗した場合は、以前の有効な版がそのまま残る。
    """
    out = corpus / "data" / record.document_id
    out.mkdir(parents=True, exist_ok=True)
    # 一時ファイルは取り込みごとに別の名前にする（同じプロセスで並行して取り込んでも混ざらない）。
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=out, prefix=f".{SNAPSHOT}.", suffix=".tmp", delete=False
    ) as f:
        temporary = Path(f.name)
    try:
        temporary.write_text(
            json.dumps({"record": asdict(record), "chunks": [asdict(c) for c in chunks]}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, out / SNAPSHOT)
    finally:
        temporary.unlink(missing_ok=True)


def pages_of(name: str, data: bytes) -> list[tuple[str, str]]:
    """（ページ、本文）の並び。PDF・Markdown・テキスト以外は ValueError。"""
    return _pages_of(name, data)


def _pages_of(name: str, data: bytes) -> list[tuple[str, str]]:
    if data[:5] == b"%PDF-":
        return [(str(i), text) for i, text in enumerate(pdf_pages(data), start=1)]
    if name.endswith((".md", ".txt")):
        return [("1", data.decode("utf-8"))]
    raise ValueError(f"PDF・Markdown・テキスト以外は取り込めません: {name}")


@dataclass(frozen=True)
class Snapshot:
    """一つの文書の、ある時点の取得記録と断片。必ず同じファイルから一緒に読む。"""

    record: IngestRecord
    chunks: tuple[Chunk, ...]


def load_snapshots(target: Any) -> dict[str, Snapshot]:
    """取り込み済みの文書を、文書ごとに取得記録と断片を一緒に読む（target は Store か一覧のディレクトリ）。"""
    from .store import store_of

    return store_of(target).snapshots()


def read_snapshot_files(corpus: Path) -> dict[str, Snapshot]:
    """ファイルに保存した取得記録と断片を、文書ごとに一度の読み込みで一緒に読む。"""
    found = {}
    for path in sorted((corpus / "data").glob(f"*/{SNAPSHOT}")):
        data = json.loads(path.read_text(encoding="utf-8"))
        record = IngestRecord(**data["record"])
        chunks = tuple(Chunk(**c) for c in data["chunks"])
        if len(chunks) != record.chunks or any(c.document_id != record.document_id for c in chunks):
            raise ValueError(f"取り込みの記録と断片が一致しません: {path}")
        found[record.document_id] = Snapshot(record, chunks)
    return found


def records(target: Any) -> dict[str, IngestRecord]:
    from .store import store_of

    return {k: s.record for k, s in store_of(target).snapshots().items()}


def chunks_of(snapshots: dict[str, Snapshot], source_ids: list[str] | None = None) -> list[Chunk]:
    return [
        c for s in snapshots.values() for c in s.chunks if source_ids is None or c.source_id in source_ids
    ]


def load_chunks(target: Any, source_ids: list[str] | None = None) -> list[Chunk]:
    return chunks_of(load_snapshots(target), source_ids)
