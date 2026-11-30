"""Group-3 INM fixes (cardinality, derived doses, recipe, controls, audit).

Builds synthetic staging folders + sibling ``.eln.json`` sidecars and runs
``ISAJsonGenerator.generate_study`` — no real dataset required.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_archive import extract_conditions
from utils.batch.factor_rules import FactorRulesExtractor
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.config_loader import get_profile, set_profile

_PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / "domain-profile"


@pytest.fixture
def profile():
    if not (_PROFILE_DIR / "config" / "factor_extraction_rules.json").is_file():
        pytest.skip("domain-profile not available")
    return set_profile(str(_PROFILE_DIR))


@pytest.fixture
def rules(profile):
    return FactorRulesExtractor(get_profile().get_factor_extraction_rules())


def _values(study, name):
    out = set()
    for sample in study.materials["samples"]:
        for fv in sample.get("factorValues") or []:
            if (fv.get("category") or {}).get("@id", "").endswith("/" + name):
                out.add(str((fv.get("value") or {}).get("annotationValue")))
    return out


def _make_study(
    tmp_path: Path,
    html: str,
    title: str,
    plain_text: str,
    attachments=None,
    doc_id: str = "99990",
):
    folder = tmp_path / f"INM{doc_id}_Test"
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
        "slug": "Test",
        "folder": f"INM{doc_id}_Test",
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
    (tmp_path / f"INM{doc_id}_Test.eln.json").write_text(
        json.dumps(sidecar), encoding="utf-8"
    )
    gen = ISAJsonGenerator(
        str(get_profile().get_templates_root() / "assay_templates")
    )
    return gen.generate_study(folder, "inv_inm", f"study_INM{doc_id}")


class TestCardinality:
    def test_excipient_and_dilution_do_not_expand(self, rules):
        result = rules.extract(
            "INM36393_Purified-and-concentrated-024-optimal-condition",
            [],
            None,
            text=(
                "pVV024 40 uM + 32 uM Eylea + 2 uM PPEP1 + 10% PEG "
                "\u2013 diluted after cleavage to VH 1:2"
            ),
        )
        assert result is not None
        values, combos = result
        assert values["dilution_ratio"] == {"1:2"}
        assert "PEG" in values["excipient"]
        # Group-4 defect S9: the VH dilution buffer is a DILUENT, never a
        # second excipient on the same sample.
        assert "VH buffer" not in values["excipient"]
        # expand:false — one combination, no .1/.2 doubles (defect S1).
        assert len(combos) == 1

    def test_prose_protein_series_times_dilution_is_twelve(self):
        html = (
            "<p>I would like to make a dilution series of 20 uM pVV024 to find "
            "optimal buffer conditions with PEG8000. (20uM, 4uM and 1uM)</p>"
            "<p>also, no PPEP1</p>"
            "<p>After addition of the PEG make a dilution series to VH buffer</p>"
            "<p>1:5, 1:10, 1:20, 1:80</p>"
        )
        conditions = extract_conditions(
            html, title="Purified and concentrated 024 optimal conditions part 5"
        )
        assert len(conditions) == 12
        texts = " ".join(c["text"] for c in conditions)
        assert "20 uM" in texts and "4 uM" in texts and "1 uM" in texts
        # Group-5: the absence is carried as the ``PPEP1 absent`` marker the
        # generator translates to the ``ohne PPEP1`` modifier (the marker
        # cannot trip the profile's "without PPEP1" control typing).
        assert "PPEP1 absent" in texts
        for token in ("1:5", "1:10", "1:20", "1:80"):
            assert token in texts


class TestDerivedDoses:
    def test_vh_arm_derives_eylea_and_ppep1(self, profile, tmp_path):
        html = (
            "<p>A1 (1) pVV022 80 uM + 64 uM Eylea + 4 uM PPEP1<br>"
            "A2 (2) pVV022 40 uM + Eylea + PPEP1 (dil. to VH)<br>"
            "A3 (3) pVV022 0.5 uM + Eylea + PPEP1 (dil. to VH)</p>"
        )
        plain = (
            "The mixture was diluted 1:1 to VH buffer\n"
            "Eylea 40 mg/ml = 348 uM\nPPEP1 1.5 mg/ml = 62 uM\n"
        )
        study = _make_study(tmp_path, html, "Purified test", plain)
        samples = study.materials["samples"]
        assert len(samples) == 3
        by_well = {fv["value"]["annotationValue"]: s for s in samples for fv in s["factorValues"]
                   if fv["category"]["@id"].endswith("/well")}
        arm2 = by_well["A2"]
        arm2_values = {
            fv["category"]["@id"].rsplit("/", 1)[-1]: fv["value"]["annotationValue"]
            for fv in arm2["factorValues"]
        }
        assert arm2_values["eylea_concentration"] == "32"
        assert arm2_values["ppep1_concentration"] == "2"
        assert arm2_values["dilution_ratio"] == "1:1"
        # The stock dose is never stamped on a sample (S2/S5).
        assert "348" not in _values(study, "eylea_concentration")
        assert "62" not in _values(study, "ppep1_concentration")

    def test_ohne_ppep1_arm_has_no_derived_ppep1(self, profile, tmp_path):
        html = (
            "<p>I8 (1) pVV024 40 uM + 32 uM Eylea + without PPEP1 + 10% PEG</p>"
        )
        study = _make_study(
            tmp_path, html, "Purified test", "no PPEP1 - just 10% PEG\n"
        )
        assert "ohne PPEP1" in _values(study, "modifier")
        assert not _values(study, "ppep1_concentration")
        assert _values(study, "control_type") == {"negative control"}

    def test_incubation_summary_forms(self, profile, tmp_path):
        html = "<p>A1 (1) pVV024 40 uM</p>"
        study = _make_study(
            tmp_path, html, "Purified test", "Summarize 20 ul - 37\u00b0C/ 1 hour\n"
        )
        assert _values(study, "incubation_temperature") == {"37\u00b0C"}
        assert _values(study, "incubation_time") == {"1h"}

    def test_growth_temperature_is_not_an_incubation(self, profile, tmp_path):
        html = "<p>A1 (1) pVV024 40 uM</p>"
        study = _make_study(
            tmp_path,
            html,
            "Purified test",
            "grew for 5 hours at 18 \u00b0C. Expression continued for 20 hours.\n",
        )
        assert not _values(study, "incubation_temperature")
        assert not _values(study, "incubation_time")


class TestRecipeAndVehicle:
    def test_recipe_is_study_comment_not_sample_excipient(self, profile, tmp_path):
        html = "<p>A1 (1) pVV024 40 uM + 10% gly</p>"
        plain = (
            "Final composition (per 1 ml)\n"
            "90 ul BSA, 65 ul collagen, 18 ul HA, 827 ul DPBS with ALCON BSS plus\n"
        )
        study = _make_study(tmp_path, html, "Purified test", plain)
        comments = {c.get("name"): c.get("value") for c in study.comments}
        assert "BSA" in comments["Formulation (per 1 ml)"]
        # No document-level recipe fan-out onto the arm (defect S3).
        assert _values(study, "excipient") == {"glycerol"}

    def test_vehicle_attachment_is_not_a_sample(self, profile, tmp_path):
        html = "<p>A1 (1) pVV024 40 uM</p>"
        study = _make_study(
            tmp_path,
            html,
            "Purified test",
            "Experiment\n",
            attachments=["060326 purified pVV022, pVV023 + Eylea +PBS or VH buffer.pptx"],
        )
        names = [s["name"] for s in study.materials["samples"]]
        assert not any("Pbs" in name for name in names)
        data_files = [
            f.get("name") for a in study.assays for f in (a.data_files or [])
        ]
        assert any("PBS" in (name or "") for name in data_files)

    def test_stated_dose_anchors_become_comment(self, profile, tmp_path):
        html = "<p>C4 (1) pVV022 10 uM + Eylea + PPEP1</p>"
        plain = (
            "1 ul Eylea (16 uM in final solution)\n"
            "2 ul 10 uM PPEP1 (1uM per 20 uM protein)\n"
        )
        study = _make_study(tmp_path, html, "Purified test", plain)
        comments = {c.get("name"): c.get("value") for c in study.comments}
        stated = comments["Formulation (stated doses)"]
        assert "16 uM" in stated and "per 20 uM protein" in stated


class TestControls:
    def test_yfp_and_buffer_controls(self, profile, tmp_path):
        html = (
            "<p>K12 (1) YFP 40 uM + 32 uM Eylea + without PPEP1 + 10% PEG<br>"
            "K13 (2) PBS with 10% PEG</p>"
        )
        study = _make_study(tmp_path, html, "Purified test", "no PPEP1 - 10% PEG\n")
        assert _values(study, "control_type") == {"buffer control", "negative control"}

    def test_control_formulation_prose_types_source_and_vh_row(self, profile, tmp_path):
        html = (
            "<p>G4 (1) pVV024 40 uM + 32 uM Eylea + 10% gly<br>"
            "H4 (2) pVV024 20 uM - diluted to VH<br>"
            "G5 (3) pVV048 141 uM + 6.2 uM PPEP1</p>"
        )
        plain = (
            "1) Addition of 10% glycerol to pVV024 without addition of PPEP1 - "
            "as a control (the glycerol itself does not make the LLPS)\n"
        )
        study = _make_study(tmp_path, html, "Purified test", plain)
        by_well = {}
        for sample in study.materials["samples"]:
            values = {
                fv["category"]["@id"].rsplit("/", 1)[-1]: fv["value"]["annotationValue"]
                for fv in sample["factorValues"]
            }
            by_well[values.get("well")] = values
        assert by_well["G4"]["control_type"] == "negative control"
        assert by_well["G4"]["modifier"] == "ohne PPEP1"
        assert by_well["H4"]["control_type"] == "negative control"
        assert by_well["H4"]["modifier"] == "ohne PPEP1"
        assert "control_type" not in by_well["G5"]


class TestNoConditionGuard:
    def test_no_conditions_produces_single_documentation_sample(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p></p>",
            "Purified test",
            "A note about 5% PEG and 1 uM PPEP1 per 20 uM protein.\n",
        )
        assert len(study.materials["samples"]) == 1
        # The old document-level text cross-product never runs.
        assert not _values(study, "protein_concentration")


class TestStepsSourceAndIdentity:
    def test_process_steps_are_canonical(self, profile, tmp_path):
        html = "<p>A1 (1) pVV024 40 uM</p>"
        study = _make_study(
            tmp_path, html, "Purified test", "try to cleave pVV024; diluting\n"
        )
        steps = _values(study, "process_step")
        assert "cleavage" in steps and "dilution" in steps
        assert "cleave" not in steps and "diluting" not in steps

    def test_multi_construct_source_label(self, profile, tmp_path):
        html = (
            "<p>A1 (1) pVV024 40 uM<br>A2 (2) pVV046 40 uM</p>"
        )
        study = _make_study(
            tmp_path, html, "Purified test", "expressed in E. coli BL21\n"
        )
        construct = study.materials["sources"][0]["characteristics"][1]["value"][
            "annotationValue"
        ]
        assert construct.startswith("multi-construct E. coli lysate")
