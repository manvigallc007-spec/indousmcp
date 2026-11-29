"""Anthropic Claude as the LAST-RESORT model: used only when Groq (main) and Gemini (backup) both fail.

The rest of the app speaks the OpenAI chat-completions shape (Groq and Gemini both offer it). This
module takes that same payload, converts it to Claude's Messages API with the official `anthropic`
SDK, and returns an OpenAI-style message dict ({"content": ...}) so assistant.py treats Claude like
any other endpoint. Images arrive as OpenAI `image_url` data URIs (poster reading) and become Claude
base64 image blocks. Tools are not sent: Claude answers from the grounded context in the prompt.

Paid API: set ANTHROPIC_API_KEY in .env to enable; blank = off. The key is never logged.
"""

from __future__ import annotations

import functools
import json
import re
from typing import Any

from .config import settings

# Models that accept the server-side refusal fallback (re-runs a declined request on another model).
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1",
                    "claude-sonnet-5-5"}
_DATA_URI = re.compile(r"^data:([\w/+.-]+);base64,(.*)$", re.S)


def enabled() -> bool:
    return bool((settings.anthropic_api_key or "").strip())


@functools.lru_cache(maxsize=2)
def _client(api_key: str):
    import anthropic
    # One quick retry here; assistant.py adds its own retry for busy vision calls.
    return anthropic.Anthropic(api_key=api_key, max_retries=1, timeout=float(settings.llm_timeout_s))


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return "" if content is None else str(content)


def _blocks(content: Any) -> list[dict] | str:
    """OpenAI user content -> Claude content (text stays a string; parts become blocks)."""
    if not isinstance(content, list):
        return _text_of(content)
    out: list[dict] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and part.get("text"):
            out.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            url = (part.get("image_url") or {}).get("url", "")
            m = _DATA_URI.match(url)
            if m:
                out.append({"type": "image", "source": {"type": "base64", "media_type": m.group(1),
                                                        "data": m.group(2)}})
            elif url.startswith("http"):
                out.append({"type": "image", "source": {"type": "url", "url": url}})
    # Claude reads an image best when it comes before the question about it
    out.sort(key=lambda b: 0 if b["type"] == "image" else 1)
    return out or ""


def convert(messages: list[dict]) -> tuple[str, list[dict]]:
    """OpenAI messages -> (system prompt, Claude messages)."""
    system: list[str] = []
    out: list[dict] = []
    for m in messages or []:
        role = m.get("role")
        if role == "system":
            system.append(_text_of(m.get("content")))
            continue
        if role == "tool":                         # a tool result from an earlier tool-using turn
            role, content = "user", f"Tool result:\n{_text_of(m.get('content'))}"
        elif role == "assistant":
            content = _text_of(m.get("content"))
            calls = m.get("tool_calls") or []
            if calls:
                names = ", ".join((c.get("function") or {}).get("name", "") for c in calls)
                content = (content + f"\n(looked up: {names})").strip()
        else:
            role, content = "user", _blocks(m.get("content"))
        if not content:
            continue
        out.append({"role": role, "content": content})
    if not out or out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "Hello"})
    return "\n\n".join(s for s in system if s), out


def chat(ep: dict, payload: dict, timeout: float | None = None) -> dict:
    """One Claude call for an OpenAI-shaped payload. Returns {"content": text}. Raises the SDK's
    errors (they carry .status_code) so the caller's failover/logging works unchanged."""
    from . import llm_budget
    if not llm_budget.allow("anthropic"):
        raise llm_budget.BudgetExceeded("daily spending cap for the paid AI model reached")
    system, msgs = convert(payload.get("messages") or [])
    kwargs: dict[str, Any] = {
        # 8000 output tokens bounds one call's cost (about 16 cents on Opus 5.5) under the daily cap
        "model": ep["model"], "max_tokens": 8000, "messages": msgs,
        "output_config": {"effort": settings.anthropic_effort or "low"},
    }
    if system:
        kwargs["system"] = system
    client = _client(ep["key"])
    if timeout:
        client = client.with_options(timeout=float(timeout))
    if ep["model"] in _FALLBACK_MODELS:
        resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                                           **kwargs)
    else:
        resp = client.messages.create(**kwargs)
    usage = getattr(resp, "usage", None)
    if usage is not None:
        llm_budget.record("anthropic", getattr(resp, "model", None) or ep["model"],
                          getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request (refusal)")
    text = "".join(getattr(b, "text", "") for b in resp.content if b.type == "text").strip()
    if not text:
        raise RuntimeError(f"Claude returned no text (stop_reason={resp.stop_reason})")
    return {"content": text}


def describe(exc: Exception) -> tuple[int | None, str] | None:
    """(status, message) for an Anthropic SDK error, else None."""
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        body = getattr(exc, "body", None)
        msg = json.dumps(body)[:300] if body is not None else str(exc)[:300]
        return code, msg
    return None
