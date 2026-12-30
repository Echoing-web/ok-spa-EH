"""Small shared helpers for inline bilingual UI copy.

The ok-script views translate task/config strings through Qt's catalog.  Custom
widgets sometimes need a short inline choice between Simplified Chinese and
English before a catalog entry exists; keep that decision in one place.
"""
from __future__ import annotations


def uses_simplified_chinese(locale) -> bool:
    """Return whether a QLocale selects Simplified Chinese UI text."""
    from PySide6.QtCore import QLocale

    if not isinstance(locale, QLocale):
        return False
    return locale.language() == QLocale.Language.Chinese and locale.script() in (
        QLocale.Script.SimplifiedHanScript,
        QLocale.Script.AnyScript,
    )


def uses_simplified_chinese_ui() -> bool:
    """Whether the configured interface language is Simplified Chinese."""
    from ok.ui.qt.common.config import cfg

    return uses_simplified_chinese(cfg.language.value)


def tr(zh: str, en: str) -> str:
    """Pick Simplified Chinese or English for a short inline UI string."""
    return zh if uses_simplified_chinese_ui() else en


def queue_save_warning(error) -> str | None:
    """Use the same message for queue edits, profile imports and named profiles."""
    from src.daily_queue import SAVE_FAILED, SAVE_REJECTED

    if str(error) == SAVE_REJECTED:
        return tr(
            "队列设置未通过校验，原有任务的启用状态未变。请检查队列设置后重试。",
            "Validation failed. Task selections are unchanged. Check the queue settings and try again.",
        )
    if str(error) == SAVE_FAILED:
        return tr(
            "队列未保存，原有任务的启用状态未变。请检查写入权限和磁盘空间后重试。",
            "Queue not saved. Task selections are unchanged. "
            "Check write permissions and free space, then try again.",
        )
    return None
