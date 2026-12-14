"""モデルの呼び出しの記録。費用を出せるよう、トークン数を入力・キャッシュ・出力に分けて返す。"""

from types import SimpleNamespace

import pytest

from domaid_ai.llm import ModelError, OpenAIModel


class _Stream:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_final_response(self):
        return self._response


def _model(usage, **response_fields):
    model = OpenAIModel.__new__(OpenAIModel)
    model.name = "synthetic-model"
    fields = {"output_text": '{"ok": true}', "model": "synthetic-model-1", "id": "resp_1", "usage": usage}
    response = SimpleNamespace(**(fields | response_fields))
    model.sent = []

    def stream(**kwargs):
        model.sent.append(kwargs)
        return _Stream(response)

    model._client = SimpleNamespace(responses=SimpleNamespace(stream=stream))
    return model


def test_usage_separates_cached_input_tokens():
    usage = SimpleNamespace(
        input_tokens=1200,
        output_tokens=80,
        input_tokens_details=SimpleNamespace(cached_tokens=1000, cache_write_tokens=150),
    )
    data, call = _model(usage).complete(instructions="指示", payload={}, schema={}, name="t")
    assert data == {"ok": True}
    assert call == {
        "requested_model": "synthetic-model",
        "response_model": "synthetic-model-1",
        "response_id": "resp_1",
        "input_tokens": 1200,
        "output_tokens": 80,
        "cached_input_tokens": 1000,
        "cache_write_tokens": 150,
    }


def test_missing_usage_is_reported_as_unknown():
    _, call = _model(None).complete(instructions="指示", payload={}, schema={}, name="t")
    assert call["input_tokens"] is None and call["cached_input_tokens"] is None


def test_a_response_that_is_not_json_says_why_without_the_text():
    usage = SimpleNamespace(input_tokens=50000, output_tokens=12000, input_tokens_details=None)
    model = _model(
        usage,
        output_text='{"done": false, "requests": [{"kind": "rea',
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
        output=[SimpleNamespace(content=[SimpleNamespace(type="output_text")])],
    )
    with pytest.raises(ModelError) as raised:
        model.complete(instructions="指示", payload={}, schema={}, name="t")
    message = str(raised.value)
    assert "状態 incomplete" in message and "max_output_tokens" in message
    assert "断り なし" in message and "入力 50000・出力 12000" in message
    assert "本文の部分 1個" in message and "読み取りの失敗 Unterminated string" in message
    assert "requests" not in message, "応答の本文を含めない"


def test_without_segments_the_payload_is_sent_as_before():
    model = _model(None)
    model.complete(instructions="指示", payload={"a": 1}, schema={}, name="t")
    sent = model.sent[0]
    assert sent["instructions"] == "指示" and sent["input"] == '{"a": 1}'
    assert "prompt_cache_options" not in sent


def test_segments_are_sent_as_messages_with_explicit_cache_breakpoints():
    model = _model(None)
    model.complete(
        instructions="指示", payload={}, schema={}, name="t", segments=[("前", True), ("後", False)]
    )
    sent = model.sent[0]
    # 上位の instructions には区切りを置けないので、指示は開発者メッセージに置く。
    assert "instructions" not in sent
    assert sent["prompt_cache_options"] == {"mode": "explicit"}
    assert sent["input"] == [
        {"role": "developer", "content": [{"type": "input_text", "text": "指示"}]},
        {
            "role": "user",
            "content": [
                {"type": "input_text", "text": "前", "prompt_cache_breakpoint": {"mode": "explicit"}}
            ],
        },
        {"role": "user", "content": [{"type": "input_text", "text": "後"}]},
    ]


# --- Anthropic（Claude）。実際のAPIは呼ばず、SDKの stream を差し替えて送る形と受け取り方を確かめる。


class _AnthropicStream(_Stream):
    def get_final_message(self):
        return self._response


def _claude(usage=None, *, text='{"ok": true}', stop_reason="end_turn", content=None, **fields):
    from domaid_ai.config import ModelConfig
    from domaid_ai.llm import AnthropicModel

    model = AnthropicModel(
        ModelConfig(
            model="claude-opus-5-5",
            base_url="https://api.anthropic.com",
            api_key="not-a-real-key",
            provider="anthropic",
            effort="high",
        )
    )
    if content is None:
        # 考えた過程のブロックが先に来ても、本文のブロックだけを読む。
        content = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)]
    message = SimpleNamespace(
        **(
            {
                "content": content,
                "stop_reason": stop_reason,
                "stop_details": None,
                "model": "claude-opus-5-5",
                "id": "msg_1",
                "usage": usage,
            }
            | fields
        )
    )
    model.sent = []

    def stream(**kwargs):
        model.sent.append(kwargs)
        return _AnthropicStream(message)

    model._client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    return model


SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


def test_claude_receives_the_schema_as_structured_output_and_the_payload_as_one_message():
    model = _claude()
    data, _ = model.complete(instructions="指示", payload={"a": "あ"}, schema=SCHEMA, name="t")
    assert data == {"ok": True}
    sent = model.sent[0]
    assert sent["model"] == "claude-opus-5-5" and sent["system"] == "指示"
    assert sent["messages"] == [{"role": "user", "content": [{"type": "text", "text": '{"a": "あ"}'}]}]
    assert sent["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "high"}
    # 断りのときに API 側で代わりのモデルへ回す設定。
    assert sent["fallbacks"] == "default" and sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in sent, "Opus 5.5 では思考を止められない。指定せず effort で深さを決める"
    assert "temperature" not in sent


def test_claude_segments_carry_cache_breakpoints_where_marked():
    model = _claude()
    model.complete(
        instructions="指示", payload={}, schema=SCHEMA, name="t", segments=[("前", True), ("後", False)]
    )
    assert model.sent[0]["messages"] == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "前", "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": "後"},
            ],
        }
    ]


