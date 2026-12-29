"""Manual read-only inspection: report sign-in, mail and daily reward status."""

from ok import Logger
from ok.task.exceptions import TaskDisabledException

from src.inspect import InspectRunner, InspectSession, REPORT_DIR
from src.task_control import task_is_disabled
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)

CONFIG_RANGES = {
    "Navigation Timeout (s)": (2.0, 60.0),
    "Step Timeout (s)": (1.0, 30.0),
    "Read Timeout (s)": (1.0, 20.0),
    "Unknown Page Grace (s)": (0.0, 5.0),
}
DEFAULT_CONFIG = {
    "Navigation Timeout (s)": 12.0,
    "Step Timeout (s)": 8.0,
    "Read Timeout (s)": 4.0,
    "Unknown Page Grace (s)": 1.0,
}


class AutoInspectTask(ForegroundGuard, MyBaseTask):
    """Read sign-in, mailbox and daily reward status without claiming anything."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.support_schedule_task = True
        self.icon = task_icon("inspect")
        self.name = "Inspection Report (Read-Only)"
        self.description = (
            "Read-only inspection of the sign-in/events hub, mailbox, City Roam daily rewards, "
            "Detective Pass tabs, Stage Plan and City Estate income. It only navigates and reads "
            "each item as already claimed, claimable or unknown, then saves a report under the "
            "logs directory. It never clicks claim, sign-in, confirm or purchase buttons. "
            "An unrecognized page, focus loss or stop ends input immediately and keeps the statuses "
            "read so far. Screen readings only; they do not prove that rewards arrived. "
            "Requires the foreground game window, Simplified Chinese UI and a 16:9 client."
        )
        self.default_config.update({
            "Navigation Timeout (s)": 12.0,
            "Step Timeout (s)": 8.0,
            "Read Timeout (s)": 4.0,
            "Unknown Page Grace (s)": 1.0,
        })
        self.config_description.update({
            "Navigation Timeout (s)": "Seconds allowed for returning to the main screen or moving "
                                      "between pages. When it expires, input stops and the report "
                                      "keeps the statuses already read.",
            "Step Timeout (s)": "Seconds allowed for one page transition after a navigation input.",
            "Read Timeout (s)": "Seconds allowed for a status reading to appear and stay stable "
                                "across consecutive frames before it is reported as unknown.",
            "Unknown Page Grace (s)": "Seconds an unrecognized frame may persist (for example during "
                                      "a fade) before inspection stops without sending more input.",
        })

    def validate_config(self, key, value):
        if key in CONFIG_RANGES:
            low, high = CONFIG_RANGES[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"{key} must be a number between {low:g} and {high:g}."
            if not low <= value <= high:
                return f"{key} must be a number between {low:g} and {high:g}."
            return None
        return None

    def _is_stopped(self):
        return bool(self.exit_is_set()) or task_is_disabled(self)

    def _seconds(self, key):
        low, high = CONFIG_RANGES[key]
        default = DEFAULT_CONFIG[key]
        try:
            value = float(self.config.get(key, default))
        except (TypeError, ValueError):
            value = default
        return min(max(value, low), high)

    def run(self):
        session = InspectSession(self)
        runner = InspectRunner(
            session,
            directory=REPORT_DIR,
            navigation_timeout=self._seconds("Navigation Timeout (s)"),
            step_timeout=self._seconds("Step Timeout (s)"),
            read_timeout=self._seconds("Read Timeout (s)"),
            unknown_grace=self._seconds("Unknown Page Grace (s)"),
        )
        report = runner.run()
        statuses = ", ".join(f"{item['label']}: {item['status']}" for item in report["items"])
        logger.info(
            f"Inspection {report['outcome']}: {statuses or 'no items checked'}; "
            f"report={report.get('report_file') or 'not saved'}"
        )
        if report["outcome"] == "stopped" or self._is_stopped():
            raise TaskDisabledException()
        return True
