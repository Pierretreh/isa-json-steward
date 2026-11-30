"""Core (neutral) tests for the generic ELN factor-rule mechanism.

Covers the rule schema, gating, aliases, cross-product expansion, required
merging, ``scan_text`` and ``split_concentration`` using only the committed
neutral fixture profile (generic ``treatment`` / ``concentration`` /
``excipient`` / ``time_point`` vocabulary).  No external profile directory
and no project-specific token is read.
"""

import pytest

from utils.batch.factor_rules import FactorRulesExtractor
from utils.config_loader import get_profile

pytestmark = pytest.mark.unit


@pytest.fixture
def rules(neutral_profile):
    """The neutral profile's parsed factor rules."""
    return get_profile().get_factor_extraction_rules()


@pytest.fixture
def extractor(rules):
    """A rule extractor over the neutral profile rules."""
    return FactorRulesExtractor(rules)


class TestNeutralRuleSchema:
    def test_rules_and_aliases_load(self, rules):
        assert rules.get("rules")
        names = [rule.get("name") for rule in rules["rules"]]
        assert "neutral_condition_factors" in names
        assert rules["factor_aliases"]["treatment"]["CompoundA"]
        assert rules["experiment_folder"]["group"] == 1

    def test_neutral_vocabulary_is_declared(self, rules):
        factors = {factor["name"] for factor in rules["rules"][0]["factors"]}
        assert {"treatment", "concentration", "excipient", "time_point"} <= factors

    def test_fixture_rules_stay_generic(self, rules):
        import json

        text = json.dumps(rules).lower()
        assert "compound" in text
        assert "glycerol" in text


class TestScanText:
    def test_condition_text_yields_generic_factors(self, extractor):
        result = extractor.extract(
            "ELN2001_Measurement-run",
            [],
            None,
            text="A1 (1) CompoundA 10 uM in 1% glycerol for 24 h",
        )
        assert result is not None
        values, combos = result
        assert values["treatment"] == {"CompoundA"}
        assert values["concentration"] == {"10um"}
        assert values["excipient"] == {"glycerol"}
        assert values["excipient_concentration"] == {"1%"}
        assert values["time_point"] == {"24h"}
        assert combos == [
            {
                "treatment": "CompoundA",
                "concentration": "10um",
                "excipient": "glycerol",
                "excipient_concentration": "1%",
                "time_point": "24h",
            }
        ]

    def test_multi_value_process_step_does_not_expand(self, extractor):
        result = extractor.extract(
            "ELN2001_Series",
            [],
            None,
            text="mixing dilution centrifugation",
        )
        assert result is not None
        values, combos = result
        assert {"mixing", "dilution", "centrifugation"} <= values["process_step"]
        assert len(combos) == 1

    def test_rule_gate_rejects_unrelated_names(self, extractor):
        result = extractor.extract("unknown_folder", [], None, text="CompoundA 10 uM")
        assert result is None


class TestAliases:
    def test_profile_alias_map_is_exposed(self, extractor):
        assert extractor.aliases["treatment"]["CompoundB"] == [
            "compound b",
            "cmpd b",
        ]


class TestCrossProductAndRequiredMerge:
    @staticmethod
    def _inline_rules():
        return {
            "rules": [
                {
                    "name": "inline",
                    "scan_subfolders": True,
                    "factors": [
                        {
                            "name": "donor",
                            "regex": r"donor_([AB])",
                            "group": 1,
                            "required": True,
                        },
                        {
                            "name": "treatment",
                            "regex": r"_(cmpd[AB])(?=_|$)",
                            "group": 1,
                            "multi_value": True,
                        },
                        {
                            "name": "concentration",
                            "regex": r"(\d+)\s*um",
                            "group": 1,
                        },
                    ],
                }
            ]
        }

    def test_multi_value_treatment_expands_the_cross_product(self):
        extractor = FactorRulesExtractor(self._inline_rules())
        result = extractor.extract(
            "donor_A",
            ["donor_A_cmpdA_10um.tif", "donor_A_cmpdB_20um.tif"],
        )
        assert result is not None
        _values, combos = result
        treatments = {(combo.get("treatment"), combo.get("concentration")) for combo in combos}
        assert ("cmpdA", "10") in treatments
        assert ("cmpdB", "20") in treatments

    def test_incomplete_combo_merges_into_required_complete_one(self):
        extractor = FactorRulesExtractor(self._inline_rules())
        result = extractor.extract("donor_A_cmpdA", ["x_cmpdA_10um.tif"])
        assert result is not None
        _values, combos = result
        assert len(combos) == 1
        assert combos[0]["donor"] == "A"
        assert combos[0]["treatment"] == "cmpdA"
        assert combos[0]["concentration"] == "10"


class TestSplitConcentration:
    def test_tail_is_split_into_treatment_and_concentration(self):
        rules = {
            "rules": [
                {
                    "name": "split",
                    "scan_subfolders": True,
                    "factors": [
                        {
                            "name": "treatment",
                            "regex": r"_tail_(.+)$",
                            "group": 1,
                            "split_concentration": True,
                        }
                    ],
                }
            ],
            "factor_aliases": {"treatment": {"CompoundA": ["compound a", "cmpd a"]}},
        }
        extractor = FactorRulesExtractor(rules)
        result = extractor.extract("E1_tail_cmpd a 10 zu 20uM", [])
        assert result is not None
        values, combos = result
        assert values["treatment"] == {"CompoundA"}
        assert values["concentration"] == {"10"}
        assert combos == [{"treatment": "CompoundA", "concentration": "10"}]


class TestRuleHelperHooks:
    def test_plugin_helpers_supply_neutral_defaults(self, neutral_profile):
        helpers = get_profile().get_rule_helpers()
        assert helpers.strip_patterns() == []
        assert helpers.normalize_value({}, " 10 uM ") == " 10 uM "
        assert helpers.name_modifiers("ELN1_Measurement") == []
        assert helpers.expand_dual("E1_1 und 2 uM", "concentration") == []
        assert helpers.file_modifiers("readout.csv") == []
        assert helpers.donor_gate("donor_A_readout.csv") is None
        assert helpers.enumerated_proteins("E1 4uM CompoundA und CompoundB") == []
        assert helpers.leading_concentration("E1 4uM CompoundA und CompoundB") == ""

    def test_neutral_profile_declares_no_organism_hints(self, neutral_profile):
        assert get_profile().get_organism_hints() == []

    def test_neutral_helpers_do_not_mine_name_vocabulary(self, neutral_profile):
        """Neutral defaults leave generic names untouched (no domain vocabulary)."""
        helpers = get_profile().get_rule_helpers()
        name = "E1_T_SA_4uM CompoundA und CompoundB mit und ohne Additive"
        assert helpers.enumerated_proteins(name) == []
        assert helpers.leading_concentration(name) == ""
        assert helpers.name_modifiers(name) == []
        assert helpers.expand_dual(name, "concentration") == []
        assert helpers.donor_gate("L D_091225_C_cleav.fcs") is None
