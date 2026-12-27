"""Integrate manual update-source controls into the app update card.

Auto is the default and keeps the existing rule: a saved MirrorChyan CD-KEY
prefers MirrorChyan with GitHub as fallback; otherwise GitHub is used and
MirrorChyan is never tried.  The user can also force GitHub or MirrorChyan;
a forced choice is routed by :mod:`src.update_source`, never falls back
silently, and shows a readable failure reason.  The effective source and why
it is used are shown on the card; switching back to Auto is always available.

Keep the built-in CD-KEY validation and MirrorChyan query controls visible
inside the app update section instead of a separate source section.
"""
from __future__ import annotations

from ok import Logger

from src import update_source
from src.ui_patch_guard import UPDATE_SOURCE_UI_REQUIREMENTS, guard_ui_patch

logger = Logger.get_logger(__name__)

_installed = False


def _label_text(text):
    return text or ''


def _ensure_effective_label(card):
    label = getattr(card, 'effective_label', None)
    if label is not None:
        return label
    try:
        from ok.ui.qt.kit.labels import Label
        label = Label("", "secondary", card, word_wrap=True)
    except Exception:
        from PySide6.QtWidgets import QLabel
        label = QLabel(card)
        label.setWordWrap(True)
    try:
        from PySide6.QtCore import Qt
        label.setTextFormat(Qt.TextFormat.PlainText)
    except Exception:
        pass
    label.setObjectName('updateSourceEffective')
    layout = card.layout()
    if layout is not None:
        layout.insertWidget(0, label)
    card.effective_label = label
    return label


