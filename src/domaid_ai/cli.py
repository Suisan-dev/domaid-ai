"""運営者が使うコマンド。文書の取り込み・一覧・要求の一覧の下書き・サーバーの起動。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import corpus as corpus_module
from .config import ConfigError, ModelConfig, corpus_dir, database_url, reject_old_names
from .store import open_store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="domaid-ai")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sources", help="照合に使う文書の一覧と、取り込みの状況")
    ingest = sub.add_parser("ingest", help="文書を取り込む")
    ingest.add_argument("document_id", nargs="?")
    ingest.add_argument(
        "--all", action="store_true", help="一覧のすべての文書（取得できないものは理由を出して飛ばす）"
    )
    ingest.add_argument("--file", type=Path, help="運営者が取得したファイルから取り込む")
    requirements = sub.add_parser("requirements", help="文書の要求の一覧")
    requirements_sub = requirements.add_subparsers(dest="requirements_command", required=True)
    draft = requirements_sub.add_parser("draft", help="取り込んだ文書から、AIで要求の一覧の下書きを作る")
    draft.add_argument("document_id")
    draft.add_argument(
        "--output", type=Path, help="書き出す先（既定は corpus/requirements/<文書ID>.json。既にあれば止める）"
    )
    draft.add_argument("--max-calls", type=int, default=40, help="モデルを呼ぶ回数の上限（既定 40）")
    draft.add_argument("--dry-run", action="store_true", help="モデルを呼ばず、呼ぶ回数だけを出す")
    refs = sub.add_parser("references", help="取り込んだ文書が参照している文書の名前と、一覧にあるかを出す")
    refs.add_argument(
        "--resolve-laws",
        action="store_true",
        help="一覧に無い法令の候補を e-Gov 法令API で引く（外部へ接続する）",
    )
    refs.add_argument("--json", action="store_true", help="JSON で出す")
    listing = sub.add_parser(
        "list-page", help="了承済みの発行元の一覧ページから文書の候補を拾う（一覧ページだけを取得する）"
    )
    listing.add_argument("page_url", nargs="?")
    listing.add_argument(
        "--all",
        action="store_true",
        help="読む一覧ページの一覧（corpus/list_pages.json）をすべて読み、発行元ごとに参照と照らし合わせる",
    )
    listing.add_argument("--trait", action="append", default=[], help="条件にする特徴の id（繰り返せる）")
    listing.add_argument("--json", action="store_true", help="JSON で出す")
    serve = sub.add_parser("serve", help="HTTP APIを起動する")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)
    args = parser.parse_args(argv)
    try:
        reject_old_names()
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        store = open_store(corpus_dir(), database_url())
    except Exception as error:  # データベースに接続できない・変更を適用できない
        print(f"保存先を開けません: {type(error).__name__}: {error}"[:500], file=sys.stderr)
        return 2

    if args.command == "sources":
        catalog = store.catalog()
        records = corpus_module.records(store)
        print(f"保存先: {store.name}")
        for source in catalog.sources:
            print(f"{source.id}  {source.title}（{source.publisher}、分野：{catalog.domain_label(source)}）")
            for d in source.documents:
                state = (
                    f"取り込み済み {records[d.id].fetched_at} sha256={records[d.id].sha256[:12]}…"
                    if d.id in records
                    else "未取り込み"
                )
                print(f"  {d.id}  {state}  {d.listed_title}")
        return 0

    if args.command == "ingest":
        catalog = store.catalog()
        if args.all:
            documents = [d for s in catalog.sources for d in s.documents]
            # 取得先のない文書（人が入手したファイルで取り込む文書）は --all では取り込めないので、案内だけ出す。
            for d in documents:
                if not d.url and not d.git:
                    print(
                        f"{d.id}: 取得先がないので飛ばします（domaid-ai ingest {d.id} --file で取り込む）",
                        file=sys.stderr,
                    )
            ids = [d.id for d in documents if d.url or d.git]
        else:
            ids = [args.document_id]
        if not ids or ids == [None]:
            parser.error("文書のIDか --all を指定してください")
        failed = 0
        for document_id in ids:
            try:
                if args.file is not None:
                    _warn_if_title_missing(catalog, document_id, args.file)
                record = corpus_module.ingest(store, document_id, args.file)
                print(json.dumps(asdict(record), ensure_ascii=False))
            except Exception as error:  # 取得できない文書は理由を出して続ける
                failed += 1
                print(f"{document_id}: 取り込めません: {error}", file=sys.stderr)
        return 1 if failed else 0

    if args.command == "requirements":
        return _requirements(args, store)

    if args.command == "references":
        return _references(args, store)

    if args.command == "list-page":
        return _list_page(args, store)

    if args.command == "serve":
        import uvicorn

        from .server import create_app

        token = os.environ.get("DOMAID_AI_TOKEN", "")
        try:
            config = ModelConfig.from_env()
        except ConfigError as error:
            print(error, file=sys.stderr)
            return 2
        # すべての呼び出しの利用額を保存先に記録し、月の上限を確かめる（usage.py）。
        try:
            model = _metered_model(store)
        except ConfigError as error:
            print(error, file=sys.stderr)
            return 2
        note = (
            ""
            if config
            else "運営者が DOMAID_AI_PROVIDER・DOMAID_AI_MODEL と認証（ANTHROPIC_API_KEY・OPENAI_API_KEY、または DOMAID_AI_AUTH=proxy）を設定する必要があります。"
        )
        from .discover import limits_from_env

        try:
            limits = limits_from_env()
        except ConfigError as error:
            print(error, file=sys.stderr)
            return 2
        try:
            app = create_app(token=token, corpus=store, model=model, model_note=note, discover_limits=limits)
        except ValueError as error:
            print(f"DOMAID_AI_TOKEN: {error}", file=sys.stderr)
            return 2
        uvicorn.run(app, host=args.host, port=args.port)
        return 0
    return 2


def _list_page(args: argparse.Namespace, store: Any) -> int:
    """一覧ページから文書の候補を拾う。モデルは呼ばず、一覧に足さない（了承は /v1/sources/collected）。"""
    from . import references as references_module
    from .collect import CollectError
    from .listing import ListRequest, fetch_listing_page, list_documents

    catalog = store.catalog()
    cache: list = []

    def load() -> list:
        if not cache:
            cache.append(
                references_module.mark_listed(
                    references_module.extract(corpus_module.load_chunks(store)), catalog
                )
            )
        return cache[0]

    if args.all:
        return _list_all_pages(args, catalog, load)
    if not args.page_url:
        print("一覧ページの URL か --all を指定してください", file=sys.stderr)
        return 2
    try:
        result = list_documents(
            ListRequest(page_url=args.page_url, traits=args.trait), catalog, fetch_listing_page, load
        )
    except (CollectError, OSError) as error:
        print(f"一覧ページから拾えません: {error}"[:500], file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(
        f"{result['publisher']}の一覧ページから {len(result['candidates'])}件（除いたもの {result['excluded']}）"
    )
    for c in result["candidates"]:
        mark = "推定" if c["title_from"] == "preceding_text" else "リンク"
        ref = f" ／参照あり: {c['referenced_as']}" if c["referenced_as"] else ""
        print(f"- [{c['status']}] {c['title']}（題名: {mark}）{ref}\n  {c['url']}")
    print(result["limits"])
    return 0


def _list_all_pages(args: argparse.Namespace, catalog: Any, load: Any) -> int:
    """読む一覧ページをすべて読み、発行元ごとに参照と照らし合わせる。読めないページは理由を出して続ける。"""
    from .collect import CollectError
    from .listing import (
        OVERLAP_LIMITS,
        ListRequest,
        fetch_listing_page,
        list_documents,
        load_list_pages,
        overlap_by_issuer,
    )

    try:
        pages = load_list_pages(corpus_dir(), catalog)
    except ValueError as error:
        print(str(error)[:500], file=sys.stderr)
        return 2
    if not pages:
        print("読む一覧ページがありません（corpus/list_pages.json）", file=sys.stderr)
        return 2
    results: dict[str, dict] = {}
    for page in pages:
        try:
            results[page.url] = list_documents(
                ListRequest(page_url=page.url, traits=page.traits), catalog, fetch_listing_page, load
            )
        except (CollectError, OSError) as error:
            results[page.url] = {"error": str(error)[:300]}
    overlap = overlap_by_issuer(pages, results, load())
    if args.json:
        pages_out = [{"url": p.url, "label": p.label, "issuer": p.issuer, **results[p.url]} for p in pages]
        print(
            json.dumps(
                {"limits": OVERLAP_LIMITS, "pages": pages_out, "by_issuer": overlap},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    for page in pages:
        result = results[page.url]
        if "error" in result:
            print(f"- {page.label}（{page.issuer}）: 読めません: {result['error']}")
            continue
        referenced = sum(1 for c in result["candidates"] if c["referenced_as"])
        print(
            f"- {page.label}（{page.issuer}）: {len(result['candidates'])}件、参照と同じ題名 {referenced}件"
        )
    for row in overlap:
        print(
            f"{row['issuer']}: 参照の前後にこの発行元が書かれた参照 {row['attributed']}件、"
            f"一覧ページに載っていた参照 {row['on_pages']}件、両方 {len(row['both'])}件"
        )
    print(OVERLAP_LIMITS)
    return 0


def _references(args: argparse.Namespace, store: Any) -> int:
    """取り込んだ文書が参照している文書の名前を出す。モデルは呼ばない。"""
    from . import references as references_module

    found = references_module.mark_listed(
        references_module.extract(corpus_module.load_chunks(store)), store.catalog()
    )
    if args.resolve_laws:
        # 法令API へ送るのは、公開文書の本文にあった法令名だけ。
        references_module.resolve_laws(found, references_module.fetch_law_api)
        found = references_module.merge_same_laws(found)
    result = references_module.report(found)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    counts = result["counts"]
    print(
        f"参照されている文書の名前 {counts['references']}件（一覧にある {counts['listed']}件、一覧に無い {counts['unlisted']}件）"
    )
    for reference in found:
        where = "、".join(f"{c.document_id} p{c.page}" for c in reference.citations[:3])
        more = f" ほか{len(reference.citations) - 3}か所" if len(reference.citations) > 3 else ""
        if reference.listed_source_id:
            state = f"一覧にある（{reference.listed_source_id}）"
        elif reference.law:
            state = f"一覧に無い。法令ID {reference.law['law_id']}（{reference.law['law_title']}）"
        elif reference.law_note:
            state = f"一覧に無い。法令API：{reference.law_note}"
        else:
            state = "一覧に無い"
        kind = {"law_candidate": "法令の候補", "law_number": "法令番号"}.get(reference.kind, "指針・基準など")
        also = f"\n    別の書き方：{'、'.join(reference.aliases)}" if reference.aliases else ""
        print(f"- {reference.title}［{kind}］{state}{also}\n    参照元：{where}{more}")
    print(result["limits"])
    return 0


def _metered_model(store: Any):
    """運営者の設定からモデルを作り、利用額を記録して月の上限を確かめる形で包む。設定がなければ None。"""
    from .llm import create_model
    from .usage import Budget, MeteredModel

    config = ModelConfig.from_env()
    if not config:
        return None
    return MeteredModel(
        create_model(config), provider=config.provider, ledger=store, budget=Budget.from_env()
    )


def _requirements(args: argparse.Namespace, store: Any) -> int:
    from . import requirements_draft as drafting

    catalog = store.catalog()
    try:
        catalog.find(args.document_id)
    except KeyError:
        print(f"一覧にない文書です: {args.document_id}", file=sys.stderr)
        return 2
    snapshot = store.snapshots().get(args.document_id)
    if snapshot is None:
        print(
            f"{args.document_id} は取り込まれていません（domaid-ai ingest {args.document_id}）",
            file=sys.stderr,
        )
        return 2
    calls = len(drafting.batches(snapshot.chunks))
    if args.dry_run:
        print(
            f"{args.document_id}: 断片 {len(snapshot.chunks)} 件、モデルを {calls} 回呼びます（上限 {args.max_calls} 回）"
        )
        return 0
    try:
        model = _metered_model(store)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 2
    if model is None:
        print("モデルが設定されていません（DOMAID_AI_PROVIDER・DOMAID_AI_MODEL と認証）", file=sys.stderr)
        return 2
    try:
        result = drafting.draft(args.document_id, snapshot, model, max_calls=args.max_calls)
        path = drafting.write(result.data, store.corpus, args.output)
    except Exception as error:  # 上限・応答の誤り・書き出し先の衝突は、理由を出して止める
        print(f"{args.document_id}: 下書きを作れません: {error}"[:1000], file=sys.stderr)
        return 1
    print(
        f"{path}: 要求 {len(result.data.requirements)} 件（すべて未確認）、受け取らなかった項目 {len(result.dropped)} 件、"
        f"モデルの呼び出し {result.calls} 回"
    )
    for item in result.dropped[:20]:
        print(f"  受け取らなかった: {item['reason']}: {item['text'][:60]}", file=sys.stderr)
    return 0


def _warn_if_title_missing(catalog: corpus_module.Catalog, document_id: str, file: Path) -> None:
    """収集で足した文書に別のファイルを取り込もうとしていないか、題名で確かめる（取り込みは止めない）。"""
    from .collect import title_location

    source, document = catalog.find(document_id)
    if source.origin != "collected":
        return
    data = file.read_bytes()
    try:
        pages = corpus_module.pages_of(file.name, data)
    except ValueError:
        return  # 形式の誤りは取り込みの側で理由を出す
    if title_location(document.listed_title, data, pages) is None:
        print(
            f"{document_id}: 注意: ファイルの冒頭にもPDFの文書情報にも題名「{document.listed_title}」の語が見つかりません。"
            "了承した文書と同じか確かめてください",
            file=sys.stderr,
        )


if __name__ == "__main__":
    sys.exit(main())
