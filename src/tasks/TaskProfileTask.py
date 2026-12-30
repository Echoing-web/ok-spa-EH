"""Run snapshots of the selected task settings on the existing executor thread."""
from copy import deepcopy
from datetime import date
import hashlib
from pathlib import Path

from src import daily_queue, queue_policy
from src.compat.ok_script.task_runner import app_of, prepare_foreground
from src.account_storage import profile_dir_for_ledger
from src.accounts import default_server_profile
from src.daily_rewards import TaskRewardsSession
from src.daily_rewards_reader import RewardsReader, gray, normalize_frame
from src.pending_charges import default_ledger
from src.profile_ledger import ProfileLedger
from src.queue_policy import (
    ALLOW_SPENDING_KEY, QUEUE_OPTION_DEFAULTS, safe_spending_overrides,
    task_spending_plan,
)
from src.task_icons import task_icon
from src.task_profiles import (
    PROFILE_LIBRARY_KEY, PROFILE_LIBRARY_VERSION, SELECTED_NAMED_PROFILE_KEY,
    SNAPSHOT_TASKS, TASKS, ProfileError, capture_profile, cycle_settings, execute,
    export_profiles_text, import_profiles_text, parse_plan, parse_weekdays,
    validate_profile_entry, validate_profile_library, validate_profile_name,
)
from src.tasks.MyBaseTask import MyBaseTask
from src.tasks.foreground import ForegroundGuard


def _profile_stem(profile):
    if profile in ("A", "B"):
        return f"profile-{profile}"
    digest = hashlib.sha256(str(profile).encode("utf-8")).hexdigest()[:16]
    return f"profile-named-{digest}"


def _profile_dir(ledger):
    try:
        legacy_dir = Path(ledger.path.parent)
    except TypeError:
        return ledger.path.parent
    return profile_dir_for_ledger(legacy_dir)


def _store_config_values(config, values):
    """Write imported values through Config.__setitem__ so they reach disk.

    ``Config.__setitem__`` silently drops a value its validator refuses, so the
    write is read back and any key that did not stick is returned to the caller
    instead of disappearing without a word.
    """
    stuck = []
    for key, value in values.items():
        config[key] = value
        if config.get(key) != value:
            stuck.append(key)
    return stuck


