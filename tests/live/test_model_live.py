"""実際のモデルのAPI（DOMAID_AI_PROVIDER で選んだ OpenAI か Anthropic）を使う試験。既定では実行しない（DOMAID_AI_LIVE=1 のときだけ）。

決定的な試験と分ける。送るのは公開文書の断片と架空のデータだけ。応答の内容の良し悪しは判定せず、
①照合・②試験範囲の案・②結果の説明の3経路が、サーバーの検証を通った形で1件以上返ることを確かめる。
"""

import json
import os
from pathlib import Path

import pytest

from domaid_ai import corpus as corpus_module
from domaid_ai.config import ModelConfig
from domaid_ai.dialogue import ExplainRequest, TurnRequest, explain, turn
from domaid_ai.llm import create_model
from domaid_ai.scan import ScanRequest, scan

pytestmark = pytest.mark.skipif(os.environ.get("DOMAID_AI_LIVE") != "1", reason="DOMAID_AI_LIVE=1 のときだけ")
CORPUS = Path(__file__).resolve().parents[2] / "corpus"
OUT = os.environ.get("DOMAID_AI_LIVE_OUT")

# 架空のシステムの説明。実在の医療機関・患者の情報は含まない。
SYSTEM = (
    "架空の小規模クリニック向けの電子カルテ。医師が診療記録（SOAP）を入力して保存し、後から開き直して読む。"
    "保存先はアプリと同じ試験用のMariaDB。Apacheのアクセスログに要求のURLが残る。"
)


def model():
    config = ModelConfig.from_env()
    assert config, "DOMAID_AI_PROVIDER か DOMAID_AI_MODEL を設定してください"
    return create_model(config)


