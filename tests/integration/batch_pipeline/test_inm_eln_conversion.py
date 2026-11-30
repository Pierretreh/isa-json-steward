"""Integration test: ELN staging fixture -> bare ISA-JSON study.

Covers the inv_inm contract end-to-end on a tiny synthetic fixture:
ELN title -> study title, ELN provenance comments + attachment ledger,
``studies/<id>/eln/`` record copy, one sample seed per condition line,
unit-bearing factor values, every factor declared, gapless ``#sample/N``
ids and no ``#workflow`` placeholder.
"""

import json
from pathlib import Path

import pytest

from utils.batch.batch_processor import BatchProcessor
from utils.config_loader import get_profile, set_profile

_PROFILE_DIR = Path(__file__).resolve().parent.parent.parent.parent / "domain-profile"


def _sidecar(
    doc_id: str,
    title: str,
    folder: str,
    conditions,
    record_xml: Path,
    attachments=None,
    missing=None,
) -> dict:
    return {
        "schema": "isa-inm/eln-document/1",
        "docId": doc_id,
        "studyId": f"study_INM{doc_id}",
        "title": title,
        "slug": folder.split("_", 1)[1],
        "folder": folder,
        "author": "Veronika.Vetyskova@leibniz-inm.de",
        "creationDate": "2026-03-10T14:05:43Z",
        "lastModifiedDate": "2026-03-13T10:16:13Z",
        "folderId": "21712",
        "folderName": "Expression and analysis for LL-PS",
        "plain_text": title,
        "conditions": conditions,
        "images": [],
        "attachment_records": attachments or [],
        "missing_binaries": missing or [],
        "record_xml": str(record_xml),
        "record_name": record_xml.name,
        "status": "ok",
    }


@pytest.fixture
def inm_staging(tmp_path: Path):
    """Build a two-record INM staging tree (+ sidecars)."""
    if not (_PROFILE_DIR / "config" / "factor_extraction_rules.json").is_file():
        pytest.skip("domain-profile not available")
    set_profile(str(_PROFILE_DIR))

    staging = tmp_path / "staging"
    staging.mkdir()

    record1 = tmp_path / "doc_Purified-019-test-1001.xml"
    record1.write_text("<archivalDocument docId='1001'/>", encoding="utf-8")
    folder1 = staging / "INM1001_Purified-019-condition-record"
    folder1.mkdir()
    (folder1 / "PastedImage_1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    conditions = [
        {
            "label": "E4 (1)",
            "text": "pVV024 40 uM + 32 uM Eylea + 2 uM PPEP1 + 10% gly",
            "well": "E4",
            "index": "1",
        },
        {
            "label": "F4 (2)",
            "text": "pVV024 20 uM - diluted to VH",
            "well": "F4",
            "index": "2",
        },
    ]
    attachments = [
        {
            "id": "1",
            "fileName": "analysis.xlsx",
            "name": "analysis.xlsx",
            "extension": "xlsx",
            "present": True,
        }
    ]
    (staging / "INM1001_Purified-019-condition-record.eln.json").write_text(
        json.dumps(_sidecar("1001", "Purified 019 condition record", folder1.name,
                            conditions, record1, attachments)),
        encoding="utf-8",
    )

    record2 = tmp_path / "doc_Purified-020-document-1002.xml"
    record2.write_text("<archivalDocument docId='1002'/>", encoding="utf-8")
    folder2 = staging / "INM1002_Purified-020-document-record"
    folder2.mkdir()
    (staging / "INM1002_Purified-020-document-record.eln.json").write_text(
        json.dumps(_sidecar("1002", "Purified 020 document record", folder2.name,
                            [], record2, [], ["missing.pptx"])),
        encoding="utf-8",
    )
    return staging


@pytest.mark.integration
@pytest.mark.batch_pipeline
class TestInmElnConversion:
    def test_eln_contract_end_to_end(self, inm_staging: Path, tmp_path: Path):
        output = tmp_path / "out"
        processor = BatchProcessor(
            investigation_id="inv_inm",
            templates_root=str(get_profile().get_templates_root() / "assay_templates"),
            investigation_title="BILLARD Project - INM Partner Data Investigation",
            investigation_description="Synthetic INM ELN integration fixture.",
            investigation_partner="INM - Leibniz-Institut für Neue Materialien",
            experiment_pattern=r"^(INM\d+)",
        )
        result = processor.process_batch(
            data_root=str(inm_staging),
            output_dir=str(output),
            skip_conversion=True,
            skip_validation=True,
            folder_names=["INM1001", "INM1002"],
        )

        assert result.errors == []
        assert result.total_experiments == 2
        assert set(result.selected_folders) == {
            "INM1001_Purified-019-condition-record",
            "INM1002_Purified-020-document-record",
        }

        studies = output / "inv_inm" / "studies"
        study1 = json.loads((studies / "study_INM1001" / "study.json").read_text(encoding="utf-8"))
        study2 = json.loads((studies / "study_INM1002" / "study.json").read_text(encoding="utf-8"))

        assert study1["title"] == "Purified 019 condition record"
        assert study2["title"] == "Purified 020 document record"

        comments = {c["name"]: c["value"] for c in study1["comments"]}
        assert comments["RSpace docId"] == "1001"
        assert comments["ELN author"] == "Veronika.Vetyskova@leibniz-inm.de"
        assert "Attachments" in " ".join(comments)
        assert comments["ELN condition lines"] == "2"

        # One sample per condition line (not the document-level fallback).
        sample_ids = [s["@id"] for s in study1["materials"]["samples"]]
        assert sample_ids == ["#sample/1", "#sample/2"]

        # Document-level fallback for a record without a plate map.
        assert [s["@id"] for s in study2["materials"]["samples"]] == ["#sample/1"]

        # Unit-bearing concentration factorValues.
        first = study1["materials"]["samples"][0]
        concentration = next(
            fv
            for fv in first["factorValues"]
            if (fv["category"]["@id"].rsplit("/", 1)[-1]) == "protein_concentration"
        )
        assert concentration["value"]["annotationValue"] == "40"
        assert concentration["value"]["unit"]["termAccession"].endswith("UO_0000026")

        # Every referenced factor is declared; no workflow placeholder id.
        referenced = {
            fv["category"]["@id"]
            for sample in study1["materials"]["samples"]
            for fv in sample.get("factorValues", [])
        }
        declared = {factor["@id"] for factor in study1["studyFactors"]}
        assert referenced <= declared
        assert not any(
            "#workflow" in str(proc.get("@id", ""))
            for proc in study1["processSequence"]
        )

        # ELN record copy lives in studies/<id>/eln/, not in files/ or dataFiles.
        assert (studies / "study_INM1001" / "eln" / record1_name()).is_file()
        data_files = [
            df
            for assay in study1["assays"]
            for df in assay.get("dataFiles", [])
        ]
        assert [df["name"] for df in data_files] == ["PastedImage_1.png"]
        assert (studies / "study_INM1001" / "files" / "original" / "PastedImage_1.png").is_file()

        # Partner label reaches the investigation comments.
        investigation = json.loads(
            (output / "inv_inm" / "inv_inm.json").read_text(encoding="utf-8")
        )
        inv_comments = {c["name"]: c["value"] for c in investigation["comments"]}
        assert inv_comments["Partner"] == "INM - Leibniz-Institut für Neue Materialien"


def record1_name() -> str:
    """Return the fixture ELN record file name."""
    return "doc_Purified-019-test-1001.xml"