class TaskProfileTask(ForegroundGuard, MyBaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.name = "Task Profiles"
        self.description = "Experimental. Enter task names separated by commas. Check interrupted steps before skipping."
        self.icon = task_icon("profile")
        self.default_config.update({
            "Selected Profile": "A", "Plan A": "estate,daily",
            "Plan B": "training,redvine", "Profile Action": "Off",
            "Profile Repeat": 1, "Profile Interval (s)": 0,
            "Profile Cooldown (s)": 0, "Profile Weekdays": "",
            SELECTED_NAMED_PROFILE_KEY: "",
            ALLOW_SPENDING_KEY: False,
            PROFILE_LIBRARY_KEY: {"version": PROFILE_LIBRARY_VERSION, "profiles": {}},
        })
        self.config_type.update({
            "Selected Profile": {"options": ["A", "B"]},
            "Profile Action": {"options": ["Off", "Start", "Resume", "Confirm and Skip"]},
        })
        for key in ("Plan A", "Plan B"):
            self.config_description[key] = "Use estate, daily, training, redvine or coffee. Put redvine or coffee last."
        self.config_description.update({
            "Profile Repeat": "How many times to run the whole plan (1–99).",
            "Profile Interval (s)": "Seconds to wait between completed plan cycles (0–86400).",
            "Profile Cooldown (s)": "Seconds to wait between steps inside a cycle (0–86400).",
            "Profile Weekdays": "Optional comma-separated weekdays 1–7 (Monday–Sunday); empty runs every day.",
            SELECTED_NAMED_PROFILE_KEY: "Optional saved named profile to run instead of Plan A/B.",
            ALLOW_SPENDING_KEY: "Off by default. When off, a profile only runs steps that can be forced to consume nothing; Resuming never turns it on.",
            PROFILE_LIBRARY_KEY: "Saved named profile snapshots. Edit them through Save/Apply actions or export/import.",
        })

    def validate_config(self, key, value):
        if key in ("Plan A", "Plan B"):
            try:
                parse_plan(value)
            except ProfileError as exc:
                return str(exc)
        if key in ("Profile Repeat", "Profile Interval (s)", "Profile Cooldown (s)"):
            try:
                cycle_settings({key: value})
            except ProfileError as exc:
                return str(exc)
            return None
        if key == "Profile Weekdays":
            try:
                parse_weekdays(value)
            except ProfileError as exc:
                return str(exc)
            return None
        if key == SELECTED_NAMED_PROFILE_KEY:
            if not isinstance(value, str):
                return "Selected Named Profile must be text."
            if value.strip():
                try:
                    name = validate_profile_name(value)
                    library = validate_profile_library(self.config.get(PROFILE_LIBRARY_KEY))
                except ProfileError as exc:
                    return str(exc)
                if name not in library["profiles"]:
                    return "Selected Named Profile does not exist in the profile library."
            return None
        if key == PROFILE_LIBRARY_KEY:
            try:
                validate_profile_library(value)
            except ProfileError as exc:
                return str(exc)
            return None
        if key == ALLOW_SPENDING_KEY:
            return None if isinstance(value, bool) else f"{key} must be true or false."
        if key in self.config_type and value not in self.config_type[key]["options"]:
            return "Invalid profile option."

    def run(self):
        try:
            message = self._run_plan()
        except (ProfileError, OSError, ValueError) as exc:
            self.info_set("Task Result", str(exc))
            return False
        self.info_set("Task Result", message)
        return True

    def _run_plan(self):
        action = self.config.get("Profile Action")
        if action not in ("Start", "Resume", "Confirm and Skip"):
            raise ProfileError("Choose a profile and an action first.")
        tasks_map = self._task_map()
        defaults = self._defaults_map(tasks_map)
        validator = self._validator(tasks_map)
        named = str(self.config.get(SELECTED_NAMED_PROFILE_KEY, "") or "").strip()
        settings_snapshot = {}
        daily_snapshot = None
        if named:
            profile = validate_profile_name(named)
            library = self._validated_library(tasks_map, defaults, validator)
            entry = library["profiles"].get(profile)
            if entry is None:
                raise ProfileError(f"The selected named profile {profile!r} does not exist.")
            entry = validate_profile_entry(entry, defaults, validator)
            steps = parse_plan(",".join(entry["steps"]))
            cycles_source = entry["cycles"]
            settings_snapshot = entry["task_settings"]
            daily_snapshot = entry.get("daily_queue")
        else:
            profile = self.config.get("Selected Profile")
            if profile not in ("A", "B"):
                raise ProfileError("Choose a profile and an action first.")
            steps = parse_plan(self.config.get("Plan " + profile))
            cycles_source = self.config
        registered = {type(task).__name__: task for task in self.executor.onetime_tasks}
        selected = {}
        for step in steps:
            task = registered.get(TASKS[step])
            if not task or task.enabled or task.running:
                raise ProfileError(f"{step} is unavailable or already running.")
            selected[step] = task
        settings = {name: deepcopy(dict(task.config)) for name, task in selected.items()}
        if named:
            for step in steps:
                task_name = TASKS[step]
                saved = settings_snapshot.get(task_name, {})
                if saved:
                    settings[step].update(deepcopy(saved))
                if step == "daily":
                    settings[step].update(queue_policy.daily_item_overrides(saved))
                if step == "daily" and daily_snapshot is not None:
                    settings[step][daily_queue.QUEUE_KEY] = deepcopy(
                        daily_snapshot["rows"])
                    settings[step][daily_queue.QUEUE_VERSION_KEY] = daily_queue.QUEUE_VERSION
        allow_spending = self.config.get(ALLOW_SPENDING_KEY, False) is True
        if action == "Resume":
            # Resuming an interrupted plan is never a new spending authorization.
            allow_spending = False
        run_settings = deepcopy(settings)
        # A scheduled profile has no daily item grant. Apply its zero cap
        # only to this run's daily child, leaving other tasks unchanged.
        if "daily" in run_settings and self.config.get("Daily Stabilizer Limit") == 0:
            run_settings["daily"]["Daily Stabilizer Limit"] = 0
        if action in ("Start", "Resume") and not allow_spending:
            for step in steps:
                task_name = TASKS[step]
                plan = task_spending_plan(task_name, run_settings[step])
                if not plan.runnable:
                    raise ProfileError(
                        f"{step} requires resource spending; enable {ALLOW_SPENDING_KEY} "
                        "before starting this profile."
                    )
                if plan.overrides:
                    run_settings[step].update(dict(plan.overrides))
        ledger = default_ledger()
        reader = RewardsReader()
        session = TaskRewardsSession(self)
        method = self.executor.method

        def ready():
            if ledger.snapshot().blocked:
                return False
            for _ in range(2):
                if session.stopped() or not session.foreground() or not session.input_ready()[0]:
                    return False
                image = normalize_frame(session.capture())
                if image is None or self.executor.method is not method or not reader.world(gray(image)):
                    return False
                session.sleep(.2)
            return not session.stopped() and self.executor.method is method

        def run_step(step):
            parent = self
            original = selected[step]
            if original.enabled or original.running:
                return False

            # Do not enable/enqueue or change the live task. The executor keeps
            # this profile as its current task, including pause and stop checks.
            class Step(type(original)):
                @property
                def enabled(self):
                    return parent.enabled and parent.executor.method is method

                def _profile_allows_daily_items(self):
                    # A saved profile cannot override a live revocation. Check
                    # both sources again immediately before each confirmation.
                    live = original.config
                    return (allow_spending and parent.config.get(ALLOW_SPENDING_KEY) is True
                            and live.get(ALLOW_SPENDING_KEY) is True
                            and live.get("Read Only (No Claim)") is False
                            and live.get("Allow Stamina Item Use") is True
                            and all(type(live.get(k)) is int and live[k] >= self.config[k]
                                    for k in ("Training Stabilizer Limit", "Daily Stabilizer Limit")))

            child = Step(self.executor, app_of(self))
            child.config = deepcopy(run_settings[step])
            child.info = self.info
            self.info_set("Task Result", f"{profile} · {step}")
            if not child.enabled:
                return False
            # A one-time run brings the window forward before its first frame
            # (TaskExecutor._prepare_task_for_run); the step must do the same or
            # a window lost between two steps makes ready() fail the plan.
            prepare_foreground(self.executor)
            return child.run()

        cycles = cycle_settings(cycles_source)

        def resources_for(step):
            if not allow_spending:
                return ()
            cfg = run_settings.get(step, {})
            if step == "training":
                return ("energy",)
            if step == "daily":
                if cfg.get("Run Auto Training") and not cfg.get("Read Only (No Claim)"):
                    return ("energy",)
                return ()
            if step == "coffee":
                return ("leisure",) if cfg.get("Reward Claim Limit", 0) else ()
            if step == "redvine":
                if cfg.get("Claim Rewards") and cfg.get("Reward Claim Limit", 0):
                    return ("leisure",)
            return ()

        stem = _profile_stem(profile)
        base_dir = _profile_dir(ledger)
        path = base_dir / f"{stem}.json"
        resource_ledger = ProfileLedger(path.with_name(f"{stem}-resources.json"))
        weekday = default_server_profile().game_day().weekday()
        return execute(path, profile, steps, settings, action, ready, run_step,
                       cycles=cycles, sleep=session.sleep, weekday=weekday,
                       ledger=resource_ledger, resource_for_step=resources_for)

    def _task_map(self):
        return {type(task).__name__: task
                for task in (getattr(self.executor, "onetime_tasks", None) or [])
                if type(task).__name__ in SNAPSHOT_TASKS}

    @staticmethod
    def _defaults_map(tasks):
        return {
            name: dict(getattr(task, "default_config", {}) or {})
            for name, task in tasks.items()
            if name in SNAPSHOT_TASKS
        }

    @staticmethod
    def _validator(tasks):
        def validate(name, key, value):
            check = getattr(tasks.get(name), "validate_config", None)
            if not callable(check):
                return None
            try:
                return check(key, value)
            except Exception as exc:
                return str(exc)

        return validate

    def _validated_library(self, tasks=None, defaults=None, validator=None):
        if tasks is None:
            tasks = self._task_map()
        if defaults is None:
            defaults = self._defaults_map(tasks)
        if validator is None:
            validator = self._validator(tasks)
        return validate_profile_library(
            self.config.get(PROFILE_LIBRARY_KEY), defaults, validator,
        )

    def named_profile_names(self):
        try:
            library = self._validated_library()
        except ProfileError:
            return []
        return list(library["profiles"].keys())

    def named_profile_entry(self, name):
        clean = validate_profile_name(name)
        library = self._validated_library()
        if clean not in library["profiles"]:
            raise ProfileError(f"Profile {clean!r} does not exist.")
        return deepcopy(library["profiles"][clean])

    def _apply_atomic(self, entries):
        """Apply several config updates, rolling every write back on failure."""
        plans = []
        pending_queue = None
        for config, values in entries:
            values = deepcopy(dict(values))
            # A profile carries one daily queue. Commit it last so rollback
            # cannot publish unconfirmed rows under an already saved version.
            if (daily_queue.QUEUE_KEY in values
                    and values.get(daily_queue.QUEUE_VERSION_KEY) == daily_queue.QUEUE_VERSION
                    and daily_queue.has_queue_storage(config)):
                pending_queue = config, values.pop(daily_queue.QUEUE_KEY)
                del values[daily_queue.QUEUE_VERSION_KEY]
            previous = {
                key: (key in config, config.get(key))
                for key in values
            }
            plans.append((config, values, previous))
        stuck = []
        try:
            for config, values, _ in plans:
                stuck.extend(
                    key for key in _store_config_values(config, values)
                )
            if stuck:
                raise ProfileError(
                    "These settings were refused by the task: " + ", ".join(stuck) + "."
                )
            if pending_queue is not None:
                error = daily_queue.save_rows(*pending_queue)
                if error:
                    raise ProfileError(error)
        except Exception as exc:
            for config, _, previous in reversed(plans):
                for key, (existed, old) in previous.items():
                    try:
                        if existed:
                            config[key] = old
                        else:
                            config.pop(key, None)
                    except Exception:
                        pass
            if isinstance(exc, ProfileError):
                raise
            raise ProfileError(f"Applying profile settings failed: {exc}") from exc

    def _ensure_ledgers_clear(self, profile_name=None):
        ledger = default_ledger()
        snapshot = ledger.snapshot()
        blocked = snapshot.get("blocked") if isinstance(snapshot, dict) else getattr(snapshot, "blocked", False)
        if blocked:
            raise ProfileError(
                "Resolve pending charge records before applying or running a profile."
            )
        if profile_name:
            path = getattr(ledger, "path", None)
            if path is not None:
                resources = ProfileLedger(
                    _profile_dir(ledger) / f"{_profile_stem(profile_name)}-resources.json"
                )
                if resources.snapshot().get("blocked"):
                    raise ProfileError(
                        "The profile resource ledger has an unresolved entry; check it first."
                    )

    def save_named_profile(self, name, *, plan_text=None, cycles_source=None,
                           daily_task=None, overwrite=False):
        """Save one named snapshot with task settings and the daily queue."""
        clean = validate_profile_name(name)
        tasks = self._task_map()
        defaults = self._defaults_map(tasks)
        validator = self._validator(tasks)
        library = self._validated_library(tasks, defaults, validator)
        if clean in library["profiles"] and not overwrite:
            raise ProfileError(f"Profile {clean!r} already exists; choose overwrite to replace it.")
        if plan_text is None:
            selected_named = str(self.config.get(SELECTED_NAMED_PROFILE_KEY, "") or "").strip()
            if selected_named and selected_named in library["profiles"]:
                plan_text = ",".join(library["profiles"][selected_named]["steps"])
            else:
                legacy = self.config.get("Selected Profile", "A")
                plan_text = self.config.get("Plan " + str(legacy), "estate")
        daily = daily_task if daily_task is not None else tasks.get("AutoDailyTask")
        entry = capture_profile(
            clean,
            plan_text=plan_text,
            cycles_source=cycles_source if cycles_source is not None else self.config,
            tasks=tasks,
            daily_task=daily,
        )
        library["profiles"][clean] = entry
        self._apply_atomic([(self.config, {PROFILE_LIBRARY_KEY: library})])
        return deepcopy(entry)

    def save_daily_profile(self, name, *, daily_task=None, overwrite=False):
        tasks = self._task_map()
        daily = daily_task if daily_task is not None else tasks.get("AutoDailyTask")
        if daily is None:
            raise ProfileError("The Auto Daily task configuration is not available.")
        return self.save_named_profile(name, daily_task=daily, overwrite=overwrite)

    def delete_named_profile(self, name):
        clean = validate_profile_name(name)
        library = self._validated_library()
        if clean not in library["profiles"]:
            raise ProfileError(f"Profile {clean!r} does not exist.")
        del library["profiles"][clean]
        updates = {PROFILE_LIBRARY_KEY: library}
        if str(self.config.get(SELECTED_NAMED_PROFILE_KEY, "") or "").strip() == clean:
            updates[SELECTED_NAMED_PROFILE_KEY] = ""
        self._apply_atomic([(self.config, updates)])
        return True

    def rename_named_profile(self, old_name, new_name):
        old = validate_profile_name(old_name)
        new = validate_profile_name(new_name)
        library = self._validated_library()
        if old not in library["profiles"]:
            raise ProfileError(f"Profile {old!r} does not exist.")
        if new != old and new in library["profiles"]:
            raise ProfileError(f"Profile {new!r} already exists.")
        profiles = {}
        for key, entry in library["profiles"].items():
            profiles[new if key == old else key] = entry
        library["profiles"] = profiles
        updates = {PROFILE_LIBRARY_KEY: library}
        if str(self.config.get(SELECTED_NAMED_PROFILE_KEY, "") or "").strip() == old:
            updates[SELECTED_NAMED_PROFILE_KEY] = new
        self._apply_atomic([(self.config, updates)])
        return deepcopy(library["profiles"][new])

    def apply_named_profile(self, name, *, daily_task=None, restore_spending=False):
        """Atomically apply a named snapshot; spending switches default safe."""
        clean = validate_profile_name(name)
        tasks = self._task_map()
        defaults = self._defaults_map(tasks)
        validator = self._validator(tasks)
        library = self._validated_library(tasks, defaults, validator)
        entry = library["profiles"].get(clean)
        if entry is None:
            raise ProfileError(f"Profile {clean!r} does not exist.")
        entry = validate_profile_entry(entry, defaults, validator)
        if "daily_queue" in entry:
            daily = daily_task if daily_task is not None else tasks.get("AutoDailyTask")
            if daily is None or getattr(daily, "config", None) is None:
                raise ProfileError("The profile includes a daily queue but AutoDailyTask is unavailable.")
        self._ensure_ledgers_clear(clean)
        entries = []
        index_by_config = {}

        def add(config, updates):
            if config is None:
                return
            key = id(config)
            if key in index_by_config:
                entries[index_by_config[key]][1].update(deepcopy(updates))
            else:
                index_by_config[key] = len(entries)
                entries.append((config, deepcopy(updates)))

        profile_updates = {
            SELECTED_NAMED_PROFILE_KEY: clean,
            ALLOW_SPENDING_KEY: False,
            "Profile Repeat": entry["cycles"]["repeat"],
            "Profile Interval (s)": entry["cycles"]["interval"],
            "Profile Cooldown (s)": entry["cycles"]["cooldown"],
            "Profile Weekdays": ",".join(str(day) for day in entry["cycles"]["weekdays"]),
        }
        add(self.config, profile_updates)
        for task_name, task in sorted(tasks.items()):
            config = getattr(task, "config", None)
            if config is None or task is self:
                continue
            updates = {}
            if task_name in entry["task_settings"]:
                updates.update(entry["task_settings"][task_name])
            if not restore_spending:
                updates.update(
                    safe_spending_overrides(task_name, defaults.get(task_name, {}))
                )
            if task_name == "AutoDailyTask":
                updates.update(queue_policy.daily_item_overrides(updates))
                updates.update({
                    ALLOW_SPENDING_KEY: False,
                    "Skip Coffee Reward on Handoff": False,
                    "Abandon Red Vine Loss Reward on Handoff": False,
                })
            if updates:
                add(config, updates)
        if "daily_queue" in entry:
            daily = daily_task if daily_task is not None else tasks.get("AutoDailyTask")
            add(daily.config, {
                daily_queue.QUEUE_KEY: deepcopy(entry["daily_queue"]["rows"]),
                daily_queue.QUEUE_VERSION_KEY: daily_queue.QUEUE_VERSION,
                ALLOW_SPENDING_KEY: False,
                "Skip Coffee Reward on Handoff": False,
                "Abandon Red Vine Loss Reward on Handoff": False,
            })
        self._apply_atomic(entries)
        return True

    def apply_daily_profile(self, name, *, daily_task=None, restore_spending=False):
        clean = validate_profile_name(name)
        library = self._validated_library()
        entry = library["profiles"].get(clean)
        if entry is None:
            raise ProfileError(f"Profile {clean!r} does not exist.")
        if "daily_queue" not in entry:
            raise ProfileError(f"Profile {clean!r} does not contain a daily queue snapshot.")
        return self.apply_named_profile(
            clean, daily_task=daily_task, restore_spending=restore_spending,
        )

    def export_profiles_text(self):
        return export_profiles_text(self.config, self._task_map())

    def apply_import(self, text):
        tasks = self._task_map()
        defaults = self._defaults_map(tasks)
        validator = self._validator(tasks)
        updates = import_profiles_text(text, defaults, validator)
        if "daily_queue" in updates and "AutoDailyTask" not in tasks:
            raise ProfileError(
                "The profile file includes a daily queue but AutoDailyTask is unavailable."
            )
        self._ensure_ledgers_clear()
        entries = []
        index_by_config = {}

        def add(config, values):
            key = id(config)
            if key in index_by_config:
                entries[index_by_config[key]][1].update(deepcopy(values))
            else:
                index_by_config[key] = len(entries)
                entries.append((config, deepcopy(values)))

        for name, values in updates["tasks"].items():
            add(tasks[name].config, values)
        # Imported presets always restore spending switches to safe defaults;
        # queue spending and reward-skipping authorizations stay off.
        for name, task in tasks.items():
            config = getattr(task, "config", None)
            if config is None or task is self:
                continue
            safe = safe_spending_overrides(name, defaults.get(name, {}))
            if safe:
                add(config, safe)
            if name == "AutoDailyTask":
                add(config, {
                    ALLOW_SPENDING_KEY: False,
                    "Skip Coffee Reward on Handoff": False,
                    "Abandon Red Vine Loss Reward on Handoff": False,
                })
        add(self.config, updates["profile"])
        if "library" in updates:
            add(self.config, {PROFILE_LIBRARY_KEY: updates["library"]})
        if "daily_queue" in updates:
            daily = tasks["AutoDailyTask"]
            add(daily.config, {
                daily_queue.QUEUE_KEY: updates["daily_queue"]["rows"],
                daily_queue.QUEUE_VERSION_KEY: daily_queue.QUEUE_VERSION,
            })
        self._apply_atomic(entries)
        return updates
