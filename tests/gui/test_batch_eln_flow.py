"""GUI tests for the one-step ResearchSpace ELN conversion flow.

The user selects an unzipped archive and presses Start: the dialog shows the
ELN panel, auto-computes a user-writable staging folder, materializes the
archive in a worker thread and converts the staged folders explicitly.  These
tests use the committed neutral archive/profile fixtures and a stubbed worker
for the config-plumbing assertions, so no real datasets are involved.
"""

from pathlib import Path

import pytest

try:
    from PyQt6.QtCore import QObject, pyqtSignal
    from PyQt6.QtWidgets import QApplication  # noqa: F401

    PYQT6_AVAILABLE = True
except (ImportError, OSError):  # pragma: no cover - headless envs without Qt
    PYQT6_AVAILABLE = False

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def _check_pyqt6(qapp):
    if not PYQT6_AVAILABLE:  # pragma: no cover - skip path
        pytest.skip("PyQt6 not installed")


@pytest.fixture
def dialog(neutral_profile, qtbot):
    from gui.dialogs.batch_processing import BatchProcessingDialog

    dlg = BatchProcessingDialog()
    qtbot.addWidget(dlg)
    yield dlg
    dlg.close()


def _wait_for_text(qtbot, dialog, needle):
    qtbot.waitUntil(lambda: needle in dialog.detection_label.text(), timeout=15_000)
    return dialog.detection_label.text()


class _StubWorker(QObject):
    """Recording stand-in for ``BatchWorker`` (never starts a thread)."""

    stageChanged = pyqtSignal(int, str)
    progressPct = pyqtSignal(int)
    logLine = pyqtSignal(str)
    failed = pyqtSignal(str)
    succeeded = pyqtSignal(object, str)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg

    def start(self):
        pass

    def isRunning(self):
        return False

    def request_cancel(self):
        pass


class _StubElnWorker(_StubWorker):
    """Recording stand-in for ``ElnBatchWorker`` with its extra signals."""

    phaseChanged = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    stagingReady = pyqtSignal(str)

    def __init__(
        self,
        cfg,
        *,
        archive_path,
        staging_path=None,
        include_empty=False,
        keep_staging=True,
        parser=None,
        conditions=None,
        plugin_warnings=None,
        parent=None,
    ):
        super().__init__(cfg, parent)
        self.archive_path = archive_path
        self.staging_path = staging_path
        self.include_empty = include_empty
        self.keep_staging = keep_staging
        self.parser = parser
        self.conditions = conditions
        self.plugin_warnings = list(plugin_warnings or [])
        self.staging_root = None


