import os
import subprocess
import sys
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestUpdateSourceUi(unittest.TestCase):
    def test_source_controls_are_merged_into_app_update(self):
        # Keep Qt isolated from TestMain, which needs its own QApplication.
        script = textwrap.dedent("""
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from ok.ui.qt.about import AboutTab as about_ui
            from ok.ui.qt.about import MirrorChyan as mirror_ui
            from src.config import config
            from src import update_source
            from src.update_source_ui import install_update_source_ui

            app = QApplication([])
            update_source._storage = {update_source.STORAGE_KEY: update_source.SOURCE_AUTO}

            class FakePyAppify:
                def __init__(self, info):
                    self.info = info

                def get_version_list(self, **kwargs):
                    return []

                def get_update_sources(self):
                    return self.info

                def set_update_source(self, source):
                    return self.info

            info = {
                'sources': ['github', 'mirrorchyan'],
                'selected': 'github',
                'chosen': False,
                'has_mirrorchyan_cdk': False,
                'mirrorchyan_rid': 'yiboTvT_ok-spa',
            }
            backend = FakePyAppify(info)
            about_ui.setup_mirrorchyan = lambda _config, _module: info
            assert install_update_source_ui()
            assert install_update_source_ui()
            assert about_ui.should_choose_source(info) is False
            assert mirror_ui.should_choose_source(info) is False

            page = about_ui.AboutTab(config, pyappify_module=backend)
            try:
                update_card = page.update_card
                source_card = page.mirrorchyan_card
                assert source_card is not None
                assert source_card.parent() is update_card
                assert not source_card.isHidden()
                assert all(section.widget is not source_card for section in page.sections)
                assert page.vBoxLayout.indexOf(source_card) == -1
                layout = update_card.layout()
                assert layout.itemAt(1).widget() is source_card
                assert layout.itemAt(layout.count() - 1).widget() is update_card.notes_edit
                for widget in (source_card.cdk_edit, source_card.save_button,
                               source_card.buy_button):
                    assert not widget.isHidden()
                assert not source_card.source_combo.isHidden()
                assert not source_card.source_label.isHidden()
                assert [source_card.source_combo.itemData(i)
                        for i in range(source_card.source_combo.count())] == [
                            'auto', 'github', 'mirrorchyan']
                assert source_card.selected_source() == 'auto'
                assert 'GitHub' in source_card.effective_label.text()
                assert 'CD-KEY' in source_card.effective_label.text()

                # MirrorChyan without a CD-KEY is refused and reverts to Auto.
                mirror_index = source_card.source_combo.findData('mirrorchyan')
                source_card.source_combo.setCurrentIndex(mirror_index)
                assert update_source.saved_preference() == 'auto'
                assert source_card.selected_source() == 'auto'
                assert 'CD-KEY' in source_card.status_label.text()

                backend.info = dict(info, selected='mirrorchyan', has_mirrorchyan_cdk=True)
                source_card.refresh()
                # The saved preference (Auto) stays selected even though the
                # effective automatic source now prefers MirrorChyan.
                assert source_card.selected_source() == 'auto'
                assert 'MirrorChyan' in source_card.effective_label.text()
                assert source_card.cdk_edit.placeholderText() != 'MirrorChyan CD-KEY'
                for widget in (source_card.cdk_edit, source_card.save_button,
                               source_card.buy_button, source_card.status_label):
                    assert not widget.isHidden()

                # Forcing GitHub persists and is shown as a user choice.
                source_card.source_combo.setCurrentIndex(source_card.source_combo.findData('github'))
                assert update_source.saved_preference() == 'github'
                assert source_card.selected_source() == 'github'
                assert 'GitHub' in source_card.effective_label.text()
                assert ('user' in source_card.effective_label.text().lower()
                        or '用户' in source_card.effective_label.text())

                # Forcing MirrorChyan with a saved CD-KEY works; switching back
                # to Auto clears the manual preference.
                source_card.source_combo.setCurrentIndex(source_card.source_combo.findData('mirrorchyan'))
                assert update_source.saved_preference() == 'mirrorchyan'
                assert source_card.selected_source() == 'mirrorchyan'
                source_card.source_combo.setCurrentIndex(source_card.source_combo.findData('auto'))
                assert update_source.saved_preference() == 'auto'
                assert source_card.selected_source() == 'auto'
            finally:
                page.deleteLater()
                app.processEvents()
        """)
        env = os.environ.copy()
        env['QT_QPA_PLATFORM'] = 'offscreen'
        result = subprocess.run(
            [sys.executable, '-c', script], cwd=ROOT, env=env, capture_output=True,
            text=True, encoding='utf-8', errors='replace', timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
