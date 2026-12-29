"""Hidden page-driven task that reads in-game Gacha Break Records page by page."""

from ok import Logger
from ok.task.exceptions import TaskDisabledException

from src.gacha_import import (
    GachaImportOrder,
    GachaImportRunner,
    GachaImportSession,
    GachaScreenReader,
    run_game_import,
)
from src.gacha_store import GachaStore
from src.task_control import task_is_disabled
from src.task_icons import task_icon
from src.tasks.foreground import ForegroundGuard
from src.tasks.MyBaseTask import MyBaseTask

logger = Logger.get_logger(__name__)

CONFIG_RANGES = {
    "OCR Threshold": (0.5, 1.0),
    "Navigation Timeout (s)": (2.0, 60.0),
    "Page Timeout (s)": (1.0, 30.0),
    "Page Interval (s)": (0.0, 5.0),
    "Max Pages per Pool": (1, 200),
}


class GachaTask(ForegroundGuard, MyBaseTask):
    """Read the in-game Break Records view without pulling or spending."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = task_icon("gacha")
        self.name = "Import Gacha Records"
        self.description = (
            "Opens the in-game Break Records page, selects each banner, reads records "
            "page by page and merges them into the local Gacha Analysis account records. "
            "It never pulls, spends currency or clicks purchase/confirm buttons. Rows that "
            "cannot be read completely are kept and marked as incomplete for the next import "
            "to finish. Requires the foreground game window, Simplified Chinese UI and a "
            "16:9 client; an unrecognized page or focus loss stops input immediately."
        )
        # The page drives this task through its hidden order bridge.
        self.visible = False
        self.order: GachaImportOrder | None = None
        self.default_config.update({
            "OCR Threshold": 0.75,
            "Navigation Timeout (s)": 12.0,
            "Page Timeout (s)": 6.0,
            "Page Interval (s)": 0.0,
            "Max Pages per Pool": 200,
        })
        self.config_description.update({
            "OCR Threshold": "Minimum OCR confidence (0.5-1.0) for Break Records text.",
            "Navigation Timeout (s)": "Seconds allowed for opening the in-game Break Records page.",
            "Page Timeout (s)": "Seconds allowed for one record page or page turn to become readable.",
            "Page Interval (s)": "Minimum delay between page turns; raise it if the game reports busy.",
            "Max Pages per Pool": "Safety cap on pages read for one banner.",
        })

    def validate_config(self, key, value):
        if key in CONFIG_RANGES:
            low, high = CONFIG_RANGES[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"{key} must be a number between {low:g} and {high:g}."
            if not low <= value <= high:
                return f"{key} must be a number between {low:g} and {high:g}."
            if key == "Max Pages per Pool" and (isinstance(value, float) and not value.is_integer()):
                return "Max Pages per Pool must be a whole number."
        return None

    def _is_stopped(self):
        return bool(self.exit_is_set()) or task_is_disabled(self)

    def _seconds(self, key):
        low, high = CONFIG_RANGES[key]
        default = {"OCR Threshold": 0.75, "Navigation Timeout (s)": 12.0,
                   "Page Timeout (s)": 6.0, "Page Interval (s)": 0.0,
                   "Max Pages per Pool": 200}[key]
        try:
            value = float(self.config.get(key, default))
        except (TypeError, ValueError):
            value = default
        return min(max(value, low), high)

    def _build_runner(self, order: GachaImportOrder) -> GachaImportRunner:
        session = GachaImportSession(self)
        reader = GachaScreenReader(self, threshold=self._seconds("OCR Threshold"))
        return GachaImportRunner(
            session,
            order.store,
            reader,
            progress=order.progress,
            navigation_timeout=self._seconds("Navigation Timeout (s)"),
            page_timeout=self._seconds("Page Timeout (s)"),
            page_interval=self._seconds("Page Interval (s)"),
            max_pages=int(self._seconds("Max Pages per Pool")),
        )

    def run(self):
        order = self.order or GachaImportOrder(GachaStore())
        self.order = order
        order.begun.set()
        try:
            order.result = self._build_runner(order).run()
            result = order.result
            logger.info(
                f"Gacha import finished: status={result.status}, read={result.total_read}, "
                f"added={result.total_added}, partial_pools={len(result.partial)}"
            )
            for problem in result.problems:
                logger.info(problem)
            if result.status == "stopped" or self._is_stopped():
                raise TaskDisabledException()
            return True
        finally:
            order.over.set()
            self.order = None

    def show_outcome(self):
        """Hidden task: outcome stays on the Gacha page; keep framework hook quiet."""
        return None


__all__ = ["GachaTask", "run_game_import"]
