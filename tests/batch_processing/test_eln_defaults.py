"""
Tests for the neutral (profile-free) plugin defaults.

Covers :mod:`utils.batch.eln_defaults` and :mod:`utils.batch.rule_defaults`:
neutral naming/schema ids, generic plate-map parsing only (no prose mining),
no-op semantics, and no-op rule helpers.
"""

from pathlib import Path

import pytest

from utils.batch.eln_defaults import (
    NEUTRAL_INDEX_SCHEMA,
    NEUTRAL_SIDECAR_SCHEMA,
    NeutralElnConditions,
    NeutralElnParser,
    NeutralElnSemantics,
    neutral_well_conditions,
)
from utils.batch.plugin_api import ElnRecord
from utils.batch.rule_defaults import NeutralRuleHelpers


@pytest.mark.unit
class TestNeutralNaming:
    def test_folder_name_is_doc_and_slug(self):
        conditions = NeutralElnConditions()
        assert conditions.folder_name("12345", "my_slug") == "12345_my_slug"

    def test_study_id_is_prefixed_doc(self):
        conditions = NeutralElnConditions()
        assert conditions.study_id("12345") == "study_12345"

    def test_schema_ids_are_neutral(self):
        conditions = NeutralElnConditions()
        assert conditions.sidecar_schema == NEUTRAL_SIDECAR_SCHEMA
        assert conditions.index_schema == NEUTRAL_INDEX_SCHEMA
        assert conditions.sidecar_schema == "isa-steward/eln-document/1"
        assert conditions.index_schema == "isa-steward/eln-document-index/1"


@pytest.mark.unit
class TestGenericPlateMap:
    def test_forward_well_map(self):
        text = "A4 (1) 10 uM condition A\nA5 (2) 5 uM condition B"
        conditions = neutral_well_conditions(text)
        assert [c["label"] for c in conditions] == ["A4 (1)", "A5 (2)"]
        assert conditions[0]["well"] == "A4"
        assert conditions[0]["index"] == "1"
        assert conditions[1]["text"] == "5 uM condition B"

    def test_reverse_well_map(self):
        conditions = neutral_well_conditions("1 (B7) condition one")
        assert len(conditions) == 1
        assert conditions[0]["well"] == "B7"
        assert conditions[0]["index"] == "1"

    def test_duplicate_well_kept_once(self):
        text = "C3 (1) first\nC3 (2) duplicate well"
        conditions = neutral_well_conditions(text)
        assert len(conditions) == 1
        assert conditions[0]["text"] == "first"

    def test_spaced_well_normalized(self):
        conditions = neutral_well_conditions("I 4 (67) spaced well")
        assert conditions[0]["well"] == "I4"

    def test_non_plate_lines_ignored(self):
        text = "Some prose sentence.\n20, 4 and 0.5 uM protein doses"
        assert neutral_well_conditions(text) == []

    def test_extract_uses_plain_text(self):
        conditions = NeutralElnConditions()
        record = ElnRecord(doc_id="1", plain_text="D1 (3) condition from plain text")
        extracted = conditions.extract(record)
        assert extracted == [
            {
                "label": "D1 (3)",
                "text": "condition from plain text",
                "well": "D1",
                "index": "3",
            }
        ]

    def test_extract_strips_html_when_plain_text_empty(self):
        conditions = NeutralElnConditions()
        record = ElnRecord(doc_id="1", raw_html="<p>E2 (1) html condition</p>")
        extracted = conditions.extract(record)
        assert len(extracted) == 1
        assert extracted[0]["well"] == "E2"

    def test_extract_does_not_mark_dropped_lines(self):
        conditions = NeutralElnConditions()
        record = ElnRecord(doc_id="1", plain_text="Something undecodable here")
        assert conditions.extract(record) == []
        assert record.conditions_dropped == []


@pytest.mark.unit
class TestNeutralParser:
    def test_wrapper_delegates(self, tmp_path: Path):
        entry_dir = tmp_path / "doc_Example-1"
        entry_dir.mkdir()
        (entry_dir / "doc_Example-1.xml").write_text(
            '<archivalDocument docId="1"><name>Example</name>'
            "<listFields><field><fieldData><![CDATA[<p>A1 (1) x</p>]]>"
            "</fieldData></field></listFields></archivalDocument>",
            encoding="utf-8",
        )
        parser = NeutralElnParser(tmp_path)
        records = parser.list_records(tmp_path)
        assert len(records) == 1
        record = parser.parse(records[0])
        assert record.doc_id == "1"
        assert record.title == "Example"
        assert parser.strip_html("<p>a</p><p>b</p>").splitlines() == ["a", "b"]


@pytest.mark.unit
class TestNeutralSemantics:
    def test_hooks_are_neutral_but_keep_generic_behaviour(self):
        semantics = NeutralElnSemantics()
        exp_meta = {"a": 1}
        eln = {"b": 2}
        assert semantics.prepare(exp_meta, eln) is None
        assert semantics.enrich_metadata(exp_meta, eln) is None
        # The generic pass-through keeps the condition combinations unchanged.
        assert semantics.post_process(exp_meta, eln, {}, [{"treatment": "A"}], {}, []) is None
        assert semantics.apply_combo({}, "text", "doc", []) is None
        assert exp_meta == {"a": 1, "factor_combinations": [{"treatment": "A"}]}
        assert eln == {"b": 2}

    def test_provenance_is_generic(self):
        comments = NeutralElnSemantics().provenance_comments({"docId": "1", "title": "Example"})
        values = {comment["name"]: comment["value"] for comment in comments}
        assert values["RSpace docId"] == "1"
        assert values["ELN title"] == "Example"

    def test_study_description_passthrough(self):
        assert (
            NeutralElnSemantics().study_description({"docId": "1"}, "Default text")
            == "Default text"
        )

    def test_attachment_assay_keys_have_no_opinion(self):
        semantics = NeutralElnSemantics()
        assert semantics.attachment_assay_keys({"docId": "1"}) == []
        assert semantics.attachment_assay_keys({"docId": "1"}, frap_series=True) == []


@pytest.mark.unit
class TestNeutralRuleHelpers:
    def test_strip_patterns_empty(self):
        assert NeutralRuleHelpers().strip_patterns() == []

    def test_normalize_value_identity(self):
        helpers = NeutralRuleHelpers()
        assert helpers.normalize_value({"normalize": "protein"}, " 10 uM ") == " 10 uM "

    def test_modifiers_empty(self):
        helpers = NeutralRuleHelpers()
        assert helpers.name_modifiers("E1_Example_name") == []
        assert helpers.file_modifiers("file_name.xlsx") == []
        assert helpers.expand_dual("E1_1 und 2 uM", "concentration") == []

    def test_donor_gate_none(self):
        assert NeutralRuleHelpers().donor_gate("anything_123456_A_file.csv") is None

    def test_enumerated_proteins_empty(self):
        helpers = NeutralRuleHelpers()
        assert helpers.enumerated_proteins("E1 4uM CompoundA und CompoundB") == []

    def test_leading_concentration_empty(self):
        helpers = NeutralRuleHelpers()
        assert helpers.leading_concentration("E1 4uM CompoundA und CompoundB") == ""
