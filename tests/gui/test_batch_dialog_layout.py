"""Layout regression tests for ``BatchProcessingDialog`` (small screens).

User report: opening the batch conversion dialog on a laptop, the Start
button could not be reached — the dialog's content (a single non-scrolling
QVBoxLayout) was ~835 px tall, taller than a 1366x768 screen's usable height,
so the action row fell off the bottom edge with no way to scroll to it.

The fix keeps the Start/Cancel/Close footer (plus the validation error label)
outside a ``QScrollArea`` that holds the variable-height configuration /
progress / results content, and caps the dialog to the screen's available
geometry.  These tests pin the behaviour at the common screen sizes.
"""

import pytest
from PyQt6.QtCore import QPoint, QRect

try:
    from PyQt6.QtWidgets import QApplication  # noqa: F401

    PYQT6_AVAILABLE = True
except (ImportError, OSError):  # pragma: no cover - headless without Qt
    PYQT6_AVAILABLE = False


@pytest.fixture(autouse=True)
def _check_pyqt6(qapp):
    if not PYQT6_AVAILABLE:  # pragma: no cover - skip path
        pytest.skip("PyQt6 not installed")


@pytest.fixture
def dialog(qtbot):
    from gui.dialogs.batch_processing import BatchProcessingDialog

    dlg = BatchProcessingDialog()
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.waitExposed(dlg)
    yield dlg
    dlg.close()


def _fit(qtbot, dialog, width: int, height: int) -> QRect:
    """Fit the dialog to a simulated available screen and settle the layout."""
    available = QRect(0, 0, width, height)
    dialog._fit_to_available_geometry(available)
    qtbot.wait(10)
    QApplication.processEvents()
    return available


def _rect_in_dialog(dialog, widget) -> QRect:
    """Return *widget*'s rect expressed in the dialog's coordinate system."""
    top_left = widget.mapTo(dialog, QPoint(0, 0))
    return QRect(top_left, widget.size())


@pytest.mark.gui
@pytest.mark.gui_dialog
class TestBatchDialogFitsScreen:
    def test_dialog_fits_within_1366x768(self, qtbot, dialog):
        available = _fit(qtbot, dialog, 1366, 768)

        assert dialog.width() <= available.width()
        assert dialog.height() <= available.height()
        # Sanity: the dialog must be usable, not collapsed to its minimum.
        assert dialog.height() >= dialog._MIN_SCROLL_HEIGHT

    def test_start_button_reachable_at_1366x768(self, qtbot, dialog):
        available = _fit(qtbot, dialog, 1366, 768)
        dialog.move(available.topLeft())
        qtbot.wait(10)
        QApplication.processEvents()

        assert dialog.start_btn.isVisible()
        start_rect = _rect_in_dialog(dialog, dialog.start_btn)
        # The footer sits at the bottom edge, wholly inside the dialog...
        assert dialog.rect().contains(start_rect)
        # ...and the dialog itself fits the simulated available screen, so the
        # Start button's global rect is reachable.
        dialog_rect = QRect(
            dialog.mapToGlobal(QPoint(0, 0)), dialog.size()
        )
        assert available.contains(dialog_rect)
        start_global = QRect(
            dialog.start_btn.mapToGlobal(QPoint(0, 0)), dialog.start_btn.size()
        )
        assert available.contains(start_global)

    def test_start_button_reachable_at_1920x1080(self, qtbot, dialog):
        available = _fit(qtbot, dialog, 1920, 1080)

        assert dialog.height() <= available.height()
        assert dialog.rect().contains(_rect_in_dialog(dialog, dialog.start_btn))
        # The full form fits at 1080 px tall, so no scrolling is required.
        assert dialog.scroll_area.verticalScrollBar().maximum() == 0

    def test_start_button_reachable_on_600px_tall_screen(self, qtbot, dialog):
        available = _fit(qtbot, dialog, 1024, 600)

        assert dialog.height() <= available.height()
        assert dialog.rect().contains(_rect_in_dialog(dialog, dialog.start_btn))
        # Content still exists below the fold; it must be scrollable, not lost.
        assert dialog.scroll_area.verticalScrollBar().maximum() > 0

    def test_footer_lives_outside_the_scroll_area(self, dialog):
        assert dialog.scroll_area.isAncestorOf(dialog.log_view)
        assert not dialog.scroll_area.isAncestorOf(dialog.start_btn)
        assert not dialog.scroll_area.isAncestorOf(dialog.cancel_btn)
        assert not dialog.scroll_area.isAncestorOf(dialog.close_btn)
        assert not dialog.scroll_area.isAncestorOf(dialog.error_label)

    def test_scrolling_reaches_below_fold_content(self, qtbot, dialog):
        _fit(qtbot, dialog, 1366, 768)
        viewport = dialog.scroll_area.viewport()
        scrollbar = dialog.scroll_area.verticalScrollBar()
        target = dialog.log_view  # progress/log section sits below the fold

        assert scrollbar.maximum() > 0
        # Precondition: the target is out of view before scrolling.
        target_rect = QRect(target.mapTo(viewport, QPoint(0, 0)), target.size())
        assert not viewport.rect().contains(target_rect.topLeft())

        dialog.scroll_area.ensureWidgetVisible(target)
        qtbot.wait(10)
        QApplication.processEvents()

        assert scrollbar.value() > 0
        target_rect = QRect(target.mapTo(viewport, QPoint(0, 0)), target.size())
        assert viewport.rect().intersects(target_rect)

    def test_validation_error_stays_above_the_footer_edge(self, qtbot, dialog):
        """A validation error must not push the action row off the dialog."""
        available = _fit(qtbot, dialog, 1366, 768)
        dialog.data_root_edit.setText("")
        dialog.output_dir_edit.setText("some/output")
        dialog._on_start()
        qtbot.wait(10)
        QApplication.processEvents()

        assert "Data root" in dialog.error_label.text()
        assert dialog.rect().contains(_rect_in_dialog(dialog, dialog.start_btn))
        assert dialog.rect().contains(_rect_in_dialog(dialog, dialog.error_label))
        assert dialog.height() <= available.height()

    def test_scroll_area_is_tagged_with_human_name(self, dialog):
        from gui.agent_tools.ids import get_test_id

        assert get_test_id(dialog.scroll_area) == "dialog.batchProcessing.scrollArea"
        assert dialog.scroll_area.accessibleName() == "Batch pipeline options"
