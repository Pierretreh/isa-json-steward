"""Group-5 INM generator fixes (agent-ratio gating, presence modifiers,
prose controls, excipient grades, construct fallback, dangling dataFiles,
RT incubations).

Builds synthetic staging folders + sibling ``.eln.json`` sidecars and runs
``ISAJsonGenerator.generate_study`` — no real dataset required.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_archive import extract_conditions
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.batch.validator import DataFileValidator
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


def _make_study(
    tmp_path: Path,
    html,
    title: str,
    plain_text: str,
    doc_id: str = "99981",
    folder_slug: str = "Group5",
):
    if html is None:
        html = "".join(f"<p>{line}</p>" for line in plain_text.splitlines() if line)
    folder = tmp_path / f"INM{doc_id}_{folder_slug}"
    folder.mkdir()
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
        "attachment_records": [],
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


class TestAgentPresenceGating:
    """B8/B9: explicit doses win; absence/presence never synthesises a dose."""

    def test_eylea_absent_arm_has_no_concentration(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>A1 (1) pVV019 350 uM Eylea absent PPEP1 present 1:10</p>",
            "Purified pVV019 up to 350 uM",
            "Eylea 40 mg/ml = 348 uM\nPPEP1 52 uM\n",
            doc_id="99982",
        )
        assert _values(study, "eylea_concentration") == set()
        assert _values(study, "ppep1_concentration") == set()
        assert "ohne Eylea" in _values(study, "modifier")
        assert "PPEP1 present" in _values(study, "modifier")
        assert _values(study, "treatment") == {"pVV019"}

    def test_presence_marker_blocks_stock_fan_out(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>A1 (1) pVV019 20 uM Eylea present PPEP1 present 1:10</p>",
            "Purified pVV019 20 uM",
            "Eylea 40 mg/ml = 348 uM\nPPEP1 1.5 mg/ml = 62 uM\n",
            doc_id="99983",
        )
        assert _values(study, "eylea_concentration") == set()
        assert _values(study, "ppep1_concentration") == set()
        assert {"Eylea present", "PPEP1 present"} <= _values(study, "modifier")

    def test_explicit_arm_dose_wins(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>A1 (1) pVV019 350 uM 78 uM Eylea 18 uM PPEP1 1:10</p>",
            "Purified pVV019 350 uM",
            "Eylea 40 mg/ml = 348 uM\nPPEP1 52 uM\n",
            doc_id="99984",
        )
        assert _values(study, "eylea_concentration") == {"78"}
        assert _values(study, "ppep1_concentration") == {"18"}


class TestProseControls:
    """B10: prose lysate controls become typed control samples."""

    TEXT = (
        "Purified 5% PEG, 4,0.5 uM pVV019\n"
        "Protein (4 uM and 0.5 uM) was mixed with aflibercept as well as "
        "PPEP1 in presence of 5% PEG8000.\n"
        "After an hour at 37 \u00b0C protein mixture was diluted into vitreous "
        "humor buffer in 1:1, 1:5, 1:10 and 1:20.\n"
        "As a control was used lysate of pVV023 (10 ul + 1 ul PPEP1) and "
        "pVV006 (10 ul + 1 ul PPEP1)\n"
    )

    def test_controls_are_typed_samples(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 5% PEG, 4,0.5 uM pVV019",
            self.TEXT,
            doc_id="99985",
        )
        samples = study.materials["samples"]
        assert len(samples) == 10
        controls = {}
        for sample in samples:
            for fv in sample.get("factorValues") or []:
                if fv["category"]["@id"].endswith("/control_type"):
                    treatment = next(
                        fv2["value"]["annotationValue"]
                        for fv2 in sample["factorValues"]
                        if fv2["category"]["@id"].endswith("/treatment")
                    )
                    controls[treatment] = fv["value"]["annotationValue"]
        assert controls == {
            "pVV023": "positive control",
            "pVV006": "negative control",
        }


class TestExcipientGradesAndDoses:
    """B11: PEG8000 / HPMC doses land on the right samples."""

    def test_peg8000_and_hypromellose_doses(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>A1 (1) pVV019 20 uM PEG8000 5% 1:10</p>"
            "<p>A2 (2) pVV019 20 uM hypromellose 0.75% 1:10</p>"
            "<p>A3 (3) pVV019 20 uM hypromellose 0.5% 1:10</p>",
            "Purified pVV019 PEG8000 hypromellose pharmacy",
            "Protein (20 uM) was mixed with aflibercept as well as PPEP1.\n",
            doc_id="99986",
        )
        assert "PEG8000" in _values(study, "excipient")
        assert {"5", "0.75", "0.5"} <= _values(study, "excipient_concentration")


class TestConstructFallback:
    """B12: a named construct is never "unassigned"."""

    def test_construct_from_prose(self):
        assert (
            ISAJsonGenerator._eln_construct_fallback(
                {"eln": {"title": "Purified 019", "plain_text": "pVV019 20 uM"}}
            )
            == "pVV019"
        )
        assert (
            ISAJsonGenerator._eln_construct_fallback(
                {"eln": {"title": "Untitled", "plain_text": "no construct here"}}
            )
            == ""
        )

    def test_construct_from_zero_padded_range_and_antibody(self):
        # 27515 is a results-only note: its construct panel is named only as
        # the range "018-060" plus "aflibercept" in the title.  That is a
        # known construct, never "unassigned construct".
        assert (
            ISAJsonGenerator._eln_construct_fallback(
                {
                    "eln": {
                        "title": "Results from analysis 018-060 vitreous buffer + aflibercept",
                        "plain_text": "Heatmaps.pptx\nProtein concentration.docx",
                    }
                }
            )
            == "pVV018\u2013pVV060 + Aflibercept"
        )
        # A date or an ordinary prose range is not a construct range.
        assert (
            ISAJsonGenerator._eln_construct_fallback(
                {"eln": {"title": "Analysis 2025-10-07", "plain_text": "40-53 samples"}}
            )
            == ""
        )

    def test_source_construct_is_never_unassigned(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>A1 (1) pVV019 20 uM 1:10</p>",
            "Purified pVV019 test",
            "pVV019 20 uM was measured\n",
            doc_id="99987",
        )
        construct = [
            ch["value"]["annotationValue"]
            for ch in study.materials["sources"][0]["characteristics"]
            if ch["category"]["@id"].endswith("/construct")
        ]
        assert construct and construct[0] != "unassigned construct"


class TestRtIncubation:
    """B6: a room-temperature incubation is captured (112905)."""

    def test_rt_15_minutes(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>A1 (1) pVV019 480 uM 320 uM Eylea PPEP1 absent PEG8000 5% 1:10</p>",
            "Purified pVV019 480 uM Eylea HD",
            "Leave it at RT for 15 minutes.\nAfterwards it will be diluted "
            "into VH buffer.\n",
            doc_id="99988",
        )
        assert _values(study, "incubation_temperature") == {"RT"}
        assert _values(study, "incubation_time") == {"15min"}


class TestDanglingDataFiles:
    """B13/C: a dataFile must resolve inside its own study."""

    def _investigation(self, root: Path) -> Path:
        inv = root / "inv.json"
        inv.write_text(
            json.dumps({"studies": [{"identifier": "study_X"}]}), encoding="utf-8"
        )
        study_dir = root / "studies" / "study_X"
        (study_dir / "files" / "original" / "attachments").mkdir(parents=True)
        (study_dir / "study.json").write_text(
            json.dumps(
                {
                    "identifier": "study_X",
                    "assays": [
                        {"dataFiles": [{"name": "attachments/x.xlsx"}]}
                    ],
                }
            ),
            encoding="utf-8",
        )
        return inv

    def test_present_file_resolves(self, tmp_path):
        inv = self._investigation(tmp_path)
        target = tmp_path / "studies" / "study_X" / "files" / "original" / "attachments"
        (target / "x.xlsx").write_bytes(b"PK")
        result, _files = DataFileValidator().validate_files(str(inv))
        assert result.is_valid is True

    def test_missing_file_is_an_error_and_never_resolved_across_studies(
        self, tmp_path
    ):
        inv = self._investigation(tmp_path)
        # A same-named file in ANOTHER study must not satisfy the reference.
        other = tmp_path / "studies" / "study_Y" / "files" / "original" / "attachments"
        other.mkdir(parents=True)
        (other / "x.xlsx").write_bytes(b"PK")
        result, _files = DataFileValidator().validate_files(str(inv))
        assert result.is_valid is False
        assert any("missing files" in error for error in result.errors)
