"""
Tests for the GUI batch pipeline worker and dialog (plan §5, T3–T6).

These tests verify:
* ``BatchConfig`` defaults (plain-fields contract, headless-safe, T3)
* ``BatchWorker`` construction (headless-safe, T3)
* a worker end-to-end run on a temp data root (T4)
* GUI↔CLI parity: same inputs via ``BatchProcessor`` directly vs. the
  ``BatchWorker`` yield identical summary fields (T5, the executable proof of
  the paper's "shared core modules and profile" claim)
* the dialog smoke test: Start with an empty ``data_root`` shows a validation
  error and does not start a thread (T6)

``TestBatchConfig`` imports only the Qt-free :mod:`gui.batch_config`
module (no PyQt6) so it RUNS on every machine, including headless CI
runners where ``libEGL.so.1`` is missing.  The Qt-dependent
``BatchWorker``/dialog tests skip cleanly (not fail) when PyQt6 cannot
be imported.
"""

from pathlib import Path

import pytest

try:
    from PyQt6.QtWidgets import QApplication  # noqa: F401

    PYQT6_AVAILABLE = True
except (ImportError, OSError):
    # OSError catches missing shared libraries (e.g. libEGL.so.1 on
    # headless CI runners where the Qt platform plugin cannot load).
    PYQT6_AVAILABLE = False


def _make_experiment_root(temp_dir: Path) -> Path:
    """Create a minimal ``E1_viability/data.csv`` data root."""
    exp_dir = temp_dir / "E1_viability"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n", encoding="utf-8")
    return temp_dir


@pytest.mark.gui
@pytest.mark.gui_widget
class TestBatchConfig:
    """BatchConfig dataclass defaults (T3, headless-safe)."""

    def test_batch_config_defaults(self):
        # Import the Qt-free module directly (NOT gui.batch_runner, which
        # pulls in PyQt6) so this contract test runs on every machine.
        from gui.batch_config import BatchConfig

        cfg = BatchConfig()
        assert cfg.data_root == ""
        assert cfg.output_dir == ""
        assert cfg.investigation_id == "inv_default"
        assert cfg.templates_root == ""
        assert cfg.reference_investigation == ""
        # Optional investigation metadata overrides default to empty so the
        # core BatchProcessor defaults (and CLI parity) apply.
        assert cfg.investigation_title == ""
        assert cfg.investigation_description == ""
        assert cfg.investigation_partner == ""
        assert cfg.skip_conversion is True
        assert cfg.skip_validation is True
        # New: experiment-pattern override (blank = profile/default) and the
        # investigations-link opt-out (off by default — existing behavior).
        assert cfg.experiment_pattern == ""
        assert cfg.no_link_output is False
        # Explicit ELN staging folders are opt-in (None keeps the pattern scan).
        assert cfg.folders is None

    def test_batch_config_is_plain_fields(self):
        """The config snapshot uses only plain fields (thread-safe)."""
        from dataclasses import fields
        from typing import List, Optional

        from gui.batch_config import BatchConfig

        plain_types = (str, bool, "str", "bool")
        for f in fields(BatchConfig):
            if f.name == "folders":
                # Explicit ELN staging folders: a plain list of strings (no
                # Qt/profile objects), so the snapshot stays thread-safe.
                assert f.type in (Optional[List[str]], "Optional[List[str]]")
                continue
            assert f.type in plain_types, f"{f.name} is not a plain str/bool"

    def test_batch_config_validation_fields(self):
        """Additive validation-layer fields with safe defaults (no OLS by default)."""
        from gui.batch_config import BatchConfig

        cfg = BatchConfig()
        # Default: no explicit layer selection (engine falls back to the
        # core set) and the optional OLS layer is OFF.
        assert cfg.validation_layers == ""
        assert cfg.enable_ols is False

        # Explicit selection is accepted (comma string, per the GUI contract).
        cfg2 = BatchConfig(validation_layers="schema,semantic,ols", enable_ols=True)
        assert cfg2.validation_layers == "schema,semantic,ols"
        assert cfg2.enable_ols is True


