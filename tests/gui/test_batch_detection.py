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
