"""Gating tests for the ELN/LLPS factor rules added to the domain profile.

The new ``inm_llps_conditions`` rule must NEVER fire on inv_ukf-style folder
names or on text supplied for such a folder — the inv_ukf conversion is a
byte-identical regression contract.  The rule is gated on INM-only tokens
(``inm`` prefix included), so a caller passing ELN text for an inv_ukf folder
still cannot activate it.
"""

from pathlib import Path

import pytest

from utils.batch.factor_rules import FactorRulesExtractor
from utils.batch.folder_scanner import FileInventory
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.config_loader import get_profile, set_profile

_PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / "domain-profile"
_NEW_FACTORS = {
    "excipient",
    "protein_concentration",
    "eylea_concentration",
    "ppep1_concentration",
    "dilution_ratio",
    "process_step",
}


@pytest.fixture
def inm_rules():
    """Activate the domain profile and return its factor-rules extractor."""
    if not (_PROFILE_DIR / "config" / "factor_extraction_rules.json").is_file():
        pytest.skip("domain-profile not available")
    set_profile(str(_PROFILE_DIR))
    return FactorRulesExtractor(get_profile().get_factor_extraction_rules())


class TestInmRulesDoNotContaminateInvUkf:
    @pytest.mark.parametrize(
        "folder_name,file_names",
        [
            ("E143_Explant_FACS_pVV019 ohne MBP", []),
            (
                "E10_explant_facs_treatment_donor",
                ["L D_091225_A_Amfenac 15mM.ndpi"],
            ),
            (
                "E149_HRMVEC_SA_4µM pVV019 und pVV021 mit und ohne Eylea",
                ["L D_091225_A_cleav 05 zu 20uM.ndpi"],
            ),
            ("E1_Explant_Calcein", ["Calcein innen 15mM.fcs"]),
        ],
    )
    def test_inv_ukf_style_names_never_emit_inm_factors(
        self, inm_rules, folder_name, file_names
    ):
        result = inm_rules.extract(folder_name, file_names)
        if result is None:
            return
        factor_values, _combinations = result
        assert not (set(factor_values) & _NEW_FACTORS)

    def test_text_supplied_for_inv_ukf_name_cannot_fire_inm_rule(self, inm_rules):
        """Even with ELN-like text, the name gate keeps the rule off."""
        result = inm_rules.extract(
            "E143_Explant_FACS_pVV019 ohne MBP",
            [],
            None,
            text="B3 (1) pVV019 1 uM + 2 uM PPEP1 + 1% hypromellose",
        )
        if result is None:
            return
        factor_values, _combinations = result
        assert not (set(factor_values) & _NEW_FACTORS)


class TestInmRulesFireOnInmRecords:
    def test_condition_text_emits_expected_factors(self, inm_rules):
        result = inm_rules.extract(
            "INM34260_Purified-and-concentrated-024-optimal-condition",
            [],
            None,
            text="E4 (1) pVV024 40 uM + 32 uM Eylea + 2 uM PPEP1 + 10% gly",
        )
        assert result is not None
        factor_values, combinations = result
        assert factor_values["treatment"] == {"pVV024"}
        assert factor_values["protein_concentration"] == {"40um"}
        assert factor_values["eylea_concentration"] == {"32um"}
        assert factor_values["ppep1_concentration"] == {"2um"}
        assert factor_values["excipient"] == {"glycerol"}
        assert combinations and combinations[0]["excipient"] == "glycerol"

    def test_modifier_and_dilution_factors(self, inm_rules):
        result = inm_rules.extract(
            "INM113338_pVV019-with-Eylea-after-SEC---PPEP1-and-hyprome",
            [],
            None,
            text="pVV019 after SEC without BSA diluted 1:1 to VH buffer",
        )
        assert result is not None
        factor_values, _combinations = result
        assert "after SEC" in factor_values.get("modifier", set())
        assert "ohne BSA" in factor_values.get("modifier", set())
        assert factor_values.get("dilution_ratio") == {"1:1"}
        # Group-4 defect S9: the dilution buffer is a diluent, not an
        # excipient — it stays a dilution_ratio + a ``Diluent:`` comment.
        assert "VH buffer" not in factor_values.get("excipient", set())

    def test_bare_protein_number_maps_to_pvv_label(self, inm_rules):
        result = inm_rules.extract(
            "INM82064_Purified-019-and-YFP-1-HPMC-wo-PPEP1",
            [],
            None,
            text="Purified 019 and YFP 1% HPMC wo PPEP1",
        )
        assert result is not None
        factor_values, combinations = result
        ISAJsonGenerator._prune_construct_treatments(factor_values, combinations)
        assert factor_values["treatment"] == {"pVV019", "YFP"}
        assert "ohne PPEP1" in factor_values.get("modifier", set())

    def test_glue_folder_name_never_fires_inm_rule(self, inm_rules):
        """``doc_FRAP-119218`` belongs to the GLUE profile, not inv_inm (S9)."""
        result = inm_rules.extract(
            "doc_FRAP-119218", [], None, text="frap fluorescence recovery after photobleaching"
        )
        assert result is None

    def test_multiline_text_is_not_path_truncated(self, inm_rules):
        """Slash-containing prose must not be reduced to a trailing fragment."""
        text = (
            "Analysis of pVV019 without MBP separated with Eylea\n"
            "The stock solution contains 23 uM pVV019 wo MBP and 15.3 uM Eylea.\n"
            "it will be diluted 1:1 to VH buffer"
        )
        result = inm_rules.extract(
            "INM112858_Purified-019-without-MBP-separated-with-Eylea-H",
            [],
            None,
            text=text,
        )
        assert result is not None
        factor_values, combinations = result
        ISAJsonGenerator._prune_construct_treatments(factor_values, combinations)
        assert "pVV019" in factor_values["treatment"]
        assert "MBP" not in factor_values["treatment"]


