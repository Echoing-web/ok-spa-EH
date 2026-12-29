"""Pure decision tracker for the experimental prologue assist task."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from src.quest_vision import PromptHint, TutorialAction, compact_text, objective_risk_reason


@dataclass(frozen=True)
class PrologueDecision:
    action: str  # idle, cooldown, stop, press_interact, press_grapple, click_tutorial
    reason: str = ""
    label: str = ""
    x: int = 0
    y: int = 0
    signature: str = ""


class PrologueTracker:
    """Stabilize prompt/tutorial observations and bound repeated retries."""

    def __init__(
        self,
        *,
        action_cooldown: float = 0.8,
        required_observations: int = 2,
        max_attempts: int = 3,
        stability_window: float = 1.5,
    ):
        if required_observations < 1:
            raise ValueError("required_observations must be at least 1")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.action_cooldown = float(action_cooldown)
        self.required_observations = int(required_observations)
        self.max_attempts = int(max_attempts)
        self.stability_window = float(stability_window)
        self._halt_reason = ""
        self.reset_prompt()
        self.reset_tutorial()

    @property
    def halted(self) -> bool:
        return bool(self._halt_reason)

    @property
    def halt_reason(self) -> str:
        return self._halt_reason

    def halt(self, reason: str):
        if not self._halt_reason:
            self._halt_reason = str(reason or "halted")

    def reset(self):
        self._halt_reason = ""
        self.reset_prompt()
        self.reset_tutorial()

    def reset_prompt(self):
        self._prompt_sig = None
        self._prompt_hits = 0
        self._prompt_at = 0.0
        self._prompt_attempts = 0
        self._prompt_clicked_at = 0.0

    def reset_tutorial(self):
        self._tutorial_sig = None
        self._tutorial_hits = 0
        self._tutorial_at = 0.0
        self._tutorial_attempts = 0
        self._tutorial_clicked_at = 0.0

    def _stop(self, reason: str) -> PrologueDecision:
        return PrologueDecision(action="stop", reason=reason)

    def observe_prompt(
        self,
        hint: Optional[PromptHint],
        now: float,
        *,
        allowed: bool = True,
        cooldown: Optional[float] = None,
    ) -> PrologueDecision:
        if self._halt_reason:
            return self._stop(self._halt_reason)
        if hint is None or not getattr(hint, "kind", ""):
            self.reset_prompt()
            return PrologueDecision(action="idle", reason="no_prompt")
        kind = str(hint.kind)
        if kind == "blocked":
            reason = hint.reason or objective_risk_reason(hint.label) or "blocked_prompt"
            self.halt(reason)
            return self._stop(self._halt_reason)
        if kind not in ("interact", "grapple"):
            self.reset_prompt()
            return PrologueDecision(
                action="idle", reason=hint.reason or "unrecognized_prompt",
                label=hint.label,
            )
        if not allowed:
            self.reset_prompt()
            return PrologueDecision(action="idle", reason="prompt_disabled", label=hint.label)
        signature = (kind, compact_text(hint.label))
        if signature != self._prompt_sig:
            self._prompt_sig = signature
            self._prompt_hits = 1
            self._prompt_at = float(now)
            self._prompt_attempts = 0
            self._prompt_clicked_at = 0.0
        else:
            if 0 < now - self._prompt_at <= self.stability_window:
                self._prompt_hits += 1
            else:
                self._prompt_hits = 1
            self._prompt_at = float(now)
        if self._prompt_hits < self.required_observations:
            return PrologueDecision(action="idle", reason="stabilizing_prompt", label=hint.label)
        wait = self.action_cooldown if cooldown is None else float(cooldown)
        if self._prompt_clicked_at and now - self._prompt_clicked_at < wait:
            return PrologueDecision(action="cooldown", reason="prompt_cooldown", label=hint.label)
        if self._prompt_attempts >= self.max_attempts:
            self.halt("prompt_unconfirmed")
            return self._stop(self._halt_reason)
        self._prompt_attempts += 1
        self._prompt_clicked_at = float(now)
        action = "press_grapple" if kind == "grapple" else "press_interact"
        return PrologueDecision(action=action, reason="stable_prompt", label=hint.label)

    def observe_tutorial(
        self,
        action: Optional[TutorialAction],
        now: float,
        *,
        cooldown: Optional[float] = None,
    ) -> PrologueDecision:
        if self._halt_reason:
            return self._stop(self._halt_reason)
        if action is None:
            self.reset_tutorial()
            return PrologueDecision(action="idle", reason="no_tutorial")
        if action.kind == "blocked":
            self.halt(action.reason or "blocked_tutorial")
            return self._stop(self._halt_reason)
        if action.kind not in ("next", "finish"):
            self.reset_tutorial()
            return PrologueDecision(
                action="idle", reason=action.reason or "waiting_tutorial",
                label=action.label,
            )
        signature = action.signature or f"{action.label}:{action.x}:{action.y}"
        if signature != self._tutorial_sig:
            self._tutorial_sig = signature
            self._tutorial_hits = 1
            self._tutorial_at = float(now)
            self._tutorial_attempts = 0
            self._tutorial_clicked_at = 0.0
        else:
            if 0 < now - self._tutorial_at <= self.stability_window:
                self._tutorial_hits += 1
            else:
                self._tutorial_hits = 1
            self._tutorial_at = float(now)
        if self._tutorial_hits < self.required_observations:
            return PrologueDecision(
                action="idle", reason="stabilizing_tutorial", label=action.label,
            )
        wait = self.action_cooldown if cooldown is None else float(cooldown)
        if self._tutorial_clicked_at and now - self._tutorial_clicked_at < wait:
            return PrologueDecision(
                action="cooldown", reason="tutorial_cooldown", label=action.label,
            )
        if self._tutorial_attempts >= self.max_attempts:
            self.halt("tutorial_unconfirmed")
            return self._stop(self._halt_reason)
        self._tutorial_attempts += 1
        self._tutorial_clicked_at = float(now)
        return PrologueDecision(
            action="click_tutorial", reason="tutorial_page", label=action.label,
            x=action.x, y=action.y, signature=signature,
        )


__all__ = ["PrologueDecision", "PrologueTracker"]
