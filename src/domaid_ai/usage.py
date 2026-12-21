"""モデルの利用額の記録と、月ごとの上限。

すべてのモデル呼び出しを記録し、使ったトークン数とWeb検索の回数から利用額を見積もる。上限（2026-12-13 本人決定）は
照合・推定・収集を含むすべての呼び出しに掛け、上限に近づいたら収集を先に止める。

- 月は協定世界時（UTC）の暦月で数える。請求の締めと数時間ずれることがある。
- 利用額はこのサーバーが記録した呼び出しの見積もりで、請求額そのものではない。失敗した呼び出し（応答が取れず
  トークン数が分からないもの）は記録できない。また、上限の確認は呼び出しの前に行うので、同時に走っている呼び出しや、
  1回の呼び出しの分だけ上限を超えることがある。
- 上限に達したら止める。OpenAI のキーが更新されるまでは、別の提供元へ自動で切り替えない（2026-12-13）。
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from .config import ConfigError
from .llm import Model, ModelError, Segment, WebSearch


class BudgetExceeded(ModelError):
    """月の上限のためにモデルを呼ばなかった。"""


@dataclass(frozen=True)
class Price:
    """100万トークンあたりの米ドル。web_search は検索1,000回あたり。"""

    input: float
    output: float
    cache_read: float = 0.0
    cache_write: float = 0.0
    web_search: float = 0.0


# Claude API の定価（https://platform.claude.com/docs/en/about-claude/pricing 、2026-12-13 に確認）。
# キャッシュの書き込みは5分のキャッシュ（入力の1.25倍）。Web検索は1,000回で10ドル。
# 断りで API が代わりのモデルに回したとき（llm.AnthropicModel の fallbacks）に答えうるモデルも載せる。
WEB_SEARCH_PER_1000 = 10.0
BUILTIN_PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(4.0, 20.0, 0.20, 5.0, WEB_SEARCH_PER_1000),
    "claude-opus-5": Price(5.0, 25.0, 0.50, 6.25, WEB_SEARCH_PER_1000),
    "claude-opus-4-8": Price(5.0, 25.0, 0.50, 6.25, WEB_SEARCH_PER_1000),
    "claude-sonnet-5-5": Price(2.0, 10.0, 0.10, 2.50, WEB_SEARCH_PER_1000),
    "claude-sonnet-5": Price(2.0, 10.0, 0.20, 2.50, WEB_SEARCH_PER_1000),
}

# 上限に近づいたら先に止める呼び出し（その場の収集）。照合などは上限まで続ける。
# その場で費用をかける呼び出し。上限の8割で、照合などより先に止める。要求の一覧の下書きは、長い文書で呼び出しが多くなるので入れる。
COLLECTION_CALLS = frozenset({"domaid_collect", "publisher_discover", "requirements_draft"})
DEFAULT_COLLECT_STOP_RATIO = 0.8


@dataclass(frozen=True)
class Budget:
    """月の上限（米ドル）。monthly_usd が None なら上限なし（記録だけする）。"""

    monthly_usd: float | None = None
    collect_stop_ratio: float = DEFAULT_COLLECT_STOP_RATIO
    prices: dict[str, Price] = field(default_factory=lambda: dict(BUILTIN_PRICES))

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> Budget:
        """`DOMAID_AI_MONTHLY_BUDGET_USD`（このサーバーの提供元への月の上限）、
        `DOMAID_AI_COLLECT_STOP_RATIO`（収集を止める割合、既定 0.8）、
        `DOMAID_AI_PRICES`（単価の追加・上書き。JSON で {"モデル名": {"input": 4, "output": 20, ...}}）。"""
        env = dict(os.environ) if env is None else env
        monthly = _positive(env, "DOMAID_AI_MONTHLY_BUDGET_USD")
        ratio = _positive(env, "DOMAID_AI_COLLECT_STOP_RATIO")
        if ratio is not None and ratio > 1:
            raise ConfigError("DOMAID_AI_COLLECT_STOP_RATIO は 0 より大きく 1 以下にしてください")
        prices = dict(BUILTIN_PRICES)
        raw = env.get("DOMAID_AI_PRICES", "").strip()
        if raw:
            try:
                given = json.loads(raw)
                prices.update({name: Price(**values) for name, values in given.items()})
            except (json.JSONDecodeError, TypeError, AttributeError) as error:
                raise ConfigError(
                    'DOMAID_AI_PRICES は {"モデル名": {"input": 数, "output": 数, "cache_read": 数,'
                    ' "cache_write": 数, "web_search": 数}} の形のJSONにしてください'
                ) from error
        return Budget(
            monthly_usd=monthly,
            collect_stop_ratio=DEFAULT_COLLECT_STOP_RATIO if ratio is None else ratio,
            prices=prices,
        )


def _positive(env: dict[str, str], name: str) -> float | None:
    value = env.get(name, "").strip()
    if not value:
        return None
    try:
        number = float(value)
    except ValueError as error:
        raise ConfigError(f"{name} は数で指定してください（{value!r}）") from error
    if not number > 0:
        raise ConfigError(f"{name} は 0 より大きい数にしてください")
    return number


@dataclass(frozen=True)
class UsageEvent:
    at: str  # ISO 8601（UTC）
    provider: str
    purpose: str  # 呼び出しの名前（guideline_scan など）
    requested_model: str
    response_model: str | None
    response_id: str | None
    input_tokens: int  # キャッシュから読んだ分・書いた分を含む合計
    output_tokens: int
    cached_input_tokens: int
    cache_write_tokens: int
    web_search_requests: int
    cost_usd: float
    # 単価の分かるモデルで見積もったか。False は、応答したモデルの単価が分からず、指定したモデルの単価で見積もった。
    priced: bool


class UsageLedger(Protocol):
    def record_usage(self, event: UsageEvent) -> None: ...

    def usage_since(self, provider: str, since: datetime) -> list[UsageEvent]:
        """provider の、since 以降の記録。"""
        ...


def month_start(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def estimate(meta: dict[str, Any], price: Price) -> float:
    """呼び出しの記録（llm の meta）から利用額を見積もる。"""
    total = meta.get("input_tokens") or 0
    read = meta.get("cached_input_tokens") or 0
    written = meta.get("cache_write_tokens") or 0
    fresh = max(total - read - written, 0)
    tokens = (
        fresh * price.input
        + read * price.cache_read
        + written * price.cache_write
        + (meta.get("output_tokens") or 0) * price.output
    )
    return tokens / 1_000_000 + (meta.get("web_search_requests") or 0) * price.web_search / 1000


class MeteredModel:
    """モデルを包み、呼び出しの前に月の上限を確かめ、呼び出しのあとに利用額を記録する。"""

    def __init__(
        self,
        model: Model,
        *,
        provider: str,
        ledger: UsageLedger,
        budget: Budget,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        if budget.monthly_usd is not None and model.name not in budget.prices:
            # 単価が分からないと上限を確かめられない（0ドルと数えると、上限が効かない）。
            raise ConfigError(
                f"{model.name} の単価が分かりません。上限を使うときは DOMAID_AI_PRICES に単価を指定してください"
            )
        self.model = model
        self.name = model.name
        self.provider = provider
        self.ledger = ledger
        self.budget = budget
        self._now = now

    def report(self) -> dict[str, Any]:
        now = self._now()
        start = month_start(now)
        events = self.ledger.usage_since(self.provider, start)
        spent = sum(e.cost_usd for e in events)
        by_purpose: dict[str, dict[str, Any]] = {}
        for e in events:
            row = by_purpose.setdefault(e.purpose, {"calls": 0, "cost_usd": 0.0, "web_search_requests": 0})
            row["calls"] += 1
            row["cost_usd"] += e.cost_usd
            row["web_search_requests"] += e.web_search_requests
        for row in by_purpose.values():
            row["cost_usd"] = round(row["cost_usd"], 4)
        limit = self.budget.monthly_usd
        return {
            "provider": self.provider,
            "model": self.name,
            "month": start.strftime("%Y-%m"),
            "month_basis": "UTC",
            "spent_usd": round(spent, 4),
            "monthly_budget_usd": limit,
            "collect_stop_ratio": self.budget.collect_stop_ratio if limit is not None else None,
            "state": self._state(spent),
            "calls": len(events),
            "estimated_calls": sum(1 for e in events if not e.priced),
            "by_purpose": dict(sorted(by_purpose.items())),
            "note": "このサーバーが記録した呼び出しからの見積もり。請求額そのものではない",
        }

    def _state(self, spent: float) -> str:
        limit = self.budget.monthly_usd
        if limit is None:
            return "no_budget"
        if spent >= limit:
            return "stopped"
        if spent >= limit * self.budget.collect_stop_ratio:
            return "collection_stopped"
        return "ok"

    def _check(self, purpose: str) -> None:
        limit = self.budget.monthly_usd
        if limit is None:
            return
        spent = sum(e.cost_usd for e in self.ledger.usage_since(self.provider, month_start(self._now())))
        state = self._state(spent)
        if state == "stopped":
            raise BudgetExceeded(
                f"今月の利用額（見積もり {spent:.2f} ドル）が上限 {limit:g} ドルに達したため、モデルを呼びません"
            )
        if state == "collection_stopped" and purpose in COLLECTION_CALLS:
            raise BudgetExceeded(
                f"今月の利用額（見積もり {spent:.2f} ドル）が上限 {limit:g} ドルの"
                f"{self.budget.collect_stop_ratio:.0%}に達したため、収集を止めています（照合などは続けます）"
            )

    def complete(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema: dict[str, Any],
        name: str,
        segments: list[Segment] | None = None,
        web_search: WebSearch | None = None,
    ) -> tuple[dict, dict[str, Any]]:
        self._check(name)
        data, meta = self.model.complete(
            instructions=instructions,
            payload=payload,
            schema=schema,
            name=name,
            segments=segments,
            web_search=web_search,
        )
        answered = meta.get("response_model") or self.name
        price = self.budget.prices.get(answered) or self.budget.prices.get(self.name)
        event = UsageEvent(
            at=self._now().astimezone(UTC).isoformat(),
            provider=self.provider,
            purpose=name,
            requested_model=self.name,
            response_model=meta.get("response_model"),
            response_id=meta.get("response_id"),
            input_tokens=meta.get("input_tokens") or 0,
            output_tokens=meta.get("output_tokens") or 0,
            cached_input_tokens=meta.get("cached_input_tokens") or 0,
            cache_write_tokens=meta.get("cache_write_tokens") or 0,
            web_search_requests=meta.get("web_search_requests") or 0,
            cost_usd=estimate(meta, price) if price else 0.0,
            priced=answered in self.budget.prices,
        )
        # 記録に失敗しても、モデルの答えは返す（記録の失敗で照合を失わない）。失敗は運営者のログに出す。
        try:
            self.ledger.record_usage(event)
        except Exception as error:  # 保存先の種類ごとの例外をまとめて扱う
            logging.getLogger(__name__).error("利用額を記録できませんでした: %s", type(error).__name__)
        return data, {**meta, "cost_usd": round(event.cost_usd, 6)}


def event_from_dict(raw: dict[str, Any]) -> UsageEvent:
    return UsageEvent(**raw)


def event_to_dict(event: UsageEvent) -> dict[str, Any]:
    return asdict(event)
