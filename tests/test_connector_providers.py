"""
Tests for smallh/connector/providers.py
"""
import json
import pytest

from smallh.connector.providers import (
    Request,
    Reply,
    ProviderError,
    classify,
    OpenAICompat,
    Anthropic,
    Gemini,
    ADAPTERS,
)


class TestClassify:
    """Test the classify function against the contract table."""

    def test_2xx_returns_none(self):
        assert classify(200, {}, b"{}") is None
        assert classify(201, {}, b"{}") is None
        assert classify(299, {}, b"{}") is None

    def test_429_rate_limit_with_retry_after(self):
        err = classify(429, {"Retry-After": "5"}, b"")
        assert err is not None
        assert err.kind == "rate_limit"
        assert err.status == 429
        assert err.retry_after == 5.0

    def test_429_rate_limit_case_insensitive_header(self):
        err = classify(429, {"retry-after": "3"}, b"")
        assert err.retry_after == 3.0
        err = classify(429, {"RETRY-AFTER": "7"}, b"")
        assert err.retry_after == 7.0

    def test_429_rate_limit_http_date_header_returns_none(self):
        # HTTP-date format should yield None per contract
        err = classify(429, {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, b"")
        assert err.retry_after is None

    def test_429_rate_limit_invalid_header_returns_none(self):
        err = classify(429, {"Retry-After": "not-a-number"}, b"")
        assert err.retry_after is None

    def test_401_auth(self):
        err = classify(401, {}, b"")
        assert err.kind == "auth"
        assert err.status == 401

    def test_403_auth(self):
        err = classify(403, {}, b"")
        assert err.kind == "auth"
        assert err.status == 403

    def test_500_server(self):
        err = classify(500, {}, b"")
        assert err.kind == "server"
        assert err.status == 500

    def test_503_server(self):
        err = classify(503, {}, b"")
        assert err.kind == "server"
        assert err.status == 503

    def test_599_server(self):
        err = classify(599, {}, b"")
        assert err.kind == "server"
        assert err.status == 599

    def test_0_network(self):
        err = classify(0, {}, b"")
        assert err.kind == "network"
        assert err.status == 0

    def test_400_client(self):
        err = classify(400, {}, b"")
        assert err.kind == "client"
        assert err.status == 400

    def test_404_client(self):
        err = classify(404, {}, b"")
        assert err.kind == "client"
        assert err.status == 404

    def test_499_client(self):
        err = classify(499, {}, b"")
        assert err.kind == "client"
        assert err.status == 499


class TestOpenAICompat:
    """Tests for OpenAI-compatible adapter."""

    def test_build_url(self):
        req = OpenAICompat.build("https://api.openai.com/v1", "gpt-4", [], {}, "test-key-a")
        assert req.url == "https://api.openai.com/v1/chat/completions"
        assert req.method == "POST"

    def test_build_headers_secret_only_in_auth(self):
        req = OpenAICompat.build("https://api.openai.com/v1", "gpt-4", [], {}, "test-key-a")
        assert req.headers["Authorization"] == "Bearer test-key-a"
        assert req.headers["Content-Type"] == "application/json"
        # Secret must not appear in URL or body
        assert "test-key-a" not in req.url
        assert b"test-key-a" not in req.body

    def test_build_body_with_messages_and_params(self):
        messages = [
            {"role": "system", "content": "You are helpful"},
            {"role": "user", "content": "Hello"},
        ]
        params = {"max_tokens": 100, "temperature": 0.7, "top_p": 0.9, "stop": ["END"], "seed": 42}
        req = OpenAICompat.build("https://api.openai.com/v1", "gpt-4", messages, params, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["model"] == "gpt-4"
        assert body["messages"] == messages
        assert body["max_tokens"] == 100
        assert body["temperature"] == 0.7
        assert body["top_p"] == 0.9
        assert body["stop"] == ["END"]
        assert body["seed"] == 42

    def test_build_body_excludes_none_params(self):
        params = {"max_tokens": 100, "temperature": None, "top_p": 0.9}
        req = OpenAICompat.build("https://api.openai.com/v1", "gpt-4", [], params, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert "max_tokens" in body
        assert "temperature" not in body
        assert "top_p" in body

    def test_parse_success_string_content(self):
        resp_body = json.dumps({
            "id": "chatcmpl-123",
            "model": "gpt-4",
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": "Hello there!"},
                "finish_reason": "stop"
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        }).encode("utf-8")
        reply = OpenAICompat.parse(200, {}, resp_body)
        assert reply.text == "Hello there!"
        assert reply.model == "gpt-4"
        assert reply.usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        assert reply.finish_reason == "stop"
        assert reply.status == 200

    def test_parse_success_list_content(self):
        resp_body = json.dumps({
            "model": "gpt-4",
            "choices": [{
                "message": {
                    "content": [
                        {"type": "text", "text": "Hello "},
                        {"type": "text", "text": "world!"},
                        {"type": "image", "url": "..."}
                    ]
                },
                "finish_reason": "stop"
            }],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
        }).encode("utf-8")
        reply = OpenAICompat.parse(200, {}, resp_body)
        assert reply.text == "Hello world!"
        assert reply.usage == {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}

    def test_parse_missing_fields_raises_parse_error(self):
        resp_body = b'{"model": "gpt-4"}'  # missing choices
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(200, {}, resp_body)
        assert exc.value.kind == "parse"
        assert exc.value.status == 200
        assert "test-key-a" not in str(exc.value)

    def test_parse_invalid_json_raises_parse_error(self):
        resp_body = b'not valid json'
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(200, {}, resp_body)
        assert exc.value.kind == "parse"

    def test_parse_429_raises_rate_limit(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(429, {"Retry-After": "2"}, b'{}')
        assert exc.value.kind == "rate_limit"
        assert exc.value.retry_after == 2.0
        assert "test-key-a" not in str(exc.value)

    def test_parse_401_raises_auth(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(401, {}, b'{}')
        assert exc.value.kind == "auth"

    def test_parse_403_raises_auth(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(403, {}, b'{}')
        assert exc.value.kind == "auth"

    def test_parse_500_raises_server(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(500, {}, b'{}')
        assert exc.value.kind == "server"

    def test_parse_503_raises_server(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(503, {}, b'{}')
        assert exc.value.kind == "server"

    def test_parse_400_raises_client(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(400, {}, b'{}')
        assert exc.value.kind == "client"

    def test_parse_0_raises_network(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(0, {}, b'{}')
        assert exc.value.kind == "network"


class TestAnthropic:
    """Tests for Anthropic adapter."""

    def test_build_url_no_duplicate_v1(self):
        # base_url without /v1
        req = Anthropic.build("https://api.anthropic.com", "claude-3", [], {}, "test-key-a")
        assert req.url == "https://api.anthropic.com/v1/messages"
        # base_url with /v1
        req = Anthropic.build("https://api.anthropic.com/v1", "claude-3", [], {}, "test-key-a")
        assert req.url == "https://api.anthropic.com/v1/messages"
        # base_url with trailing /v1/
        req = Anthropic.build("https://api.anthropic.com/v1/", "claude-3", [], {}, "test-key-a")
        assert req.url == "https://api.anthropic.com/v1/messages"

    def test_build_headers_secret_only_in_x_api_key(self):
        req = Anthropic.build("https://api.anthropic.com", "claude-3", [], {}, "test-key-a")
        assert req.headers["x-api-key"] == "test-key-a"
        assert req.headers["anthropic-version"] == "2023-06-01"
        assert req.headers["Content-Type"] == "application/json"
        assert "test-key-a" not in req.url
        assert b"test-key-a" not in req.body

    def test_build_system_messages_joined(self):
        messages = [
            {"role": "system", "content": "System prompt 1"},
            {"role": "user", "content": "Hello"},
            {"role": "system", "content": "System prompt 2"},
            {"role": "assistant", "content": "Hi there"},
        ]
        req = Anthropic.build("https://api.anthropic.com", "claude-3", messages, {}, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["system"] == "System prompt 1\nSystem prompt 2"
        assert len(body["messages"]) == 2
        assert body["messages"][0]["role"] == "user"
        assert body["messages"][1]["role"] == "assistant"

    def test_build_max_tokens_default_1024(self):
        req = Anthropic.build("https://api.anthropic.com", "claude-3", [], {}, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["max_tokens"] == 1024

    def test_build_max_tokens_override(self):
        req = Anthropic.build("https://api.anthropic.com", "claude-3", [], {"max_tokens": 2048}, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["max_tokens"] == 2048

    def test_build_params_passthrough(self):
        params = {"temperature": 0.5, "top_p": 0.9, "stop": ["END"], "seed": 123}
        req = Anthropic.build("https://api.anthropic.com", "claude-3", [], params, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["temperature"] == 0.5
        assert body["top_p"] == 0.9
        assert body["stop"] == ["END"]
        assert body["seed"] == 123

    def test_parse_success_multi_block(self):
        resp_body = json.dumps({
            "id": "msg_123",
            "model": "claude-3-opus",
            "content": [
                {"type": "text", "text": "Hello "},
                {"type": "text", "text": "world!"},
                {"type": "tool_use", "id": "toolu_123", "name": "calc", "input": {}}
            ],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 5}
        }).encode("utf-8")
        reply = Anthropic.parse(200, {}, resp_body)
        assert reply.text == "Hello world!"
        assert reply.model == "claude-3-opus"
        assert reply.usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        assert reply.finish_reason == "end_turn"
        assert reply.status == 200

    def test_parse_invalid_json_raises_parse_error(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(200, {}, b'not json')
        assert exc.value.kind == "parse"

    def test_parse_missing_fields_raises_parse_error(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(200, {}, b'{}')
        assert exc.value.kind == "parse"

    def test_parse_429_raises_rate_limit(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(429, {"retry-after": "1"}, b'{}')
        assert exc.value.kind == "rate_limit"
        assert exc.value.retry_after == 1.0

    def test_parse_401_raises_auth(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(401, {}, b'{}')
        assert exc.value.kind == "auth"

    def test_parse_403_raises_auth(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(403, {}, b'{}')
        assert exc.value.kind == "auth"

    def test_parse_500_raises_server(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(500, {}, b'{}')
        assert exc.value.kind == "server"

    def test_parse_503_raises_server(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(503, {}, b'{}')
        assert exc.value.kind == "server"

    def test_parse_400_raises_client(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(400, {}, b'{}')
        assert exc.value.kind == "client"

    def test_parse_0_raises_network(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(0, {}, b'{}')
        assert exc.value.kind == "network"


class TestGemini:
    """Tests for Gemini adapter."""

    def test_build_url(self):
        req = Gemini.build("https://generativelanguage.googleapis.com", "gemini-pro", [], {}, "test-key-a")
        assert req.url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-pro:generateContent"
        assert req.method == "POST"

    def test_build_headers_secret_only_in_x_goog_api_key(self):
        req = Gemini.build("https://generativelanguage.googleapis.com", "gemini-pro", [], {}, "test-key-a")
        assert req.headers["x-goog-api-key"] == "test-key-a"
        assert req.headers["Content-Type"] == "application/json"
        assert "test-key-a" not in req.url
        assert b"test-key-a" not in req.body

    def test_build_roles_mapping(self):
        messages = [
            {"role": "system", "content": "Be helpful"},
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
            {"role": "user", "content": "How are you?"},
        ]
        req = Gemini.build("https://generativelanguage.googleapis.com", "gemini-pro", messages, {}, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["systemInstruction"] == {"parts": [{"text": "Be helpful"}]}
        assert len(body["contents"]) == 3
        assert body["contents"][0]["role"] == "user"
        assert body["contents"][0]["parts"][0]["text"] == "Hello"
        assert body["contents"][1]["role"] == "model"
        assert body["contents"][1]["parts"][0]["text"] == "Hi there"
        assert body["contents"][2]["role"] == "user"
        assert body["contents"][2]["parts"][0]["text"] == "How are you?"

    def test_build_generation_config(self):
        params = {
            "max_tokens": 500,
            "temperature": 0.8,
            "top_p": 0.95,
            "stop": ["STOP", "END"],
            "seed": 999,
        }
        req = Gemini.build("https://generativelanguage.googleapis.com", "gemini-pro", [], params, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        gen = body["generationConfig"]
        assert gen["maxOutputTokens"] == 500
        assert gen["temperature"] == 0.8
        assert gen["topP"] == 0.95
        assert gen["stopSequences"] == ["STOP", "END"]
        assert gen["seed"] == 999

    def test_build_stop_string_converted_to_list(self):
        params = {"stop": "END"}
        req = Gemini.build("https://generativelanguage.googleapis.com", "gemini-pro", [], params, "test-key-a")
        body = json.loads(req.body.decode("utf-8"))
        assert body["generationConfig"]["stopSequences"] == ["END"]

    def test_parse_success_multi_part(self):
        resp_body = json.dumps({
            "candidates": [{
                "content": {
                    "parts": [
                        {"text": "Hello "},
                        {"text": "world!"}
                    ],
                    "role": "model"
                },
                "finishReason": "STOP"
            }],
            "modelVersion": "gemini-1.5-pro",
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 5,
                "totalTokenCount": 15
            }
        }).encode("utf-8")
        reply = Gemini.parse(200, {}, resp_body)
        assert reply.text == "Hello world!"
        assert reply.model == "gemini-1.5-pro"
        assert reply.usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        assert reply.finish_reason == "STOP"
        assert reply.status == 200

    def test_parse_invalid_json_raises_parse_error(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(200, {}, b'not json')
        assert exc.value.kind == "parse"

    def test_parse_missing_fields_raises_parse_error(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(200, {}, b'{}')
        assert exc.value.kind == "parse"

    def test_parse_429_raises_rate_limit(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(429, {"RETRY-AFTER": "3"}, b'{}')
        assert exc.value.kind == "rate_limit"
        assert exc.value.retry_after == 3.0

    def test_parse_401_raises_auth(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(401, {}, b'{}')
        assert exc.value.kind == "auth"

    def test_parse_403_raises_auth(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(403, {}, b'{}')
        assert exc.value.kind == "auth"

    def test_parse_500_raises_server(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(500, {}, b'{}')
        assert exc.value.kind == "server"

    def test_parse_503_raises_server(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(503, {}, b'{}')
        assert exc.value.kind == "server"

    def test_parse_400_raises_client(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(400, {}, b'{}')
        assert exc.value.kind == "client"

    def test_parse_0_raises_network(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(0, {}, b'{}')
        assert exc.value.kind == "network"


class TestAdaptersDict:
    """Test ADAPTERS registry."""

    def test_adapters_contains_expected_keys(self):
        assert set(ADAPTERS.keys()) == {"openai", "anthropic", "gemini"}

    def test_adapters_kind_matches(self):
        assert ADAPTERS["openai"].kind == "openai"
        assert ADAPTERS["anthropic"].kind == "anthropic"
        assert ADAPTERS["gemini"].kind == "gemini"

    def test_adapters_instances_are_singletons(self):
        assert ADAPTERS["openai"] is OpenAICompat
        assert ADAPTERS["anthropic"] is Anthropic
        assert ADAPTERS["gemini"] is Gemini


class TestSecretNeverLeaks:
    """Ensure secret appears only in auth header, never in URL, body, or error messages."""

    def test_openai_secret_not_in_url_or_body(self):
        req = OpenAICompat.build("https://api.example.com", "model", [], {}, "secret-123")
        assert "secret-123" not in req.url
        assert b"secret-123" not in req.body
        assert req.headers["Authorization"] == "Bearer secret-123"

    def test_anthropic_secret_not_in_url_or_body(self):
        req = Anthropic.build("https://api.example.com", "model", [], {}, "secret-123")
        assert "secret-123" not in req.url
        assert b"secret-123" not in req.body
        assert req.headers["x-api-key"] == "secret-123"

    def test_gemini_secret_not_in_url_or_body(self):
        req = Gemini.build("https://api.example.com", "model", [], {}, "secret-123")
        assert "secret-123" not in req.url
        assert b"secret-123" not in req.body
        assert req.headers["x-goog-api-key"] == "secret-123"

    def test_openai_error_message_no_secret(self):
        with pytest.raises(ProviderError) as exc:
            OpenAICompat.parse(401, {}, b'{}')
        assert "secret-123" not in str(exc.value)
        assert "secret-123" not in exc.value.message

    def test_anthropic_error_message_no_secret(self):
        with pytest.raises(ProviderError) as exc:
            Anthropic.parse(401, {}, b'{}')
        assert "secret-123" not in str(exc.value)

    def test_gemini_error_message_no_secret(self):
        with pytest.raises(ProviderError) as exc:
            Gemini.parse(401, {}, b'{}')
        assert "secret-123" not in str(exc.value)

    def test_classify_error_message_no_secret(self):
        err = classify(401, {}, b'{}')
        assert "secret-123" not in str(err)
        assert "secret-123" not in err.message
