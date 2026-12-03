"""
Batch pipeline worker for the ISA-JSON Data Steward GUI.

This module hosts the Qt-side orchestration of the shared 7-stage batch
pipeline (``utils.batch.batch_processor.BatchProcessor``).  It deliberately
reuses the *exact same* core modules and active profile as the CLI entry
point (``isa-json-steward-batch``) so that the GUI and the CLI execute
identical pipeline code.

Design notes (see ``plans/gui-parity-plan.md``, decisions D2/D3/D5):

* ``BatchConfig`` is a plain ``str``/``bool`` dataclass snapshot taken on
  the main thread, defined in the Qt-free :mod:`gui.batch_config` module
  (stdlib ``dataclasses`` only, no PyQt6) so it stays importable on
  machines where PyQt6 or its native graphics libraries are missing.  The
  worker never touches the ``ProfileLoader`` singleton:
  ``investigation_id`` and ``templates_root`` must already be resolved on
  the main thread (``get_profile()``) and passed in as plain strings.
* Per-stage progress is obtained by attaching a private ``logging.Handler``
  to the ``utils.batch.batch_processor`` logger and regex-matching the
  ``Step 1: ...`` .. ``Step 7: ...`` lines.  The handler is attached inside
  ``run()`` and always detached again in ``finally``.
"""

import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any, List, Optional

from PyQt6.QtCore import QThread, pyqtSignal

# Qt-free config snapshot, re-exported for backward compatibility (consumers
# may keep using ``from gui.batch_runner import BatchConfig``).
from .batch_config import BatchConfig  # noqa: F401

# Matches the per-stage log lines emitted by BatchProcessor.process_batch(),
# e.g. "Step 1: Scanning experiment folders" (batch_processor.py, "Step N: ...").
STAGE_LOG_PATTERN = re.compile(r"^Step ([1-7]): (.*)$")

# Total number of pipeline stages (used to scale the progress bar).
TOTAL_STAGES = 7


class _StageHandler(logging.Handler):
    """Private logging handler that translates stage log lines into signals.

    It only forwards records that carry a message matching
    :data:`STAGE_LOG_PATTERN`; everything else is silently ignored.
    """

    def __init__(self, on_stage, on_log):
        super().__init__(level=logging.INFO)
        self._on_stage = on_stage
        self._on_log = on_log

    def emit(self, record: logging.LogRecord) -> None:  # noqa: D102
        try:
            message = record.getMessage()
            match = STAGE_LOG_PATTERN.match(message)
            if match:
                stage = int(match.group(1))
                self._on_stage(stage, match.group(2))
                self._on_log(message)
            else:
                self._on_log(message)
        except Exception:  # pragma: no cover - never break the pipeline for logging
            self.handleError(record)


