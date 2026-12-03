"""Mechanism-level tests for ELN sidecar integration in the ISA-JSON generator.

Merged replacement for the former domain-specific generator test files.  They
exercise the generic behaviour only, against the committed neutral fixture
profile and neutral names:

* sidecar merge (title/provenance comments),
* one sample per condition line + distinct combinations,
* declared factors covering every referenced value,
* quote/unit handling (molar concentration, percent excipient dose),
* note-only records (documentation assay, no fabricated factors),
* the attachment ledger comments.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_defaults import NeutralElnSemantics, neutral_well_conditions
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.config_loader import get_profile

pytestmark = pytest.mark.unit


def _values(study, name):
    """Return the set of ``(value, unit)`` pairs for factor *name*."""
    out = set()
    for sample in study.materials["samples"]:
        for fv in sample.get("factorValues") or []:
            if (fv.get("category") or {}).get("@id", "").endswith("/" + name):
                value = fv.get("value") or {}
                unit = (value.get("unit") or {}).get("annotationValue")
                out.add((value.get("annotationValue"), unit))
    return out


def _make_study(
    tmp_path: Path,
    *,
    doc_id: str,
    title: str,
    plain_text: str,
    conditions=None,
    attachments=None,
    missing=None,
    slug: str = "Test",
):
    folder = tmp_path / f"ELN{doc_id}_{slug}"
    folder.mkdir()
    records = []
    if attachments:
        attachments_dir = folder / "attachments"
        attachments_dir.mkdir()
        for name in attachments:
            (attachments_dir / name).write_bytes(b"PK\x03\x04")
            records.append(
                {
                    "present": True,
                    "copied": True,
                    "extension": Path(name).suffix.lstrip("."),
                    "fileName": name,
                    "name": name,
                }
            )
    sidecar = {
        "schema": "isa-steward-test/eln-document/1",
        "docId": doc_id,
        "studyId": f"study_ELN{doc_id}",
        "title": title,
        "slug": slug,
        "folder": folder.name,
        "author": "analyst@example.org",
        "creationDate": "2026-02-01T09:00:00Z",
        "lastModifiedDate": "2026-02-02T10:00:00Z",
        "folderId": "5001",
        "folderName": "Neutral ELN notebook",
        "plain_text": plain_text,
        "conditions": conditions if conditions is not None else neutral_well_conditions(plain_text),
        "attachment_records": records,
        "missing_binaries": missing or [],
        "record_name": f"doc_{slug}-{doc_id}.xml",
    }
    (tmp_path / f"{folder.name}.eln.json").write_text(json.dumps(sidecar), encoding="utf-8")
    return folder


@pytest.fixture
def generator(neutral_profile):
    return ISAJsonGenerator(str(get_profile().get_templates_root() / "assay_templates"))


_CONDITION_TEXT = (
    "The samples were prepared for measurement and incubated.\n"
    "A1 (1) CompoundA 10 uM in 1% glycerol for 24 h\n"
    "B1 (2) CompoundB 5 uM in 1% glycerol for 24 h"
)


@pytest.fixture
def study(generator, tmp_path):
    folder = _make_study(
        tmp_path,
        doc_id="2001",
        title="Measurement run",
        plain_text=_CONDITION_TEXT,
        attachments=["analysis.xlsx"],
        missing=["missing.pptx"],
    )
    return generator.generate_study(folder, "inv_neutral", "study_ELN2001")


class TestSidecarMerge:
    def test_title_comes_from_the_sidecar(self, study):
        assert study.study_title == "Measurement run"

    def test_provenance_comments_are_present(self, study):
        comments = {c["name"]: c["value"] for c in study.comments}
        assert comments["RSpace docId"] == "2001"
        assert comments["ELN author"] == "analyst@example.org"
        assert comments["ELN created"] == "2026-02-01T09:00:00Z"

    def test_attachment_ledger_comments(self, study):
        labels = [c["name"] for c in study.comments]
        assert any(name.startswith("Attachments") for name in labels)
        joined = " ".join(c["value"] for c in study.comments if c["name"].startswith("Attachments"))
        assert "analysis.xlsx" in joined
        assert "missing.pptx" in joined


class TestConditionSamples:
    def test_one_sample_per_condition_line(self, study):
        ids = [sample["@id"] for sample in study.materials["samples"]]
        assert ids == ["#sample/1", "#sample/2"]

    def test_each_condition_is_a_distinct_combination(self, study):
        first, second = study.materials["samples"]
        first_values = {
            fv["category"]["@id"].rsplit("/", 1)[-1]: fv["value"]["annotationValue"]
            for fv in first["factorValues"]
        }
        second_values = {
            fv["category"]["@id"].rsplit("/", 1)[-1]: fv["value"]["annotationValue"]
            for fv in second["factorValues"]
        }
        assert first_values["treatment"] == "CompoundA"
        assert second_values["treatment"] == "CompoundB"
        assert first_values["well"] == "A1"
        assert second_values["well"] == "B1"

    def test_condition_text_factors_are_captured(self, study):
        assert _values(study, "treatment") == {("CompoundA", None), ("CompoundB", None)}
        assert _values(study, "time_point") == {("24h", None)}


class TestQuotesAndUnits:
    def test_molar_concentration_carries_the_micromolar_unit(self, study):
        assert _values(study, "concentration") == {
            ("10", "micromolar"),
            ("5", "micromolar"),
        }

    def test_percent_excipient_dose_keeps_the_percent_unit(self, study):
        assert _values(study, "excipient_concentration") == {("1", "percent")}
        assert _values(study, "excipient") == {("glycerol", None)}


class TestFactorDeclaration:
    def test_every_referenced_factor_is_declared(self, study):
        referenced = {
            fv["category"]["@id"]
            for sample in study.materials["samples"]
            for fv in sample.get("factorValues", [])
        }
        declared = {factor["@id"] for factor in study.factors}
        assert referenced <= declared

    def test_no_empty_declared_factor(self, study):
        for factor in study.factors:
            name = factor.get("@id", "").rsplit("/", 1)[-1]
            assert _values(study, name), f"declared factor {name} has no values"

    def test_no_workflow_placeholder(self, study):
        assert not any("#workflow" in str(process.process_id) for process in study.process_sequence)


class TestNoteOnlyRecord:
    def test_note_only_record_is_documentation_without_factors(self, generator, tmp_path):
        folder = _make_study(
            tmp_path,
            doc_id="2002",
            title="Documentation note",
            plain_text="Protocol note.",
            conditions=[],
            attachments=["protocol.docx"],
            slug="Documentation-note",
        )
        study = generator.generate_study(folder, "inv_neutral", "study_ELN2002")
        assert {assay.assay_type_key for assay in study.assays} == {"documentation"}
        assert study.factors == []
        for sample in study.materials["samples"]:
            assert not sample.get("factorValues")


def _eln_with_attachments(*names: str) -> dict:
    """Return a minimal ELN sidecar carrying *names* as present attachments."""
    return {
        "docId": "3001",
        "title": "Attachment routing",
        "plain_text": "Signal recorded during the run.",
        "conditions": [],
        "attachment_records": [
            {
                "present": True,
                "copied": True,
                "extension": Path(name).suffix.lstrip("."),
                "fileName": name,
                "name": name,
            }
            for name in names
        ],
    }


class TestAttachmentAssayKeysHook:
    """The optional semantics hook replaces (never unions) MIME routing."""

    def test_neutral_semantics_keep_builtin_routing(self, generator, neutral_profile):
        keys = generator._attachment_assay_keys(_eln_with_attachments("analysis.xlsx"))
        assert keys == ["fluorescence"]

    def test_profile_keys_replace_builtin_routing(self, generator, neutral_profile, monkeypatch):
        class StubSemantics(NeutralElnSemantics):
            def attachment_assay_keys(self, eln, frap_series=False):
                return ["custom_assay"]

        monkeypatch.setattr(get_profile(), "get_eln_semantics", lambda: StubSemantics())
        keys = generator._attachment_assay_keys(_eln_with_attachments("analysis.xlsx"))
        # A non-empty hook result replaces the MIME map instead of unioning.
        assert keys == ["custom_assay"]
        assert "fluorescence" not in keys

    def test_custom_extension_is_routed_by_the_hook(self, generator, neutral_profile, monkeypatch):
        class StubSemantics(NeutralElnSemantics):
            def attachment_assay_keys(self, eln, frap_series=False):
                return ["custom_assay"]

        monkeypatch.setattr(get_profile(), "get_eln_semantics", lambda: StubSemantics())
        keys = generator._attachment_assay_keys(_eln_with_attachments("read.ab1"))
        assert keys == ["custom_assay"]

    def test_empty_hook_result_keeps_builtin_routing(self, generator, neutral_profile, monkeypatch):
        class StubSemantics(NeutralElnSemantics):
            def attachment_assay_keys(self, eln, frap_series=False):
                return []

        monkeypatch.setattr(get_profile(), "get_eln_semantics", lambda: StubSemantics())
        keys = generator._attachment_assay_keys(_eln_with_attachments("analysis.xlsx"))
        assert keys == ["fluorescence"]

    def test_object_without_the_hook_keeps_builtin_routing(
        self, generator, neutral_profile, monkeypatch
    ):
        monkeypatch.setattr(get_profile(), "get_eln_semantics", lambda: object())
        keys = generator._attachment_assay_keys(_eln_with_attachments("analysis.xlsx"))
        assert keys == ["fluorescence"]

    def test_raising_hook_falls_back_to_builtin_routing(
        self, generator, neutral_profile, monkeypatch
    ):
        class StubSemantics(NeutralElnSemantics):
            def attachment_assay_keys(self, eln, frap_series=False):
                raise RuntimeError("hook failed")

        monkeypatch.setattr(get_profile(), "get_eln_semantics", lambda: StubSemantics())
        keys = generator._attachment_assay_keys(_eln_with_attachments("analysis.xlsx"))
        assert keys == ["fluorescence"]

    def test_hook_receives_frap_series(self, generator, neutral_profile, monkeypatch):
        seen = {}

        class StubSemantics(NeutralElnSemantics):
            def attachment_assay_keys(self, eln, frap_series=False):
                seen["frap_series"] = frap_series
                return []

        monkeypatch.setattr(get_profile(), "get_eln_semantics", lambda: StubSemantics())
        generator._attachment_assay_keys(_eln_with_attachments("deck.pptx"), frap_series=True)
        assert seen["frap_series"] is True


class TestElnAssayKeywordVeto:
    """``-phrase`` entries in profile keywords veto their key."""

    @staticmethod
    def _patch_keywords(monkeypatch, keywords):
        monkeypatch.setattr(get_profile(), "get_eln_text_assay_keywords", lambda: keywords)
        monkeypatch.setattr(
            get_profile(),
            "get_type_to_template",
            lambda: {key: f"{key}.json" for key in keywords},
        )

    def test_veto_suppresses_a_matching_key(self, generator, neutral_profile, monkeypatch):
        self._patch_keywords(
            monkeypatch,
            {"custom_assay": ["example_keyword", "-excluded phrase"]},
        )
        eln = {"title": "Run", "plain_text": "example_keyword plus excluded phrase"}
        assert generator._eln_assay_keys(eln) == []

    def test_key_is_assigned_without_the_veto_phrase(self, generator, neutral_profile, monkeypatch):
        self._patch_keywords(
            monkeypatch,
            {"custom_assay": ["example_keyword", "-excluded phrase"]},
        )
        eln = {"title": "Run", "plain_text": "example_keyword was used"}
        assert generator._eln_assay_keys(eln) == ["custom_assay"]

    def test_veto_only_affects_its_own_key(self, generator, neutral_profile, monkeypatch):
        self._patch_keywords(
            monkeypatch,
            {
                "custom_assay": ["example_keyword", "-excluded phrase"],
                "other_assay": ["other_keyword"],
            },
        )
        eln = {
            "title": "Run",
            "plain_text": "example_keyword and other_keyword with excluded phrase",
        }
        assert generator._eln_assay_keys(eln) == ["other_assay"]

    def test_matching_is_word_bounded(self, generator, neutral_profile, monkeypatch):
        self._patch_keywords(monkeypatch, {"custom_assay": ["example_keyword"]})
        eln = {"title": "Run", "plain_text": "example_keywords were used"}
        assert generator._eln_assay_keys(eln) == []
