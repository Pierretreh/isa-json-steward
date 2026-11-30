"""Group-2 generator fixes (dose binding, global factors, source, ids).

Builds a synthetic staging folder + sibling ``.eln.json`` sidecar and runs
``ISAJsonGenerator.generate_study`` — no real dataset required.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_archive import extract_conditions
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.config_loader import get_profile, set_profile

_PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / "domain-profile"

_HTML = (
    "<p>BL21 (DE3) lysate expression, sonication. "
    "Everything 1 hour 37 °C. Stock: Eylea 40 mg/ml 348 uM. "
    "concentrator concentrators dilutions dilute.</p>"
    "<p>E4 (1) 2.25 uM pVV019 + 1.8 uM Eylea + 1 uM PPEP1<br>"
    "E5 (2) 0.5 uM pVV019 + 0.4 uM Eylea + 1 uM PPEP1<br>"
    "E6 (3) C + pVV024<br>"
    "E7 (4) C \u2013 pVV006<br>"
    "E8 (5) 10 x dil = 0.48 uM pVV019</p>"
)


@pytest.fixture
def profile():
    if not (_PROFILE_DIR / "config" / "factor_extraction_rules.json").is_file():
        pytest.skip("domain-profile not available")
    return set_profile(str(_PROFILE_DIR))


@pytest.fixture
def staging(tmp_path: Path) -> Path:
    folder = tmp_path / "INM99999_Test"
    folder.mkdir()
    (folder / "attachments").mkdir()
    (folder / "attachments" / "readout.xlsx").write_bytes(b"PK\x03\x04")
    sidecar = {
        "schema": "isa-inm/eln-document/1",
        "docId": "99999",
        "studyId": "study_INM99999",
        "title": "Analysis of 900-901 vitreous buffer",
        "slug": "Test",
        "folder": "INM99999_Test",
        "author": "test@example.com",
        "creationDate": "2026-01-01T00:00:00Z",
        "lastModifiedDate": "2026-01-01T00:00:00Z",
        "folderId": "1",
        "folderName": "notebook",
        "plain_text": (
            "BL21 (DE3) lysate expression sonication.\n"
            "Everything 1 hour 37 \u00b0C\n"
            "Stock: Eylea 40 mg/ml 348 uM\n"
            "concentrator concentrators dilutions dilute\n"
        ),
        "conditions": extract_conditions(_HTML, title="Analysis of 900-901"),
        "attachment_records": [
            {
                "present": True,
                "copied": True,
                "extension": "xlsx",
                "fileName": "readout.xlsx",
                "name": "readout.xlsx",
            }
        ],
        "missing_binaries": [],
        "record_name": "doc.xml",
    }
    (tmp_path / "INM99999_Test.eln.json").write_text(
        json.dumps(sidecar), encoding="utf-8"
    )
    return folder


def _values(study, name):
    out = set()
    for sample in study.materials["samples"]:
        for fv in sample.get("factorValues") or []:
            if (fv.get("category") or {}).get("@id", "").endswith("/" + name):
                value = fv.get("value") or {}
                unit = (value.get("unit") or {}).get("annotationValue")
                out.add((value.get("annotationValue"), unit))
    return out


@pytest.fixture
def study(profile, staging):
    gen = ISAJsonGenerator(str(get_profile().get_templates_root() / "assay_templates"))
    return gen.generate_study(staging, "inv_inm", "study_INM99999")


class TestGroup2GeneratorFixes:
    def test_one_sample_per_condition(self, study):
        assert len(study.materials["samples"]) == 5

    def test_doses_bind_per_condition_not_stock(self, study):
        assert _values(study, "protein_concentration") == {
            ("2.25", "micromolar"),
            ("0.5", "micromolar"),
            ("0.48", "micromolar"),
        }
        assert _values(study, "eylea_concentration") == {
            ("1.8", "micromolar"),
            ("0.4", "micromolar"),
        }
        assert _values(study, "ppep1_concentration") == {("1", "micromolar")}
        # The document-level Eylea stock (348 µM) never reaches a sample.
        assert ("348", "micromolar") not in _values(study, "eylea_concentration")

    def test_global_incubation_attached_to_every_sample(self, study):
        assert _values(study, "incubation_time") == {("1h", None)}
        assert _values(study, "incubation_temperature") == {("37°C", None)}

    def test_control_types(self, study):
        assert _values(study, "control_type") == {
            ("positive control", None),
            ("negative control", None),
        }

    def test_process_steps_canonical(self, study):
        steps = {v[0] for v in _values(study, "process_step")}
        assert {"concentration", "dilution"} <= steps
        assert not ({"concentrator", "concentrators", "dilutions", "dilute"} & steps)

    def test_x_dilution_is_not_an_excipient_dose(self, study):
        # "10 x dil" in the condition text is a dilution multiplier, not an
        # excipient concentration: reporting it as "10x" under
        # excipient_concentration (with no unit) was the Group-2 defect.
        assert _values(study, "excipient_concentration") == set()

    def test_lysate_source_naming(self, study):
        sources = study.materials["sources"]
        assert len(sources) == 1
        assert sources[0]["name"] == "Source_E_coli_BL21(DE3)_lysate"
        cats = {
            c["category"]["@id"]: (c.get("value") or {}).get("annotationValue")
            for c in sources[0]["characteristics"]
        }
        assert cats["#characteristic_category/organism"] == "Escherichia coli"
        assert "pVV019" in cats["#characteristic_category/construct"]
        assert "#characteristic_category/cell_type" not in cats

    def test_process_ids_are_unique(self, study):
        ids = [p.process_id for p in study.process_sequence]
        assert len(ids) == len(set(ids))

    def test_ledger_label_derived_from_copied(self, study):
        labels = [c.get("name", "") for c in study.comments]
        attachment_labels = [name for name in labels if name.startswith("Attachments")]
        assert attachment_labels
        assert any("copied" in name for name in attachment_labels)
        assert all("not imported" not in name for name in attachment_labels)

    def test_no_empty_declared_factors(self, study):
        declared = {f.get("@id", "").rsplit("/", 1)[-1] for f in study.factors}
        # Every declared factor must be carried by at least one sample.
        for name in declared:
            assert _values(study, name), f"declared factor {name} has no values"


class TestEmptyFactorSuppression:
    def test_growth_temp_time_not_declared_without_global_incubation(
        self, profile, tmp_path: Path
    ):
        folder = tmp_path / "INM99998_Test"
        folder.mkdir()
        sidecar = {
            "docId": "99998",
            "title": "Analysis of 900",
            "plain_text": (
                "BL21 (DE3) lysate expression. grew for 5 hours at 18 \u00b0C. "
                "Expression continued for 20 hours."
            ),
            "conditions": extract_conditions(
                "<p>E4 (1) 2.25 uM pVV019 + 1.8 uM Eylea</p>", title="x"
            ),
            "attachment_records": [],
            "missing_binaries": [],
            "record_name": "doc.xml",
        }
        (tmp_path / "INM99998_Test.eln.json").write_text(
            json.dumps(sidecar), encoding="utf-8"
        )
        gen = ISAJsonGenerator(
            str(get_profile().get_templates_root() / "assay_templates")
        )
        study = gen.generate_study(folder, "inv_inm", "study_INM99998")
        names = {f.get("@id", "").rsplit("/", 1)[-1] for f in study.factors}
        assert "incubation_temperature" not in names
        assert "incubation_time" not in names


class TestManifestScopeAndFileParity:
    def test_cumulative_totals_describe_on_disk_studies(self, tmp_path):
        from utils.batch.batch_processor import BatchProcessor

        inv = tmp_path / "inv_x"
        study_dir = inv / "studies" / "study_INM1"
        (study_dir / "eln").mkdir(parents=True)
        (study_dir / "study.json").write_text(
            json.dumps(
                {
                    "identifier": "study_INM1",
                    "materials": {"samples": [{"@id": "#sample/1"}, {"@id": "#sample/2"}]},
                    "assays": [{"dataFiles": [{"name": "a.xlsx"}, {"name": "b.pptx"}]}],
                }
            ),
            encoding="utf-8",
        )
        (study_dir / "eln" / "attachment_ledger.json").write_text(
            json.dumps({"copied": ["a.xlsx"]}), encoding="utf-8"
        )
        totals = BatchProcessor._cumulative_totals(inv)
        assert totals["studies"] == 1
        assert totals["study_ids"] == ["study_INM1"]
        assert totals["samples"] == 2
        assert totals["data_files"] == 2
        assert totals["attachments_copied"] == 1

    def test_verify_study_files_flags_missing(self, tmp_path):
        from utils.batch.file_organizer import FileOrganizer

        inv = tmp_path / "inv_y"
        study_dir = inv / "studies" / "study_INM2"
        (study_dir / "files" / "original").mkdir(parents=True)
        (study_dir / "files" / "original" / "present.xlsx").write_bytes(b"x")
        (study_dir / "eln" / "attachments").mkdir(parents=True)
        (study_dir / "eln" / "attachments" / "present.xlsx").write_bytes(b"x")
        (study_dir / "eln" / "attachment_ledger.json").write_text(
            json.dumps({"copied": ["present.xlsx", "gone.xlsx"]}), encoding="utf-8"
        )
        studies = [
            {
                "identifier": "study_INM2",
                "assays": [{"dataFiles": [{"name": "present.xlsx"}, {"name": "missing.docx"}]}],
            }
        ]
        result = FileOrganizer("inv_y").verify_study_files(inv, studies)
        assert result["ok"] is False
        kinds = {(m["kind"], m["name"]) for m in result["missing"]}
        assert ("dataFile", "missing.docx") in kinds
        assert ("attachment", "gone.xlsx") in kinds
        assert (inv / "file_parity.json").is_file()
