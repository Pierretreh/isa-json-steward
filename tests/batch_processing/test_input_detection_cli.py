"""CLI reporting tests for the generic input detector.

Covers the batch CLI ``--detect-only`` / ``--json`` modes and the concise
detection line printed at normal startup, plus the ELN archive CLI's
pre-materialization detection summary.  All fixtures are neutral and local.
"""

import json

import pytest

from utils.batch.batch_processor import main

pytestmark = pytest.mark.unit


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


@pytest.fixture
def eln_archive(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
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


@pytest.fixture
def experiment_root(tmp_path):
    root = tmp_path / "experiments"
    (root / "E1_alpha").mkdir(parents=True)
    (root / "E1_alpha" / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "E2_beta").mkdir()
    (root / "E2_beta" / "image.png").write_text("x", encoding="utf-8")
    return root


@pytest.fixture
def staging_root(tmp_path):
    """A two-document materialized ELN staging root (folders + sidecars)."""
    root = tmp_path / "staging"
    root.mkdir()

    for name, doc_id in (("1001_alpha-run", "1001"), ("1002_beta-run", "1002")):
        (root / name).mkdir()
        (root / f"{name}.eln.json").write_text(
            json.dumps(
                {
                    "schema": "example/eln-sidecar/1",
                    "docId": doc_id,
                    "conditions": [{"well": "1"}],
                    "images": [],
                    "attachment_records": [{"fileName": "data.csv", "present": True}],
                    "missing_binaries": [],
                }
            ),
            encoding="utf-8",
        )
    return root


class TestBatchCliDetection:
    def test_detect_only_json(self, eln_archive, capsys):
        exit_code = main(["--data-root", str(eln_archive), "--detect-only", "--json"])

        payload = json.loads(capsys.readouterr().out)
        assert exit_code == 0
        assert payload["kind"] == "researchspace_eln"
        assert payload["counts"]["documents"] == 2
        assert payload["counts"]["attachments"] == 2
        assert payload["counts"]["attachments_missing"] == 1
        assert payload["counts"]["inline_images"] == 1
        assert payload["counts"]["empty_records"] == 1

    def test_detect_only_text(self, eln_archive, capsys):
        exit_code = main(["--data-root", str(eln_archive), "--detect-only"])

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "ResearchSpace ELN archive" in out
        assert "Details:" in out
        assert "Counts:" in out

    def test_detect_only_without_profile(self, experiment_root, capsys):
        """The detector uses neutral defaults when no profile is available."""
        exit_code = main(["--data-root", str(experiment_root), "--detect-only", "--json"])

        payload = json.loads(capsys.readouterr().out)
        assert exit_code == 0
        assert payload["kind"] == "experiment_folders"
        assert payload["counts"]["experiment_folders"] == 2

    def test_normal_startup_prints_detection_line(self, experiment_root, tmp_path, capsys):
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(experiment_root),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
            ]
        )

        out = capsys.readouterr().out
        assert exit_code == 0
        assert "Input detection:" in out
        assert "Experiment folders" in out

    def test_normal_eln_run_warns_to_materialize(self, eln_archive, tmp_path, capsys):
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(eln_archive),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
            ]
        )

        out = capsys.readouterr().out
        # The pipeline itself finds 0 experiment folders in an archive root
        # and reports failure; the detection contract is the warning line.
        assert exit_code in (0, 1)
        assert "Input detection:" in out
        assert "ResearchSpace ELN archive" in out
        assert "materialize" in out.lower()

    def test_detect_only_reports_eln_staging(self, staging_root, capsys):
        exit_code = main(["--data-root", str(staging_root), "--detect-only", "--json"])

        payload = json.loads(capsys.readouterr().out)
        assert exit_code == 0
        assert payload["kind"] == "eln_staging"
        assert payload["counts"]["documents"] == 2
        assert payload["counts"]["condition_lines"] == 2

    def test_detect_only_honours_experiment_pattern_override(self, staging_root, capsys):
        exit_code = main(
            [
                "--data-root",
                str(staging_root),
                "--detect-only",
                "--json",
                "--experiment-pattern",
                r"^([A-Za-z]*\d+)",
            ]
        )

        payload = json.loads(capsys.readouterr().out)
        assert exit_code == 0
        # The broad pattern matches the payload folders, but staging wins.
        assert payload["kind"] == "eln_staging"

    def test_normal_staging_run_prints_hint(self, staging_root, tmp_path, capsys):
        output_dir = tmp_path / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(staging_root),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--experiment-pattern",
                r"^([A-Za-z]*\d+)",
            ]
        )

        out = capsys.readouterr().out
        assert "Materialized ELN staging" in out
        assert "HINT:" in out
        assert exit_code in (0, 1)

    def test_json_requires_detect_only(self, experiment_root, tmp_path, capsys):
        exit_code = main(
            [
                "--data-root",
                str(experiment_root),
                "--output-dir",
                str(tmp_path / "out"),
                "--json",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 2
        assert "--json requires --detect-only" in captured.err

    def test_output_dir_still_required_for_normal_run(self, experiment_root, capsys):
        exit_code = main(["--data-root", str(experiment_root)])

        captured = capsys.readouterr()
        assert exit_code == 1
        assert "--output-dir is required" in captured.err
