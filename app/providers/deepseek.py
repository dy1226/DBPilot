"""DeepSeek chat-completion provider."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import httpx

from app.config.settings import Settings
from app.core.exceptions import LLMProviderError
from app.core.retry import is_retryable_status, with_exponential_backoff
from app.providers.base import LLMResponse
from app.schemas.common import TokenUsage

logger = logging.getLogger(__name__)


def read_usage(raw: dict) -> TokenUsage:
    inputs = max(0, int(raw.get("prompt_tokens") or 0))
    outputs = max(0, int(raw.get("completion_tokens") or 0))
    return TokenUsage(
        prompt_tokens=inputs,
        completion_tokens=outputs,
        total_tokens=max(inputs + outputs, int(raw.get("total_tokens") or 0)),
    )


class DeepSeekProvider:
    """OpenAI-compatible DeepSeek chat completions client.

    Timeouts are split so a hung connect does not block a worker forever.
    400/401/403 are not retried.
    """

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._model_options: dict[str, object] = {"model": settings.deepseek_model}
        if settings.deepseek_model in ("deepseek-flash", "deepseek-v4-flash"):
            self._model_options["thinking"] = {"type": "disabled"}
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=settings.deepseek_base_url.rstrip("/"),
            timeout=httpx.Timeout(
                connect=3.0,
                read=settings.llm_timeout_seconds,
                write=10.0,
                pool=5.0,
            ),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def ping(self) -> bool:
        """Do not call chat completions here — readiness must stay cheap."""
        return bool(self._settings.deepseek_api_key.get_secret_value())

    async def generate(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        response_format: dict[str, str] | None = None,
    ) -> LLMResponse:
        payload: dict[str, object] = {
            **self._model_options,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            payload["response_format"] = response_format

        body = await self._complete(payload)
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError("DeepSeek response missing choices") from exc
        usage = read_usage(body.get("usage") or {})
        return LLMResponse(content=content or "", usage=usage, model=self._settings.deepseek_model)

    async def choose_tool(
        self, messages: list[dict[str, str]], tools: list[dict], usage: TokenUsage
    ) -> str:
        """Accept one parameter-free function call. Never evaluate generated arguments."""
        body = await self._complete(
            {
                **self._model_options,
                "messages": messages,
                "temperature": 0,
                "max_tokens": 128,
                "tools": tools,
                "tool_choice": "auto",
            }
        )
        counts = read_usage(body.get("usage") or {})
        usage.prompt_tokens = counts.prompt_tokens
        usage.completion_tokens = counts.completion_tokens
        usage.total_tokens = counts.total_tokens
        choices = body.get("choices") or []
        if len(choices) != 1 or choices[0].get("finish_reason") != "tool_calls":
            raise ValueError("expected a tool call")
        calls = choices[0]["message"].get("tool_calls") or []
        if len(calls) != 1 or calls[0].get("type") != "function":
            raise ValueError("expected exactly one function")
        fn = calls[0]["function"]
        if json.loads(fn["arguments"]) != {} or fn["name"] not in {
            tool["function"]["name"] for tool in tools
        }:
            raise ValueError("unexpected arguments or tool")
        return fn["name"]

    async def _complete(self, payload: dict) -> dict:
        api_key = self._settings.deepseek_api_key.get_secret_value()
        if not api_key:
            raise LLMProviderError("DeepSeek API key is not configured")

        async def _call() -> dict:
            try:
                response = await self._client.post(
                    "/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=payload,
                )
            except httpx.TimeoutException as exc:
                raise LLMProviderError("DeepSeek request timed out", timeout=True) from exc
            except httpx.HTTPError as exc:
                raise LLMProviderError("DeepSeek transport error") from exc

            if response.status_code in {400, 401, 403, 404, 422}:
                raise LLMProviderError(
                    f"DeepSeek HTTP {response.status_code}",
                    retryable=False,
                )
            if response.status_code == 429:
                raise LLMProviderError("DeepSeek rate limited", rate_limited=True)
            if is_retryable_status(response.status_code):
                raise LLMProviderError(f"DeepSeek HTTP {response.status_code}")
            if response.status_code >= 400:
                raise LLMProviderError(f"DeepSeek HTTP {response.status_code}")

            body = response.json()
            return body

        return await with_exponential_backoff(
            _call,
            max_attempts=self._settings.llm_max_retries,
            operation_name="deepseek.generate",
        )

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        response_format: dict[str, str] | None = None,
        usage: TokenUsage | None = None,
    ) -> AsyncIterator[str]:
        api_key = self._settings.deepseek_api_key.get_secret_value()
        if not api_key:
            raise LLMProviderError("DeepSeek API key is not configured")

        payload: dict[str, object] = {
            **self._model_options,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        if usage is not None:
            payload["stream_options"] = {"include_usage": True}
        if response_format is not None:
            payload["response_format"] = response_format

        try:
            async with self._client.stream(
                "POST",
                "/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            ) as response:
                if response.status_code in {400, 401, 403, 404, 422}:
                    raise LLMProviderError(
                        f"DeepSeek HTTP {response.status_code}",
                        retryable=False,
                    )
                if response.status_code == 429:
                    raise LLMProviderError("DeepSeek rate limited", rate_limited=True)
                if is_retryable_status(response.status_code):
                    raise LLMProviderError(f"DeepSeek HTTP {response.status_code}")
                if response.status_code >= 400:
                    raise LLMProviderError(f"DeepSeek HTTP {response.status_code}")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    chunk = json.loads(data)
                    if "error" in chunk:
                        raise LLMProviderError("Stream error")
                    if usage is not None and chunk.get("usage"):
                        counts = read_usage(chunk["usage"])
                        usage.prompt_tokens = counts.prompt_tokens
                        usage.completion_tokens = counts.completion_tokens
                        usage.total_tokens = counts.total_tokens
                    choices = chunk.get("choices", [])
                    if choices:
                        if choices[0].get("finish_reason") not in (None, "stop"):
                            raise LLMProviderError("Incomplete completion")
                        delta = choices[0].get("delta", {}).get("content")
                        if delta:
                            yield delta
                raise LLMProviderError("Stream interrupted")
        except httpx.TimeoutException as exc:
            raise LLMProviderError("DeepSeek stream timed out", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError("DeepSeek stream transport error") from exc
