"""LLM router: tiered model lists with fallback, retries, JSON parsing, caching and budgets.

Only free-tier models are configured by default. Every call is metered (tokens + USD) and
recorded through `on_call`, which the agent uses to build the visible trace.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from app.core.config import Settings

log = logging.getLogger(__name__)

Tier = Literal["fast", "strong"]

PROVIDER_KEYS = {
    "gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY", "cerebras": "CEREBRAS_API_KEY",
    "xai": "XAI_API_KEY", "openrouter": "OPENROUTER_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY", "mistral": "MISTRAL_API_KEY",
}


class BudgetExceeded(Exception):
    pass


class LLMUnavailable(Exception):
    """Every model is rate-limited or unusable: stop the scan."""


class LLMBadOutput(Exception):
    """Models answered, but not with usable JSON: skip this step, the scan can go on."""


class LLMCancelled(Exception):
    """The scan was cancelled while waiting on a provider."""


@dataclass
class Budget:
    token_limit: int
    usd_limit: float = 0.0  # 0 = no USD spend allowed beyond free models (cost is tracked anyway)
    tokens_used: int = 0
    usd_used: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def check(self) -> None:
        if self.tokens_used >= self.token_limit:
            raise BudgetExceeded(f"token budget exhausted ({self.tokens_used}/{self.token_limit})")
        if self.usd_limit > 0 and self.usd_used >= self.usd_limit:
            raise BudgetExceeded(f"USD budget exhausted (${self.usd_used:.4f}/${self.usd_limit:.2f})")

    def add(self, tokens: int, usd: float) -> None:
        with self._lock:
            self.tokens_used += tokens
            self.usd_used += usd


@dataclass
class CallMeta:
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    duration_ms: int
    cached: bool
    attempts: list[str]


class LLMClient(Protocol):
    def complete_json(self, tier: Tier, system: str, user: str, purpose: str, max_tokens: int | None = None) -> tuple[dict[str, Any], CallMeta]: ...


_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def parse_json_response(text: str) -> dict[str, Any]:
    """Tolerant JSON extraction: plain JSON, fenced JSON, or the outermost {...} block."""
    text = text.strip()
    candidates = [text]
    candidates += [m.group(1).strip() for m in _JSON_FENCE.finditer(text)]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for c in candidates:
        try:
            val = json.loads(c)
            if isinstance(val, dict):
                return val
        except json.JSONDecodeError:
            continue
    raise ValueError("response is not a JSON object")


class _Cache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS c (k TEXT PRIMARY KEY, v TEXT, ts REAL)")

    def get(self, key: str) -> str | None:
        with self._lock, sqlite3.connect(self.path) as db:
            row = db.execute("SELECT v FROM c WHERE k=?", (key,)).fetchone()
        return row[0] if row else None

    def put(self, key: str, value: str) -> None:
        with self._lock, sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO c VALUES (?,?,?)", (key, value, time.time()))


_RETRY_RE = re.compile(r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s", re.I)


def _retry_after(message: str, default: float = 20.0, cap: float = 90.0) -> float:
    """Seconds to wait from a provider rate-limit message like 'Please try again in 10.2s' or '1m5s'."""
    m = _RETRY_RE.search(message)
    if not m:
        return default
    return min(cap, int(m.group(1) or 0) * 60 + float(m.group(2)) + 1.0)


def provider_available(model: str) -> bool:
    provider = model.split("/", 1)[0]
    env = PROVIDER_KEYS.get(provider)
    return env is None or bool(os.environ.get(env))


class LLMRouter:
    _cooldown: dict[str, float] = {}  # model -> unix time until which it is skipped (shared per process)

    def __init__(self, settings: Settings, budget: Budget, on_call: Callable[[str, CallMeta], None] | None = None) -> None:
        self.s = settings
        self.budget = budget
        self.on_call = on_call
        self.cache = _Cache(settings.cache_dir / "llm_cache.sqlite") if settings.llm_cache else None
        self.should_stop: Callable[[], bool] | None = None  # set by the pipeline so Cancel works mid-wait

    def _sleep(self, seconds: float) -> None:
        """Sleep in short steps so a cancelled scan stops within ~2 seconds, even during long waits."""
        end = time.monotonic() + seconds
        while True:
            if self.should_stop and self.should_stop():
                raise LLMCancelled("scan cancelled")
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(2.0, left))

    def models(self, tier: Tier) -> list[str]:
        ordered = self.s.llm_fast_models if tier == "fast" else self.s.llm_strong_models
        if tier == "strong":  # strong tier falls back to the fast list as a last resort
            ordered = ordered + [m for m in self.s.llm_fast_models if m not in ordered]
        usable = [m for m in ordered if provider_available(m)]
        if not usable:
            raise LLMUnavailable("no LLM provider key configured (set e.g. GEMINI_API_KEY or GROQ_API_KEY)")
        now = time.time()
        fresh = [m for m in usable if self._cooldown.get(m, 0) <= now]
        return fresh or usable

    def complete_json(self, tier: Tier, system: str, user: str, purpose: str, max_tokens: int | None = None) -> tuple[dict[str, Any], CallMeta]:
        import litellm

        litellm.suppress_debug_info = True
        self.budget.check()
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        attempts: list[str] = []
        last_err: Exception | None = None
        bad_output = False  # at least one model answered, just not usefully
        for model in self.models(tier):
            key = hashlib.sha256(json.dumps([model, messages, self.s.llm_temperature]).encode()).hexdigest()
            if self.cache and (hit := self.cache.get(key)):
                meta = CallMeta(model, 0, 0, 0.0, 0, True, [model])
                if self.on_call:
                    self.on_call(purpose, meta)
                return json.loads(hit), meta
            for attempt in range(self.s.llm_max_retries):
                attempts.append(model)
                t0 = time.monotonic()
                try:
                    kwargs: dict[str, Any] = {
                        "model": model, "messages": messages, "temperature": self.s.llm_temperature,
                        "max_tokens": max_tokens or self.s.llm_max_output_tokens,
                        "timeout": self.s.llm_request_timeout_s, "num_retries": 0,
                    }
                    if not model.startswith(("groq/", "cerebras/")):
                        kwargs["response_format"] = {"type": "json_object"}
                    resp = litellm.completion(**kwargs)
                    text = resp.choices[0].message.content or ""
                    usage = getattr(resp, "usage", None)
                    tin = int(getattr(usage, "prompt_tokens", 0) or 0)
                    tout = int(getattr(usage, "completion_tokens", 0) or 0)
                    try:
                        cost = float(litellm.completion_cost(completion_response=resp) or 0.0)
                    except Exception:
                        cost = 0.0
                    self.budget.add(tin + tout, cost)
                    meta = CallMeta(model, tin, tout, cost, int((time.monotonic() - t0) * 1000), False, attempts)
                    try:
                        data = parse_json_response(text)
                    except ValueError as e:
                        last_err = e
                        bad_output = True
                        messages = [*messages, {"role": "assistant", "content": text[:4000]},
                                    {"role": "user", "content": "That was not valid JSON. Reply with ONLY the JSON object."}]
                        if self.on_call:
                            self.on_call(purpose + ":invalid_json", meta)
                        if attempt >= 1:
                            break  # two bad answers from this model: try the next one
                        continue
                    if self.cache:
                        self.cache.put(key, json.dumps(data))
                    if self.on_call:
                        self.on_call(purpose, meta)
                    return data, meta
                except (BudgetExceeded, LLMCancelled):
                    raise
                except Exception as e:  # provider errors: rate limit, timeout, auth, bad model id...
                    last_err = e
                    name = type(e).__name__
                    if name == "BadRequestError" and "tool" in str(e).lower():
                        # the model tried to call a tool instead of answering: a bad answer, not a bad model
                        bad_output = True
                        if attempt < 1:
                            continue
                        break
                    if name in ("AuthenticationError", "NotFoundError", "BadRequestError", "PermissionDeniedError"):
                        log.warning("model %s unusable (%s): %s", model, name, str(e)[:200])
                        break  # next model
                    if name == "RateLimitError":
                        # Free tiers have per-minute limits: wait as long as the provider asks, then retry.
                        wait = _retry_after(str(e))
                        if attempt == self.s.llm_max_retries - 1:
                            self._cooldown[model] = time.time() + wait
                            break
                        log.info("rate limited on %s, waiting %.0fs", model, wait)
                        self._sleep(wait)
                        continue
                    self._sleep(min(2**attempt * 2, 20))
        if bad_output:
            raise LLMBadOutput(f"no usable answer for {purpose}: {last_err}")
        raise LLMUnavailable(f"all models failed for {purpose}: {last_err}")