def install_update_source_ui():
    """Patch the built-in update-source card once; safe to call repeatedly."""
    global _installed
    if _installed:
        return True
    if not guard_ui_patch("update-source controls", UPDATE_SOURCE_UI_REQUIREMENTS):
        return False
    try:
        from ok.ui.qt.about import AboutTab as about_ui
        from ok.ui.qt.about import MirrorChyan as mirror_ui
    except Exception as error:
        logger.debug(f'update-source card unavailable; source-specific controls not installed: {error}')
        return False

    card_type = mirror_ui.MirrorChyanCard
    original_about_init = about_ui.AboutTab.__init__

    def _effective_text(card):
        info = getattr(card, 'info', None) or {}
        return update_source.status_text(info)

    def show_source_controls(self):
        """Show CD-KEY controls and render the effective source + reason."""
        for widget in (self.cdk_edit, self.save_button, self.buy_button):
            widget.setVisible(True)
        effective = _effective_text(self)
        label = _ensure_effective_label(self)
        label.setText(effective)
        label.setVisible(bool(effective))
        # Keep the CD-KEY hint below the effective-source line.  The upstream
        # card writes transient CD-KEY feedback through _set_status, which does
        # not touch effective_label.
        has_cdk = bool((getattr(self, 'info', None) or {}).get('has_mirrorchyan_cdk'))
        selected = self.selected_source()
        if selected == update_source.SOURCE_MIRRORCHYAN and not has_cdk:
            hint = self.tr("MirrorChyan needs a CD-KEY to download updates; "
                           "without one, updates download from the next source.")
        elif has_cdk:
            hint = self.tr("A MirrorChyan CD-KEY is saved.")
        else:
            hint = ""
        text = effective if not hint else f"{effective}\n{hint}"
        self._set_status(text)

    def refresh(self, info=None):
        """Show Auto / GitHub / MirrorChyan and select the saved preference."""
        if info is None:
            try:
                info = self.pyappify_module.get_update_sources()
            except Exception as error:
                logger.error(f"get_update_sources failed: {error}", error)
                return
        self.info = dict(info or {})
        sources = [str(item).strip().lower() for item in (self.info.get('sources') or [])]
        preference = update_source.saved_preference()
        combo = self.source_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(update_source.source_label(update_source.SOURCE_AUTO), update_source.SOURCE_AUTO)
        combo.addItem(update_source.source_label(update_source.SOURCE_GITHUB), update_source.SOURCE_GITHUB)
        if update_source.SOURCE_MIRRORCHYAN in sources:
            combo.addItem(update_source.source_label(update_source.SOURCE_MIRRORCHYAN),
                          update_source.SOURCE_MIRRORCHYAN)
            if not self.info.get('has_mirrorchyan_cdk'):
                try:
                    from PySide6.QtCore import Qt
                    mirror_index = combo.findData(update_source.SOURCE_MIRRORCHYAN)
                    item = combo.model().item(mirror_index) if hasattr(combo, 'model') else None
                    if item is not None:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                except Exception:
                    pass
        preference_index = combo.findData(preference)
        if preference_index < 0:
            preference_index = combo.findData(update_source.SOURCE_AUTO)
        combo.setCurrentIndex(max(preference_index, 0))
        combo.blockSignals(False)
        self.cdk_edit.setPlaceholderText(
            self.tr("A CD-KEY is saved; enter another to replace it") if self.info.get("has_mirrorchyan_cdk")
            else self.tr("MirrorChyan CD-KEY"))
        self._show_source_hint()

    def _source_selected(self, _index):
        source = self.selected_source()
        if not source:
            return
        info = getattr(self, 'info', None) or {}
        previous = update_source.saved_preference()
        try:
            update_source.validate_preference(
                source, info.get('sources'), bool(info.get('has_mirrorchyan_cdk')))
        except ValueError as error:
            message = str(error)
            self.source_combo.blockSignals(True)
            index = self.source_combo.findData(previous)
            if index < 0:
                index = self.source_combo.findData(update_source.SOURCE_AUTO)
            self.source_combo.setCurrentIndex(max(index, 0))
            self.source_combo.blockSignals(False)
            self._set_status(message, error=True)
            return
        try:
            update_source.save_preference(source)
        except Exception as error:
            logger.error(f"saving update source preference failed: {error}", error)
            self._set_status(str(error), error=True)
            return
        # Keep the built-in info flag in sync where the backend supports it,
        # but never let a legacy backend failure undo the saved preference.
        try:
            backend = self.pyappify_module
            legacy = '' if source == update_source.SOURCE_AUTO else source
            if callable(getattr(backend, 'set_update_source', None)):
                backend.set_update_source(legacy)
            if callable(getattr(backend, 'get_update_sources', None)):
                latest = backend.get_update_sources()
                if isinstance(latest, dict):
                    self.info = latest
        except Exception as error:
            logger.debug(f"refreshing update source info failed: {error}")
        self.refresh()
        self.source_changed.emit(source)

    def merge_source_card(tab):
        update_card = getattr(tab, 'update_card', None)
        source_card = getattr(tab, 'mirrorchyan_card', None)
        update_layout = update_card.layout() if update_card is not None else None
        if source_card is None or update_layout is None:
            return False
        section = next(
            (item for item in getattr(tab, 'sections', ())
             if getattr(item, 'widget', None) is source_card),
            None,
        )
        if section is not None:
            tab.vBoxLayout.removeWidget(section)
            tab.sections.remove(section)
            section.hide()
            section.deleteLater()
        source_card.setParent(update_card)
        # [version controls, source picker + CD-KEY + mirror, custom GitHub mirror, changelog].
        update_layout.insertWidget(1, source_card)
        source_card.show()
        # Update the effective-source line after checks/downloads finish.
        for signal_name in ('check_started', '_versions_loaded', '_update_finished'):
            signal = getattr(update_card, signal_name, None)
            connect = getattr(signal, 'connect', None)
            if not callable(connect):
                continue
            try:
                connect(lambda *args, card=source_card: card._show_source_hint())
            except Exception:
                pass
        return True

    def init_with_merged_source(self, *args, **kwargs):
        original_about_init(self, *args, **kwargs)
        try:
            merge_source_card(self)
        except Exception as error:
            logger.error(f'could not merge update source controls into app update: {error}')

    def no_first_run_dialog(info):
        # The source picker lives on the About page; Auto is always available.
        return False

    card_type._show_source_hint = show_source_controls
    card_type.refresh = refresh
    card_type._source_selected = _source_selected
    mirror_ui.should_choose_source = no_first_run_dialog
    about_ui.should_choose_source = no_first_run_dialog
    about_ui.AboutTab.__init__ = init_with_merged_source
    _installed = True
    logger.info('installed manual update source controls in the app update card')
    return True
