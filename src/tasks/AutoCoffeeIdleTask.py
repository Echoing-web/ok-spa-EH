"""Standalone Coffee Workshop idle-itinerary cleanup task.

Each round serves five cups, ends service early and claims the 20-cost
理论与实践 reward through the fast flow.  It never buys stamina, never refills
with items and never touches the daily queue's built-in steps.
"""
from __future__ import annotations

from src.coffee import options as coffee_options
from src.tasks.AutoCoffeeTask import AutoCoffeeTask
from src.task_icons import task_icon


class AutoCoffeeIdleTask(AutoCoffeeTask):
    """Quickly spend idle itinerary in five-cup Coffee Workshop rounds."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("coffee_idle")
        self.name = "Coffee Idle Cleanup"
        self.description = (
            "Quickly cleans up idle itinerary in Coffee Workshop (Simplified Chinese UI, "
            "16:9 at 1920x1080 reference). Each round serves 5 cups, exits service early "
            "and claims the 20-idle-stamina 理论与实践 reward; Consumption Mode All keeps "
            "going until stamina is insufficient (up to 15 claims / 300 points per run), "
            "while Partial stops after Partial Claim Limit (1-15). Before every claim it "
            "verifies OCR balance, the 20-point cost and the paid receipt; incomplete or "
            "mismatched readings stop without clicking or leave the claim pending. It "
            "never buys stamina, never uses Travel Plan items to refill and never changes "
            "daily queue steps. A 60-86400 second total timeout stops the run and releases "
            "held input."
        )
        self.default_config = {
            "Consumption Mode": coffee_options.IDLE_CONSUME_ALL,
            "Partial Claim Limit": 1,
            "Total Timeout (s)": coffee_options.IDLE_TOTAL_TIMEOUT_DEFAULT,
        }
        self.config_description = {
            "Consumption Mode": "All claims until idle stamina is insufficient (up to 15 claims / 300 points per run); Partial stops after Partial Claim Limit.",
            "Partial Claim Limit": "Claims allowed in Partial mode (1-15). Ignored when Consumption Mode is All.",
            "Total Timeout (s)": (
                "Maximum total run time in seconds (60-86400); on expiry the task stops "
                "and releases held input."
            ),
        }
        self.config_type = {
            "Consumption Mode": {
                "options": list(coffee_options.IDLE_CONSUME_OPTIONS),
            },
        }

    def validate_config(self, key, value):
        if key == "Consumption Mode":
            return coffee_options.validate_consumption(value)
        if key == "Partial Claim Limit":
            if not coffee_options.valid_int(
                value, coffee_options.IDLE_PARTIAL_MIN, coffee_options.IDLE_PARTIAL_MAX
            ):
                return "Partial Claim Limit must be an integer from 1 to 15."
            return None
        if key == "Total Timeout (s)":
            if not coffee_options.valid_int(
                value,
                coffee_options.TOTAL_TIMEOUT_MIN,
                coffee_options.TOTAL_TIMEOUT_MAX,
            ):
                return "Total Timeout (s) must be an integer from 60 to 86400."
            return None
        return None

    def _config_keys(self):
        return ("Consumption Mode", "Partial Claim Limit", "Total Timeout (s)")

    def _claim_limit(self, config):
        mode = config.get("Consumption Mode", coffee_options.IDLE_CONSUME_ALL)
        count = config.get("Partial Claim Limit", 1)
        return coffee_options.idle_claim_limit(mode, count), None

    def _mode(self, config):
        return "Fast"

    def _budget_source(self):
        return "coffee_idle"

    def _configure_engine(self, engine, config):
        engine.idle_clear = True
        engine.verify_cost = True
        engine.expected_cost = coffee_options.IDLE_COST
        engine.allow_refill = False
        engine.reserve = 0
        engine.max_runs = 0
        engine.level = None
        engine.total_timeout = config.get(
            "Total Timeout (s)", coffee_options.IDLE_TOTAL_TIMEOUT_DEFAULT
        )

    def _leave_after_run(self, config):
        return False

    def _continue_message(self, budget, mode):
        return (
            "Coffee Idle Cleanup run finished.  "
            f"Verified claims: {budget.confirmed}/{budget.limit}."
        )

    def run_scope(self):
        return "Fast"

