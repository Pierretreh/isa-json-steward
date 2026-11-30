"""Group-7 INM generator fixes (FRAP PEG series).

Covers the shared fixes discovered by the Group-7 deep evaluation:

* S5 — the ``Treatments detected`` comment lists the whole protein panel,
* S3 — the PPEP1 sign is an arm-level modifier, never a document-wide absence,
* S4 — the FRAP series routes its ``pptx``/``xlsx`` to ONE ``frap`` assay and
  no separate ``autofluorescence`` assay is emitted,
* S6 — the record-level temperature/time reaches every arm (both written
  orders: ``37 °C, 1 hour`` and ``60 minutes at 37 °C``),
* S7 — ``precleaved`` / ``cleavage`` are extracted and the aggregation
  observation is preserved as a study comment,
* S8 — the German percentage words (``proc``) and the ``PEG8000`` grade are
  honoured,
* S2 — the stock concentrations never become arm doses,
* S1 — the arm count is the stated protein × dose × PEG × ±PPEP1 cross-product.

Builds synthetic staging folders + sibling ``.eln.json`` sidecars and runs
``ISAJsonGenerator.generate_study`` — no real dataset required.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_archive import extract_conditions
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.config_loader import get_profile, set_profile

_PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / "domain-profile"


@pytest.fixture
def profile():
    if not (_PROFILE_DIR / "config" / "factor_extraction_rules.json").is_file():
        pytest.skip("domain-profile not available")
    return set_profile(str(_PROFILE_DIR))


def _values(study, name):
    out = set()
    for sample in study.materials["samples"]:
        for fv in sample.get("factorValues") or []:
            if (fv.get("category") or {}).get("@id", "").endswith("/" + name):
                out.add(str((fv.get("value") or {}).get("annotationValue")))
    return out


def _comment(study, name):
    for comment in study.comments:
        if comment.get("name") == name:
            return comment.get("value")
    return None


def _measurement_types(study):
    return [
        (assay.measurement_type or {}).get("annotationValue", "")
        for assay in study.assays
    ]


def _make_study(
    tmp_path: Path,
    title: str,
    plain_text: str,
    attachments=None,
    doc_id: str = "120155",
    folder_slug: str = "Group7",
):
    html = "".join(f"<p>{line}</p>" for line in plain_text.splitlines() if line)
    folder = tmp_path / f"INM{doc_id}_{folder_slug}"
    folder.mkdir()
    records = []
    if attachments:
        att_dir = folder / "attachments"
        att_dir.mkdir()
        for name in attachments:
            (att_dir / name).write_bytes(b"PK\x03\x04")
            records.append(
                {
                    "present": True,
                    "copied": True,
                    "fileName": name,
                    "name": name,
                    "extension": Path(name).suffix.lstrip("."),
                }
            )
    sidecar = {
        "schema": "isa-inm/eln-document/1",
        "docId": doc_id,
        "studyId": f"study_INM{doc_id}",
        "title": title,
        "slug": folder_slug,
        "folder": f"INM{doc_id}_{folder_slug}",
        "author": "test@example.com",
        "creationDate": "2026-01-01T00:00:00Z",
        "lastModifiedDate": "2026-01-01T00:00:00Z",
        "folderId": "1",
        "folderName": "notebook",
        "plain_text": plain_text,
        "conditions": extract_conditions(html, title=title),
        "conditions_dropped": [],
        "attachment_records": records,
        "missing_binaries": [],
        "record_name": "doc.xml",
    }
    (tmp_path / f"INM{doc_id}_{folder_slug}.eln.json").write_text(
        json.dumps(sidecar), encoding="utf-8"
    )
    gen = ISAJsonGenerator(
        str(get_profile().get_templates_root() / "assay_templates")
    )
    return gen.generate_study(folder, "inv_inm", f"study_INM{doc_id}")


TEXT_120155 = (
    "221026.docx\n"
    "2201026.pptx\n"
    "2201026.xlsx\n"
    "22.10.2026\n"
    "For the cell Glue project, we have decided to try the pVV018 and pVV022 "
    "in presence of PEG in order to try FRAP on the protein itself.\n"
    "Based on my previous results in presence of PEG and pVV024 the optimal "
    "condition 4 uM and 1 uM protein was 5% PEG or 10% PEG.\n"
    "PEG stock solution was 50%.\n"
    "Also try +/- PPEP1\n"
    "4 uM pVV018 + 5% PEG + PPEP1\n"
    "4 uM pVV018 + 5% PEG - PPEP1\n"
    "1 uM pVV018 + 10% PEG + PPEP1\n"
    "1 uM pVV018 + 10% PEG - PPEP1\n"
    "4 uM pVV022 + 5% PEG + PPEP1\n"
    "4 uM pVV022 + 5% PEG - PPEP1\n"
    "1 uM pVV022 + 10% PEG + PPEP1\n"
    "1 uM pVV022 + 10% PEG - PPEP1\n"
    "37\u00b0C, 1 hour incubation.\n"
    "20 ul of the mixture\n"
    "Concentrations\n"
    "pVV018 60 uM = 5.2 mg/ml\n"
    "pVV022 541 uM = 65.7 mg/ml (stock solution 6.6 mg/ml)\n"
    "PPEP1 = 54 uM = 1.3 mg/ml (stock solution 0.13 mg/ml)\n"
    "PEG 50%"
)

TEXT_120317 = (
    "28.10.2026\n"
    "For the cell Glue project, we have decided to try the pVV018 and pVV022 "
    "in presence of PEG in order to distinguish between pVV018 and pVV022.\n"
    "PEG 8000 stock solution was 50%.\n"
    "+ and - PPEP1\n"
    "37\u00b0C, 1 hour incubation.\n"
    "Concentrations\n"
    "pVV018 60 uM = 5.2 mg/ml\n"
    "pVV022 541 uM = use 100 uM stock solution\n"
    "PPEP1 = 54 uM\n"
    "PEG 50%\n"
    "try 10 proc, 5 proc and 2.5 proc\n"
    "This time we tried to precleaved the protein for an hour and then add "
    "the PEG. In the end the sample was even more aggregated.\n"
    "281026.docx\n"
    "281026.pptx\n"
    "281026.xlsx"
)

TEXT_120376 = (
    "30.10.2026\n"
    "For the cell Glue project, we have decided to try the pVV018 and pVV022 "
    "in presence of PEG.\n"
    "PEG 8000 stock solution was 50%.\n"
    "+ and - PPEP1\n"
    "Since we just want to prove that pVV022 creates condensates in presence "
    "of PEG I would like to use 7.5 uM protein\n"
    "37\u00b0C, 1 hour incubation with PEG.\n"
    "Concentrations\n"
    "pVV018 60 uM = 5.2 mg/ml\n"
    "pVV022 541 uM = use 100 uM stock solution\n"
    "PPEP1 = 54 uM (10 times dil)\n"
    "PEG 50%\n"
    "try 10 proc, 5 proc PEG\n"
    "291026.docx\n"
    "291026.pptx\n"
    "291026.xlsx"
)

TEXT_122150 = (
    "20.11.2026\n"
    "pVV018 and pVV022 analysed at 40 uM and 20 uM, concentration in presence "
    "of 5% or 10% PEG with and without PPEP 1\n"
    "60 minutes at 37\u00b0C in order to activate to protease\n"
    "201126.pptx\n"
    "201126.xlsx\n"
    "the 40 and 20 uM was a lot... so try 4 uM\n"
    "201126 - 4 uM.pptx"
)


class TestFrapSeriesArms:
    def test_enumerated_series_has_eight_arms(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV018 and pVV022 + PEG for FRAP",
            TEXT_120155,
            attachments=["221026.docx", "2201026.pptx", "2201026.xlsx"],
        )
        assert len(study.materials["samples"]) == 8
        assert _values(study, "protein_concentration") == {"4", "1"}
        assert _values(study, "excipient_concentration") == {"5", "10"}
        assert _values(study, "excipient") == {"PEG"}
        # S2: stock values are never arm doses.
        assert "60" not in _values(study, "protein_concentration")
        assert "541" not in _values(study, "protein_concentration")
        assert _values(study, "ppep1_concentration") == set()
        # S3: the sign is arm-level (both signs, never a document-wide absence).
        assert _values(study, "modifier") == {"PPEP1 present", "ohne PPEP1"}
        # S1: no dilution axis exists for this record.
        assert _values(study, "dilution_ratio") == set()

    def test_proc_series_has_twelve_arms_with_grade(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV022 and pVV018 with PEG cell glue project",
            TEXT_120317,
            attachments=["281026.docx", "281026.pptx", "281026.xlsx"],
            doc_id="120317",
        )
        assert len(study.materials["samples"]) == 12
        assert _values(study, "protein_concentration") == {"60", "100"}
        assert _values(study, "excipient_concentration") == {"10", "5", "2.5"}
        assert _values(study, "excipient") == {"PEG8000"}
        assert _values(study, "modifier") == {
            "PPEP1 present",
            "ohne PPEP1",
            "precleaved",
        }
        assert "cleavage" in _values(study, "process_step")
        assert _comment(study, "Pre-cleavage observation")
        assert "54" not in _values(study, "ppep1_concentration")

    def test_seven_point_five_um_series_has_eight_arms(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV018 and pVV022 7.5 uM",
            TEXT_120376,
            attachments=["291026.docx", "291026.pptx", "291026.xlsx"],
            doc_id="120376",
        )
        assert len(study.materials["samples"]) == 8
        assert _values(study, "protein_concentration") == {"7.5"}
        assert _values(study, "excipient") == {"PEG8000"}

    def test_dose_x_peg_series_has_sixteen_arms(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV022 and pVV018 dilution series in 5% and 10% PEG",
            TEXT_122150,
            attachments=["201126.pptx", "201126.xlsx", "201126 - 4 uM.pptx"],
            doc_id="122150",
        )
        assert len(study.materials["samples"]) == 16
        assert _values(study, "protein_concentration") == {"40", "20"}
        assert _values(study, "excipient_concentration") == {"5", "10"}
        assert _values(study, "dilution_ratio") == set()
        assert _comment(study, "Follow-up dose documented")


class TestFrapAssayRouting:
    def test_series_routes_to_one_frap_assay(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV022 and pVV018 with PEG cell glue project",
            TEXT_120317,
            attachments=["281026.docx", "281026.pptx", "281026.xlsx"],
            doc_id="120317",
        )
        measurement_types = _measurement_types(study)
        assert any("photobleaching" in item for item in measurement_types)
        # S4: the workbook is FRAP evidence, not a separate fluorescence assay.
        assert "fluorescence measurement" not in measurement_types
        assert "autofluorescence assay" not in measurement_types
        # The deck + workbook live in the FRAP assay; the docx is documentation.
        frap = next(
            assay
            for assay in study.assays
            if "photobleaching"
            in (assay.measurement_type or {}).get("annotationValue", "")
        )
        assert len(frap.data_files) == 2
        documentation = [
            assay
            for assay in study.assays
            if (assay.measurement_type or {}).get("annotationValue") == "documentation"
        ]
        assert documentation and len(documentation[0].data_files) == 1

    def test_fluorescence_template_is_not_autofluorescence(self):
        template = json.loads(
            (_PROFILE_DIR / "templates" / "assay_templates" / "fluorescence_assay.json")
            .read_text(encoding="utf-8")
        )
        assert template["measurementType"]["annotationValue"] == "fluorescence measurement"


class TestTreatmentComment:
    def test_comment_lists_both_proteins(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV018 and pVV022 + PEG for FRAP",
            TEXT_120155,
            attachments=["221026.docx", "2201026.pptx", "2201026.xlsx"],
        )
        treatments = _comment(study, "Treatments detected")
        assert "pVV018" in treatments and "pVV022" in treatments
        # Deterministic (sorted) order: the panel originates from a set, so an
        # unsorted join flipped between reconversion runs (34554).
        assert treatments == "pVV018, pVV022"
        variants = _comment(study, "Protein variants detected")
        assert "pVV018" in variants and "pVV022" in variants


class TestRecordIncubation:
    def test_temperature_first_reaches_every_arm(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV018 and pVV022 + PEG for FRAP",
            TEXT_120155,
            attachments=["221026.docx", "2201026.pptx", "2201026.xlsx"],
        )
        assert _values(study, "incubation_temperature") == {"37°C"}
        assert _values(study, "incubation_time") == {"1h"}

    def test_time_first_reaches_every_arm(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "pVV022 and pVV018 dilution series in 5% and 10% PEG",
            TEXT_122150,
            attachments=["201126.pptx", "201126.xlsx", "201126 - 4 uM.pptx"],
            doc_id="122150",
        )
        assert _values(study, "incubation_temperature") == {"37°C"}
        assert _values(study, "incubation_time") == {"60min"}
