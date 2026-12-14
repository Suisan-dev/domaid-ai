"""利用額の記録と月の上限の試験。実際のモデルは呼ばず、トークン数を返す偽のモデルを使う。"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from domaid_ai.config import ConfigError
from domaid_ai.llm import FakeModel
from domaid_ai.server import create_app
from domaid_ai.store import FileStore
from domaid_ai.usage import (
    BUILTIN_PRICES,
    Budget,
    BudgetExceeded,
    MeteredModel,
    Price,
    estimate,
    month_start,
)

TOKEN = "t" * 32
HEADERS = {"X-Domaid-AI-Token": TOKEN}
TURN_ANSWER = {"reply": "r", "questions": [], "aspects": [], "out_of_scope": []}


class TokenModel(FakeModel):
    """FakeModel に、呼び出しごとのトークン数を足す。"""

    def __init__(self, *responses: dict, usage: dict[str, Any], name: str = "claude-opus-5-5"):
        super().__init__(*responses, name=name)
        self.usage = usage

    def complete(self, **kwargs):
        data, meta = super().complete(**kwargs)
        return data, {**meta, **self.usage}


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


# 入力100万（うちキャッシュから読む20万・書く10万）、出力10万、検索10回 →
# 0.7×4 + 0.2×0.2 + 0.1×5 + 0.1×20 + 10×10/1000 = 2.8 + 0.04 + 0.5 + 2.0 + 0.1 = 5.44 ドル
ONE_CALL = {
    "input_tokens": 1_000_000,
    "cached_input_tokens": 200_000,
    "cache_write_tokens": 100_000,
    "output_tokens": 100_000,
    "web_search_requests": 10,
}


def test_the_estimate_uses_each_token_kind_and_searches():
    assert estimate(ONE_CALL, BUILTIN_PRICES["claude-opus-5-5"]) == pytest.approx(5.44)
    # OpenAI の記録（キャッシュの書き込みの項目なし）も同じ式で見積もれる。
    assert estimate({"input_tokens": 1_000_000, "cached_input_tokens": 500_000}, Price(2, 8, 0.5)) == (
        pytest.approx(1.25)
    )


def metered(tmp_path, *responses, budget=None, usage=ONE_CALL, at=datetime(2026, 12, 13, tzinfo=UTC)):
    store = FileStore(tmp_path)
    clock = Clock(at)
    model = MeteredModel(
        TokenModel(*responses, usage=usage),
        provider="anthropic",
        ledger=store,
        budget=Budget(monthly_usd=budget),
        now=clock,
    )
    return model, store, clock


def call(model, name="guideline_scan"):
    return model.complete(instructions="i", payload={}, schema={}, name=name)


def test_every_call_is_recorded_and_summed_by_purpose(tmp_path):
    model, store, _ = metered(tmp_path, {"a": 1}, {"a": 2})
    data, meta = call(model)
    assert data == {"a": 1} and meta["cost_usd"] == pytest.approx(5.44)
    call(model, "domaid_collect")
    report = model.report()
    assert report["spent_usd"] == pytest.approx(10.88) and report["calls"] == 2
    assert report["state"] == "no_budget" and report["month"] == "2026-12"
    assert report["by_purpose"]["domaid_collect"]["web_search_requests"] == 10
    # 記録は保存先に残り、別のサーバー（別の保存先の口）からも読める。
    assert (
        len(FileStore(tmp_path).usage_since("anthropic", month_start(datetime(2026, 12, 1, tzinfo=UTC)))) == 2
    )
    assert store.usage_since("openai", datetime(2026, 12, 1, tzinfo=UTC)) == []


def test_collection_stops_first_and_everything_stops_at_the_budget(tmp_path):
    # 1回 5.44 ドル、上限 12 ドル：2回で 10.88（上限の 80% 以上）→ 収集だけ止める。3回目で 16.32 → すべて止める。
    model, _, _ = metered(tmp_path, *[{"a": i} for i in range(5)], budget=12)
    call(model)
    call(model, "domaid_collect")
    assert model.report()["state"] == "collection_stopped"
    with pytest.raises(BudgetExceeded, match="収集を止めています"):
        call(model, "domaid_collect")
    with pytest.raises(BudgetExceeded):
        call(model, "publisher_discover")
    call(model)  # 照合などは上限まで続ける（1回の分だけ上限を超えうる）
    assert model.report()["state"] == "stopped"
    with pytest.raises(BudgetExceeded, match="上限 12 ドルに達した"):
        call(model)
    assert len(model.model.calls) == 3, "止めた呼び出しではモデルを呼ばない"


def test_a_new_month_starts_from_zero(tmp_path):
    model, _, clock = metered(tmp_path, {"a": 1}, {"a": 2}, budget=5)
    call(model)
    assert model.report()["state"] == "stopped"
    clock.at = datetime(2027, 1, 1, 0, 0, 1, tzinfo=UTC)
    assert model.report()["spent_usd"] == 0 and model.report()["state"] == "ok"
    call(model)


def test_an_unknown_model_needs_a_price_only_when_a_budget_is_set(tmp_path):
    store = FileStore(tmp_path)
    with pytest.raises(ConfigError, match="DOMAID_AI_PRICES"):
        MeteredModel(FakeModel(name="gpt-x"), provider="openai", ledger=store, budget=Budget(monthly_usd=100))
    model = MeteredModel(FakeModel({"a": 1}, name="gpt-x"), provider="openai", ledger=store, budget=Budget())
    call(model)
    assert model.report()["estimated_calls"] == 1


def test_a_fallback_model_is_priced_by_the_model_that_answered(tmp_path):
    usage = {**ONE_CALL, "response_model": "claude-opus-4-8"}
    model, _, _ = metered(tmp_path, {"a": 1}, usage=usage)
    _, meta = call(model)
    assert meta["cost_usd"] == pytest.approx(estimate(ONE_CALL, BUILTIN_PRICES["claude-opus-4-8"]))


def test_budget_settings_are_read_from_the_environment():
    budget = Budget.from_env(
        {
            "DOMAID_AI_MONTHLY_BUDGET_USD": "80",
            "DOMAID_AI_PRICES": '{"gpt-x": {"input": 2, "output": 8, "cache_read": 0.5}}',
        }
    )
    assert budget.monthly_usd == 80 and budget.collect_stop_ratio == 0.8
    assert budget.prices["gpt-x"] == Price(2, 8, 0.5) and "claude-opus-5-5" in budget.prices
    assert Budget.from_env({}).monthly_usd is None
    for env in (
        {"DOMAID_AI_MONTHLY_BUDGET_USD": "abc"},
        {"DOMAID_AI_MONTHLY_BUDGET_USD": "0"},
        {"DOMAID_AI_COLLECT_STOP_RATIO": "1.5"},
        {"DOMAID_AI_PRICES": '{"gpt-x": {"in": 2}}'},
    ):
        with pytest.raises(ConfigError):
            Budget.from_env(env)


def test_the_server_reports_usage_and_answers_429_at_the_budget(corpus):
    model = MeteredModel(
        TokenModel(TURN_ANSWER, usage=ONE_CALL),
        provider="anthropic",
        ledger=FileStore(corpus),
        budget=Budget(monthly_usd=5),
    )
    c = TestClient(create_app(token=TOKEN, corpus=corpus, model=model))
    turn = {"system": "s", "concern": "c"}
    assert c.post("/v1/dialogue/turn", headers=HEADERS, json=turn).status_code == 200
    usage = c.get("/v1/usage", headers=HEADERS).json()
    assert usage["status"] == "recorded" and usage["state"] == "stopped" and usage["monthly_budget_usd"] == 5
    r = c.post("/v1/dialogue/turn", headers=HEADERS, json=turn)
    assert r.status_code == 429 and "上限" in r.json()["detail"]
    # 推定は上限でも止めず、手がかりだけの結果に、モデルを使えなかった理由を付けて返す。
    p = c.post("/v1/profile", headers=HEADERS, json={"summary": "決済を扱う", "use_model": True}).json()
    assert p["model"]["status"] == "failed" and "上限" in p["model"]["note"]
    assert c.get("/v1/usage").status_code == 403


def test_without_a_meter_the_server_says_usage_is_not_recorded(corpus):
    c = TestClient(create_app(token=TOKEN, corpus=corpus, model=None))
    assert c.get("/v1/usage", headers=HEADERS).json() == {"status": "not_recorded"}


URL = os.environ.get("DOMAID_AI_TEST_DATABASE_URL")


@pytest.mark.skipif(not URL, reason="DOMAID_AI_TEST_DATABASE_URL が未設定")
def test_usage_is_shared_between_servers_through_postgres(corpus):
    import psycopg

    from domaid_ai.store import PostgresStore

    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    at = datetime(2026, 12, 13, tzinfo=UTC)
    first = MeteredModel(
        TokenModel({"a": 1}, usage=ONE_CALL),
        provider="anthropic",
        ledger=PostgresStore(URL, corpus),
        budget=Budget(monthly_usd=5),
        now=Clock(at),
    )
    second = MeteredModel(
        TokenModel({"a": 2}, usage=ONE_CALL),
        provider="anthropic",
        ledger=PostgresStore(URL, corpus),
        budget=Budget(monthly_usd=5),
        now=Clock(at),
    )
    call(first)
    # 別のサーバーが使った分も数えて止める。
    with pytest.raises(BudgetExceeded):
        call(second)
    assert second.report()["spent_usd"] == pytest.approx(5.44)
    assert not (corpus / "data" / "usage.jsonl").exists()
