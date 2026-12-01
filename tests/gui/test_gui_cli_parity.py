"""GUI↔CLI output parity for the generated ISA-JSON files.

The GUI batch dialog delegates to :class:`gui.batch_runner.BatchWorker`, which
in turn calls the same :class:`utils.batch.batch_processor.BatchProcessor` as
the CLI.  This module locks the *output* parity, not just the summary counts
covered by ``tests/gui/test_batch_runner.py``:

* the optional investigation metadata (title / description / partner) that the
  CLI exposes as ``--investigation-title`` / ``--investigation-description`` /
  ``--partner`` must reach the generated investigation JSON through the GUI
  ``BatchConfig`` → ``BatchWorker`` path too (it was previously dropped), and
* an identical configuration must yield identical per-study JSON and identical
  investigation study references.

Runs headless and fast: conversion and validation are skipped, and the neutral
fixture is a two-column CSV.
"""

import json
from pathlib import Path

import pytest

try:
    from PyQt6.QtWidgets import QApplication  # noqa: F401

    PYQT6_AVAILABLE = True
except (ImportError, OSError):
    # OSError catches missing native graphics libraries on headless runners.
    PYQT6_AVAILABLE = False


def _make_data_root(temp_dir: Path) -> Path:
    """Create a minimal ``E1_viability/data.csv`` neutral data root."""
    exp_dir = temp_dir / "data" / "E1_viability"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n", encoding="utf-8")
    return temp_dir / "data"


def _normalize_json(obj):
    """Drop wall-clock fields so two same-configuration runs compare equal.

    ``submissionDate`` is the only volatile field in these small fixtures; the
    investigation JSON additionally carries a ``Generation date`` comment.
    """
    if isinstance(obj, dict):
        result = {}
        for key, value in obj.items():
            if key == "submissionDate":
                continue
            if key == "comments" and isinstance(value, list):
                result[key] = [
                    _normalize_json(item)
                    for item in value
                    if not (isinstance(item, dict) and item.get("name") == "Generation date")
                ]
                continue
            result[key] = _normalize_json(value)
        return result
    if isinstance(obj, list):
        return [_normalize_json(item) for item in obj]
    return obj


@pytest.mark.gui
@pytest.mark.gui_widget
class TestGuiCliOutputParity:
    """Identical options through BatchProcessor vs BatchWorker give identical ISS-JSON."""

    @pytest.fixture(autouse=True)
    def _check_pyqt6(self, qapp):
        if not PYQT6_AVAILABLE:
            pytest.skip("PyQt6 not installed")

    def test_investigation_metadata_and_studies_match(self, qtbot, temp_dir):
        from gui.batch_runner import BatchConfig, BatchWorker
        from utils.batch.batch_processor import BatchProcessor

        data_root = _make_data_root(temp_dir)
        out_direct = temp_dir / "out_direct"
        out_worker = temp_dir / "out_worker"
        out_direct.mkdir()
        out_worker.mkdir()

        investigation_id = "inv_parity"
        metadata = {
            "investigation_title": "Parity title",
            "investigation_description": "Parity description",
            "investigation_partner": "Parity partner",
        }

        # CLI-equivalent run: BatchProcessor invoked directly with the exact
        # arguments the CLI ``main()`` builds from its flags.
        processor = BatchProcessor(
            investigation_id=investigation_id,
            bind_profile=True,
            **metadata,
        )
        direct = processor.process_batch(
            data_root=str(data_root),
            output_dir=str(out_direct),
            skip_conversion=True,
            skip_validation=True,
        )
        assert direct.failed_experiments == 0

        # GUI run: the BatchConfig snapshot + BatchWorker used by the dialog.
        cfg = BatchConfig(
            data_root=str(data_root),
            output_dir=str(out_worker),
            investigation_id=investigation_id,
            bind_profile=True,
            skip_conversion=True,
            skip_validation=True,
            **metadata,
        )
        worker = BatchWorker(cfg)
        with qtbot.waitSignal(worker.succeeded, timeout=60_000) as blocker:
            worker.start()
        worker.wait(5_000)  # clean thread teardown
        result, _report_path = blocker.args
        assert result.failed_experiments == 0

        # --- per-study JSON parity (normalized for the run date) ---------
        direct_studies = sorted((out_direct / investigation_id / "studies").glob("*/study.json"))
        worker_studies = sorted((out_worker / investigation_id / "studies").glob("*/study.json"))
        assert direct_studies, "direct run produced no studies"
        assert [p.parent.name for p in direct_studies] == [
            p.parent.name for p in worker_studies
        ]
        for direct_study, worker_study in zip(direct_studies, worker_studies):
            direct_data = json.loads(direct_study.read_text(encoding="utf-8"))
            worker_data = json.loads(worker_study.read_text(encoding="utf-8"))
            assert _normalize_json(direct_data) == _normalize_json(worker_data), (
                f"study drift for {direct_study.parent.name}"
            )

        # --- investigation JSON parity -----------------------------------
        direct_inv = json.loads(
            (out_direct / investigation_id / f"{investigation_id}.json").read_text(
                encoding="utf-8"
            )
        )
        worker_inv = json.loads(
            (out_worker / investigation_id / f"{investigation_id}.json").read_text(
                encoding="utf-8"
            )
        )
        assert _normalize_json(direct_inv) == _normalize_json(worker_inv)
        assert _normalize_json(direct_inv.get("studies")) == _normalize_json(
            worker_inv.get("studies")
        )

        # --- the metadata overrides are actually present (regression) ----
        assert worker_inv["title"] == "Parity title"
        assert worker_inv["description"] == "Parity description"
        partners = [
            comment.get("value")
            for comment in worker_inv.get("comments", [])
            if comment.get("name") == "Partner"
        ]
        assert partners == ["Parity partner"]
        # Profile binding is propagated identically (provenance block).
        assert direct_inv.get("profile") == worker_inv.get("profile")
        assert worker_inv.get("profile") is not None
