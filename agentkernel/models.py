"""Bounded model adapters. Model responses are data, never effect authorization."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

TIMEOUT = httpx.Timeout(15.0, connect=3.0)
DEFAULT_RATES = {"OPENAI": ("0.10", "0.50"), "ANTHROPIC": ("0.10", "0.50")}


@dataclass(frozen=True)
class ModelResult:
    provider: str
    model: str
    text: str
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None


def _cost(provider: str, input_tokens: int, output_tokens: int) -> int | None:
    prefix = provider.upper()
    try:
        defaults = DEFAULT_RATES[prefix]
        input_rate = Decimal(os.environ.get(f"{prefix}_INPUT_USD_PER_MILLION", defaults[0]))
        output_rate = Decimal(os.environ.get(f"{prefix}_OUTPUT_USD_PER_MILLION", defaults[1]))
    except (KeyError, InvalidOperation):
        return None
    return int(input_tokens * input_rate + output_tokens * output_rate + Decimal("0.5"))


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=transport)


def _openai(prompt: str, transport: httpx.BaseTransport | None) -> ModelResult:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("OpenAI credentials unavailable")
    model = os.environ.get("OPENAI_MODEL", "gpt-6-luna")
    with _client(transport) as client:
        response = client.post(
            "https://api.openai.com/v1/responses",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "input": prompt,
                "max_output_tokens": 1000,
                "store": False,
            },
        )
        response.raise_for_status()
    data = response.json()
    text = "".join(
        part.get("text", "")
        for item in data.get("output", [])
        for part in item.get("content", [])
        if part.get("type") == "output_text"
    )
    usage = data.get("usage", {})
    return ModelResult(
        "openai",
        data.get("model", model),
        text,
        int(usage.get("input_tokens", 0)),
        int(usage.get("output_tokens", 0)),
        _cost(
            "openai",
            int(usage.get("input_tokens", 0)),
            int(usage.get("output_tokens", 0)),
        ),
    )


def _anthropic(prompt: str, transport: httpx.BaseTransport | None) -> ModelResult:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise RuntimeError("Anthropic credentials unavailable")
    model = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
    with _client(transport) as client:
        response = client.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            json={
                "model": model,
                "max_tokens": 1000,
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        response.raise_for_status()
    data = response.json()
    text = "".join(
        part.get("text", "") for part in data.get("content", []) if part.get("type") == "text"
    )
    usage = data.get("usage", {})
    input_tokens, output_tokens = (
        int(usage.get("input_tokens", 0)),
        int(usage.get("output_tokens", 0)),
    )
    return ModelResult(
        "anthropic",
        data.get("model", model),
        text,
        input_tokens,
        output_tokens,
        _cost("anthropic", input_tokens, output_tokens),
    )


def _ollama(prompt: str, transport: httpx.BaseTransport | None) -> ModelResult:
    """Call a local Ollama server; local inference is accounted at zero API cost."""
    base_url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    model = os.environ.get("OLLAMA_MODEL", "qwen3:4b-instruct")
    timeout = httpx.Timeout(120.0, connect=3.0)
    with httpx.Client(timeout=timeout, transport=transport, trust_env=False) as client:
        response = client.post(
            base_url + "/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "stream": False,
                "options": {"num_predict": 1000},
            },
        )
        response.raise_for_status()
    data = response.json()
    text = data.get("response")
    if not isinstance(text, str):
        raise RuntimeError("Ollama response was missing generated text")
    return ModelResult(
        "ollama",
        str(data.get("model", model)),
        text,
        int(data.get("prompt_eval_count", 0)),
        int(data.get("eval_count", 0)),
        0,
    )


def generate(
    prompt: str,
    providers: list[str],
    *,
    simulate_failure: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> tuple[ModelResult, list[str]]:
    """Try only the explicitly configured providers, in order, with a hard timeout."""
    attempted: list[str] = []
    errors: list[Exception] = []
    for provider in providers:
        attempted.append(provider)
        if provider.startswith("mock-"):
            if provider == "mock-primary" and simulate_failure:
                continue
            return ModelResult(
                provider,
                provider,
                f"Mock analysis of {len(prompt)} characters",
                0,
                0,
                0,
            ), attempted
        try:
            if provider == "openai":
                return _openai(prompt, transport), attempted
            if provider == "anthropic":
                return _anthropic(prompt, transport), attempted
            if provider == "ollama":
                return _ollama(prompt, transport), attempted
        except (httpx.HTTPError, RuntimeError) as exc:
            errors.append(exc)
    raise RuntimeError("Configured model providers unavailable") from (
        errors[-1] if errors else None
    )
