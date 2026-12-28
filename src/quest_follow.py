"""Pure follow-quest decision engine shared by the trigger task and tests."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from src.quest_vision import (
    Marker,
    Objective,
    classify_objective,
    compact_text,
    interaction_matches,
    is_talk_objective,
    normalize_text,
    objective_complete,
    objective_risk_reason,
)


@dataclass(frozen=True)
class FollowDecision:
    action: str  # idle, turn_left, turn_right, walk, near, interact, stop
    reason: str = ""
    label: str = ""
    distance: Optional[int] = None
    marker_x: Optional[int] = None
    turn_step: int = 0


class FollowEngine:
    """Decide one bounded follow action from fresh objective/marker readings.

    Movement actions require the same reading on consecutive frames and are
    separated by ``action_cooldown`` seconds.  Dangerous, completed, manual or
    unsupported objectives latch a halt until :meth:`reset` is called, so a
    transient misrecognition cannot immediately resume input.
    """

    def __init__(
        self,
        *,
        interact_distance: int = 4,
        turn_deadzone: int = 155,
        near_distance: int = 9,
        center_x: int = 640,
        required_observations: int = 2,
        action_cooldown: float = 0.4,
        stability_window: float = 1.5,
        max_stuck: int = 8,
        max_turns: int = 10,
    ):
        if required_observations < 1:
            raise ValueError("required_observations must be at least 1")
        if action_cooldown < 0:
            raise ValueError("action_cooldown must not be negative")
        self.interact_distance = int(interact_distance)
        self.turn_deadzone = int(turn_deadzone)
        self.near_distance = int(near_distance)
        self.center_x = int(center_x)
        self.required_observations = int(required_observations)
        self.action_cooldown = float(action_cooldown)
        self.stability_window = float(stability_window)
        self.max_stuck = int(max_stuck)
        self.max_turns = int(max_turns)
        self._halt_reason = ""
        self.reset_stability()
        self._reset_progress()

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
        self.reset_stability()
        self._reset_progress()
        self._next_action_at = 0.0

    def reset_stability(self):
        self._candidate_key = None
        self._candidate_hits = 0
        self._candidate_at = 0.0

    def _reset_progress(self):
        self._objective_key = None
        self._best_distance = None
        self._stuck = 0
        self._turns = 0
        self._next_action_at = 0.0

    def _stable(self, key, now: float) -> bool:
        if key == self._candidate_key and 0 < now - self._candidate_at <= self.stability_window:
            self._candidate_hits += 1
        else:
            self._candidate_hits = 1
        self._candidate_key = key
        self._candidate_at = float(now)
        return self._candidate_hits >= self.required_observations

    def _idle(self, reason: str, objective: Optional[Objective] = None,
              label: str = "", marker: Optional[Marker] = None) -> FollowDecision:
        return FollowDecision(
            action="idle",
            reason=reason,
            label=label,
            distance=objective.distance if objective is not None else None,
            marker_x=marker.x if marker is not None else None,
        )

    def _stop(self, reason: str, objective: Optional[Objective] = None,
              marker: Optional[Marker] = None) -> FollowDecision:
        return FollowDecision(
            action="stop",
            reason=reason,
            distance=objective.distance if objective is not None else None,
            marker_x=marker.x if marker is not None else None,
        )

    def decide(
        self,
        *,
        objective: Optional[Objective],
        marker: Optional[Marker],
        prompt_label: str = "",
        prompt_present: bool = False,
        now: float,
        allow_walk: bool = True,
        allow_interact: bool = True,
        blocked_reason: str = "",
    ) -> FollowDecision:
        if self._halt_reason:
            return self._stop(self._halt_reason, objective, marker)
        if blocked_reason:
            self.halt(blocked_reason)
            return self._stop(self._halt_reason, objective, marker)
        if objective is None or (
            len(compact_text(objective.title)) < 2
            and len(compact_text(objective.text)) < 2
        ):
            self.reset_stability()
            return self._idle("objective_unreadable", objective, marker=marker)
        risk = objective_risk_reason(f"{objective.title} {objective.text}")
        if risk:
            self.halt(risk)
            return self._stop(risk, objective, marker)
        if objective_complete(f"{objective.title} {objective.text}"):
            self.halt("objective_complete")
            return self._stop("objective_complete", objective, marker)
        kind, reason = classify_objective(objective)
        if kind == "complete":
            self.halt("objective_complete")
            return self._stop("objective_complete", objective, marker)
        if kind == "risk":
            self.halt(reason)
            return self._stop(reason, objective, marker)
        if kind == "combat":
            self.halt("manual_combat")
            return self._stop("manual_combat", objective, marker)
        if kind not in ("walk", "talk"):
            self.halt("unsupported_objective")
            return self._stop("unsupported_objective", objective, marker)

        objective_key = (objective.title, objective.text)
        if objective_key != self._objective_key:
            self._objective_key = objective_key
            self._best_distance = objective.distance
            self._stuck = 0
            self._turns = 0
            self.reset_stability()

        if marker is None or objective.distance is None:
            self.reset_stability()
            return self._idle("waiting_marker_or_distance", objective, marker=marker)

        offset = marker.x - self.center_x
        prompt = str(prompt_label or "").strip()
        near = objective.distance <= self.interact_distance
        candidate = None  # (action, reason, label, identity, turn_step)

        if prompt and near and interaction_matches(
            objective, prompt, objective.distance, self.interact_distance,
        ):
            if not allow_interact:
                self.reset_stability()
                return self._idle("interact_disabled", objective, prompt, marker)
            candidate = ("interact", "matched_prompt", prompt, ("interact", objective.name, prompt), 0)
        elif objective.distance <= self.interact_distance:
            if abs(offset) > self.turn_deadzone:
                action = "turn_right" if offset > 0 else "turn_left"
                step = max(160, min(900, int(round(abs(offset) * 2.4))))
                candidate = (action, "align_marker", "", (action, objective.name), step)
            elif kind == "talk" and allow_interact and not prompt and not prompt_present:
                candidate = ("interact", "talk_arrival", "", ("interact", objective.name, "talk_arrival"), 0)
            elif kind == "talk" and not allow_interact:
                self.reset_stability()
                return self._idle("interact_disabled", objective, prompt, marker)
            elif prompt or prompt_present:
                self.reset_stability()
                return self._idle("ignoring_unmatched_prompt", objective, prompt, marker)
            else:
                self.reset_stability()
                return self._idle("waiting_for_interaction_prompt", objective, prompt, marker)
        else:
            if not allow_walk:
                self.reset_stability()
                return self._idle("walk_disabled", objective, prompt, marker)
            if abs(offset) > self.turn_deadzone:
                action = "turn_right" if offset > 0 else "turn_left"
                step = max(160, min(900, int(round(abs(offset) * 2.4))))
                candidate = (action, "face_marker", "", (action, objective.name), step)
            elif objective.distance <= 2:
                self.reset_stability()
                return self._idle("waiting_for_interaction_prompt", objective, prompt, marker)
            else:
                action = "near" if objective.distance < self.near_distance else "walk"
                candidate = (action, "approach_marker", "", (action, objective.name), 0)

        if candidate is None:
            return self._idle("no_action", objective, prompt, marker)
        action, reason, label, identity, turn_step = candidate
        if not self._stable(identity, now):
            return self._idle("stabilizing", objective, label, marker)
        if now < self._next_action_at:
            return self._idle("cooldown", objective, label, marker)

        if action == "interact":
            self._turns = 0
            self._stuck = 0
            self._next_action_at = float(now) + self.action_cooldown
            return FollowDecision(
                action=action, reason=reason, label=label,
                distance=objective.distance, marker_x=marker.x,
            )
        if action in ("turn_left", "turn_right"):
            self._turns += 1
            if self._turns > self.max_turns:
                self.halt("cannot_align_marker")
                return self._stop(self._halt_reason, objective, marker)
            self._next_action_at = float(now) + self.action_cooldown
            return FollowDecision(
                action=action, reason=reason, distance=objective.distance,
                marker_x=marker.x, turn_step=turn_step,
            )
        # walk / near
        self._turns = 0
        if self._best_distance is None or objective.distance < self._best_distance:
            self._best_distance = objective.distance
            self._stuck = 0
        else:
            self._stuck += 1
            if self._stuck >= self.max_stuck:
                self.halt("no_progress")
                return self._stop(self._halt_reason, objective, marker)
        self._next_action_at = float(now) + self.action_cooldown
        return FollowDecision(
            action=action, reason=reason, distance=objective.distance,
            marker_x=marker.x,
        )


__all__ = ["FollowDecision", "FollowEngine"]