@pytest.mark.gui
@pytest.mark.gui_widget
class TestBatchWorker:
    """BatchWorker construction and end-to-end execution (T3/T4/T5)."""

    @pytest.fixture(autouse=True)
    def _check_pyqt6(self, qapp):
        if not PYQT6_AVAILABLE:
            pytest.skip("PyQt6 not installed")

    def test_worker_constructible(self):
        from gui.batch_runner import BatchConfig, BatchWorker

        cfg = BatchConfig(
            data_root=".",
            output_dir=".",
            skip_conversion=True,
            skip_validation=True,
        )
        worker = BatchWorker(cfg)
        assert worker is not None
        assert not worker.isRunning()
        assert hasattr(worker, "request_cancel")

    def test_request_cancel_sets_event(self):
        from gui.batch_runner import BatchConfig, BatchWorker

        worker = BatchWorker(BatchConfig())
        assert not worker._cancel_event.is_set()
        worker.request_cancel()
        assert worker._cancel_event.is_set()

    def test_worker_end_to_end(self, qtbot, temp_dir):
        """T4: worker runs the full pipeline on a temp data root."""
        from gui.batch_runner import BatchConfig, BatchWorker

        data_root = _make_experiment_root(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        cfg = BatchConfig(
            data_root=str(data_root),
            output_dir=str(output_dir),
            investigation_id="test_inv",
            skip_conversion=True,
            skip_validation=True,
        )
        worker = BatchWorker(cfg)

        with qtbot.waitSignal(worker.succeeded, timeout=60_000) as blocker:
            worker.start()
        result, report_path = blocker.args
        assert result is not None
        assert result.total_experiments == 1
        assert (output_dir / "processing_report.json").exists()
        assert report_path is not None and report_path.endswith("processing_report.json")
        worker.wait(5_000)  # clean thread teardown

    def test_worker_failure_path(self, qtbot, monkeypatch):
        """A pipeline exception surfaces via the ``failed`` signal."""
        import utils.batch.batch_processor as batch_processor
        from gui.batch_runner import BatchConfig, BatchWorker

        def _boom(self, *args, **kwargs):
            raise RuntimeError("pipeline exploded")

        monkeypatch.setattr(batch_processor.BatchProcessor, "process_batch", _boom)
        worker = BatchWorker(BatchConfig())

        with qtbot.waitSignal(worker.failed, timeout=60_000) as blocker:
            worker.start()
        (message,) = blocker.args
        assert "pipeline exploded" in message
        worker.wait(5_000)  # clean thread teardown

    def test_gui_cli_parity(self, qtbot, temp_dir):
        """T5: identical summary fields via BatchProcessor directly vs BatchWorker.

        This is the executable proof of the paper's claim that the GUI and the
        CLI "share the same core modules and profile".
        """
        from gui.batch_runner import BatchConfig, BatchWorker
        from utils.batch.batch_processor import BatchProcessor

        data_root = _make_experiment_root(temp_dir)
        out_direct = temp_dir / "out_direct"
        out_worker = temp_dir / "out_worker"
        out_direct.mkdir()
        out_worker.mkdir()

        # Direct (CLI-equivalent) run
        processor = BatchProcessor(investigation_id="test_inv")
        direct = processor.process_batch(
            data_root=str(data_root),
            output_dir=str(out_direct),
            skip_conversion=True,
            skip_validation=True,
        )

        # GUI worker run with the same inputs
        cfg = BatchConfig(
            data_root=str(data_root),
            output_dir=str(out_worker),
            investigation_id="test_inv",
            skip_conversion=True,
            skip_validation=True,
        )
        worker = BatchWorker(cfg)
        with qtbot.waitSignal(worker.succeeded, timeout=60_000) as blocker:
            worker.start()
        result, _report = blocker.args
        worker.wait(5_000)  # clean thread teardown

        # Compare the summary fields (deterministic across both paths)
        summary_fields = (
            "total_experiments",
            "successful_experiments",
            "failed_experiments",
            "total_files",
            "converted_files",
            "failed_conversions",
            "validation_passed",
        )
        for field_name in summary_fields:
            assert getattr(result, field_name) == getattr(direct, field_name), (
                f"parity mismatch on {field_name}: "
                f"worker={getattr(result, field_name)} direct={getattr(direct, field_name)}"
            )
        # Both produced a report with the same summary block.  Wall-clock
        # processing time is inherently nondeterministic across two runs --
        # compare only the deterministic fields (same set as above).
        import json

        direct_report = json.loads((out_direct / "processing_report.json").read_text())
        worker_report = json.loads((out_worker / "processing_report.json").read_text())
        direct_summary = dict(direct_report["summary"])
        worker_summary = dict(worker_report["summary"])
        direct_summary.pop("processing_time_seconds", None)
        worker_summary.pop("processing_time_seconds", None)
        assert direct_summary == worker_summary
        assert direct_report["summary"]["total_experiments"] == 1


@pytest.mark.gui
@pytest.mark.gui_dialog
class TestBatchProcessingDialog:
    """BatchProcessingDialog smoke tests (T6)."""

    @pytest.fixture(autouse=True)
    def _check_pyqt6(self, qapp):
        if not PYQT6_AVAILABLE:
            pytest.skip("PyQt6 not installed")

    def test_dialog_constructs(self):
        from gui.dialogs.batch_processing import BatchProcessingDialog

        dialog = BatchProcessingDialog()
        try:
            assert dialog.data_root_edit is not None
            assert dialog.output_dir_edit is not None
            assert dialog.progress_bar is not None
            assert dialog.start_btn is not None
        finally:
            dialog.close()

    def test_start_with_empty_data_root_shows_error(self):
        """Start with an empty data_root shows a validation error, no thread."""
        from gui.dialogs.batch_processing import BatchProcessingDialog

        dialog = BatchProcessingDialog()
        try:
            dialog.data_root_edit.setText("")
            dialog.output_dir_edit.setText("some/output")
            dialog._on_start()
            assert dialog.error_label.text().strip() != ""
            assert "Data root" in dialog.error_label.text()
            assert dialog.worker is None
        finally:
            dialog.close()

    def test_start_with_valid_paths_starts_worker(self, qtbot, temp_dir):
        """Start with valid paths constructs and starts the worker."""
        from gui.dialogs.batch_processing import BatchProcessingDialog

        data_root = _make_experiment_root(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        dialog = BatchProcessingDialog()
        try:
            dialog.data_root_edit.setText(str(data_root))
            dialog.output_dir_edit.setText(str(output_dir))
            dialog.investigation_title_edit.setText("Dialog title")
            dialog.investigation_description_edit.setText("Dialog description")
            dialog.partner_edit.setText("Dialog partner")
            dialog.skip_conversion_check.setChecked(True)
            dialog.skip_validation_check.setChecked(True)

            dialog._on_start()
            assert dialog.worker is not None
            # The dialog fields must reach the worker's config snapshot
            # (CLI parity: --investigation-title/-description/--partner).
            assert dialog.worker.cfg.investigation_title == "Dialog title"
            assert dialog.worker.cfg.investigation_description == "Dialog description"
            assert dialog.worker.cfg.investigation_partner == "Dialog partner"
            # Wait until the (queued) succeeded/failed slot has been delivered
            # and the dialog re-enabled its inputs.
            qtbot.waitUntil(lambda: dialog.start_btn.isEnabled(), timeout=60_000)
        finally:
            dialog.close()

    def test_results_parsing_from_classifications(self):
        """The D5 classifications path drives the results table."""
        from gui.dialogs.batch_processing import BatchProcessingDialog
        from utils.batch.batch_processor import BatchProcessingResult

        result = BatchProcessingResult(
            total_experiments=1,
            successful_experiments=1,
            failed_experiments=0,
            total_files=1,
            converted_files=0,
            failed_conversions=0,
            validation_passed=True,
            processing_time_seconds=0.5,
            classifications={
                "E1": {
                    "type": "microscopy",
                    "template": "microscopy_assay.json",
                    "confidence": 0.85,
                }
            },
        )
        rows = BatchProcessingDialog._parse_experiment_rows(result)
        assert rows == [("E1", "microscopy", "0.85")]

    def test_results_parsing_fallback_from_info_lines(self):
        """The D4 regex fallback parses human-readable info lines."""
        from gui.dialogs.batch_processing import BatchProcessingDialog
        from utils.batch.batch_processor import BatchProcessingResult

        result = BatchProcessingResult(
            total_experiments=1,
            successful_experiments=1,
            failed_experiments=0,
            total_files=1,
            converted_files=0,
            failed_conversions=0,
            validation_passed=True,
            processing_time_seconds=0.5,
            info=["  E1: microscopy (0.85 confidence)"],
        )
        rows = BatchProcessingDialog._parse_experiment_rows(result)
        assert rows == [("E1", "microscopy", "0.85")]

    def test_cancel_event_short_circuits_pipeline(self, qtbot, temp_dir):
        """D5: a pre-set cancel_event stops the run before Step 2."""
        import threading as _threading

        from gui.batch_runner import BatchConfig, BatchWorker

        data_root = _make_experiment_root(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        cfg = BatchConfig(
            data_root=str(data_root),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )
        worker = BatchWorker(cfg)
        # Pre-set the cancel event so the pipeline stops before Step 2.
        worker._cancel_event = _threading.Event()
        worker._cancel_event.set()

        with qtbot.waitSignal(worker.succeeded, timeout=60_000) as blocker:
            worker.start()
        result, _report = blocker.args
        worker.wait(5_000)  # clean thread teardown
        assert "Pipeline cancelled by user" in result.errors
        assert result.classifications == {}
        # The run was short-circuited before organizing, but the processing
        # report is ALWAYS written (batch_processor._save_processing_report,
        # even for cancelled/crashed runs) so the outcome stays inspectable;
        # it must record the cancellation.
        import json

        report = json.loads((output_dir / "processing_report.json").read_text(encoding="utf-8"))
        assert any("cancelled" in error.lower() for error in report.get("errors", []))