class TestElnPanel:
    def test_panel_is_shown_with_auto_staging_and_derived_defaults(
        self, qtbot, dialog, neutral_archive
    ):
        dialog.data_root_edit.setText(str(neutral_archive))
        _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")

        assert dialog.eln_panel.isHidden() is False
        staging = dialog.staging_path_edit.text()
        assert staging
        assert "staging" in staging.lower()
        assert Path(staging).name.startswith(f"{neutral_archive.name}-")

        # Derived investigation defaults stay editable.
        assert dialog.investigation_id_edit.text().startswith("inv_")
        assert dialog.investigation_title_edit.text() == neutral_archive.name

        # Options default: empty records excluded, staging kept.
        assert dialog.include_empty_check.isChecked() is False
        assert dialog.keep_staging_check.isChecked() is True

    def test_panel_is_hidden_for_experiment_folders(self, qtbot, dialog, tmp_path):
        root = tmp_path / "data"
        (root / "E1_alpha").mkdir(parents=True)
        (root / "E1_alpha" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")

        dialog.data_root_edit.setText(str(root))
        _wait_for_text(qtbot, dialog, "Experiment folders")

        assert dialog.eln_panel.isHidden() is True

    def test_staging_inside_archive_is_rejected_without_starting(
        self, qtbot, dialog, neutral_archive
    ):
        dialog.data_root_edit.setText(str(neutral_archive))
        dialog.output_dir_edit.setText(str(Path(neutral_archive).parent / "out"))
        _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")

        dialog.staging_path_edit.setText(str(Path(neutral_archive) / "staging"))
        dialog._staging_auto = False
        dialog._on_start()

        assert dialog.worker is None
        assert "outside the selected archive" in dialog.error_label.text()

    def test_output_inside_archive_is_rejected_without_starting(
        self, qtbot, dialog, neutral_archive
    ):
        dialog.data_root_edit.setText(str(neutral_archive))
        dialog.output_dir_edit.setText(str(Path(neutral_archive) / "output"))
        _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")

        dialog.staging_path_edit.setText(str(Path(neutral_archive).parent / "staging"))
        dialog._staging_auto = False
        dialog._on_start()

        assert dialog.worker is None
        assert "Output: " in dialog.error_label.text()


class TestElnWorkerConfigPlumbing:
    def test_include_empty_and_staging_reach_the_worker(
        self, qtbot, dialog, neutral_archive, tmp_path, monkeypatch
    ):
        import gui.dialogs.batch_processing as dialog_module

        monkeypatch.setattr(dialog_module, "ElnBatchWorker", _StubElnWorker)

        out = tmp_path / "out"
        out.mkdir()
        staging = tmp_path / "staging"

        dialog.data_root_edit.setText(str(neutral_archive))
        dialog.output_dir_edit.setText(str(out))
        _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")
        dialog.staging_path_edit.setText(str(staging))
        dialog._staging_auto = False
        dialog.include_empty_check.setChecked(True)
        dialog.keep_staging_check.setChecked(False)

        dialog._on_start()

        worker = dialog.worker
        assert isinstance(worker, _StubElnWorker)
        assert worker.archive_path == str(neutral_archive)
        assert worker.staging_path == str(staging)
        assert worker.include_empty is True
        assert worker.keep_staging is False

    def test_materialized_staging_skips_materialization_and_uses_explicit_folders(
        self, qtbot, dialog, neutral_profile, neutral_archive, tmp_path, monkeypatch
    ):
        import gui.dialogs.batch_processing as dialog_module
        from gui.eln_import import prepare_eln_archive

        monkeypatch.setattr(dialog_module, "BatchWorker", _StubWorker)

        prepared = prepare_eln_archive(neutral_archive, staging_path=tmp_path / "staging")
        out = tmp_path / "out"
        out.mkdir()

        dialog.data_root_edit.setText(prepared["staging_root"])
        dialog.output_dir_edit.setText(str(out))
        _wait_for_text(qtbot, dialog, "Materialized ELN staging")

        dialog._on_start()

        assert isinstance(dialog.worker, _StubWorker)
        assert not isinstance(dialog.worker, _StubElnWorker)
        assert dialog.worker.cfg.folders == prepared["folders"]


class TestElnProgress:
    def test_two_phase_progress_is_rendered(self, dialog):
        dialog._on_phase_changed("Preparing ELN archive…")
        assert dialog.progress_bar.maximum() == 0

        dialog._on_prepare_progress(12, 55)
        assert dialog.progress_bar.maximum() == 55
        assert dialog.progress_bar.value() == 12
        assert "12/55" in dialog.progress_bar.format()

        dialog._on_stage_changed(1, "Scanning experiment folders")
        assert dialog.progress_bar.maximum() == 7
        assert dialog.progress_bar.value() == 1
        assert "Stage 1/7" in dialog.progress_bar.format()


class TestElnEndToEnd:
    def test_run_materializes_then_converts(
        self, qtbot, dialog, neutral_archive, tmp_path
    ):
        from gui.batch_runner import ElnBatchWorker

        out = tmp_path / "out"
        out.mkdir()
        staging = tmp_path / "staging"

        dialog.data_root_edit.setText(str(neutral_archive))
        dialog.output_dir_edit.setText(str(out))
        _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")
        dialog.staging_path_edit.setText(str(staging))
        dialog._staging_auto = False
        dialog.skip_conversion_check.setChecked(True)
        dialog.skip_validation_check.setChecked(True)

        dialog._on_start()

        assert isinstance(dialog.worker, ElnBatchWorker)
        qtbot.waitUntil(lambda: dialog.start_btn.isEnabled(), timeout=120_000)

        assert dialog._result is not None
        assert dialog._result.total_experiments == 3
        assert (staging / "eln_index.json").is_file()
        assert any(staging.glob("*.eln.json"))
        assert str(staging) in dialog.staging_result_label.text()

        log = dialog.log_view.toPlainText()
        assert "Preparing ELN archive…" in log
        assert "Prepared 3 staged folder(s)." in log
        assert "Stage 1/7" in log, log

    def test_no_documents_reports_a_clear_error_with_the_staging_path(
        self, qtbot, dialog, tmp_path
    ):
        archive = tmp_path / "empty-export"
        archive.mkdir()
        (archive / "manifest.txt").write_text("archiveSource:ResearchSpace\n", encoding="utf-8")
        out = tmp_path / "out"
        out.mkdir()
        staging = tmp_path / "staging"

        dialog.data_root_edit.setText(str(archive))
        dialog.output_dir_edit.setText(str(out))
        _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")
        dialog.staging_path_edit.setText(str(staging))
        dialog._staging_auto = False

        dialog._on_start()
        qtbot.waitUntil(
            lambda: "No ELN records were found" in dialog.error_label.text(),
            timeout=60_000,
        )

        message = dialog.error_label.text()
        assert "No ELN records were found" in message
        assert str(staging) in message
        assert dialog.start_btn.isEnabled()
