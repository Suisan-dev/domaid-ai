"""照合に使う文書の一覧と、取り込んだ断片の保存先。

二層の構成（設計 https://claude.ai/artifact/YDHbH4dNjZETCNhSXQ4QUp ）にそろえ、保存先を二つに分ける。

- ストック：リポジトリの `corpus/catalog.json`。人がレビューしてコミットした一覧で、どちらの保存先でも読むだけにする。
- その場で集めたもの（人が了承した収集の文書と、一覧にない特徴）と、取り込んだ断片：保存先に書く。

保存先は二つある。

- PostgresStore（DOMAID_AI_DATABASE_URL を設定したとき）：複数のサーバー・利用者から同時に書き込み、ディスクが消える
  環境（コンテナ）で動かすため（2026-12-11 本人判断。SQLite は使わない）。同じURLの二重登録は一意の制約で防ぐ。
- FileStore（設定しないとき）：`corpus/catalog.json` を書き換え、断片を `corpus/data/` に置く。手元で1つのプロセスから
  使うためのもので、複数のサーバーから書くと排他が効かない。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .corpus import (
    Catalog,
    Chunk,
    Group,
    IngestRecord,
    Snapshot,
    Source,
    Trait,
    load_catalog,
    read_snapshot_files,
    write_snapshot,
)
from .usage import UsageEvent, event_from_dict, event_to_dict

COLLECTED_DOMAIN = "collected"
COLLECTED_GROUP = "collected"
COLLECTED_LABEL = "収集した文書（人が了承）"


class Store(Protocol):
    name: str
    corpus: Path

    def catalog(self) -> Catalog:
        """ストックの一覧に、その場で集めて了承したものを合わせた一覧。"""
        ...

    def snapshots(self) -> dict[str, Snapshot]:
        """取り込み済みの文書の、取得記録と断片。文書ごとに、同じ時点の取得記録と断片を返す。"""
        ...

    def save_snapshot(self, record: IngestRecord, chunks: list[Chunk]) -> None:
        """文書の取得記録と断片を、まとめて置き換える（途中で失敗したら以前の版が残る）。"""
        ...

    def add_collected(self, source: Source, new_trait: Trait | None) -> Source | None:
        """了承した収集の文書を足す。同じURL（source.collected['url']）が既にあれば足さずに、その出典を返す。"""
        ...

    def record_usage(self, event: UsageEvent) -> None:
        """モデルの呼び出し1回の利用額を記録する（usage.py）。"""
        ...

    def usage_since(self, provider: str, since: datetime) -> list[UsageEvent]: ...


def store_of(target: Store | Path) -> Store:
    """Store をそのまま返す。ディレクトリ（Path）なら、そのディレクトリの FileStore にする。"""
    if isinstance(target, Path):
        return FileStore(target)
    return target


def open_store(corpus: Path, database_url: str | None) -> Store:
    if database_url:
        return PostgresStore(database_url, corpus)
    return FileStore(corpus)


def with_collected(stock: dict[str, Any], rows: list[tuple[Source, Trait | None]]) -> dict[str, Any]:
    """ストックの一覧（JSON）に、了承した収集の文書と、そのとき足した特徴を合わせる。"""
    raw = json.loads(json.dumps(stock))
    if rows:
        raw.setdefault("domains", {}).setdefault(COLLECTED_DOMAIN, COLLECTED_LABEL)
        if not any(g.get("id") == COLLECTED_GROUP for g in raw.setdefault("groups", [])):
            raw["groups"].append(Group(id=COLLECTED_GROUP, label=COLLECTED_LABEL).model_dump())
    for source, trait in rows:
        if trait is not None:
            raw.setdefault("traits", []).append(trait.model_dump())
        raw.setdefault("sources", []).append(source.model_dump())
    return raw


def _collected_url(source: Source) -> str:
    url = (source.collected or {}).get("url")
    if not url:
        raise ValueError("収集の文書には collected.url が必要です")
    return url


def _existing(catalog: Catalog, url: str) -> Source | None:
    for source in catalog.sources:
        if (source.collected and source.collected.get("url") == url) or any(
            d.url == url for d in source.documents
        ):
            return source
    return None


# ---- ファイル ----

_FILE_LOCK = threading.Lock()


class FileStore:
    name = "file"

    def __init__(self, corpus: Path):
        self.corpus = corpus

    def catalog(self) -> Catalog:
        return load_catalog(self.corpus)

    def snapshots(self) -> dict[str, Snapshot]:
        return read_snapshot_files(self.corpus)

    def save_snapshot(self, record: IngestRecord, chunks: list[Chunk]) -> None:
        write_snapshot(self.corpus, record, chunks)

    def add_collected(self, source: Source, new_trait: Trait | None) -> Source | None:
        url = _collected_url(source)
        with _FILE_LOCK:
            path = self.corpus / "catalog.json"
            raw = json.loads(path.read_text(encoding="utf-8"))
            existing = _existing(Catalog.model_validate(raw), url)
            if existing:
                return existing
            merged = with_collected(raw, [(source, new_trait)])
            # 書く前に一覧として読めることを確かめる（読めない一覧を書くと、以後すべての要求が失敗する）。
            Catalog.model_validate(merged)
            _write_atomically(path, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
        return None

    # 利用額の記録。取り込んだ断片と同じく、リポジトリに入れないディレクトリに置く。
    def _usage_path(self) -> Path:
        return self.corpus / "data" / "usage.jsonl"

    def record_usage(self, event: UsageEvent) -> None:
        path = self._usage_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with _FILE_LOCK, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event_to_dict(event), ensure_ascii=False) + "\n")

    def usage_since(self, provider: str, since: datetime) -> list[UsageEvent]:
        path = self._usage_path()
        if not path.exists():
            return []
        found = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = event_from_dict(json.loads(line))
            if event.provider == provider and datetime.fromisoformat(event.at) >= since:
                found.append(event)
        return found


def _write_atomically(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as f:
        f.write(text)
        temporary = Path(f.name)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


# ---- PostgreSQL ----

# 版ごとの変更。足すときは末尾に足し、既にある版は書き換えない（動いているデータベースには適用済みのため）。
MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE collected_sources (
            id text PRIMARY KEY,
            url text NOT NULL UNIQUE,
            source jsonb NOT NULL,
            new_trait jsonb,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE ingested_documents (
            document_id text PRIMARY KEY,
            record jsonb NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE chunks (
            document_id text NOT NULL REFERENCES ingested_documents (document_id) ON DELETE CASCADE,
            seq integer NOT NULL,
            id text NOT NULL,
            source_id text NOT NULL,
            page text NOT NULL,
            text text NOT NULL,
            PRIMARY KEY (document_id, seq)
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE usage_events (
            id bigserial PRIMARY KEY,
            at timestamptz NOT NULL,
            provider text NOT NULL,
            purpose text NOT NULL,
            requested_model text NOT NULL,
            response_model text,
            response_id text,
            input_tokens bigint NOT NULL,
            output_tokens bigint NOT NULL,
            cached_input_tokens bigint NOT NULL,
            cache_write_tokens bigint NOT NULL,
            web_search_requests integer NOT NULL,
            cost_usd numeric(14, 6) NOT NULL,
            priced boolean NOT NULL
        );
        CREATE INDEX usage_events_provider_at ON usage_events (provider, at);
        """,
    ),
]

