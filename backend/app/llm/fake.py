"""Scripted LLM for tests and offline demos. Same interface as LLMRouter."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.llm.router import Budget, CallMeta, Tier

Responder = Callable[[str, str, str, str], dict[str, Any]]  # (tier, purpose, system, user) -> json


class FakeLLM:
    def __init__(self, responder: Responder, budget: Budget | None = None,
                 on_call: Callable[[str, CallMeta], None] | None = None) -> None:
        self.responder = responder
        self.budget = budget or Budget(token_limit=10**9)
        self.on_call = on_call
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, tier: Tier, system: str, user: str, purpose: str, max_tokens: int | None = None) -> tuple[dict[str, Any], CallMeta]:
        self.budget.check()
        self.calls.append((tier, purpose))
        data = self.responder(tier, purpose, system, user)
        tokens = (len(system) + len(user)) // 4
        self.budget.add(tokens + 100, 0.0)
        meta = CallMeta(f"fake/{tier}", tokens, 100, 0.0, 1, False, [f"fake/{tier}"])
        if self.on_call:
            self.on_call(purpose, meta)
        return data, meta
