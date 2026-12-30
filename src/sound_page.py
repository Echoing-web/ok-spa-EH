"""Sidebar page for background mute and observation-only prompt statistics.

Both switches default off. Background mute only mutes the game process while
another window is in the foreground and restores the original session state
when the game returns, the switch is turned off, or the app exits. Prompt
observation only stores local spectral features and counts; it never records
audio, uploads data, sends input, or changes any task decision.
"""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget,
)

from ok.ui.qt.kit import Button, Card, Label, Switch, theme
from ok.ui.qt.widget.CustomTab import CustomTab

from src.sound_controller import SoundController, game_window_state
from src.ui_page_parts import PageHeader
from src.ui_text import tr as _tr


class SoundPage(CustomTab):
    """User-facing controls for local game audio muting and observation."""

    icon = str(Path(__file__).resolve().parents[1] / "icons" / "tasks" / "sound.svg")
    add_after_default_tabs = True

    @property
    def name(self):
        return _tr("游戏声音", "Game Audio")

    def __init__(self, controller=None, window_probe=None, timer_interval_ms: int = 500, parent=None):
        super().__init__()
        if parent is not None:
            self.setParent(parent)
        self.controller = controller if controller is not None else SoundController()
        self.window_probe = window_probe if window_probe is not None else game_window_state
        self._closed = False
        self._last_status = ""
        theme.changed.connect(self._render_status)
        self._build_ui()
        self._load_settings()
        self._timer = QTimer(self)
        self._timer.setInterval(max(100, int(timer_interval_ms)))
        self._timer.timeout.connect(self.poll)
        self._timer.start()
        app = self._qapp()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self.poll()

    @staticmethod
    def _qapp():
        try:
            from PySide6.QtWidgets import QApplication

            return QApplication.instance()
        except Exception:
            return None

    # -- construction ---------------------------------------------------------
    def _build_ui(self) -> None:
        self.content = QWidget(self.view)
        self.content.setObjectName("soundContent")
        self.content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding,
        )
        self.vBoxLayout.addWidget(self.content, 1)
        root = QVBoxLayout(self.content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        root.addWidget(PageHeader(
            _tr("游戏声音", "Game Audio"),
            _tr(
                "两个开关都默认关闭，只影响本机，不发送任何按键或游戏输入。",
                "Both switches default off, stay local, and never send keys or game input.",
            ),
            self.content,
        ))

        mute_card = Card(self.content)
        mute_card.setObjectName("soundMuteCard")
        mute_layout = QVBoxLayout(mute_card)
        mute_layout.setContentsMargins(16, 12, 16, 14)
        mute_layout.setSpacing(6)
        mute_head = QHBoxLayout()
        mute_head.setContentsMargins(0, 0, 0, 0)
        mute_head.setSpacing(12)
        mute_head.addWidget(Label(_tr("后台静音", "Background mute"), "subtitle", mute_card))
        mute_head.addStretch(1)
        self.mute_checkbox = Switch(False, mute_card)
        self.mute_checkbox.setObjectName("soundBackgroundMute")
        self.mute_checkbox.setAccessibleName(_tr(
            "切到其他窗口时静音游戏", "Mute the game while another window is active",
        ))
        self.mute_checkbox.toggled.connect(self._on_mute_toggled)
        mute_head.addWidget(self.mute_checkbox, 0, Qt.AlignmentFlag.AlignVCenter)
        mute_layout.addLayout(mute_head)
        mute_help = Label(
            _tr(
                "切到其他窗口时，自动静音游戏进程的声音；切回游戏、关闭本开关或退出助手时恢复原有声音状态。"
                "只处理游戏进程的活动音频会话，不影响其他应用；系统音频或权限不可用时保持原样并提示。",
                "While another window is in the foreground, mute only the game process's audio. "
                "Returning to the game, turning this off, or exiting the app restores the original "
                "mute state. Other applications are never touched; unavailable audio or permission "
                "leaves sound unchanged and shows a notice.",
            ),
            "secondary", mute_card, word_wrap=True,
        )
        mute_help.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        mute_layout.addWidget(mute_help)
        root.addWidget(mute_card)

        observe_card = Card(self.content)
        observe_card.setObjectName("soundObserveCard")
        observe_layout = QVBoxLayout(observe_card)
        observe_layout.setContentsMargins(16, 12, 16, 14)
        observe_layout.setSpacing(6)
        observe_head = QHBoxLayout()
        observe_head.setContentsMargins(0, 0, 0, 0)
        observe_head.setSpacing(12)
        observe_head.addWidget(Label(
            _tr(
                "声音与战斗提示（仅观察）",
                "Sound and combat prompts (observation only)",
            ),
            "subtitle", observe_card,
        ))
        observe_head.addStretch(1)
        self.observe_checkbox = Switch(False, observe_card)
        self.observe_checkbox.setObjectName("soundObservePrompts")
        self.observe_checkbox.setAccessibleName(_tr(
            "观察化解和闪避提示", "Observe resolve and dodge prompts",
        ))
        self.observe_checkbox.toggled.connect(self._on_observe_toggled)
        observe_head.addWidget(
            self.observe_checkbox, 0, Qt.AlignmentFlag.AlignVCenter
        )
        observe_layout.addLayout(observe_head)
        observe_help = Label(
            _tr(
                "关闭后台静音后，可观察游戏进程的声音，并把画面明确出现的化解、闪避提示与声音峰值对齐统计。"
                "每类先积累 20 个训练样本，再各验证至少 50 次并保留至少 300 个无提示对照；"
                "两类精确率均达到 98%、召回率达到 95%、对照误报率不超过 1% 才显示达标。"
                "样本达标前不会用于任何判断，达标后也只显示本机统计，不会自动发键或影响任务。"
                "只在本机 configs/sound/combat_audio.json 保存频谱特征与统计，不保存录音、不上传。",
                "After background mute is off, observe only the game process's audio and align clear "
                "on-screen resolve/dodge prompts with sound peaks. Each class first collects 20 "
                "training samples, then verifies at least 50 each with at least 300 no-prompt "
                "controls; both classes need precision >= 98%, recall >= 95% and control false "
                "positive rate <= 1% before validation is shown as passed. Before that threshold "
                "nothing is used for decisions, and afterwards it stays a local statistic only: "
                "no automatic key presses or task changes. Only spectral features and counts are "
                "saved locally in configs/sound/combat_audio.json; no recordings and no uploads.",
            ),
            "secondary", observe_card, word_wrap=True,
        )
        observe_help.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        observe_layout.addWidget(observe_help)
        observe_layout.addSpacing(4)
        stats_head = QHBoxLayout()
        stats_head.setContentsMargins(0, 0, 0, 0)
        stats_head.setSpacing(8)
        stats_head.addWidget(Label(
            _tr("状态与统计", "Status and statistics"), "section", observe_card,
        ))
        stats_head.addStretch(1)
        self.clear_button = Button(
            _tr("清空声音样本", "Clear sound samples"), icon="trash",
            variant="subtle", size="small", parent=observe_card,
        )
        self.clear_button.setObjectName("soundClearSamples")
        self.clear_button.clicked.connect(self._on_clear_samples)
        stats_head.addWidget(self.clear_button)
        observe_layout.addLayout(stats_head)
        self.status_panel = Card(observe_card, look="inset")
        self.status_panel.setObjectName("soundStatusPanel")
        status_layout = QVBoxLayout(self.status_panel)
        status_layout.setContentsMargins(12, 10, 12, 10)
        self.status_label = Label("", "secondary", self.status_panel, word_wrap=True)
        self.status_label.setObjectName("soundStatus")
        self.status_label.setTextFormat(Qt.TextFormat.RichText)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_layout.addWidget(self.status_label)
        observe_layout.addWidget(self.status_panel)
        root.addWidget(observe_card)
        root.addStretch(1)

    # -- state ---------------------------------------------------------------
    def _load_settings(self) -> None:
        self.mute_checkbox.blockSignals(True)
        self.observe_checkbox.blockSignals(True)
        self.mute_checkbox.setChecked(bool(self.controller.settings.background_mute))
        self.observe_checkbox.setChecked(bool(self.controller.settings.observe_prompts))
        self.mute_checkbox.blockSignals(False)
        self.observe_checkbox.blockSignals(False)

    def _on_mute_toggled(self, checked: bool) -> None:
        self.controller.set_background_mute(bool(checked))
        self.poll()

    def _on_observe_toggled(self, checked: bool) -> None:
        self.controller.set_observe_prompts(bool(checked))
        self.poll()

    def _window_state(self) -> tuple[int, bool, bool]:
        try:
            state = self.window_probe()
            if isinstance(state, tuple) and len(state) == 3:
                pid, foreground, available = state
                return int(pid or 0), bool(foreground), bool(available)
        except Exception:
            pass
        return 0, False, False

    def poll(self) -> str:
        """Advance controller state from the current game window snapshot."""
        if self._closed:
            return self._last_status
        pid, foreground, available = self._window_state()
        try:
            self.controller.tick(pid, foreground, available)
            status = self.controller.status_text()
            mute_error = str(getattr(self.controller, "mute_error", "") or "")
            if mute_error and mute_error not in status:
                status = (mute_error + "\n" + status).strip()
        except Exception as exc:
            status = _tr("声音控制不可用：", "Sound controls unavailable: ") + type(exc).__name__
        self._last_status = status
        self._render_status()
        self._sync_checks()
        return status

    def _render_status(self) -> None:
        text = self._last_status or ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            self.status_label.setText("")
            return
        secondary = theme.color("text_secondary").name()
        primary = theme.color("text").name()
        warning = theme.color("warning").name()
        success = theme.color("success").name()
        blocks = []
        for index, line in enumerate(lines):
            escaped = html.escape(line)
            if index == 0 and "观察" in line:
                style = f"color:{primary}; font-weight:600;"
            elif line.startswith(("状态：", "状态:")):
                style = f"color:{primary}; font-weight:600;"
            elif line.startswith(("样本不足", "尚未达标", "当前采样率")):
                style = f"color:{warning}; font-weight:600;"
            elif line.startswith("验证达标"):
                style = f"color:{success}; font-weight:600;"
            else:
                style = f"color:{secondary};"
            blocks.append(f"<div style='{style}'>{escaped}</div>")
        self.status_label.setText("".join(blocks))

    def _sync_checks(self) -> None:
        for widget, value in (
            (self.mute_checkbox, bool(self.controller.settings.background_mute)),
            (self.observe_checkbox, bool(self.controller.settings.observe_prompts)),
        ):
            if widget.isChecked() != value:
                widget.blockSignals(True)
                widget.setChecked(value)
                widget.blockSignals(False)

    def _confirm_clear(self) -> bool:
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(
            self,
            _tr("清空声音样本", "Clear sound samples"),
            _tr(
                "删除本机保存的声音频谱特征和观察统计？此操作不能撤销。",
                "Delete the locally stored sound spectral features and observation counts? "
                "This cannot be undone.",
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _on_clear_samples(self) -> None:
        self.clear_samples(confirm=True)

    def clear_samples(self, confirm: bool = False) -> bool:
        if confirm and not self._confirm_clear():
            return False
        self.observe_checkbox.blockSignals(True)
        self.observe_checkbox.setChecked(False)
        self.observe_checkbox.blockSignals(False)
        self.controller.clear_samples()
        self.poll()
        return True

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._timer.stop()
        except Exception:
            pass
        try:
            self.controller.shutdown()
        except Exception:
            pass

    def closeEvent(self, event):  # noqa: N802 - Qt override
        self.shutdown()
        super().closeEvent(event)


__all__ = ["SoundPage"]