class TestMultiValueAndDoseRules:
    def test_eylea_mg_ml_captures_molar_equivalent(self, inm_rules):
        result = inm_rules.extract(
            "INM81930_Purified-20-uM-pVV019",
            [],
            None,
            text="pVV019 20 uM\nEylea 40 mg/ml = 348 uM\nPPEP1 52 uM",
        )
        assert result is not None
        values, _combos = result
        assert values["eylea_concentration"] == {"348um"}
        assert values["ppep1_concentration"] == {"52um"}

    def test_ppep1_number_before_does_not_cross_newline(self, inm_rules):
        result = inm_rules.extract(
            "INM81930_Purified-20-uM-pVV019",
            [],
            None,
            text="Eylea 40 mg/ml = 348 uM\nPPEP1 52 uM",
        )
        assert result is not None
        values, _combos = result
        assert "348um" not in values.get("ppep1_concentration", set())

    def test_excipient_dose_and_multi_value_excipient(self, inm_rules):
        result = inm_rules.extract(
            "INM112858_Purified-019-without-MBP",
            [],
            None,
            text=(
                "in presence of 5% PEG and 1% and 0.5% Hypromellose; "
                "diluted to 1:1, 1:5 and 1:10"
            ),
        )
        assert result is not None
        values, combos = result
        assert values["excipient"] == {"PEG", "hypromellose"}
        assert values["excipient_concentration"] == {"0.5%", "1%", "5%"}
        assert values["dilution_ratio"] == {"1:1", "1:5", "1:10"}
        # Group-3 defect S1: excipient and dilution_ratio are multi-valued
        # *attributes* with ``expand: false`` — they keep every value in
        # ``values`` but never multiply the sample count (the old cross
        # product produced 2 x 3 = 6 samples per document).
        assert len(combos) == 1
        combo = combos[0]
        assert combo["excipient"] in {"PEG", "hypromellose"}
        assert combo["dilution_ratio"] in {"1:1", "1:5", "1:10"}
        assert "excipient_concentration" in combo

    def test_process_step_keeps_all_values_without_expanding(self, inm_rules):
        result = inm_rules.extract(
            "INM21713_Analysis-of-018-039",
            [],
            None,
            text="transformation expression lysis sonication microscopy",
        )
        assert result is not None
        values, combos = result
        assert {"transformation", "expression", "lysis", "sonication", "microscopy"} <= set(
            values["process_step"]
        )
        # process_step is not a sample dimension.
        assert len(combos) == 1

    def test_protein_shorthand_normalisation(self, inm_rules):
        result = inm_rules.extract(
            "INM21713_Analysis-of-018-039",
            [],
            None,
            text="pVV 018 and pVV19",
        )
        assert result is not None
        values, _combos = result
        assert {"pVV018", "pVV019"} <= set(values["treatment"])


