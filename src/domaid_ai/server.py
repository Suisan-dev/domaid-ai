"""domaidから呼ぶHTTP API。

認証は運営者が設定する共有トークン（ヘッダー X-Domaid-AI-Token）。モデルが未設定なら、
照合・対話は 503 と未設定の理由を返し、固定の文で代わりに答えない。
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from . import corpus as corpus_module
from . import discover as discover_module
from . import requirements as requirements_module
from .collect import ApproveRequest, CollectError, ProposeRequest, approve, propose
from .dialogue import DialogueError, ExplainRequest, TurnRequest, explain, turn
from .discover import (
    DiscoverError,
    DiscoverRequest,
    PublisherApproveRequest,
    PublisherRejectRequest,
    approve_publisher,
    reject_publisher,
)
from .flow import AskRequest, FlowError, PlanRequest, ask, plan
from .investigate import InvestigateError, InvestigateRequest, investigate
from .listing import FetchListing, ListRequest, fetch_listing_page, list_documents
from .llm import Model, ModelError
from .profile import ProfileRequest, profile
from .scan import ScanError, ScanRequest, scan, unknown_traits
from .store import Store, store_of
from .usage import BudgetExceeded, MeteredModel

MAX_BODY = 1024 * 1024


def _list_pages_of(store: Store, catalog) -> list[dict]:
    """ストックの読む一覧ページ（corpus/list_pages.json）。読めなければ空にする（収集の手がかりで、処理は止めない）。"""
    from .listing import load_list_pages

    corpus = getattr(store, "corpus", None)
    if corpus is None:
        return []
    try:
        pages = load_list_pages(Path(corpus), catalog)
    except (ValueError, OSError):
        return []
    return [{"url": p.url, "label": p.label, "issuer": p.issuer, "traits": p.traits} for p in pages]


def _references_of(store: Store, catalog) -> list:
    """取り込んだ断片から、参照されている文書の名前を拾い直す（モデルも法令API も呼ばない）。"""
    from . import references as references_module

    return references_module.mark_listed(references_module.extract(corpus_module.load_chunks(store)), catalog)


def model_failure(error: Exception) -> HTTPException:
    """処理の失敗を応答にする。月の上限で呼ばなかったときは 429、そのほかの失敗は 502。"""
    if isinstance(error, BudgetExceeded):
        return HTTPException(status_code=429, detail=str(error))
    return HTTPException(status_code=502, detail=str(error))


class BodyLimit:
    """入力の大きさを、実際に受け取ったバイト数で制限する（Content-Length の有無によらない）。

    本文をすべて受け取ってから処理へ渡すため、上限を超えた入力では処理（モデルの呼び出し）に進まない。
    """

    def __init__(self, app, limit: int = MAX_BODY):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None and (not length.isdigit() or int(length) > self.limit):
            return await self._reject(scope, receive, send)
        body = b""
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > self.limit:
                return await self._reject(scope, receive, send)
            more = message.get("more_body", False)
        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send):
        await JSONResponse({"error": "入力は1MiBまでです"}, status_code=413)(scope, receive, send)


def create_app(
    *,
    token: str,
    corpus: Store | Path | None,
    model: Model | None,
    model_note: str = "",
    fetch: Callable[[str], bytes] = corpus_module.fetch_url,
    fetch_page: discover_module.FetchPage = discover_module.fetch_page,
    # 一覧ページの取得（同じホストの中のリダイレクトを追う）。渡さなければ、fetch を渡したときはそれで取得する（試験用）。
    fetch_listing: FetchListing | None = None,
    discover_limits: tuple[int, int] = (discover_module.MAX_ROUNDS, discover_module.MAX_TOKENS),
) -> FastAPI:
    if len(token) < 16:
        raise ValueError("共有トークンは16文字以上にしてください")
    app = FastAPI(title="domaid-ai", docs_url=None, redoc_url=None, openapi_url=None)
    # 一覧と断片の保存先。ディレクトリを渡したときはファイル（手元で1つのプロセスから使う）。
    store = store_of(corpus) if corpus is not None else None
    if fetch_listing is None:
        fetch_listing = (
            fetch_listing_page
            if fetch is corpus_module.fetch_url
            else (lambda url, allowed: (url, fetch(url)))
        )

    app.add_middleware(BodyLimit)

    def authorized(x_domaid_ai_token: str = Header(default="")) -> None:
        if not hmac.compare_digest(x_domaid_ai_token.encode(), token.encode()):
            raise HTTPException(status_code=403, detail="トークンが一致しません")

    def require_model() -> Model:
        if model is None:
            raise HTTPException(status_code=503, detail=f"AIモデルが未設定です。{model_note}".strip())
        return model

    @app.get("/v1/health", dependencies=[Depends(authorized)])
    def health():
        records = corpus_module.records(store)
        return {
            "model": model.name if model else None,
            "model_status": "configured" if model else "not_configured",
            "storage": store.name,
            "ingested_documents": sorted(records),
        }

    @app.get("/v1/usage", dependencies=[Depends(authorized)])
    def usage():
        # 今月の利用額（見積もり）と上限。記録していないとき（モデルが未設定・試験）は記録なしと返す。
        if not isinstance(model, MeteredModel):
            return {"status": "not_recorded"}
        return {"status": "recorded", **model.report()}

    @app.get("/v1/sources", dependencies=[Depends(authorized)])
    def sources():
        catalog = store.catalog()
        records = corpus_module.records(store)
        return {
            "note": catalog.note,
            "domains": catalog.domains,
            "groups": [g.model_dump() for g in catalog.groups],
            "sources": [
                {
                    **source.model_dump(exclude={"documents"}),
                    "documents": [
                        {**d.model_dump(), "ingested": asdict(records[d.id]) if d.id in records else None}
                        for d in source.documents
                    ],
                }
                for source in catalog.sources
            ],
        }

    @app.get("/v1/requirements/{document_id}", dependencies=[Depends(authorized)])
    def requirements_endpoint(document_id: str):
        # 人がレビューしてコミットした要求の一覧を返す。モデルは呼ばず、区分も決めない（区分は domaid が決める）。
        catalog = store.catalog()
        try:
            catalog.find(document_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=f"一覧にない文書です: {document_id}") from error
        try:
            data = requirements_module.load(store.corpus, document_id)
        except requirements_module.RequirementsError as error:
            # 文書IDの形の誤りは上の find で弾かれる。ここに来るのはコミットしたデータの誤り。
            raise HTTPException(status_code=500, detail=str(error)[:500]) from error
        if data is None:
            raise HTTPException(
                status_code=404, detail=f"この文書の要求の一覧はまだありません: {document_id}"
            )
        record = corpus_module.records(store).get(document_id)
        return requirements_module.response(data, catalog, record)

    @app.post("/v1/profile", dependencies=[Depends(authorized)])
    def profile_endpoint(body: ProfileRequest):
        # モデルが未設定・失敗のときも、決定的な手がかりだけで答える（use_model を指定したときだけモデルを呼ぶ）。
        return profile(body, store.catalog(), model)

    @app.post("/v1/sources/propose", dependencies=[Depends(authorized)])
    def propose_endpoint(body: ProposeRequest, model: Model = Depends(require_model)):
        try:
            catalog = store.catalog()
            return propose(
                body,
                catalog,
                model,
                fetch,
                lambda: _references_of(store, catalog),
                _list_pages_of(store, catalog),
            )
        except CollectError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except ModelError as error:
            raise model_failure(error) from error

    @app.post("/v1/sources/list", dependencies=[Depends(authorized)])
    def list_endpoint(body: ListRequest):
        # 了承済みの発行元の一覧ページから文書の候補を拾う。モデルは呼ばず、文書も取得しない。
        catalog = store.catalog()
        try:
            return list_documents(body, catalog, fetch_listing, lambda: _references_of(store, catalog))
        except CollectError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except OSError as error:
            raise HTTPException(
                status_code=502, detail=f"一覧ページを取得できません: {error}"[:500]
            ) from error

    @app.post("/v1/sources/collected", dependencies=[Depends(authorized)])
    def approve_endpoint(body: ApproveRequest):
        # 人が了承した候補を一覧に足して取り込む。モデルは呼ばない。
        try:
            return approve(body, store, fetch)
        except CollectError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (OSError, ValueError) as error:
            raise HTTPException(
                status_code=502, detail=f"取得または取り込みに失敗しました: {error}"[:500]
            ) from error

    @app.post("/v1/publishers/discover", dependencies=[Depends(authorized)])
    def discover_endpoint(body: DiscoverRequest, model: Model = Depends(require_model)):
        # 1周分を行い、更新した地図を返す。周を回すのは domaid（前の地図を map に入れて呼び直す）。
        rounds, tokens = discover_limits
        try:
            return discover_module.discover(
                body,
                store.catalog(),
                model,
                fetch_page,
                store.publisher_rejections(),
                max_rounds=rounds,
                max_tokens=tokens,
            )
        except DiscoverError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except ModelError as error:
            raise model_failure(error) from error

    @app.post("/v1/publishers/approve", dependencies=[Depends(authorized)])
    def approve_publisher_endpoint(body: PublisherApproveRequest):
        # 人が了承した発行元を、その特徴の検索先・取得先に足す。モデルは呼ばない。
        try:
            return approve_publisher(body, store)
        except DiscoverError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/v1/publishers/reject", dependencies=[Depends(authorized)])
    def reject_publisher_endpoint(body: PublisherRejectRequest):
        try:
            return reject_publisher(body, store)
        except DiscoverError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/v1/scan", dependencies=[Depends(authorized)])
    def scan_endpoint(body: ScanRequest, model: Model = Depends(require_model)):
        catalog = store.catalog()
        unknown = unknown_traits(body, catalog)
        if unknown:
            # 知らない特徴を黙って捨てると、渡したつもりの特徴で選んでいない結果が返る。
            raise HTTPException(status_code=422, detail=f"一覧にない特徴です: {unknown}")
        try:
            # 断片と取得記録を一度に読んだ同じスナップショットから取る（取り込みと重なっても混ざらない）。
            return scan(body, store.snapshots(), catalog, model)
        except (ScanError, ModelError) as error:
            raise model_failure(error) from error

    @app.post("/v1/ask", dependencies=[Depends(authorized)])
    def ask_endpoint(body: AskRequest, model: Model = Depends(require_model)):
        try:
            return ask(body, store.snapshots(), store.catalog(), model)
        except (FlowError, ModelError) as error:
            raise model_failure(error) from error

    @app.post("/v1/plan", dependencies=[Depends(authorized)])
    def plan_endpoint(body: PlanRequest, model: Model = Depends(require_model)):
        try:
            return plan(body, model)
        except (FlowError, ModelError) as error:
            raise model_failure(error) from error

    @app.post("/v1/investigate", dependencies=[Depends(authorized)])
    def investigate_endpoint(body: InvestigateRequest, model: Model = Depends(require_model)):
        try:
            return investigate(body, model)
        except (InvestigateError, ModelError) as error:
            raise model_failure(error) from error

    @app.post("/v1/dialogue/turn", dependencies=[Depends(authorized)])
    def turn_endpoint(body: TurnRequest, model: Model = Depends(require_model)):
        try:
            return turn(body, model)
        except (DialogueError, ModelError) as error:
            raise model_failure(error) from error

    @app.post("/v1/results/explain", dependencies=[Depends(authorized)])
    def explain_endpoint(body: ExplainRequest, model: Model = Depends(require_model)):
        try:
            return explain(body, model)
        except (DialogueError, ModelError) as error:
            raise model_failure(error) from error

    return app
