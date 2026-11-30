"""
Provider adapters for LLM APIs (pure functions, no I/O).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Request:
    """HTTP request representation."""
    url: str
    method: str
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class Reply:
    """Normalized provider reply."""
    text: str
    model: str
    usage: dict[str, int]
    finish_reason: str | None
    status: int


class ProviderError(Exception):
    """Provider error with classified kind."""
    def __init__(
        self,
        status: int,
        retry_after: float | None,
        kind: str,
        message: str,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.kind = kind
        self.message = message


def classify(status: int, headers: dict[str, str], body: bytes) -> ProviderError | None:
    """Classify HTTP response into a ProviderError or None for 2xx."""
    if 200 <= status < 300:
        return None

    # Retry-After header (case-insensitive)
    retry_after: float | None = None
    for k, v in headers.items():
        if k.lower() == "retry-after":
            try:
                retry_after = float(v)
            except ValueError:
                retry_after = None
            break

    if status == 429:
        return ProviderError(status, retry_after, "rate_limit", "Rate limited")
    if status in (401, 403):
        return ProviderError(status, retry_after, "auth", "Authentication failed")
    if status >= 500:
        return ProviderError(status, retry_after, "server", "Server error")
    if status == 0:
        return ProviderError(status, retry_after, "network", "Network error")
    if 400 <= status < 500:
        return ProviderError(status, retry_after, "client", "Client error")
    return ProviderError(status, retry_after, "client", "Client error")


class _OpenAICompat:
    kind = "openai"

    def build(
        self,
        base_url: str,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        secret: str,
    ) -> Request:
        url = base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
        }
        body_dict: dict[str, Any] = {"model": model, "messages": messages}
        for key in ("max_tokens", "temperature", "top_p", "stop", "seed"):
            if key in params and params[key] is not None:
                body_dict[key] = params[key]
        body = json.dumps(body_dict).encode("utf-8")
        return Request(url=url, method="POST", headers=headers, body=body)

    def parse(self, status: int, headers: dict[str, str], body: bytes) -> Reply:
        err = classify(status, headers, body)
        if err is not None:
            raise err
        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise ProviderError(status, None, "parse", f"Invalid JSON: {e}") from e

        try:
            choice = data["choices"][0]
            msg = choice["message"]
            content = msg.get("content", "")
            if isinstance(content, list):
                # list of {type: 'text', text: '...'}
                text = "".join(part.get("text", "") for part in content if part.get("type") == "text")
            else:
                text = str(content) if content is not None else ""
            model = data.get("model", "")
            usage_data = data.get("usage", {})
            usage = {
                "prompt_tokens": int(usage_data.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage_data.get("completion_tokens", 0) or 0),
                "total_tokens": int(usage_data.get("total_tokens", 0) or 0),
            }
            finish_reason = choice.get("finish_reason")
            return Reply(
                text=text,
                model=model,
                usage=usage,
                finish_reason=finish_reason,
                status=status,
            )
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(status, None, "parse", f"Missing fields: {e}") from e


class _Anthropic:
    kind = "anthropic"

    def build(
        self,
        base_url: str,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        secret: str,
    ) -> Request:
        base = base_url.rstrip("/")
        if base.endswith("/v1"):
            url = base + "/messages"
        else:
            url = base + "/v1/messages"
        headers = {
            "x-api-key": secret,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        system = "\n".join(system_parts) if system_parts else None
        non_system = [m for m in messages if m.get("role") != "system"]
        body_dict: dict[str, Any] = {
            "model": model,
            "messages": non_system,
            "max_tokens": params.get("max_tokens", 1024),
        }
        if system is not None:
            body_dict["system"] = system
        for key in ("temperature", "top_p", "stop", "seed"):
            if key in params and params[key] is not None:
                body_dict[key] = params[key]
        body = json.dumps(body_dict).encode("utf-8")
        return Request(url=url, method="POST", headers=headers, body=body)

    def parse(self, status: int, headers: dict[str, str], body: bytes) -> Reply:
        err = classify(status, headers, body)
        if err is not None:
            raise err
        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise ProviderError(status, None, "parse", f"Invalid JSON: {e}") from e

        try:
            # Validate required fields
            if "content" not in data:
                raise KeyError("'content'")
            if "model" not in data:
                raise KeyError("'model'")
            if "usage" not in data:
                raise KeyError("'usage'")
            
            content_blocks = data["content"]
            text = "".join(block.get("text", "") for block in content_blocks if block.get("type") == "text")
            model = data["model"]
            usage_data = data["usage"]
            usage = {
                "prompt_tokens": int(usage_data.get("input_tokens", 0) or 0),
                "completion_tokens": int(usage_data.get("output_tokens", 0) or 0),
                "total_tokens": int(usage_data.get("input_tokens", 0) or 0) + int(usage_data.get("output_tokens", 0) or 0),
            }
            finish_reason = data.get("stop_reason")
            return Reply(
                text=text,
                model=model,
                usage=usage,
                finish_reason=finish_reason,
                status=status,
            )
        except (KeyError, TypeError) as e:
            raise ProviderError(status, None, "parse", f"Missing fields: {e}") from e


class _Gemini:
    kind = "gemini"

    def build(
        self,
        base_url: str,
        model: str,
        messages: list[dict[str, Any]],
        params: dict[str, Any],
        secret: str,
    ) -> Request:
        url = base_url.rstrip("/") + f"/v1beta/models/{model}:generateContent"
        headers = {
            "x-goog-api-key": secret,
            "Content-Type": "application/json",
        }
        contents = []
        system_instruction = None
        for m in messages:
            role = m.get("role")
            content = m.get("content", "")
            if role == "system":
                system_instruction = {"parts": [{"text": content}]}
            elif role == "user":
                contents.append({"role": "user", "parts": [{"text": content}]})
            elif role == "assistant":
                contents.append({"role": "model", "parts": [{"text": content}]})
        body_dict: dict[str, Any] = {"contents": contents}
        if system_instruction is not None:
            body_dict["systemInstruction"] = system_instruction
        # Generation config from params
        gen_config = {}
        for key in ("max_tokens", "temperature", "top_p", "stop", "seed"):
            if key in params and params[key] is not None:
                if key == "max_tokens":
                    gen_config["maxOutputTokens"] = params[key]
                elif key == "temperature":
                    gen_config["temperature"] = params[key]
                elif key == "top_p":
                    gen_config["topP"] = params[key]
                elif key == "stop":
                    gen_config["stopSequences"] = params[key] if isinstance(params[key], list) else [params[key]]
                elif key == "seed":
                    gen_config["seed"] = params[key]
        if gen_config:
            body_dict["generationConfig"] = gen_config
        body = json.dumps(body_dict).encode("utf-8")
        return Request(url=url, method="POST", headers=headers, body=body)

    def parse(self, status: int, headers: dict[str, str], body: bytes) -> Reply:
        err = classify(status, headers, body)
        if err is not None:
            raise err
        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise ProviderError(status, None, "parse", f"Invalid JSON: {e}") from e

        try:
            candidate = data["candidates"][0]
            content = candidate.get("content", {})
            parts = content.get("parts", [])
            text = "".join(part.get("text", "") for part in parts)
            model = data.get("modelVersion", "")
            usage_meta = data.get("usageMetadata", {})
            usage = {
                "prompt_tokens": int(usage_meta.get("promptTokenCount", 0) or 0),
                "completion_tokens": int(usage_meta.get("candidatesTokenCount", 0) or 0),
                "total_tokens": int(usage_meta.get("totalTokenCount", 0) or 0),
            }
            finish_reason = candidate.get("finishReason")
            return Reply(
                text=text,
                model=model,
                usage=usage,
                finish_reason=finish_reason,
                status=status,
            )
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(status, None, "parse", f"Missing fields: {e}") from e


OpenAICompat = _OpenAICompat()
Anthropic = _Anthropic()
Gemini = _Gemini()

ADAPTERS: dict[str, Any] = {
    "openai": OpenAICompat,
    "anthropic": Anthropic,
    "gemini": Gemini,
}