class TestGroup2RuleFixes:
    def test_control_type_positive_and_negative(self, inm_rules):
        pos = inm_rules.extract(
            "INM27297_Analysis", [], None, text="I18 (15) C + pVV024 20 ul"
        )
        assert pos is not None
        assert pos[0].get("control_type") == {"positive control"}
        neg = inm_rules.extract(
            "INM27297_Analysis", [], None, text="J18 (30) C \u2013 pVV006 20 ul"
        )
        assert neg is not None
        assert neg[0].get("control_type") == {"negative control"}

    def test_process_steps_are_canonical_and_deduplicated(self, inm_rules):
        result = inm_rules.extract(
            "INM27917_Analysis",
            [],
            None,
            text="concentrator concentrators dilutions dilute expression lysis sonication",
        )
        assert result is not None
        steps = result[0].get("process_step", set())
        assert "concentration" in steps
        assert "dilution" in steps
        assert not ({"concentrator", "concentrators", "dilutions", "dilute"} & steps)

    def test_glycerol_stocks_is_not_an_excipient(self, inm_rules):
        result = inm_rules.extract(
            "INM27297_Analysis",
            [],
            None,
            text="40-53 were inoculated from glycerol stocks - BL21 (DE3)",
        )
        if result is not None:
            assert "glycerol" not in result[0].get("excipient", set())

    def test_x_dilution_is_not_a_concentration(self, inm_rules):
        # "10 x dil" is a dilution multiplier, not an excipient dose; the
        # factor rule must not capture it as a unit-less excipient
        # concentration (INM25404 samples 5-8 carried "10x" before the fix).
        result = inm_rules.extract(
            "INM25404_Analysis",
            [],
            None,
            text="3 (K5) 10 x dil = 0.48 uM pVV024 + 1.2 uM PPEP1",
        )
        assert result is not None
        assert not result[0].get("excipient_concentration")
        # The working concentrations on the same line are still mined.
        assert result[0].get("protein_concentration") == {"0.48um"}

    def test_eln_assay_keywords_are_narrowed(self):
        from utils.config_loader import get_profile

        keywords = get_profile().get_eln_text_assay_keywords()
        assert "concentration" not in keywords.get("fluorescence", [])
        # Group-3 defect S11: TECAN / "protein concentration" are stock-QC
        # phrases, not fluorescence evidence.
        assert "tecan" not in keywords.get("fluorescence", [])
        assert "protein concentration" not in keywords.get("fluorescence", [])
        assert "concentrated" not in keywords.get("protein_purification", [])
        assert "depot" not in keywords.get("depot_microscopy", [])
        assert not keywords.get("lysis")
        assert not keywords.get("cleavage")

    def test_xlsx_attachment_routes_to_fluorescence_not_elisa(self):
        gen = ISAJsonGenerator("templates/assay_templates")
        eln = {
            "title": "Analysis of 040-053",
            "plain_text": "",
            "attachment_records": [
                {"present": True, "extension": "xlsx", "fileName": "readout.xlsx"}
            ],
        }
        keys = gen._attachment_assay_keys(eln)
        assert keys == ["fluorescence"]
        assert "elisa" not in keys


class TestExcipientCanonicalIdentity:
    def test_buffer_tokens_are_diluents_not_excipients(self, inm_rules):
        """S9: the buffer recipe/diluent never becomes an ``excipient``.

        ``ALCON BSS plus`` / vitreous buffer / Tris are formulation or
        dilution buffers; they stay in the ``Formulation`` / ``Diluent``
        study comments.  A real excipient in the same text is kept.
        """
        result = inm_rules.extract(
            "INM121735_pVV019Eylea-in-ALCON-pharma-grade-additives",
            [],
            None,
            text=(
                "part II of ALCON\u00ae BSS Plus\u00ae solution; "
                "vitreous humor buffer; 50 mM Tris HCl; 0.5% Hypromellose"
            ),
        )
        assert result is not None
        values, _combos = result
        excipients = values["excipient"]
        assert "hypromellose" in excipients
        assert not {"ALCON BSS plus", "VH buffer", "Tris"} & excipients

    def test_excipient_grade_vocabulary(self, inm_rules):
        """S10: grade tokens stay part of the record prose, not the token."""
        result = inm_rules.extract(
            "INM88702_Purified-100-uM-019-different-conc-Hypromellose",
            [],
            None,
            text="Hypromellose 0.75%, 0.5% and 0.35% Hypromellose from Merck",
        )
        assert result is not None
        values, _combos = result
        assert "hypromellose" in values["excipient"]
        assert values["excipient_concentration"] == {"0.75%", "0.5%", "0.35%"}


class TestFlowOnlyPartition:
    def test_flow_only_assay_set_with_images_does_not_crash(self, inm_rules):
        """``assay_types == ["facs"]`` leaves no image assay to fall back on.

        Previously the rich-image branch indexed an empty ``image_assays``
        list (IndexError) for a FACS folder that also holds scans; the
        fallback now degrades to the first assay key.
        """
        gen = ISAJsonGenerator()
        inventory = FileInventory(
            png_files=["export/plot.png"],
            tiff_files=["scan.tif"],
        )
        partition = gen._partition_files_for_assays(inventory, ["facs"])
        assert sorted(partition["facs"]) == ["export/plot.png", "scan.tif"]