class BatchWorker(QThread):
    """QThread worker running the shared 7-stage batch pipeline.

    Signals:
        stageChanged: ``(stage_index 1..7, stage_title)``
        progressPct:  coarse percentage (``stage / 7 * 100``)
        logLine:      one log line from the pipeline
        failed:       error message when the run did not complete
        succeeded:    ``(BatchProcessingResult, report_path)``
    """

    stageChanged = pyqtSignal(int, str)
    progressPct = pyqtSignal(int)
    logLine = pyqtSignal(str)
    failed = pyqtSignal(str)
    succeeded = pyqtSignal(object, str)

    def __init__(self, cfg: BatchConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self._cancel_event = threading.Event()
        self._handler: Optional[_StageHandler] = None

    def run(self) -> None:
        """Execute the batch pipeline (runs on the worker thread).

        IMPORTANT (D2): this method must never call ``get_profile()`` or
        ``set_profile()``.  All profile-derived values are passed in as plain
        strings on :attr:`cfg`.
        """
        from utils.batch.batch_processor import BatchProcessor

        target_logger = logging.getLogger("utils.batch.batch_processor")
        self._handler = _StageHandler(self._emit_stage, self._emit_log)
        target_logger.addHandler(self._handler)

        result = None
        try:
            processor = BatchProcessor(
                investigation_id=self.cfg.investigation_id,
                reference_investigation=self.cfg.reference_investigation or None,
                templates_root=self.cfg.templates_root or None,
                # Investigation metadata overrides — identical semantics to the
                # CLI flags.  Empty GUI values become None here so the core
                # defaults (and therefore CLI↔GUI byte parity) apply.
                investigation_title=self.cfg.investigation_title or None,
                investigation_description=self.cfg.investigation_description or None,
                investigation_partner=self.cfg.investigation_partner or None,
                experiment_pattern=self.cfg.experiment_pattern or None,
                attachment_ledger_schema=self.cfg.attachment_ledger_schema or None,
                bind_profile=self.cfg.bind_profile,
                link_output=not self.cfg.no_link_output,
            )
            result = processor.process_batch(
                data_root=self.cfg.data_root,
                output_dir=self.cfg.output_dir,
                skip_conversion=self.cfg.skip_conversion,
                skip_validation=self.cfg.skip_validation,
                cancel_event=self._cancel_event,
                validation_layers=self.cfg.validation_layers or None,
                enable_ols=self.cfg.enable_ols,
                # Explicit folder names (materialized ELN staging) bypass the
                # experiment pattern; ``None`` keeps the historical scan.
                folders=self.cfg.folders or None,
            )
            report_path = str(Path(self.cfg.output_dir) / "processing_report.json")
            self.succeeded.emit(result, report_path)
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            self.failed.emit(str(exc))
        finally:
            if self._handler is not None:
                target_logger.removeHandler(self._handler)
                self._handler = None

    def _emit_stage(self, stage: int, title: str) -> None:
        """Emit the stageChanged + progressPct signals."""
        self.stageChanged.emit(stage, title)
        self.progressPct.emit(int(stage / TOTAL_STAGES * 100))

    def _emit_log(self, message: str) -> None:
        """Emit a single log line."""
        self.logLine.emit(message)

    def request_cancel(self) -> None:
        """Request cancellation of the running pipeline (D5).

        The pipeline checks the underlying ``threading.Event`` between stages
        and stops before the next step.
        """
        self._cancel_event.set()


class ElnBatchWorker(BatchWorker):
    """Two-phase worker: materialize a ResearchSpace archive, then convert it.

    Phase 1 (``Preparing ELN archive…``) calls
    :func:`gui.eln_import.prepare_eln_archive` in this worker thread — no
    subprocess, so it works in a frozen app — and reports per-document
    progress.  Phase 2 reuses the batch pipeline with the materialized folder
    names passed explicitly, so no ``--experiment-pattern`` guessing is
    required.

    Inherits the :class:`BatchWorker` signals (``stageChanged``,
    ``progressPct``, ``logLine``, ``failed``, ``succeeded``) and adds:

    * ``phaseChanged(str)`` — human phase label for the progress bar.
    * ``progress(int, int)`` — ``(done, total)`` while materializing.
    * ``stagingReady(str)`` — emitted once the staging tree is ready.
    """

    phaseChanged = pyqtSignal(str)
    progress = pyqtSignal(int, int)
    stagingReady = pyqtSignal(str)

    def __init__(
        self,
        cfg: BatchConfig,
        *,
        archive_path: str,
        staging_path: Optional[str] = None,
        include_empty: bool = False,
        keep_staging: bool = True,
        parser: Any = None,
        conditions: Any = None,
        plugin_warnings: Optional[List[str]] = None,
        parent=None,
    ):
        """Store the archive/import options alongside the batch snapshot.

        ``parser``/``conditions`` are resolved on the main thread (D2), so the
        worker never calls ``get_profile()``; passing ``None`` lets
        :func:`prepare_eln_archive` use the neutral/profile default itself.
        """
        super().__init__(cfg, parent)
        self.archive_path = archive_path
        self.staging_path = staging_path
        self.include_empty = include_empty
        self.keep_staging = keep_staging
        self.parser = parser
        self.conditions = conditions
        self.plugin_warnings = list(plugin_warnings or [])
        self.staging_root: Optional[str] = None

    def run(self) -> None:  # noqa: D102 - documented on the class
        from gui.eln_import import ElnImportError, prepare_eln_archive
        from utils.batch.batch_processor import BatchProcessor

        target_logger = logging.getLogger("utils.batch.batch_processor")
        handler: Optional[_StageHandler] = None
        previous_level: Optional[int] = None
        try:
            self.phaseChanged.emit("Preparing ELN archive…")
            self.logLine.emit(f"Archive: {self.archive_path}")
            if self.staging_path:
                self.logLine.emit(f"Staging: {self.staging_path}")
            for warning in self.plugin_warnings:
                self.logLine.emit(f"Warning: {warning}")

            prepared = prepare_eln_archive(
                self.archive_path,
                staging_path=self.staging_path,
                include_empty=self.include_empty,
                parser=self.parser,
                conditions=self.conditions,
                progress=self._emit_prepare_progress,
            )
            staging_root = str(prepared["staging_root"])
            self.staging_root = staging_root
            for note in prepared.get("staging_notes", []):
                self.logLine.emit(note)
            for warning in prepared.get("warnings", []):
                self.logLine.emit(f"Warning: {warning}")
            if prepared.get("index_path"):
                self.logLine.emit(f"Archive index: {prepared['index_path']}")
            folders = list(prepared.get("folders") or [])
            self.logLine.emit(f"Prepared {len(folders)} staged folder(s).")
            self.stagingReady.emit(staging_root)

            if self._cancel_event.is_set():
                # Still run the pipeline so it records the cancellation and
                # writes the processing report (same contract as BatchWorker).
                self.logLine.emit("Cancellation requested before conversion.")

            self.phaseChanged.emit("Converting staged folders…")
            handler = _StageHandler(self._emit_stage, self._emit_log)
            # A GUI/test boot can leave INFO records disabled on the root
            # logger; enable this pipeline logger for the conversion phase so
            # stage progress is always observable, then restore it.
            previous_level = target_logger.level
            target_logger.setLevel(logging.INFO)
            target_logger.addHandler(handler)
            self._handler = handler

            processor = BatchProcessor(
                investigation_id=self.cfg.investigation_id,
                reference_investigation=self.cfg.reference_investigation or None,
                templates_root=self.cfg.templates_root or None,
                investigation_title=self.cfg.investigation_title or None,
                investigation_description=self.cfg.investigation_description or None,
                investigation_partner=self.cfg.investigation_partner or None,
                experiment_pattern=self.cfg.experiment_pattern or None,
                attachment_ledger_schema=self.cfg.attachment_ledger_schema or None,
                bind_profile=self.cfg.bind_profile,
                link_output=not self.cfg.no_link_output,
                folders=folders,
            )
            result = processor.process_batch(
                data_root=staging_root,
                output_dir=self.cfg.output_dir,
                skip_conversion=self.cfg.skip_conversion,
                skip_validation=self.cfg.skip_validation,
                cancel_event=self._cancel_event,
                validation_layers=self.cfg.validation_layers or None,
                enable_ols=self.cfg.enable_ols,
                folders=folders,
            )
            report_path = str(Path(self.cfg.output_dir) / "processing_report.json")

            if result.total_experiments == 0:
                details = "; ".join(result.errors) if result.errors else "no folders"
                self.failed.emit(
                    "No staged folders were converted: "
                    f"{details}. Staging kept at {staging_root}"
                )
                return

            if not self.keep_staging:
                shutil.rmtree(staging_root, ignore_errors=True)
                self.logLine.emit(f"Removed staging tree: {staging_root}")
            else:
                self.logLine.emit(f"Staging kept at {staging_root}")
            self.succeeded.emit(result, report_path)
        except ElnImportError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            message = str(exc)
            if self.staging_root:
                message = f"{message} (staging: {self.staging_root})"
            self.failed.emit(message)
        finally:
            if handler is not None:
                target_logger.removeHandler(handler)
            if previous_level is not None:
                target_logger.setLevel(previous_level)
            self._handler = None

    def _emit_prepare_progress(self, done: int, total: int) -> None:
        """Forward materialization progress to the dialog."""
        self.progress.emit(done, total)

    def _emit_stage(self, stage: int, title: str) -> None:
        """Emit stage signals **and** a human log line for the second phase.

        The log line does not depend on the application's logging level: a GUI
        boot that leaves INFO records disabled still shows
        ``Stage 1/7: Scanning experiment folders`` in the dialog.
        """
        super()._emit_stage(stage, title)
        self.logLine.emit(f"Stage {stage}/{TOTAL_STAGES}: {title}")
