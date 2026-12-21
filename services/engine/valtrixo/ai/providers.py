"""HTTP clients for OpenAI (Responses API) and Anthropic (Messages API) with JSON-schema output.

Only the API key the user stored is used. Error messages never include the key.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

Provider = Literal["openai", "anthropic"]
PROVIDERS: tuple[Provider, ...] = ("openai", "anthropic")
SUGGESTED_MODELS: dict[str, list[str]] = {
    "openai": [],  # filled from the account's model list; names change often
    "anthropic": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
}


class ProviderError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class ProviderReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


@dataclass(frozen=True)
class ProviderConfig:
    openai_base_url: str = "https://api.openai.com/v1"
    anthropic_base_url: str = "https://api.anthropic.com/v1"
    anthropic_version: str = "2023-06-01"
    timeout_s: float = 120.0


def _error_message(r: httpx.Response, provider: str) -> str:
    detail = ""
    try:
        body = r.json()
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("type") or "")
        elif isinstance(err, str):
            detail = err
    except ValueError:
        detail = r.text[:200]
    hints = {
        401: "the API key was rejected",
        403: "this key has no access to that model or endpoint",
        404: "model or endpoint not found",
        429: "rate limit or quota reached on your account",
    }
    base = hints.get(r.status_code, f"HTTP {r.status_code}")
    return f"{provider}: {base}" + (f" ({detail[:300]})" if detail else "")


class AIClient:
    def __init__(self, config: ProviderConfig, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._client = client or httpx.AsyncClient(timeout=config.timeout_s)
        self._own = client is None

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()

    def _headers(self, provider: Provider, key: str) -> dict[str, str]:
        if provider == "openai":
            return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        return {
            "x-api-key": key,
            "anthropic-version": self.config.anthropic_version,
            "content-type": "application/json",
        }

    async def _request(
        self, provider: Provider, method: str, url: str, key: str, json: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            r = await self._client.request(method, url, headers=self._headers(provider, key), json=json)
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{provider}: no answer within {self.config.timeout_s:.0f}s") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"{provider}: connection failed ({type(exc).__name__})") from exc
        if r.status_code >= 400:
            raise ProviderError(_error_message(r, provider), r.status_code)
        data = r.json()
        if not isinstance(data, dict):
            raise ProviderError(f"{provider}: unexpected response")
        return data

    async def list_models(self, provider: Provider, key: str) -> list[str]:
        if provider == "openai":
            data = await self._request(provider, "GET", f"{self.config.openai_base_url}/models", key)
            ids = [str(m.get("id")) for m in data.get("data", []) if isinstance(m, dict)]
            chat = [i for i in ids if i.startswith(("gpt-", "o", "chatgpt"))]
            return sorted(chat or ids, reverse=True)
        data = await self._request(provider, "GET", f"{self.config.anthropic_base_url}/models?limit=100", key)
        return [str(m.get("id")) for m in data.get("data", []) if isinstance(m, dict)]

    async def complete_json(
        self,
        provider: Provider,
        key: str,
        model: str,
        system: str,
        user: str,
        schema: dict[str, Any],
        max_tokens: int,
        schema_name: str = "trade_view",
    ) -> ProviderReply:
        started = time.perf_counter()
        if provider == "openai":
            body = {
                "model": model,
                "instructions": system,
                "input": user,
                "max_output_tokens": max_tokens,
                "text": {
                    "format": {"type": "json_schema", "name": schema_name, "strict": True, "schema": schema}
                },
            }
            data = await self._request(
                provider, "POST", f"{self.config.openai_base_url}/responses", key, body
            )
            if data.get("status") == "incomplete":
                reason = (data.get("incomplete_details") or {}).get("reason", "unknown")
                raise ProviderError(f"openai: answer cut off ({reason}); raise the output token limit")
            text = ""
            for item in data.get("output", []):
                if not isinstance(item, dict) or item.get("type") != "message":
                    continue
                for part in item.get("content", []):
                    if part.get("type") == "refusal":
                        raise ProviderError(f"openai: the model refused ({str(part.get('refusal'))[:200]})")
                    if part.get("type") == "output_text":
                        text += str(part.get("text", ""))
            usage = data.get("usage") or {}
            in_t, out_t = usage.get("input_tokens"), usage.get("output_tokens")
        else:
            body = {
                "model": model,
                "max_tokens": max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
                "output_config": {"format": {"type": "json_schema", "schema": schema}},
            }
            data = await self._request(
                provider, "POST", f"{self.config.anthropic_base_url}/messages", key, body
            )
            stop = data.get("stop_reason")
            if stop == "max_tokens":
                raise ProviderError("anthropic: answer cut off (max_tokens); raise the output token limit")
            if stop == "refusal":
                raise ProviderError("anthropic: the model refused to answer")
            text = "".join(
                str(b.get("text", ""))
                for b in data.get("content", [])
                if isinstance(b, dict) and b.get("type") == "text"
            )
            usage = data.get("usage") or {}
            in_t, out_t = usage.get("input_tokens"), usage.get("output_tokens")
        if not text.strip():
            raise ProviderError(f"{provider}: empty answer")
        return ProviderReply(text, in_t, out_t, int((time.perf_counter() - started) * 1000))
