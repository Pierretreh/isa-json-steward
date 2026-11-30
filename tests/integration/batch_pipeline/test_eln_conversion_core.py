"""End-to-end (neutral) ELN archive -> profile -> ISA-JSON conversion.

Materializes the committed synthetic neutral archive with the neutral
fixture profile, runs the batch pipeline and verifies the generic ELN
contract: study titles from the sidecar, provenance comments + attachment
ledger, ELN record copies under ``eln/``, one sample seed per condition
line, unit-bearing factor values, every referenced factor declared, and the
investigation partner comment.  No external profile or real dataset.
"""

import json
from pathlib import Path

import pytest

from utils.batch.batch_processor import BatchProcessor
from utils.batch.eln_archive import load_archive, materialize
from utils.config_loader import get_profile

pytestmark = [pytest.mark.integration, pytest.mark.batch_pipeline]


@pytest.fixture
def staging(neutral_profile, neutral_archive, tmp_path):
    """Materialize the neutral archive into a staging tree."""
    staging_dir = tmp_path / "staging"
    materialize(load_archive(neutral_archive), staging_dir)
    return staging_dir


def _studies_by_title(output: Path):
    studies = {}
    for path in output.glob("*/studies/*/study.json"):
        study = json.loads(path.read_text(encoding="utf-8"))
        studies[study["title"]] = (path.parent, study)
    return studies


class TestNeutralElnConversion:
    def test_eln_contract_end_to_end(self, staging, tmp_path):
        output = tmp_path / "out"
        processor = BatchProcessor(
            investigation_id="inv_neutral",
            templates_root=str(get_profile().get_templates_root() / "assay_templates"),
            investigation_title="Neutral Profile - ELN Conversion",
            investigation_description="Synthetic neutral ELN integration fixture.",
            investigation_partner="Neutral Partner",
            experiment_pattern=r"^([A-Z]+\d+)",
        )
        result = processor.process_batch(
            data_root=str(staging),
            output_dir=str(output),
            skip_conversion=True,
            skip_validation=True,
        )

        assert result.errors == []
        assert result.total_experiments == 3
        assert result.successful_experiments == 3

        studies = _studies_by_title(output)
        assert {"Measurement run", "Documentation note", "Series run"} <= set(studies)

        study_dir, study = studies["Measurement run"]
        comments = {comment["name"]: comment["value"] for comment in study["comments"]}
        assert comments["RSpace docId"] == "2001"
        assert comments["ELN author"] == "analyst@example.org"
        assert "Attachments" in " ".join(comments)
        assert comments["ELN condition lines"] == "2"

        sample_ids = [sample["@id"] for sample in study["materials"]["samples"]]
        assert sample_ids == ["#sample/1", "#sample/2"]

        first = study["materials"]["samples"][0]
        concentration = next(
            factor_value
            for factor_value in first["factorValues"]
            if factor_value["category"]["@id"].rsplit("/", 1)[-1] == "concentration"
        )
        assert concentration["value"]["annotationValue"] == "10"
        assert concentration["value"]["unit"]["termAccession"].endswith("UO_0000026")

        referenced = {
            factor_value["category"]["@id"]
            for sample in study["materials"]["samples"]
            for factor_value in sample.get("factorValues", [])
        }
        declared = {factor["@id"] for factor in study["studyFactors"]}
        assert referenced <= declared
        assert not any(
            "#workflow" in str(process.get("@id", "")) for process in study["processSequence"]
        )

        # The ELN record copy lives in studies/<id>/eln/, not in dataFiles.
        eln_copies = list((study_dir / "eln").glob("doc_*.xml"))
        assert eln_copies
        assert eln_copies[0].name == "doc_Measurement-run-2001.xml"

        data_file_names = {
            data_file["name"]
            for assay in study["assays"]
            for data_file in assay.get("dataFiles", [])
        }
        assert "PastedImage_1.png" in data_file_names
        assert "attachments/analysis.xlsx" in data_file_names

        investigation = json.loads(
            (output / "inv_neutral" / "inv_neutral.json").read_text(encoding="utf-8")
        )
        investigation_comments = {
            comment["name"]: comment["value"] for comment in investigation["comments"]
        }
        assert investigation_comments["Partner"] == "Neutral Partner"

    def test_note_only_record_gets_a_documentation_assay(self, staging, tmp_path):
        output = tmp_path / "out"
        processor = BatchProcessor(
            investigation_id="inv_neutral",
            templates_root=str(get_profile().get_templates_root() / "assay_templates"),
            investigation_title="Neutral Profile - ELN Conversion",
            investigation_description="Synthetic neutral ELN integration fixture.",
            experiment_pattern=r"^([A-Z]+\d+)",
        )
        processor.process_batch(
            data_root=str(staging),
            output_dir=str(output),
            skip_conversion=True,
            skip_validation=True,
        )
        studies = _studies_by_title(output)
        _directory, study = studies["Documentation note"]
        assert {assay["@id"].rsplit("_", 1)[-1] for assay in study["assays"]} == {"documentation"}
        for sample in study["materials"]["samples"]:
            assert not sample.get("factorValues")