# 変更の適用と、収集の文書を足す処理を、複数のサーバーの間で一つずつにするための鍵（pg_advisory_lock）。
_MIGRATE_LOCK = 0x646F6D61  # "doma"
_COLLECT_LOCK = 0x636F6C6C  # "coll"


class PostgresStore:
    name = "postgres"

    def __init__(self, database_url: str, corpus: Path):
        import psycopg

        self._psycopg = psycopg
        self.database_url = database_url
        self.corpus = corpus
        self.migrate()

    def _connect(self):
        return self._psycopg.connect(self.database_url, autocommit=False)

    def migrate(self) -> list[int]:
        """未適用の変更を版の順に適用する。複数のサーバーが同時に起動しても、一つずつ適用する。"""
        applied_now = []
        with self._connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATE_LOCK,))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations"
                " (version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            for version, sql in MIGRATIONS:
                if version in done:
                    continue
                conn.execute(sql)
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
                applied_now.append(version)
        return applied_now

    def _rows(self, conn) -> list[tuple[Source, Trait | None]]:
        rows = conn.execute(
            "SELECT source, new_trait FROM collected_sources ORDER BY created_at, id"
        ).fetchall()
        return [
            (Source.model_validate(source), Trait.model_validate(trait) if trait is not None else None)
            for source, trait in rows
        ]

    def catalog(self) -> Catalog:
        stock = json.loads((self.corpus / "catalog.json").read_text(encoding="utf-8"))
        with self._connect() as conn:
            rows = self._rows(conn)
        return Catalog.model_validate(with_collected(stock, rows))

    def snapshots(self) -> dict[str, Snapshot]:
        found: dict[str, Snapshot] = {}
        with self._connect() as conn:
            # 取得記録と断片を同じ時点で読む（読んでいる間に取り込みが終わっても、混ざらない）。
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            records = {
                document_id: IngestRecord(**record)
                for document_id, record in conn.execute(
                    "SELECT document_id, record FROM ingested_documents ORDER BY document_id"
                )
            }
            chunks: dict[str, list[Chunk]] = {k: [] for k in records}
            for document_id, chunk_id, source_id, page, text in conn.execute(
                "SELECT document_id, id, source_id, page, text FROM chunks ORDER BY document_id, seq"
            ):
                chunks[document_id].append(Chunk(chunk_id, source_id, document_id, page, text))
        for document_id, record in records.items():
            if len(chunks[document_id]) != record.chunks:
                raise ValueError(f"取り込みの記録と断片が一致しません: {document_id}")
            found[document_id] = Snapshot(record, tuple(chunks[document_id]))
        return found

    def save_snapshot(self, record: IngestRecord, chunks: list[Chunk]) -> None:
        if any(c.document_id != record.document_id for c in chunks) or len(chunks) != record.chunks:
            raise ValueError(f"取り込みの記録と断片が一致しません: {record.document_id}")
        with self._connect() as conn:
            # 同じ文書を同時に取り込んだときは、後から書いたほうが残る（行の鍵で一つずつ置き換える）。
            conn.execute(
                "INSERT INTO ingested_documents (document_id, record) VALUES (%s, %s)"
                " ON CONFLICT (document_id) DO UPDATE SET record = EXCLUDED.record, updated_at = now()",
                (record.document_id, self._psycopg.types.json.Jsonb(asdict(record))),
            )
            conn.execute("DELETE FROM chunks WHERE document_id = %s", (record.document_id,))
            with (
                conn.cursor() as cursor,
                cursor.copy("COPY chunks (document_id, seq, id, source_id, page, text) FROM STDIN") as copy,
            ):
                for seq, chunk in enumerate(chunks):
                    copy.write_row(
                        (chunk.document_id, seq, chunk.id, chunk.source_id, chunk.page, chunk.text)
                    )

    def add_collected(self, source: Source, new_trait: Trait | None) -> Source | None:
        url = _collected_url(source)
        Jsonb = self._psycopg.types.json.Jsonb
        stock = json.loads((self.corpus / "catalog.json").read_text(encoding="utf-8"))
        with self._connect() as conn:
            # 了承を一つずつ処理する（同じURLや同じ特徴の id を、別のサーバーが同時に足しても重ならない）。
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_COLLECT_LOCK,))
            rows = self._rows(conn)
            current = Catalog.model_validate(with_collected(stock, rows))
            existing = _existing(current, url)
            if existing:
                return existing
            # 足したあとの一覧が読めることを確かめる（特徴の id の重複などを、書く前に見つける）。
            Catalog.model_validate(with_collected(stock, [*rows, (source, new_trait)]))
            conn.execute(
                "INSERT INTO collected_sources (id, url, source, new_trait) VALUES (%s, %s, %s, %s)",
                (
                    source.id,
                    url,
                    Jsonb(source.model_dump()),
                    Jsonb(new_trait.model_dump()) if new_trait else None,
                ),
            )
        return None

    _USAGE_COLUMNS = (
        "at, provider, purpose, requested_model, response_model, response_id, input_tokens, output_tokens,"
        " cached_input_tokens, cache_write_tokens, web_search_requests, cost_usd, priced"
    )

    def record_usage(self, event: UsageEvent) -> None:
        values = event_to_dict(event)
        names = [n.strip() for n in self._USAGE_COLUMNS.split(",")]
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO usage_events ({self._USAGE_COLUMNS}) VALUES ({', '.join(['%s'] * len(names))})",
                [values[n] for n in names],
            )

    def usage_since(self, provider: str, since: datetime) -> list[UsageEvent]:
        names = [n.strip() for n in self._USAGE_COLUMNS.split(",")]
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {self._USAGE_COLUMNS} FROM usage_events WHERE provider = %s AND at >= %s ORDER BY at, id",
                (provider, since),
            ).fetchall()
        found = []
        for row in rows:
            raw = dict(zip(names, row, strict=True))
            raw["at"] = raw["at"].isoformat()
            raw["cost_usd"] = float(raw["cost_usd"])
            found.append(event_from_dict(raw))
        return found
