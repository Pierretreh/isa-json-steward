"""GUI tests for the batch dialog's automatic input detection.

The dialog must report what kind of folder the user selected, using the
generic detector from :mod:`utils.input_detection`.  These tests point the
data-root field at neutral temporary fixtures and wait for the debounced
label update; no modal ``exec()`` is used.
"""

import json

import pytest

try:
    from PyQt6.QtWidgets import QApplication  # noqa: F401

    PYQT6_AVAILABLE = True
except (ImportError, OSError):  # pragma: no cover - headless envs without Qt
    PYQT6_AVAILABLE = False

pytestmark = pytest.mark.gui


def _eln_doc_xml(doc_id, attachments=(), images=(), field_text="<p>text</p>"):
    parts = [
        f'<archivalDocument docId="{doc_id}">',
        f"<name>Doc {doc_id}</name>",
        "<listFields>",
        '<field id="1">',
        "<fieldName>Data</fieldName>",
        "<fieldType>TEXT</fieldType>",
    ]
    if field_text is not None:
        parts.append(f"<fieldData><![CDATA[{field_text}]]></fieldData>")
    if images:
        parts.append("<imageList>")
        for index, name in enumerate(images):
            parts.append(f'<image-Info id="i{index}"><fileName>{name}</fileName></image-Info>')
        parts.append("</imageList>")
    if attachments:
        parts.append("<attachList>")
        for index, name in enumerate(attachments):
            parts.append(f'<attach-info id="a{index}"><fileName>{name}</fileName></attach-info>')
        parts.append("</attachList>")
    parts += ["</field>", "</listFields>", "</archivalDocument>"]
    return "".join(parts)


