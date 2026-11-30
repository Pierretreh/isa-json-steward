"""Group-6 INM generator fixes (dose-list expansion, record-wide ``ohne BSA``,
``+PPEP1`` marker, Series-only metadata, single protocol id, excipient grades,
``pVV19``→``pVV019`` normalisation, xlsx composition routing, A-D matrix).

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


def _modifiers(study):
    return [
        [
            fv["value"].get("annotationValue")
            for fv in sample.get("factorValues") or []
            if (fv.get("category") or {}).get("@id", "").endswith("/modifier")
        ]
        for sample in study.materials["samples"]
    ]


def _comment(study, name):
    for comment in study.comments:
        if comment.get("name") == name:
            return comment.get("value")
    return None


def _make_study(
    tmp_path: Path,
    html,
    title: str,
    plain_text: str,
    attachments=None,
    doc_id: str = "99991",
    folder_slug: str = "Group6",
):
    if html is None:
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


VARIANT_4_TEXT = (
    "4 different variants:\n"
    "1) protein +Eylea +-PPEP1\n"
    "2) protein + Eylea +- PPEP1 + 1% hypromellose form pharmacy\n"
    "3) protein + Eylea +- PPEP1 + 0.5% hypromellose form Merck\n"
    "4) protein + Eylea +- PPEP1 + 10% PEG 4000\n"
    "The mixture was kept at 37\u00b0C for an hour due to the presence of PPEP1.\n"
    "Afterwards the mixture was diluted into VH buffer according to gain "
    "4 uM Eylea, 2.25 uM Eylea, and 0.5 uM Eylea\n"
)


class TestVariantListExpansion:
    """S2/S3/S4/S9: no max-collapse, plain arm, ±PPEP1, grades."""

    def test_variant_list_is_24_with_grades_and_plain_arm(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "pVV019 with addition of VH buffer",
            VARIANT_4_TEXT,
            doc_id="113500",
        )
        assert len(study.materials["samples"]) == 24
        assert _values(study, "eylea_concentration") == {"4", "2.25", "0.5"}
        assert _values(study, "modifier") == {"PPEP1 present", "ohne PPEP1"}
        excipients = _values(study, "excipient")
        assert {"hypromellose (pharmacy)", "hypromellose (Merck)", "PEG 4000"} <= excipients
        assert _values(study, "excipient_concentration") == {"1", "0.5", "10"}
        # The plain additive-free arm exists (variant 1).
        plain = [
            sample
            for sample in study.materials["samples"]
            if not any(
                (fv.get("category") or {}).get("@id", "").endswith("/excipient")
                for fv in sample.get("factorValues") or []
            )
        ]
        assert len(plain) == 6

    def test_no_phantom_stock_dose(self, profile, tmp_path):
        text = VARIANT_4_TEXT + "Eylea 40 mg/ml = 348 uM\nPPEP1 1.5 mg/ml = 62 uM\n"
        study = _make_study(
            tmp_path,
            None,
            "pVV019 with addition of VH buffer",
            text,
            doc_id="113501",
        )
        assert "348" not in _values(study, "eylea_concentration")
        assert "62" not in _values(study, "ppep1_concentration")


class TestPpepAbsenceModifier:
    """S4/S5: both arms carry ``ohne BSA``; the + arm carries a marker."""

    def test_both_arms_have_ohne_bsa_and_positive_marker(self, profile, tmp_path):
        text = (
            "pVV022 in complex with Eylea in VH buffer\n"
            "I also tried with and without PPEP1 as well as without BSA\n"
            "37 \u00b0C an hour - after that directly diluted to prewarmed VH\n"
        )
        study = _make_study(
            tmp_path,
            None,
            "pVV022 + Eylea after SEC S5.3 without BSA",
            text,
            doc_id="117905",
        )
        assert len(study.materials["samples"]) == 2
        modifiers = _modifiers(study)
        assert all("ohne BSA" in arm for arm in modifiers)
        assert any("PPEP1 present" in arm for arm in modifiers)
        assert any("ohne PPEP1" in arm for arm in modifiers)
        # Eylea is a stated treatment of the complex.
        assert "Eylea" in _values(study, "treatment")


class TestSeriesMetadata:
    """S7: ``repeat v2`` / ``reproducibility`` are Series comments, not samples."""

    def test_reproducibility_is_series_only(self, profile, tmp_path):
        text = (
            "pVV022 in complex with Eylea in VH buffer\n"
            "I decided to repeat S5.3\n"
            "I also tried with and without PPEP1 as well as without BSA\n"
            "37 \u00b0C an hour\n"
        )
        study = _make_study(
            tmp_path,
            None,
            "pVV022 + Eylea after SEC S5.3 reproducibility",
            text,
            doc_id="115076",
        )
        series = [
            c.get("value") for c in study.comments if c.get("name") == "Series"
        ]
        assert "reproducibility" in series
        assert "reproducibility" not in _values(study, "modifier")


class TestProtocolIdAndS12:
    """S8: single protocol prefix; S12: composition workbook -> documentation."""

    def test_documentation_protocol_id_has_single_prefix(self, profile, tmp_path):
        # S8: the study-level declaration strips an existing ``#protocol/``
        # prefix, so nothing is prefixed twice.
        assert (
            ISAJsonGenerator._bare_protocol_name("#protocol/documentation")
            == "documentation"
        )
        assert (
            ISAJsonGenerator._bare_protocol_name("#protocol/#protocol/documentation")
            == "documentation"
        )

    def test_composition_workbook_routes_to_documentation(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "pVV019+Eylea in ALCON (pharma grade additives)",
            "pVV019 in complex with Eylea\n",
            attachments=["101126 additives.xlsx"],
            doc_id="121735",
        )
        keys = {a.assay_type_key for a in study.assays}
        assert "documentation" in keys
        assert "fluorescence" not in keys


class TestConditionMatrix:
    """S6: four A-D samples with per-excipient doses."""

    def test_condition_matrix_samples(self, profile, tmp_path):
        text = (
            "Prepare the samples with a final concentration of 160 uM Eylea, "
            "240 uM pVV19, 12 uM PPEP1\n"
            "Condition A: BSA 1.62 x, Collagen 1.5 x, HA 8 x, HPMC 0.8 %\n"
            "Condition B: BSA 1.62 x, Collagen 1.5 x, HA 8 x, HPMC 1 %\n"
            "Condition C: BSA 1.62 x, Collagen 1.5 x, HA 16 x, HPMC 0.8 %\n"
            "Condition D: BSA 1.62 x, Collagen 1.5 x, HA 16 x, HPMC 1 %\n"
            "The four conditions were incubated at 37 \u00b0C for 30 minutes\n"
            "And then diluted 1:40 and kept at 37 for an hour\n"
        )
        study = _make_study(
            tmp_path,
            None,
            "pVV019+Eylea in ALCON (pharma grade additives)",
            text,
            doc_id="121735",
        )
        assert len(study.materials["samples"]) == 4
        assert _values(study, "protein_concentration") == {"240"}
        assert _values(study, "eylea_concentration") == {"160"}
        assert _values(study, "ppep1_concentration") == {"12"}
        assert _values(study, "dilution_ratio") == {"1:40"}
        assert {"30min", "1h"} <= _values(study, "incubation_time")
        excipients = _values(study, "excipient")
        assert {"BSA 1.62x", "Collagen Type 2 1.5x", "HA 8x", "HA 16x"} <= excipients
        assert {"hypromellose 0.8%", "hypromellose 1%"} <= excipients
        # S10: the treatment comment normalises pVV19 -> pVV019.
        assert "pVV01," not in str(_comment(study, "Treatments detected"))


class TestPvvNormalisation:
    """S10: shorthand / glued construct labels normalise to ``pVVNNN``."""

    def test_shorthand_label(self):
        assert ISAJsonGenerator._normalize_pvv_label("pVV19") == "pVV019"
        assert ISAJsonGenerator._normalize_pvv_label("pVV019") == "pVV019"

    def test_glued_folder_name_is_split(self):
        from utils.batch.isa_json_generator import _split_glued_pvv

        assert _split_glued_pvv("INM121735_pVV019Eylea-in-ALCON").startswith(
            "INM121735_pVV019 Eylea"
        )


class TestPerHalfMlRecipe:
    """S11: the ``per 0.5 ml`` recipe becomes a named study comment."""

    def test_half_ml_recipe_comment(self, profile, tmp_path):
        text = (
            "pVV019 buffer exchange\n"
            "Final composition (per 0.5 ml)\n"
            "45 ul BSA, 33 ul collagen, 9 ul HA, 414 ul DPBS with ALCON BSS plus\n"
        )
        study = _make_study(
            tmp_path,
            None,
            "pVV019 buffer exchange to VH buffer",
            text,
            doc_id="113820",
        )
        assert _comment(study, "Formulation (per 0.5 ml)") is not None
