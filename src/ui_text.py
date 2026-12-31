"""Small shared helpers for inline bilingual UI copy.

The ok-script views translate task/config strings through Qt's catalog.  Custom
widgets sometimes need a short inline choice between Simplified Chinese,
Traditional Chinese and English before a catalog entry exists; keep
that decision in one place.

Traditional Chinese copy for the existing ``tr(zh, en)`` call sites lives in
:mod:`src.ui_text_zh_tw`, keyed by the ``(zh, en)`` pair so call sites do not
need a third argument.  A pair missing from that table falls back to the
Simplified Chinese text, which stays readable for Traditional Chinese users
instead of switching the whole widget to English.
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


def uses_traditional_chinese(locale) -> bool:
    """Return whether a QLocale selects Traditional Chinese UI text.

    The script decides, not the territory: ok-script's built-in
    ``CHINESE_TRADITIONAL`` locale is ``QLocale(Chinese,
    TraditionalChineseScript)`` with no explicit territory, and zh_TW,
    zh_HK and zh_MO all share the Traditional Han script.
    """
    from PySide6.QtCore import QLocale

    if not isinstance(locale, QLocale):
        return False
    return (
        locale.language() == QLocale.Language.Chinese
        and locale.script() == QLocale.Script.TraditionalHanScript
    )


def _configured_locale():
    from ok.ui.qt.common.config import cfg

    return cfg.language.value


def uses_simplified_chinese_ui() -> bool:
    """Whether the configured interface language is Simplified Chinese."""
    return uses_simplified_chinese(_configured_locale())


def uses_traditional_chinese_ui() -> bool:
    """Whether the configured interface language is Traditional Chinese."""
    return uses_traditional_chinese(_configured_locale())


def ui_language() -> str:
    """Return ``zh_CN``, ``zh_TW`` or ``en`` for the configured UI language."""
    if uses_simplified_chinese_ui():
        return "zh_CN"
    if uses_traditional_chinese_ui():
        return "zh_TW"
    return "en"


def traditional_chinese_text(zh: str, en: str) -> str:
    """Return the Traditional Chinese form of an inline string pair.

    Falls back to the Simplified Chinese text when the pair is not in the
    central table yet.
    """
    from src.ui_text_zh_tw import ZH_TW_TEXT

    return ZH_TW_TEXT.get((zh, en), zh)


def display_value_text(value: str) -> str:
    """Return the label for a stored Simplified Chinese option value.

    Some drop-downs store the game's own Simplified Chinese names (they are
    also OCR targets), so the saved value must never change with the UI
    language.  Only the displayed label is converted for Traditional
    Chinese; Simplified Chinese and English keep the stored value, as
    these game terms have no English names.
    """
    if ui_language() != "zh_TW":
        return value
    from src.ui_text_zh_tw import ZH_TW_VALUE_TEXT

    return ZH_TW_VALUE_TEXT.get(value, value)


def tr(zh: str, en: str, zh_tw: str | None = None) -> str:
    """Pick Simplified Chinese, Traditional Chinese or English UI copy.

    ``zh_tw`` is only needed for sentences assembled at runtime (f-strings),
    whose finished text cannot be a key in the central table; static pairs
    are looked up by ``(zh, en)`` instead.
    """
    language = ui_language()
    if language == "zh_CN":
        return zh
    if language == "zh_TW":
        return zh_tw if zh_tw is not None else traditional_chinese_text(zh, en)
    return en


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