def test_claude_usage_reports_total_input_with_cache_reads_and_writes_separated():
    usage = SimpleNamespace(
        input_tokens=50, cache_read_input_tokens=1000, cache_creation_input_tokens=150, output_tokens=80
    )
    _, call = _claude(usage).complete(instructions="指示", payload={}, schema=SCHEMA, name="t")
    assert call == {
        "requested_model": "claude-opus-5-5",
        "response_model": "claude-opus-5-5",
        "response_id": "msg_1",
        "input_tokens": 1200,
        "output_tokens": 80,
        "cached_input_tokens": 1000,
        "cache_write_tokens": 150,
    }


def test_claude_missing_usage_is_reported_as_unknown():
    _, call = _claude(None).complete(instructions="指示", payload={}, schema=SCHEMA, name="t")
    assert call["input_tokens"] is None and call["cached_input_tokens"] is None


def test_claude_refusal_is_an_error_that_names_the_category_without_the_text():
    usage = SimpleNamespace(input_tokens=10, output_tokens=3)
    model = _claude(
        usage,
        text='{"secret": "本文"}',
        stop_reason="refusal",
        stop_details=SimpleNamespace(category="cyber"),
    )
    with pytest.raises(ModelError) as raised:
        model.complete(instructions="指示", payload={}, schema=SCHEMA, name="t")
    message = str(raised.value)
    assert "終わった理由 refusal" in message and "断りの分類 cyber" in message
    assert "secret" not in message, "応答の本文を含めない"


def test_claude_output_cut_at_max_tokens_is_an_error():
    model = _claude(
        SimpleNamespace(input_tokens=10, output_tokens=64000), text='{"ok": tr', stop_reason="max_tokens"
    )
    with pytest.raises(ModelError) as raised:
        model.complete(instructions="指示", payload={}, schema=SCHEMA, name="t")
    assert "終わった理由 max_tokens" in str(raised.value)


def test_claude_text_that_is_not_json_says_why():
    model = _claude(None, text="こんにちは")
    with pytest.raises(ModelError) as raised:
        model.complete(instructions="指示", payload={}, schema=SCHEMA, name="t")
    assert "読み取りの失敗 Expecting value" in str(raised.value)


def test_claude_sdk_errors_are_not_shown_as_is():
    import anthropic

    model = _claude()

    def broken(**kwargs):
        raise anthropic.APIConnectionError(request=None)

    model._client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=broken)))
    with pytest.raises(ModelError) as raised:
        model.complete(instructions="指示", payload={}, schema=SCHEMA, name="t")
    assert str(raised.value) == "モデルの呼び出しに失敗しました: APIConnectionError"


def test_create_model_follows_the_provider():
    from domaid_ai.config import ModelConfig
    from domaid_ai.llm import AnthropicModel, create_model

    claude = ModelConfig.from_env({"DOMAID_AI_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": "not-a-real-key"})
    openai = ModelConfig.from_env({"DOMAID_AI_MODEL": "m", "OPENAI_API_KEY": "not-a-real-key"})
    assert isinstance(create_model(claude), AnthropicModel)
    assert isinstance(create_model(openai), OpenAIModel)


def test_claude_request_as_the_sdk_sends_it():
    """SDK が実際に組み立てる HTTP 要求を、送らずに受け止めて確かめる（キーは偽物、外部へは出ない）。"""
    import json

    # anthropic 1.x 以降の SDK は httpx2 を使う（httpx の Client は受け付けない）。
    import httpx2 as httpx
    from anthropic import Anthropic

    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}
        )

    model = _claude()
    model._client = Anthropic(
        api_key="not-a-real-key",
        base_url="https://api.anthropic.com",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ModelError):
        model.complete(
            instructions="指示", payload={"a": 1}, schema=SCHEMA, name="t", segments=[("前", True)]
        )
    request = seen[0]
    assert request.url.path == "/v1/messages"
    # この版の SDK は、キーを Authorization ヘッダーで送る（x-api-key ではない）。
    assert request.headers["authorization"] == "Bearer not-a-real-key"
    assert "server-side-fallback-2026-07-01" in request.headers["anthropic-beta"]
    body = json.loads(request.content)
    assert body["stream"] is True and body["max_tokens"] == 64000
    assert body["fallbacks"] == "default"
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": SCHEMA}, "effort": "high"}
    assert body["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_claude_web_search_limits_hosts_or_blocks_repost_sites():
    from domaid_ai.llm import WebSearch

    model = _claude()
    model.complete(instructions="i", payload={}, schema=SCHEMA, name="t", web_search=WebSearch(("go.jp",), 3))
    model.complete(
        instructions="i", payload={}, schema=SCHEMA, name="t", web_search=WebSearch((), 8, ("docplayer.jp",))
    )
    first, second = (sent["tools"][0] for sent in model.sent)
    assert first["allowed_domains"] == ["go.jp"] and "blocked_domains" not in first
    # 発行元の洗い出しは検索先を限らず、転載サイトだけを除く（API は両方を同時には受け付けない）。
    assert second["blocked_domains"] == ["docplayer.jp"] and "allowed_domains" not in second
    assert second["max_uses"] == 8
