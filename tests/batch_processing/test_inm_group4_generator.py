"""Group-4 INM fixes (construct vs removed tag, protein dose, Eylea stock,
assay routing, prose controls, organism, investigation comments, parity).

Builds synthetic staging folders + sibling ``.eln.json`` sidecars and runs
``ISAJsonGenerator.generate_study`` — no real dataset required.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_archive import extract_conditions
from utils.batch.file_organizer import FileOrganizer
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


def _make_study(
    tmp_path: Path,
    html,
    title: str,
    plain_text: str,
    attachments=None,
    doc_id: str = "99991",
    folder_slug: str = "Test",
):
    # ``html=None`` means "the sidecar's prose IS the record body" (the real
    # importer also stores the stripped narrative in ``plain_text``).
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
    return gen.generate_study(
        folder, "inv_inm", f"study_INM{doc_id}"
    )


class TestConstructVersusRemovedTag:
    """S3: "without MBP" must not become the treatment."""

    LESSATE_TEXT = (
        "Analysis of pVV019 without MBP in presence of Eylea as well as "
        "1% hypromellose from Pharmacy.\n"
        "20 uM pVV019 wo MBP was detected. Different hypromellose timing "
        "and temperature.\n"
        "37\u00b0C, 1 hour, 25 \u00b0C, 1 hour, 25 \u00b0C 10 minutes\n"
        "After the effect the mixture was diluted into VH buffer 1:10, 1:80\n"
    )

    def test_construct_is_treatment_and_mbp_is_modifier(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 20uM 019 without MBP + 1% hypromellose",
            self.LESSATE_TEXT,
            folder_slug="Purified-20uM-019-without-MBP",
            doc_id="112734",
        )
        assert _values(study, "treatment") == {"pVV019"}
        assert "ohne MBP" in _values(study, "modifier")
        sources = study.materials["sources"]
        assert sources and sources[0]["name"].startswith("Source_E_coli")
        construct = [
            ch["value"]["annotationValue"]
            for ch in sources[0]["characteristics"]
            if ch["category"]["@id"].endswith("/construct")
        ]
        assert construct == ["pVV019"]

    def test_time_temperature_arms_and_dilutions(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 20uM 019 without MBP + 1% hypromellose",
            self.LESSATE_TEXT,
            folder_slug="Purified-20uM-019-without-MBP-tt",
            doc_id="112735",
        )
        samples = study.materials["samples"]
        assert len(samples) == 6  # 3 time x temperature pairs x 2 dilutions
        assert _values(study, "incubation_temperature") == {"37\u00b0C", "25\u00b0C"}
        assert _values(study, "incubation_time") == {"1h", "10min"}
        assert _values(study, "dilution_ratio") == {"1:10", "1:80"}


class TestDocumentProteinConcentration:
    """S4: the record-level working protein dose reaches factorValues."""

    PROSE = (
        "20 uM was measured in presence of PPEP1, Eylea and Hypromellose "
        "1%, 0.75%, 0.5% 0.3% Hypromellose from pharmacy\n"
        "After an hour at 37 \u00b0C protein mixture was diluted into "
        "vitreous humor buffer in 1:1 ratio\n"
        "pVV019 106 uM\n"
        "Eylea 40 mg/ml = 348 uM\n"
        "PPEP1 52 uM\n"
    )

    def test_document_dose_not_stock(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>pVV019 hypromellose 1% 1:1</p><p>pVV019 hypromellose 0.3% 1:1</p>",
            "Purified 20uM 019 different conc of Hypromellose from pharmacy",
            self.PROSE,
            folder_slug="Purified-20uM-019-pharmacy",
            doc_id="89039",
        )
        assert _values(study, "protein_concentration") == {"20"}
        assert len(study.materials["samples"]) == 2

    def test_eylea_stock_is_not_stamped_and_ratio_applies(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 20uM 019 different conc of Hypromellose from pharmacy",
            self.PROSE,
            folder_slug="Purified-20uM-019-pharmacy-2",
            doc_id="89040",
        )
        assert "348" not in _values(study, "eylea_concentration")
        assert _values(study, "eylea_concentration") == {"16"}

    def test_grade_is_carried_in_the_excipient_value(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 20uM 019 different conc of Hypromellose from pharmacy",
            self.PROSE,
            folder_slug="Purified-20uM-019-grade",
            doc_id="89041",
        )
        assert _values(study, "excipient") == {"hypromellose (pharmacy)"}


class TestAssayRoutingAndPhantomAssays:
    """S7: pptx -> microscopy, "Microscopy of ..." docx -> microscopy."""

    def test_pptx_and_microscopy_docx_route_to_microscopy(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>Protein (20 uM) was mixed with aflibercept as well as PPEP1 "
            "in presence of 1.5%, 1.25% methylcellulose.</p>",
            "Purified pVV019 different concentration of methylcellulose",
            (
                "Protein (20 uM) was mixed with aflibercept as well as PPEP1 "
                "in presence of 1.5%, 1.25% methylcellulose.\n"
                "After an hour at 37 \u00b0C protein mixture was diluted into "
                "vitreous humor buffer in 1:1 ratio\n"
                "Microscopy of purified pVV019 different additives.docx\n"
            ),
            attachments=[
                "purified.xlsx",
                "gallery.pptx",
            ],
            folder_slug="Purified-pVV019-mcellulose",
            doc_id="80637",
        )
        names = [assay.assay_name for assay in study.assays]
        microscopy = [a for a in study.assays if a.assay_type_key == "microscopy"]
        assert microscopy and microscopy[0].data_files
        assert not any(a.assay_type_key == "documentation" for a in study.assays)
        assert names


class TestProseControls:
    """S11: additive-free arms are typed negative controls."""

    def test_additive_free_control_is_typed_and_excipient_free(
        self, profile, tmp_path
    ):
        html = (
            "<p>Protein (20 uM, 4 uM and 0.5 uM) was mixed with aflibercept "
            "as well as PPEP1 in presence of 5% PEG8000, 0.5% methylcellulose, "
            "or 0.5% HA</p>"
            "<p>Samples without addition of additives were also analyzed.</p>"
        )
        plain = (
            "Protein (20 uM, 4 uM and 0.5 uM) was mixed with aflibercept as "
            "well as PPEP1 in presence of 5% PEG8000, 0.5% methylcellulose, "
            "or 0.5% HA\n"
            "After an hour at 37 \u00b0C protein mixture was diluted into "
            "vitreous humor buffer in 1:1 ratio. Samples without addition of "
            "additives were also analyzed.\n"
        )
        study = _make_study(
            tmp_path,
            html,
            "Purified pVV019 5%PEG, 0.5%mcellulose, 0.5%HA",
            plain,
            folder_slug="Purified-pVV019-PEG-mcellulose-HA",
            doc_id="79633",
        )
        samples = study.materials["samples"]
        assert len(samples) == 12  # 4 additive conditions x 3 protein doses
        assert "hyaluronic acid" in _values(study, "excipient")
        assert "negative control" in _values(study, "control_type")
        typed = [
            s
            for s in samples
            if any(
                fv["category"]["@id"].endswith("/control_type")
                for fv in s.get("factorValues") or []
            )
        ]
        assert len(typed) == 3
        # A control arm never carries an excipient.
        for sample in typed:
            cats = {fv["category"]["@id"].rsplit("/", 1)[-1] for fv in sample["factorValues"]}
            assert "excipient" not in cats


class TestZeroValueDeclarations:
    """S8: no declared-but-unreferenced factor."""

    def test_note_only_record_declares_no_factor(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>Heatmaps.pptx</p><p>Protein concentration.docx</p>",
            "Results from analysis 018-060",
            "Heatmaps.pptx\nProtein concentration.docx\n",
            attachments=["Heatmaps.pptx", "Protein concentration.docx"],
            folder_slug="Results-from-analysis",
            doc_id="27515",
        )
        assert study.factors == []

    def test_no_empty_declared_factor_on_series_record(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 20uM 019 different conc Merck Hypromellose",
            "20 uM pVV019\nDifferent Hypromellose concnetrations "
            "(1.5%, 1.25% solution).\n"
            "Try the same thing but with 20uM, 4 uM and 0.5 uM 019 in "
            "presence of 0.75% hypromellose\n"
            "Eylea 40 mg/ml = 348 uM\nPPEP1 52 uM\n",
            folder_slug="Purified-20uM-019-merck",
            doc_id="87111",
        )
        referenced = set()
        for sample in study.materials["samples"]:
            for fv in sample.get("factorValues") or []:
                referenced.add(fv["category"]["@id"].rsplit("/", 1)[-1])
        declared = {f["@id"].rsplit("/", 1)[-1] for f in study.factors}
        assert declared == referenced
        assert "concentration" not in declared


class TestOrganismPolicy:
    """S12: deterministic INM organism."""

    def test_recombinant_pvv_record_is_ecoli_expression(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            None,
            "Purified 20uM 019 different conc of Hypromellose from pharmacy",
            "20 uM pVV019 was measured in presence of Hypromellose 1%\n",
            folder_slug="Purified-20uM-019-org",
            doc_id="89042",
        )
        source = study.materials["sources"][0]
        assert source["name"] == "Source_E_coli_BL21(DE3)_expression"
        organism = [
            ch["value"]["annotationValue"]
            for ch in source["characteristics"]
            if ch["category"]["@id"].endswith("/organism")
        ]
        assert organism == ["Escherichia coli"]

    def test_lysis_record_keeps_the_lysate_source(self, profile, tmp_path):
        study = _make_study(
            tmp_path,
            "<p>Lysate 023 and 006</p>",
            "Lysate 023 and 006 w wo PPEP1",
            "Lysis in BL21(DE3) with lysozyme, sonication.\n",
            folder_slug="Lysate-023-and-006",
            doc_id="95587",
        )
        assert study.materials["sources"][0]["name"].endswith("_lysate")


class TestInvestigationComments:
    """S14: deduplicated names, no generation timestamp."""

    def test_comments_are_unique_and_timestamp_free(self, profile):
        gen = ISAJsonGenerator(
            str(get_profile().get_templates_root() / "assay_templates")
        )
        comments = gen._build_investigation_comments()
        names = [c["name"] for c in comments]
        assert len(names) == len(set(names))
        assert "Generation date" not in names
        assert names.count("Generated by") == 1


class TestFileParity:
    """S16: parity covers dataFiles and eln/attachments."""

    def test_ledger_attachment_and_datafile_are_verified(self, tmp_path):
        inv = tmp_path / "inv"
        study_path = inv / "studies" / "study_INM1"
        (study_path / "eln" / "attachments").mkdir(parents=True)
        (study_path / "files" / "original").mkdir(parents=True)
        (study_path / "eln" / "attachments" / "present.docx").write_bytes(b"x")
        (study_path / "files" / "original" / "image.png").write_bytes(b"x")
        (study_path / "eln" / "attachment_ledger.json").write_text(
            json.dumps(
                {
                    "attachments": [
                        {"fileName": "present.docx", "present": True, "copied": True},
                        {"fileName": "gone.docx", "present": True, "copied": True},
                    ]
                }
            ),
            encoding="utf-8",
        )
        study = {
            "identifier": "study_INM1",
            "assays": [
                {
                    "dataFiles": [
                        {"name": "image.png"},
                        {"name": "attachments/missing.xlsx"},
                    ]
                }
            ],
        }
        organizer = FileOrganizer("inv_parity")
        result = organizer.verify_study_files(inv, [study])
        assert result["ok"] is False
        kinds = {(m["kind"], m["name"]) for m in result["missing"]}
        assert ("attachment", "gone.docx") in kinds
        assert ("dataFile", "attachments/missing.xlsx") in kinds
        assert all(m["name"] != "present.docx" for m in result["missing"])

    def test_validator_resolves_eln_attachments(self, tmp_path):
        from utils.batch.validator import DataFileValidator

        inv = tmp_path / "inv"
        target = inv / "studies" / "study_INM1" / "eln" / "attachments"
        target.mkdir(parents=True)
        (target / "record.docx").write_bytes(b"x")
        validator = DataFileValidator()
        found = validator._find_file(
            "attachments/record.docx", inv, "study_INM1", "assay_INM1_documentation"
        )
        assert found is not None
        assert Path(found).name == "record.docx"
        assert (
            validator._find_file(
                "attachments/absent.docx", inv, "study_INM1", "assay_INM1_documentation"
            )
            is None
        )