def _make_eln_archive(root):
    """Two documents: one with 2 attachments (1 missing) + 1 image, one empty."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.txt").write_text("archiveSource:ResearchSpace\n", encoding="utf-8")

    first = root / "doc_First-1001"
    first.mkdir()
    (first / "doc_First-1001.xml").write_text(
        _eln_doc_xml(
            "1001",
            attachments=["present.xlsx", "missing.pptx"],
            images=["img1.png"],
        ),
        encoding="utf-8",
    )
    (first / "present.xlsx").write_text("x", encoding="utf-8")
    (first / "img1.png").write_text("x", encoding="utf-8")

    empty = root / "doc_Empty-1002"
    empty.mkdir()
    (empty / "doc_Empty-1002.xml").write_text(
        _eln_doc_xml("1002", field_text=None), encoding="utf-8"
    )
    return root


def _make_experiment_root(root):
    (root / "E1_alpha").mkdir(parents=True)
    (root / "E1_alpha" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "E2_beta").mkdir()
    (root / "E2_beta" / "image.png").write_text("x", encoding="utf-8")
    return root


def _make_staging_root(root):
    """Two materialized-ELN payload folders, each with a sibling sidecar."""
    root.mkdir(parents=True, exist_ok=True)
    for name, doc_id, conditions in (
        ("1001_alpha-run", "1001", [{"well": "1"}, {"well": "2"}]),
        ("1002_beta-run", "1002", []),
    ):
        (root / name).mkdir()
        (root / f"{name}.eln.json").write_text(
            json.dumps(
                {
                    "schema": "example/eln-sidecar/1",
                    "docId": doc_id,
                    "conditions": conditions,
                    "images": [],
                    "attachment_records": [{"fileName": "data.csv", "present": True}],
                    "missing_binaries": [],
                }
            ),
            encoding="utf-8",
        )
    return root


@pytest.fixture(autouse=True)
def _check_pyqt6(qapp):
    if not PYQT6_AVAILABLE:  # pragma: no cover - skip path
        pytest.skip("PyQt6 not installed")


@pytest.fixture
def dialog(qtbot):
    from gui.dialogs.batch_processing import BatchProcessingDialog

    dlg = BatchProcessingDialog()
    qtbot.addWidget(dlg)
    yield dlg
    dlg.close()


def _wait_for_text(qtbot, dialog, needle):
    qtbot.waitUntil(lambda: needle in dialog.detection_label.text(), timeout=10_000)
    return dialog.detection_label.text()


class TestBatchDialogDetection:
    def test_label_is_tagged_and_wrapped(self, dialog):
        from gui.agent_tools.ids import get_test_id

        assert get_test_id(dialog.detection_label) == ("dialog.batchProcessing.detectionLabel")
        assert dialog.detection_label.wordWrap() is True
        assert dialog.detection_label.accessibleName() == "Detected input kind"

    def test_placeholder_before_a_path_is_selected(self, dialog):
        assert "Select a data root" in dialog.detection_label.text()

    def test_researchspace_eln_reported(self, qtbot, dialog, tmp_path):
        archive = _make_eln_archive(tmp_path / "archive")

        dialog.data_root_edit.setText(str(archive))
        text = _wait_for_text(qtbot, dialog, "ResearchSpace ELN archive")

        assert "2 documents" in text
        assert "2 attachments (1 missing)" in text
        assert "1 inline image" in text
        assert "1 empty record" in text
        # Tooltip carries the details + recommended action.
        tooltip = dialog.detection_label.toolTip()
        assert "Details:" in tooltip
        assert "Materialize" in tooltip

    def test_experiment_folders_reported(self, qtbot, dialog, tmp_path):
        root = _make_experiment_root(tmp_path / "data")

        dialog.data_root_edit.setText(str(root))
        text = _wait_for_text(qtbot, dialog, "Experiment folders")

        assert "2 folders" in text
        assert "2 files" in text

    def test_eln_staging_reported(self, qtbot, dialog, tmp_path):
        staging = _make_staging_root(tmp_path / "staging")

        dialog.data_root_edit.setText(str(staging))
        text = _wait_for_text(qtbot, dialog, "Materialized ELN staging")

        assert "2 documents" in text
        assert "2 condition lines" in text
        assert "2 attachments (0 missing)" in text
        assert "batch conversion" in text

    def test_unknown_folder_reports_neutral_message(self, qtbot, dialog, tmp_path):
        (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")

        dialog.data_root_edit.setText(str(tmp_path))
        text = _wait_for_text(qtbot, dialog, "Unrecognised input")
        assert "no known input format" in text

    def test_empty_folder_reported(self, qtbot, dialog, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()

        dialog.data_root_edit.setText(str(empty))
        _wait_for_text(qtbot, dialog, "Empty folder")

    def test_investigation_reported(self, qtbot, dialog, tmp_path):
        (tmp_path / "investigation.json").write_text(
            json.dumps({"studies": [{"identifier": "s1"}]}), encoding="utf-8"
        )

        dialog.data_root_edit.setText(str(tmp_path))
        text = _wait_for_text(qtbot, dialog, "ISA-JSON investigation")
        assert "1 study" in text

    def test_clearing_the_path_restores_placeholder(self, qtbot, dialog, tmp_path):
        root = _make_experiment_root(tmp_path / "data")
        dialog.data_root_edit.setText(str(root))
        _wait_for_text(qtbot, dialog, "Experiment folders")

        dialog.data_root_edit.setText("")
        _wait_for_text(qtbot, dialog, "Select a data root")


class TestExperimentPatternField:
    """GUI experiment-pattern field (walkthrough GAP: no pattern field)."""

    def test_field_is_tagged_and_accessible(self, dialog):
        from gui.agent_tools.ids import get_test_id

        field = dialog.experiment_pattern_edit
        assert get_test_id(field) == "dialog.batchProcessing.experimentPatternField"
        assert field.accessibleName() == "Experiment folder pattern"
        placeholder = field.placeholderText().lower()
        assert "regular expression" in placeholder
        assert "top-level folder names" in placeholder

    def test_field_is_prefilled(self, dialog):
        # Prefilled from the active profile or the neutral default — never blank.
        assert dialog.experiment_pattern_edit.text().strip() != ""

    def test_typed_pattern_drives_detection(self, qtbot, dialog, tmp_path):
        root = tmp_path / "data"
        (root / "EXP1_alpha").mkdir(parents=True)
        (root / "EXP1_alpha" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")

        dialog.data_root_edit.setText(str(root))
        _wait_for_text(qtbot, dialog, "Unrecognised input")

        dialog.experiment_pattern_edit.setText(r"^(EXP\d+)")
        _wait_for_text(qtbot, dialog, "Experiment folders")

    def test_no_link_output_checkbox_is_tagged_and_off(self, dialog):
        from gui.agent_tools.ids import get_test_id

        check = dialog.no_link_output_check
        assert get_test_id(check) == "dialog.batchProcessing.noLinkOutputCheck"
        assert check.accessibleName() == "Do not register output in investigations"
        assert check.isChecked() is False
        assert "scratch" in check.toolTip().lower()


class _StubWorker:
    """Recording stand-in for ``BatchWorker`` (never starts a thread)."""

    def __init__(self, cfg, parent=None):
        from PyQt6.QtCore import QObject, pyqtSignal

        # Build a real QObject subclass so the dialog's signal connections work.
        class _Worker(QObject):
            stageChanged = pyqtSignal(int, str)
            progressPct = pyqtSignal(int)
            logLine = pyqtSignal(str)
            failed = pyqtSignal(str)
            succeeded = pyqtSignal(object, str)

            def start(self):
                pass

            def isRunning(self):
                return False

            def request_cancel(self):
                pass

        self.cfg = cfg
        self._obj = _Worker(parent)
        for name in ("stageChanged", "progressPct", "logLine", "failed", "succeeded"):
            setattr(self, name, getattr(self._obj, name))

    def start(self):
        pass

    def isRunning(self):
        return False

    def request_cancel(self):
        pass


class TestBatchConfigPlumbing:
    """The dialog's field values reach ``BatchConfig`` (runner -> BatchProcessor)."""

    def test_pattern_and_no_link_reach_batch_config(self, qtbot, dialog, tmp_path, monkeypatch):
        import gui.dialogs.batch_processing as dialog_module

        monkeypatch.setattr(dialog_module, "BatchWorker", _StubWorker)

        data_root = _make_experiment_root(tmp_path / "data")
        output_dir = tmp_path / "out"
        output_dir.mkdir()

        dialog.data_root_edit.setText(str(data_root))
        dialog.output_dir_edit.setText(str(output_dir))
        dialog.experiment_pattern_edit.setText(r"^(EXP\d+)")
        dialog.no_link_output_check.setChecked(True)

        dialog.start_btn.click()

        cfg = dialog.worker.cfg
        assert cfg.experiment_pattern == r"^(EXP\d+)"
        assert cfg.no_link_output is True

    def test_blank_pattern_stays_blank_in_config(self, qtbot, dialog, tmp_path, monkeypatch):
        """Blank field → blank config → ``BatchProcessor(experiment_pattern=None)``."""
        import gui.dialogs.batch_processing as dialog_module

        monkeypatch.setattr(dialog_module, "BatchWorker", _StubWorker)

        data_root = _make_experiment_root(tmp_path / "data")
        output_dir = tmp_path / "out"
        output_dir.mkdir()

        dialog.data_root_edit.setText(str(data_root))
        dialog.output_dir_edit.setText(str(output_dir))
        dialog.experiment_pattern_edit.setText("")

        dialog.start_btn.click()

        assert dialog.worker.cfg.experiment_pattern == ""
        assert dialog.worker.cfg.no_link_output is False