def keep(name, result):
    if OUT:
        Path(OUT).mkdir(parents=True, exist_ok=True)
        (Path(OUT) / f"{name}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def test_scan_returns_at_least_one_validated_candidate():
    if not corpus_module.records(CORPUS):
        pytest.skip("文書が取り込まれていない（domaid-ai ingest --all）")
    result = scan(
        ScanRequest.model_validate(
            {"system": {"summary": SYSTEM}, "source_ids": ["mhlw-security", "ppc-medical-guidance"]}
        ),
        corpus_module.load_snapshots(CORPUS),
        corpus_module.load_catalog(CORPUS),
        model(),
    )
    keep("scan", result)
    assert result["status"] == "candidate"
    assert len(result["findings"]) >= 1
    passages = {p["id"] for p in result["passages"]}
    assert all(c["passage_id"] in passages for f in result["findings"] for c in f["citations"])
    assert result["model_call"]["response_id"]


def test_dialogue_returns_at_least_one_unlinked_draft():
    result = turn(
        TurnRequest.model_validate(
            {"system": SYSTEM, "concern": "診療データは意図した場所に正しく保存される？"}
        ),
        model(),
    )
    keep("turn", result)
    assert result["status"] == "draft"
    assert len(result["aspects"]) >= 1
    assert all(a["aspect"]["trial_checks"] == [] for a in result["aspects"])


def test_explain_returns_one_explanation_per_aspect_and_keeps_statuses():
    request = {
        "check_text": "架空の患者のSOAPを保存し、開き直しても同じ内容を読める",
        "verdict": "satisfied",
        "verification_passed": False,
        "coverage": {
            "status": "partial",
            "summary": "登録した2件のうち1件を観測した。残りは未確認",
            "aspects": [
                {
                    "id": "p1",
                    "text": "SOAPが試験用DBに保存される",
                    "observation_label": "DBの行",
                    "status": "observed",
                    "status_label": "domaidが観測した",
                    "detail": "判定条件 soap-row: 期待どおり",
                },
                {
                    "id": "p2",
                    "text": "診療データが外部へ送信されない",
                    "observation_label": "外部の送信先",
                    "status": "unsupported",
                    "status_label": "基盤が観測できない",
                    "detail": "外部の送信先は基盤が観測できない",
                },
            ],
        },
    }
    result = explain(ExplainRequest.model_validate(request), model())
    keep("explain", result)
    assert [a["id"] for a in result["aspects"]] == ["p1", "p2"]
    assert [a["status"] for a in result["aspects"]] == ["observed", "unsupported"]
    assert all(a["explanation"] for a in result["aspects"])
    assert result["verification_passed"] is False


def test_profile_with_the_model_returns_traits_with_checked_evidence():
    from domaid_ai.profile import ProfileRequest, profile

    request = ProfileRequest.model_validate(
        {
            "summary": "架空の通販サイト。会員がクレジットカードで支払い、配送先を登録する。",
            "paths": ["src/checkout/page.tsx", "src/members/address.ts", "README.md"],
            "manifests": [
                {"path": "package.json", "text": '{\n  "dependencies": {\n    "stripe": "17"\n  }\n}'}
            ],
            "excerpts": [
                {
                    "ref": "src/members/address.ts",
                    "text": "type Address = {\n  name: string\n  zip: string\n}",
                }
            ],
            "use_model": True,
        }
    )
    result = profile(request, corpus_module.load_catalog(CORPUS), model())
    keep("profile", result)
    assert result["model"]["status"] == "used"
    assert any(t["id"] == "payment" and "model" in t["found_by"] for t in result["traits"])
    assert all(e["lines"] for t in result["traits"] for e in t["model_evidence"])


SYSTEMS = {
    "payment": "架空の通販サイト。会員がクレジットカードで支払う。",
    "finance": "架空の地方銀行のインターネットバンキング。預金の残高照会と振込を行う。",
}


@pytest.mark.parametrize("trait", ["payment", "finance"])
def test_propose_returns_candidates_checked_by_the_server(tmp_path, trait):
    import shutil

    from domaid_ai.collect import ApproveRequest, ProposeRequest, approve, propose

    catalog = corpus_module.load_catalog(CORPUS)
    result = propose(
        ProposeRequest(summary=SYSTEMS[trait], traits=[trait]),
        catalog,
        model(),
        corpus_module.fetch_url,
    )
    keep(f"propose-{trait}", result)
    assert result["candidates"], result["not_found"]
    statuses = ("verified", "manual", "rejected", "already_listed")
    assert all(c["check"]["status"] in statuses for c in result["candidates"])
    verified = [c for c in result["candidates"] if c["check"]["status"] == "verified"]
    if not verified:
        pytest.skip("確かめを通った候補がない（理由は propose-<特徴>.json）")
    # 了承と取り込みは一時的な一覧で試す（リポジトリの一覧は変えない）。
    shutil.copy(CORPUS / "catalog.json", tmp_path / "catalog.json")
    first = verified[0]
    added = approve(
        ApproveRequest(
            url=first["url"],
            title=first["title"],
            publisher=first["publisher"],
            traits=[trait],
            approved_by="live-test",
        ),
        tmp_path,
        corpus_module.fetch_url,
    )
    keep(f"approve-{trait}", added)
    assert added["status"] == "added" and added["ingested"]["chunks"] > 0


def test_publisher_discovery_runs_two_rounds_with_web_search_and_server_checks():
    """発行元の洗い出しを0周目と1周目だけ回す（Claude だけ。約10万トークン×4回）。内容の良し悪しは判定しない。"""
    from domaid_ai.discover import DiscoverRequest, discover, fetch_page

    config = ModelConfig.from_env()
    if config is None or config.provider != "anthropic":
        pytest.skip("Web検索は Claude だけ")
    catalog = corpus_module.load_catalog(CORPUS)
    target = {"label": "車載ソフトウェア（自動車の電子制御とOTAの更新）"}
    first = discover(DiscoverRequest(target=target), catalog, model(), fetch_page, [], max_rounds=1)
    keep("discover-0", first)
    assert first["round"] == 0 and not first["done"]
    assert first["map"]["organizations"], "団体が1件以上挙がる"
    second = discover(
        DiscoverRequest(target=target, map=first["map"]), catalog, model(), fetch_page, [], max_rounds=1
    )
    keep("discover-1", second)
    assert second["done"] and second["stop_reason"] in ("saturated", "issues_filled", "max_rounds")
    assert all(c["response_id"] for c in first["model_calls"] + second["model_calls"])
