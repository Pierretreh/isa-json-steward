"""Unit tests for the generic input detector (``utils.input_detection``).

All fixtures are neutral and temporary: a synthetic ResearchSpace archive, a
small experiment-folder collection, an investigation JSON, a profile, and the
empty/unknown/not-found cases.  No project names or domain vocabulary.
"""

import json
import re

import pytest

from utils import input_detection
from utils.input_detection import INPUT_KINDS, InputDetection, detect_input, format_detection

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Neutral fixture builders
# ---------------------------------------------------------------------------


def _eln_doc_xml(doc_id, attachments=(), images=(), field_text="<p>text</p>"):
    """Return a minimal ResearchSpace ``archivalDocument`` XML string."""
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
    """Build a 3-document neutral ELN archive under *root*."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.txt").write_text("archiveSource:ResearchSpace\n", encoding="utf-8")
    (root / "documentSchema.xsd").write_text("<schema/>", encoding="utf-8")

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

    second = root / "doc_Second-1002"
    second.mkdir()
    (second / "doc_Second-1002.xml").write_text(
        _eln_doc_xml("1002", attachments=["protocol.csv"]), encoding="utf-8"
    )
    (second / "protocol.csv").write_text("x", encoding="utf-8")

    empty = root / "doc_Empty-1003"
    empty.mkdir()
    (empty / "doc_Empty-1003.xml").write_text(
        _eln_doc_xml("1003", field_text=None), encoding="utf-8"
    )
    return root


@pytest.fixture
def eln_archive(tmp_path):
    return _make_eln_archive(tmp_path / "archive")


@pytest.fixture
def experiment_root(tmp_path):
    root = tmp_path / "experiments"
    (root / "E1_alpha").mkdir(parents=True)
    (root / "E1_alpha" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "E2_beta").mkdir()
    (root / "E2_beta" / "image.png").write_text("x", encoding="utf-8")
    (root / "E3_gamma" / "sub").mkdir(parents=True)
    (root / "E3_gamma" / "sub" / "sample.fcs").write_text("x", encoding="utf-8")
    return root


def _make_staging_root(root):
    """Build a neutral materialized-ELN staging root (payload folders + sidecars)."""
    root.mkdir(parents=True, exist_ok=True)

    first = root / "1001_alpha-run"
    first.mkdir()
    (first / "img1.png").write_text("x", encoding="utf-8")
    (root / "1001_alpha-run.eln.json").write_text(
        json.dumps(
            {
                "schema": "example/eln-sidecar/1",
                "docId": "1001",
                "folderName": "alpha-run",
                "plain_text": "Well 1 sample A 10 uM",
                "conditions": [{"well": "1"}, {"well": "2"}],
                "conditions_dropped": [],
                "images": [{"fileName": "img1.png", "present": True}],
                "attachment_records": [
                    {"fileName": "plate-map.csv", "present": True},
                    {"fileName": "missing.pdf", "present": False},
                ],
                "missing_binaries": ["missing.pdf"],
            }
        ),
        encoding="utf-8",
    )

    second = root / "1002_beta-run"
    second.mkdir()
    (root / "1002_beta-run.eln.json").write_text(
        json.dumps(
            {
                "schema": "example/eln-sidecar/1",
                "docId": "1002",
                "conditions": [],
                "images": [],
                "attachment_records": [{"fileName": "data.csv", "present": True}],
                "missing_binaries": [],
            }
        ),
        encoding="utf-8",
    )
    return root


class _CustomPatternProfile:
    """Minimal profile stub supplying a non-default experiment pattern."""

    def get_experiment_folder_pattern(self):
        return re.compile(r"^EXP(\d+)"), 1


# ---------------------------------------------------------------------------
# Kinds and counts
# ---------------------------------------------------------------------------


class TestResearchSpaceEln:
    def test_kind_and_counts(self, eln_archive):
        detection = detect_input(eln_archive)
        assert isinstance(detection, InputDetection)
        assert detection.kind == "researchspace_eln"
        assert detection.label == "ResearchSpace ELN archive"
        assert detection.counts["documents"] == 3
        assert detection.counts["attachments"] == 3
        assert detection.counts["attachments_present"] == 2
        assert detection.counts["attachments_missing"] == 1
        assert detection.counts["inline_images"] == 1
        assert detection.counts["empty_records"] == 1
        assert detection.counts["doc_ids"] == ["1001", "1002", "1003"]

    def test_warnings_and_action(self, eln_archive):
        detection = detect_input(eln_archive)
        assert any("not present on disk" in warning for warning in detection.warnings)
        assert any("no field data" in warning for warning in detection.warnings)
        assert "eln_archive" in (detection.recommended_action or "")
        assert detection.details

    def test_message_carries_counts(self, eln_archive):
        detection = detect_input(eln_archive)
        assert detection.message.startswith("Detected: ResearchSpace ELN archive —")
        assert "3 documents" in detection.message
        assert "3 attachments (1 missing)" in detection.message


class TestExperimentFolders:
    def test_kind_and_counts(self, experiment_root):
        detection = detect_input(experiment_root)
        assert detection.kind == "experiment_folders"
        assert detection.counts["experiment_folders"] == 3
        assert detection.counts["files"] == 3
        assert detection.counts["extensions"][".csv"] == 1
        assert detection.counts["extensions"][".png"] == 1
        assert detection.counts["extensions"][".fcs"] == 1
        assert "1–3" in detection.summary

    def test_profile_supplied_pattern(self, tmp_path):
        (tmp_path / "EXP1").mkdir()
        (tmp_path / "EXP1" / "data.csv").write_text("x", encoding="utf-8")
        detection = detect_input(tmp_path, profile=_CustomPatternProfile())
        assert detection.kind == "experiment_folders"
        assert detection.counts["experiment_folders"] == 1

    def test_file_scan_is_bounded(self, experiment_root, monkeypatch):
        monkeypatch.setattr(input_detection, "MAX_FILES", 1)
        detection = detect_input(experiment_root)
        assert detection.counts["scan_truncated"] is True
        assert detection.counts["files"] == 1
        assert any("lower bound" in warning for warning in detection.warnings)


class TestInvestigation:
    def test_investigation_json(self, tmp_path):
        (tmp_path / "investigation.json").write_text(
            json.dumps({"studies": [{"identifier": "s1"}, {"identifier": "s2"}]}),
            encoding="utf-8",
        )
        detection = detect_input(tmp_path)
        assert detection.kind == "investigation"
        assert detection.counts["studies"] == 2

    def test_nested_name_layout(self, tmp_path):
        investigation_dir = tmp_path / "inv_1"
        investigation_dir.mkdir()
        (investigation_dir / "inv_1.json").write_text(
            json.dumps({"studies": [{"identifier": "s1"}]}), encoding="utf-8"
        )
        (tmp_path / "investigation.json").write_text("{}", encoding="utf-8")
        detection = detect_input(tmp_path)
        assert detection.kind == "investigation"
        assert detection.counts["studies"] == 1


class TestProfile:
    def test_profile_layout(self, tmp_path):
        (tmp_path / "profile.json").write_text("{}", encoding="utf-8")
        (tmp_path / "config").mkdir()
        (tmp_path / "config" / "a.json").write_text("{}", encoding="utf-8")
        (tmp_path / "config" / "b.json").write_text("{}", encoding="utf-8")
        detection = detect_input(tmp_path)
        assert detection.kind == "profile"
        assert detection.counts["config_files"] == 2


class TestElnStaging:
    """Materialized ELN staging detection (walkthrough GAP-2)."""

    @pytest.fixture
    def staging_root(self, tmp_path):
        return _make_staging_root(tmp_path / "staging")

    def test_kind_label_and_summary(self, staging_root):
        detection = detect_input(staging_root)
        assert detection.kind == "eln_staging"
        assert detection.label == "Materialized ELN staging"
        assert detection.message.startswith("Detected: Materialized ELN staging —")
        assert "2 documents" in detection.message
        assert "2 condition lines" in detection.message
        assert "3 attachments (1 missing)" in detection.message

    def test_counts(self, staging_root):
        detection = detect_input(staging_root)
        assert detection.counts["documents"] == 2
        assert detection.counts["condition_lines"] == 2
        assert detection.counts["attachments"] == 3
        assert detection.counts["attachments_present"] == 2
        assert detection.counts["attachments_missing"] == 1
        assert detection.counts["inline_images"] == 1
        assert detection.counts["inline_images_present"] == 1
        assert detection.counts["doc_ids"] == ["1001", "1002"]
        assert detection.counts["folders"] == ["1001_alpha-run", "1002_beta-run"]

    def test_recommended_action_names_batch_conversion(self, staging_root):
        detection = detect_input(staging_root)
        action = detection.recommended_action or ""
        assert "batch conversion" in action
        assert "experiment folder pattern" in action

    def test_missing_attachment_warning(self, staging_root):
        detection = detect_input(staging_root)
        assert any("not present in staging" in warning for warning in detection.warnings)

    def test_to_dict_is_json_serialisable(self, staging_root):
        payload = detect_input(staging_root).to_dict()
        assert payload["kind"] == "eln_staging"
        assert payload["counts"]["documents"] == 2
        assert json.loads(json.dumps(payload))["kind"] == "eln_staging"

    def test_verbose_rendering_includes_counts(self, staging_root):
        text = format_detection(detect_input(staging_root), verbose=True)
        assert "Details:" in text
        assert "condition_lines: 2" in text
        assert "attachments_missing: 1" in text

    def test_eln_staging_is_a_declared_kind(self):
        assert "eln_staging" in INPUT_KINDS

    def test_profile_pattern_is_mentioned_in_details(self, tmp_path):
        root = _make_staging_root(tmp_path / "staging")
        detection = detect_input(root, profile=_CustomPatternProfile())
        assert detection.kind == "eln_staging"
        assert any("Experiment pattern (profile): ^EXP(\\d+)" in d for d in detection.details)

    def test_staging_wins_over_a_broad_experiment_pattern(self, tmp_path):
        """A broad pattern matching the payload folders must not yield ``mixed``."""
        root = _make_staging_root(tmp_path / "staging")
        detection = detect_input(root, experiment_pattern=r"^([A-Za-z]*\d+)")
        assert detection.kind == "eln_staging"

    def test_ordinary_folder_with_unrelated_json_is_not_staging(self, tmp_path):
        folder = tmp_path / "E1_alpha"
        folder.mkdir()
        (folder / "data.csv").write_text("x", encoding="utf-8")
        (tmp_path / "E1_alpha.eln.json").write_text(
            json.dumps({"unrelated": True}), encoding="utf-8"
        )
        detection = detect_input(tmp_path)
        assert detection.kind == "experiment_folders"

    def test_eln_archive_is_not_staging(self, eln_archive):
        """A raw ResearchSpace export (no sidecars) keeps its own kind."""
        assert detect_input(eln_archive).kind == "researchspace_eln"


class TestExperimentPatternOverride:
    """The GUI field / CLI ``--experiment-pattern`` override detection."""

    def test_override_selects_folders_outside_the_default(self, tmp_path):
        (tmp_path / "EXP1_alpha").mkdir()
        (tmp_path / "EXP1_alpha" / "data.csv").write_text("x", encoding="utf-8")

        assert detect_input(tmp_path).kind == "unknown"
        detection = detect_input(tmp_path, experiment_pattern=r"^EXP(\d+)")
        assert detection.kind == "experiment_folders"
        assert detection.counts["experiment_folders"] == 1

    def test_invalid_override_warns_and_falls_back(self, experiment_root):
        detection = detect_input(experiment_root, experiment_pattern="[")
        assert detection.kind == "experiment_folders"
        assert any("not a valid regular expression" in w for w in detection.warnings)


class TestDegenerateInputs:
    def test_empty_folder(self, tmp_path):
        detection = detect_input(tmp_path / "empty")
        assert detection.kind == "not_found"

        empty = tmp_path / "empty"
        empty.mkdir()
        detection = detect_input(empty)
        assert detection.kind == "empty"

    def test_unknown_folder(self, tmp_path):
        (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
        detection = detect_input(tmp_path)
        assert detection.kind == "unknown"
        assert detection.warnings

    def test_not_found(self, tmp_path):
        detection = detect_input(tmp_path / "does-not-exist")
        assert detection.kind == "not_found"
        assert detection.warnings
        assert detection.counts == {}

    def test_file_path_is_not_found(self, tmp_path):
        target = tmp_path / "a.txt"
        target.write_text("x", encoding="utf-8")
        assert detect_input(target).kind == "not_found"

    def test_empty_string(self):
        assert detect_input("").kind == "not_found"

    def test_mixed(self, tmp_path):
        (tmp_path / "E1_alpha").mkdir()
        (tmp_path / "E1_alpha" / "data.csv").write_text("x", encoding="utf-8")
        (tmp_path / "investigation.json").write_text(json.dumps({"studies": []}), encoding="utf-8")
        detection = detect_input(tmp_path)
        assert detection.kind == "mixed"
        assert detection.warnings


# ---------------------------------------------------------------------------
# Rendering / serialisation
# ---------------------------------------------------------------------------


class TestFormatting:
    def test_non_verbose_omits_details(self, experiment_root):
        detection = detect_input(experiment_root)
        text = format_detection(detection)
        assert detection.message in text
        assert "Details:" not in text
        assert "Counts:" not in text

    def test_verbose_includes_details_and_counts(self, experiment_root):
        detection = detect_input(experiment_root)
        text = format_detection(detection, verbose=True)
        assert "Details:" in text
        assert "Counts:" in text
        assert "experiment_folders: 3" in text

    def test_to_dict_is_json_serialisable(self, eln_archive):
        detection = detect_input(eln_archive)
        payload = detection.to_dict()
        assert isinstance(payload["path"], str)
        assert payload["kind"] == "researchspace_eln"
        assert payload["counts"]["documents"] == 3
        assert json.loads(json.dumps(payload))["kind"] == "researchspace_eln"

    def test_input_kinds_are_declared(self):
        assert "researchspace_eln" in INPUT_KINDS
        assert "experiment_folders" in INPUT_KINDS
        assert "not_found" in INPUT_KINDS
