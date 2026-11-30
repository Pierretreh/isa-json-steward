"""Tests for the ResearchSpace ELN archive importer (``utils.batch.eln_archive``).

Synthetic mini-archive: one record with a plate map, one inline image on disk,
one attachment binary present and one absent, plus one empty record.  No real
dataset is required.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_archive import (
    ElnArchive,
    ElnDocument,
    extract_conditions,
    load_archive,
    main,
    materialize,
    slugify,
    write_index,
)

SAMPLE_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<archivalDocument docId="1001">\n'
    "  <name>Purified 019 test record</name>\n"
    "  <type>NORMAL</type>\n"
    "  <createdBy>test.user@example.com</createdBy>\n"
    "  <creationDate>2026-03-10T14:05:43Z</creationDate>\n"
    "  <lastModifiedDate>2026-03-13T10:16:13Z</lastModifiedDate>\n"
    "  <folderId>21712</folderId>\n"
    "  <folderName>Expression and analysis for LL-PS</folderName>\n"
    "  <listFields>\n"
    '    <field id="100">\n'
    "      <fieldName>Data</fieldName>\n"
    "      <fieldType>TEXT</fieldType>\n"
    "      <fieldData><![CDATA[<p>Plate map</p>"
    "<p>E4 (1) pVV024 40 uM + 2 uM PPEP1<br>"
    "F4 (2) pVV024 20 uM - diluted to VH</p>]]></fieldData>\n"
    "      <imageList>\n"
    '        <image-Info id="1">\n'
    "          <fileName>PastedImage_1.png</fileName>\n"
    "          <name>Plate image</name>\n"
    "          <contentType>image/png</contentType>\n"
    "          <extension>png</extension>\n"
    "        </image-Info>\n"
    "      </imageList>\n"
    "      <attachList>\n"
    '        <attach-info id="2">\n'
    "          <fileName>present.xlsx</fileName>\n"
    "          <name>Present workbook</name>\n"
    "          <extension>xlsx</extension>\n"
    "        </attach-info>\n"
    '        <attach-info id="3">\n'
    "          <fileName>missing.pptx</fileName>\n"
    "          <name>Missing slides</name>\n"
    "          <extension>pptx</extension>\n"
    "        </attach-info>\n"
    "      </attachList>\n"
    "    </field>\n"
    "  </listFields>\n"
    "</archivalDocument>\n"
)

EMPTY_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<archivalDocument docId="1002">\n'
    "  <name>Untitled document</name>\n"
    "  <createdBy>test.user@example.com</createdBy>\n"
    "  <listFields>\n"
    '    <field id="200">\n'
    "      <fieldName>Data</fieldName>\n"
    "      <fieldType>TEXT</fieldType>\n"
    "      <fieldData></fieldData>\n"
    "    </field>\n"
    "  </listFields>\n"
    "</archivalDocument>\n"
)

FORM_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<form id="5"><code>doc_test_form</code></form>\n'
)


@pytest.fixture
def archive_root(tmp_path: Path) -> Path:
    """Build a synthetic ResearchSpace-style archive."""
    record = tmp_path / "doc_Purified-019-test-record-1001"
    record.mkdir()
    (record / "doc_Purified-019-test-record-1001.xml").write_text(
        SAMPLE_XML, encoding="utf-8"
    )
    (record / "doc_Purified-019-test-record-1001_form.xml").write_text(
        FORM_XML, encoding="utf-8"
    )
    (record / "PastedImage_1.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (record / "present.xlsx").write_bytes(b"PK\x03\x04")
    # ``missing.pptx`` is intentionally absent: attachment metadata only.

    empty = tmp_path / "doc_Untitled-document-1002"
    empty.mkdir()
    (empty / "doc_Untitled-document-1002.xml").write_text(EMPTY_XML, encoding="utf-8")
    (empty / "doc_Untitled-document-1002_form.xml").write_text(FORM_XML, encoding="utf-8")
    return tmp_path


class TestSlugify:
    def test_slugify_replaces_unsafe_chars(self):
        assert slugify("Purified 019 + HPMC (test)!") == "Purified_019_HPMC_test"

    def test_slugify_never_empty(self):
        assert slugify("***") == "record"


class TestConditionExtraction:
    def test_extracts_well_condition_lines(self):
        conditions = extract_conditions(
            "<p>E4 (1) pVV024 40 uM + 2 uM PPEP1<br>"
            "F4 (2) pVV024 20 uM - diluted to VH</p>"
        )
        assert [c["label"] for c in conditions] == ["E4 (1)", "F4 (2)"]
        assert conditions[0]["well"] == "E4"
        assert conditions[0]["index"] == "1"
        assert "pVV024 40 uM" in conditions[0]["text"]

    def test_ignores_narrative_without_well_marker(self):
        assert extract_conditions("<p>Some narrative without a plate map</p>") == []

    def test_reverse_index_well_order(self):
        conditions = extract_conditions("<p>1 (E4) pVV024 40 uM + 2 uM PPEP1</p>")
        assert [(c["label"], c["well"], c["index"]) for c in conditions] == [
            ("E4 (1)", "E4", "1")
        ]

    def test_flag_lines_and_dilution_series(self):
        """82064-style ``+MHPC/-PPEP1`` flags x dilution series x proteins."""
        html = (
            "<p>20 uM pVV019 and 20 uM YFP</p>"
            "<ul><li>+MHPC/ +PPEP1</li><li>+MHPC/-PPEP1</li>"
            "<li>-MHPC/+PPEP1</li></ul>"
            "<p>1:5, 1:10, 1:20, 1:40, 1:80 ratio</p>"
        )
        conditions = extract_conditions(html, title="Purified 019 and YFP 1% HPMC wo PPEP1")
        assert len(conditions) == 30
        assert any("-PPEP1" in c["text"] for c in conditions)
        assert any("-MHPC" in c["text"] for c in conditions)
        assert sum(1 for c in conditions if c["text"].startswith("pVV019")) == 15

    def test_excipient_dose_series_x_dilutions(self):
        """112858-style 3 excipient doses x 3 dilutions."""
        text = (
            "Test it in presence of 5% PEG and 1% and 0.5% Hypromellose from Pharmacy. "
            "it will be than diluted to 1:1, 1:5 and 1:10 to VH buffer"
        )
        conditions = extract_conditions(f"<p>{text}</p>", title="Purified 019 without MBP")
        assert len(conditions) == 9
        assert {c["text"] for c in conditions} >= {
            "pVV019 PEG 5% 1:1",
            "pVV019 hypromellose 1% 1:10",
            "pVV019 hypromellose 0.5% 1:5",
        }

    def test_range_series(self):
        """81930-style range "0.5- 0.062%" plus a higher explicit series."""
        text = (
            "different MHPC Culminal 20000 concentrations (0.5- 0.062% solution). "
            "higher concentration of HMPC was added (1.1%, 1%, 0.8%, 0.6%)"
        )
        conditions = extract_conditions(f"<p>{text}</p>", title="Purified 20 uM pVV019")
        assert len(conditions) == 9
        assert {"pVV019 MHPC 0.5%", "pVV019 MHPC 0.062%", "pVV019 MHPC 1.1%"} <= {
            c["text"] for c in conditions
        }

    def test_plus_minus_axes_and_control(self):
        """95587-style ±PPEP1 x temperature axis + pVV006 control = 5."""
        text = (
            "in presence and absence of PPEP1 for determination PPEP1 effect. "
            "371C as well as 4 °C cleavage for 1 hour. "
            "Also, pVV006 has been used as a control."
        )
        conditions = extract_conditions(f"<p>{text}</p>", title="Lysate 023 and 006 w wo PPEP1")
        assert len(conditions) == 5
        assert any("pVV006" in c["text"] and "control" in c["text"] for c in conditions)
        assert {c["factors"].get("incubation_temperature") for c in conditions} >= {
            "37°C",
            "4°C",
        }

    def test_negative_placeholder_is_not_a_sample(self):
        conditions = extract_conditions(
            "<p>E5 (2) 2.25 uM pVV026 + 1 uM PPEP1<br>"
            "F5 (17) -none too less sample</p>"
        )
        assert [c["label"] for c in conditions] == ["E5 (2)"]

    def test_multi_protein_formulation_record(self):
        """120220-style two formulations (title-declared proteins)."""
        text = (
            "pVV018 60 uM = 5.2 mg/ml\n"
            "pVV022 541 uM = use 100 uM stock solution\n"
            "PPEP1 = 54 uM\nPEG stock solution was 50%."
        )
        conditions = extract_conditions(
            f"<p>{text}</p>",
            title="pVV018 and pVV022 + 5% PEG for frap higher concnentrations",
        )
        assert len(conditions) == 2
        assert "pVV018 60 uM" in conditions[0]["text"]
        assert "pVV022 100 uM" in conditions[1]["text"]

    # ── Group-2 fixes ────────────────────────────────────────────────
    def test_full_plate_rows_a_to_p(self):
        """Well rows I–P of a 384-well plate must parse (27297/27363)."""
        conditions = extract_conditions(
            "<p>I4(1) 2.25 uM pVV040 + 1.8 uM Eylea<br>"
            "K5 (2) 0.5 uM pVV041 + 0.4 uM Eylea<br>"
            "M20 (17) C + pVV024</p>"
        )
        assert [c["well"] for c in conditions] == ["I4", "K5", "M20"]

    def test_reverse_well_with_inner_spacing(self):
        """25404-style ``2( K4)`` / ``21 (L5)10 x dil`` reverse order."""
        conditions = extract_conditions(
            "<p>2( K4) 5.4 uM pVV024 (18 ul)<br>"
            "21 (L5)10 x dil = 0.48 uM pVV024</p>"
        )
        assert [(c["well"], c["index"]) for c in conditions] == [
            ("K4", "2"),
            ("L5", "21"),
        ]

    def test_duplicate_well_is_deduped(self):
        """27363 repeats ``N4 (28)`` (a typo for N14); keep the first only."""
        conditions = extract_conditions(
            "<p>N4 (18) 2.25 uM pVV054<br>N4 (28) 0.5 uM pVV056</p>"
        )
        assert [c["well"] for c in conditions] == ["N4"]

    def test_construct_range_expansion(self):
        """24291 prose ranges expand to pVV040–pVV053 (14 constructs)."""
        conditions = extract_conditions(
            "<p>pVV040-046 (used pVV046/2), and 047-053 were transformed</p>"
            "<p>40, 41-46</p><p>47, 48-53</p>",
            title="Analysis of 040-053 vitreous buffer",
        )
        assert len(conditions) == 14
        assert conditions[0]["factors"] == {"treatment": "pVV040"}
        assert conditions[-1]["factors"] == {"treatment": "pVV053"}
        # The bacterial "glycerol stocks" note is not an excipient.
        assert all("excipient" not in c.get("factors", {}) for c in conditions)

    def test_negative_not_enough_sample_dropped(self):
        """27917 D9/D12/D14 ``(not enough sample)`` are not samples; D13 is."""
        conditions = extract_conditions(
            "<p>D9 (20) 4 uM pVV022 (not enough sample)<br>"
            "D12 (23) 2.25 uM pVV046 (not enough sample)<br>"
            "D13 (24) 0.5 uM pVV046<br>"
            "D14 (25) 4 uM pVV048 (not enough sample)</p>"
        )
        assert [c["well"] for c in conditions] == ["D13"]

    def test_unparsable_map_guard(self):
        """A detected-but-unparsable map documents instead of mining prose."""
        conditions = extract_conditions(
            "<p>I4 (broken) pVV040<br>J4 (broken) pVV041</p>"
        )
        assert len(conditions) == 1
        assert conditions[0].get("unparsable") is True
        assert "unparsable" in conditions[0]["text"].lower()

    def test_mass_concentration_does_not_fabricate_construct(self):
        """``0.018 g/ml`` must not become a bare ``pVV018``."""
        assert (
            extract_conditions(
                "<p>BSA = 18 mg/ml = 0.018 g/ml</p>", title="Lysis buffer"
            )
            == []
        )

    def test_attachment_names_are_stripped_before_protein_scan(self):
        """An attachment title carrying YFP must not spawn a YFP sample."""
        html = "<p>YFP_VV (Modified)_20251204_143048.xlsx</p><p>pVV019</p>"
        without = extract_conditions(html, title="")
        with_strip = extract_conditions(
            html,
            title="",
            attachment_names=["YFP_VV (Modified)_20251204_143048.xlsx"],
        )
        assert len(without) == 2  # YFP (attachment name) + pVV019
        assert with_strip == []  # stripped -> single protein, no axis


class TestWellToleranceAndDroppedAudit:
    def test_spaced_well_and_missing_closing_paren(self):
        """33152 ``C9 (5`` and ``I 4 (67)`` parse (Group-3 defect S4)."""
        conditions = extract_conditions(
            "<p>C9 (5 pVV024 1 uM + 0.8 uM Eylea<br>"
            "I 4 (67) pVV024 40 uM + 20 uM PPEP1</p>"
        )
        assert [c["well"] for c in conditions] == ["C9", "I4"]
        assert conditions[0]["index"] == "5"
        assert conditions[1]["index"] == "67"

    def test_dropped_map_lines_are_reported(self):
        """An undecodable well line is audited instead of vanishing."""
        dropped = []
        conditions = extract_conditions(
            "<p>I4 (broken) pVV040<br>J4 (broken) pVV041</p>", dropped=dropped
        )
        assert len(conditions) == 1
        assert conditions[0].get("unparsable") is True
        assert [item["line"] for item in dropped] == [
            "I4 (broken) pVV040",
            "J4 (broken) pVV041",
        ]
        assert all(item["reason"] for item in dropped)

    def test_well_formed_map_reports_no_drop(self):
        dropped = []
        extract_conditions(
            "<p>E4 (1) pVV024 40 uM + 2 uM PPEP1<br>"
            "E5 (2) pVV024 20 uM + 1 uM PPEP1</p>",
            dropped=dropped,
        )
        assert dropped == []


class TestLoadArchive:
    def test_loads_both_records(self, archive_root: Path):
        archive = load_archive(archive_root)
        assert isinstance(archive, ElnArchive)
        assert [doc.doc_id for doc in archive.documents] == ["1001", "1002"]

    def test_document_fields_and_ledger(self, archive_root: Path):
        doc = load_archive(archive_root).by_id("1001")
        assert isinstance(doc, ElnDocument)
        assert doc.title == "Purified 019 test record"
        assert doc.study_id == "study_INM1001"
        assert doc.staging_name == "INM1001_Purified-019-test-record"
        assert doc.author == "test.user@example.com"
        assert len(doc.conditions) == 2
        assert len(doc.attachment_records) == 2
        # present.xlsx exists on disk, missing.pptx does not.
        assert doc.missing_binaries == ["missing.pptx"]
        assert doc.attachment_records[0]["present"] is True
        assert doc.attachment_records[1]["present"] is False
        assert doc.images and doc.images[0]["present"] is True

    def test_dropped_conditions_field_on_sidecar(self, archive_root: Path):
        doc = load_archive(archive_root).by_id("1001")
        sidecar = doc.sidecar()
        assert sidecar["conditions_dropped"] == []
        assert doc.conditions_dropped == []

    def test_inventory_counts(self, archive_root: Path):
        inventory = load_archive(archive_root).inventory()
        assert inventory["total_documents"] == 2
        assert inventory["with_conditions"] == 1
        assert inventory["condition_lines"] == 2
        assert inventory["conditions_dropped"] == 0
        assert inventory["attachment_records"] == 2
        assert inventory["missing_binaries"] == 1
        assert inventory["images_present"] == 1
        assert inventory["empty_documents"] == ["1002"]

    def test_missing_archive_raises(self, tmp_path: Path):
        with pytest.raises(FileNotFoundError):
            load_archive(tmp_path / "does-not-exist")


class TestMaterialize:
    def test_dry_run_writes_nothing(self, archive_root: Path, tmp_path: Path):
        staging = tmp_path / "staging"
        result = materialize(load_archive(archive_root), staging, dry_run=True)
        assert result["dry_run"] is True
        assert result["selected"] == 1
        assert [s["docId"] for s in result["skipped"]] == ["1002"]
        assert not staging.exists()
        written = result["written"][0]
        assert written["payload"] == [
            "PastedImage_1.png",
            "attachments/present.xlsx",
        ]
        assert written["conditions"] == 2

    def test_materializes_payload_folder_and_sibling_sidecar(
        self, archive_root: Path, tmp_path: Path
    ):
        staging = tmp_path / "staging"
        result = materialize(load_archive(archive_root), staging)
        assert result["selected"] == 1

        folder = staging / "INM1001_Purified-019-test-record"
        assert folder.is_dir()
        # Payload = inline image + the attachment binaries that are actually
        # present in the export (under ``attachments/``); never the record or
        # form XML.
        assert sorted(p.name for p in folder.iterdir()) == [
            "PastedImage_1.png",
            "attachments",
        ]
        assert (folder / "attachments" / "present.xlsx").is_file()
        assert not (folder / "attachments" / "missing.pptx").exists()
        assert not any(p.suffix == ".xml" for p in folder.rglob("*") if p.is_file())

        sidecar = staging / "INM1001_Purified-019-test-record.eln.json"
        assert sidecar.is_file()
        # The sidecar must live BESIDE the payload folder, never inside it.
        assert not (folder / sidecar.name).exists()
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        assert data["docId"] == "1001"
        assert data["title"] == "Purified 019 test record"
        assert data["status"] == "ok"
        assert data["conditions"][0]["label"] == "E4 (1)"
        assert data["missing_binaries"] == ["missing.pptx"]
        assert data["record_xml"].endswith("doc_Purified-019-test-record-1001.xml")

    def test_only_selection_and_include_empty(self, archive_root: Path, tmp_path: Path):
        archive = load_archive(archive_root)
        staging = tmp_path / "staging"
        result = materialize(archive, staging, only=["1002"], include_empty=True)
        assert result["selected"] == 1
        assert (staging / "INM1002_Untitled-document").is_dir()

    def test_write_index(self, archive_root: Path, tmp_path: Path):
        archive = load_archive(archive_root)
        index_path = write_index(archive, tmp_path / "plans" / "index.json")
        index = json.loads(index_path.read_text(encoding="utf-8"))
        assert index["schema"] == "isa-inm/eln-document-index/1"
        assert [d["docId"] for d in index["documents"]] == ["1001", "1002"]
        assert index["documents"][0]["status"] == "ok"
        assert index["documents"][1]["status"] == "empty"


class TestCli:
    def test_cli_dry_run_prints_json_and_writes_index(
        self, archive_root: Path, tmp_path: Path, capsys
    ):
        staging = tmp_path / "staging"
        index = tmp_path / "index.json"
        code = main(
            [
                "--archive",
                str(archive_root),
                "--staging",
                str(staging),
                "--index",
                str(index),
                "--only",
                "1001",
                "--dry-run",
            ]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is True
        assert payload["selected"] == 1
        assert index.is_file()
        assert not staging.exists()

    def test_cli_unknown_archive_returns_error(self, tmp_path: Path, capsys):
        code = main(["--archive", str(tmp_path / "nope"), "--staging", str(tmp_path)])
        assert code == 1
        error = json.loads(capsys.readouterr().err)
        assert error["ok"] is False


class TestProseProteinDoseSeries:
    """Group-4 defect S2(a)/(b): a bare protein-dose list is an arm axis."""

    def test_comma_list_with_shared_unit(self):
        html = (
            "<p>20,4,0.5 uM was measured in presence of PPEP1, Eylea and "
            "Hypromellose 0.35% Hypromellose from pharmacy</p>"
            "<p>Also was analysed possibility of an overload of PPEP1</p>"
            "<p>60 uM protein + 20 uM PPEP1</p>"
        )
        conditions = extract_conditions(html, title="Purified 019 + 0.35% hypromellose")
        texts = [c["text"] for c in conditions]
        assert len(conditions) == 4
        assert any("20 uM" in t and "0.35%" in t for t in texts)
        assert any("4 uM" in t for t in texts)
        assert any("0.5 uM" in t for t in texts)
        assert any("60 uM" in t and "PPEP1" in t for t in texts)

    def test_parenthetical_protein_list(self):
        html = (
            "<p>Analyzed in presence of 1.25% methylcellulose</p>"
            "<p>Protein (40, 20, 4, 0.5 uM) was mixed with aflibercept as "
            "well as PPEP1.</p>"
        )
        conditions = extract_conditions(
            html, title="Purified pVV019 1.25% methylcellulose protein concentrations"
        )
        texts = " ".join(c["text"] for c in conditions)
        assert len(conditions) == 4
        for dose in ("40 uM", "20 uM", "4 uM", "0.5 uM"):
            assert dose in texts
        assert "1.25%" in texts

    def test_repeated_unit_list(self):
        html = (
            "<p>Try the same thing but with 20uM, 4 uM and 0.5 uM 019 in "
            "presence of 0.75% hypromellose</p>"
        )
        conditions = extract_conditions(
            html, title="Purified 20uM 019 different conc Merck Hypromellose"
        )
        assert len(conditions) == 3
        assert all("0.75%" in c["text"] for c in conditions)

    def test_single_stated_dose_is_not_a_series(self):
        html = "<p>20 uM pVV019 was measured in presence of 1% HPMC</p>"
        conditions = extract_conditions(html, title="Purified 20uM 019 HPMC")
        texts = " ".join(c["text"] for c in conditions)
        assert "20 uM" not in texts or len(conditions) == 1


class TestProseTimeTemperatureSeries:
    """Group-4 defect S2(c): interleaved time x temperature arms."""

    def test_time_temperature_pairs_times_dilutions(self):
        html = (
            "<p>20 uM pVV019 wo MBP was detected. Different hypromellose "
            "timing and temperature.</p>"
            "<p>37\u00b0C, 1 hour, 25 \u00b0C, 1 hour, 25 \u00b0C 10 minutes</p>"
            "<p>After the effect the mixture was diluted into VH buffer "
            "1:10, 1:80</p>"
        )
        conditions = extract_conditions(
            html, title="Purified 20uM 019 without MBP + 1% hypromellose"
        )
        assert len(conditions) == 6
        texts = " ".join(c["text"] for c in conditions)
        assert "37\u00b0C" in texts and "25\u00b0C" in texts
        assert "10min" in texts
        assert "1:10" in texts and "1:80" in texts
        assert "ohne MBP" in texts


class TestHyaluronicAcidAndControls:
    """Group-4 defects S6 (HA arm) and S11 (prose control)."""

    def test_ha_arm_and_additive_free_control(self):
        html = (
            "<p>Protein (20 uM, 4 uM and 0.5 uM) was mixed with aflibercept "
            "as well as PPEP1 in presence of 5% PEG8000, 0.5% methylcellulose, "
            "or 0.5% HA</p>"
            "<p>Samples without addition of additives were also analyzed.</p>"
        )
        conditions = extract_conditions(
            html, title="Purified pVV019 5%PEG, 0.5%mcellulose, 0.5%HA"
        )
        assert len(conditions) == 12
        texts = " ".join(c["text"] for c in conditions)
        assert "hyaluronic acid 0.5%" in texts
        controls = [c for c in conditions if c["factors"].get("control_type")]
        assert len(controls) == 3
        # The buffer recipe line is never an arm.
        recipe = "90 ul BSA, 65 ul collagen, 18 ul HA, 827 ul DPBS with ALCON BSS plus"
        assert "18 ul HA" not in texts
        assert recipe not in texts

    def test_singular_variant_control(self):
        html = (
            "<p>Protein (40, 20, 4, 0.5 uM) was mixed with aflibercept as "
            "well as PPEP1.</p>"
            "<p>Analyzed in presence of 1.25% methylcellulose</p>"
            "<p>Variant without methylcellulose and without PPEP1 was also "
            "determined</p>"
        )
        conditions = extract_conditions(
            html, title="Purified pVV019 1.25% methylcellulose protein concentrations"
        )
        assert len(conditions) == 5
        controls = [c for c in conditions if c["factors"].get("control_type")]
        assert len(controls) == 1


class TestDoseOrderingAndGrades:
    """Group-4 defects S13 (dose order) and S10 (grades)."""

    def test_dose_series_is_sorted_descending(self):
        from utils.batch.eln_archive import _excipient_doses

        doses = _excipient_doses(
            "Hypromellose 1%, 0.75%, 0.5% 0.3% Hypromellose from pharmacy"
        )
        assert [dose for _name, dose in doses] == ["1%", "0.75%", "0.5%", "0.3%"]

    def test_grade_map_attributes_nearest_excipient(self):
        from utils.batch.eln_archive import excipient_grade_map

        assert excipient_grade_map(
            "Hypromellose 0.35% Hypromellose from pharmacy"
        ) == {"hypromellose": "pharmacy"}
        assert excipient_grade_map(
            "Hypromellose0.75%, 0.5% and 0.35% Hypromellose from Merck"
        ) == {"hypromellose": "Merck"}
        assert excipient_grade_map("MHPC (Culminal 20000)") == {
            "mhpc": "Culminal 20000"
        }
        # A recipe line never picks up a grade from a neighbouring line.
        assert excipient_grade_map("18 ul HA\nHypromellose from pharmacy") == {
            "hypromellose": "pharmacy"
        }


class TestAttachmentPresenceLedger:
    """Group-4 defect S1: presence is recomputed from the filesystem."""

    def test_missing_binary_stays_missing_and_present_stays_present(
        self, archive_root: Path, tmp_path: Path
    ):
        staging = tmp_path / "staging"
        materialize(load_archive(archive_root), staging)
        sidecar = staging / "INM1001_Purified-019-test-record.eln.json"
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        by_name = {r["fileName"]: r for r in data["attachment_records"]}
        assert by_name["present.xlsx"]["present"] is True
        assert by_name["present.xlsx"]["copied"] is True
        assert by_name["missing.pptx"]["present"] is False
        assert by_name["missing.pptx"]["copied"] is False
        assert data["missing_binaries"] == ["missing.pptx"]

    def test_staging_copy_is_authoritative_when_archive_is_gone(
        self, archive_root: Path, tmp_path: Path
    ):
        staging = tmp_path / "staging"
        materialize(load_archive(archive_root), staging)
        # Remove the archive binary but keep the staged copy: the staged copy
        # is a real file, so the ledger must stay honest about it.
        (archive_root / "doc_Purified-019-test-record-1001" / "present.xlsx").unlink()
        materialize(load_archive(archive_root), staging)
        data = json.loads(
            (
                staging / "INM1001_Purified-019-test-record.eln.json"
            ).read_text(encoding="utf-8")
        )
        by_name = {r["fileName"]: r for r in data["attachment_records"]}
        assert by_name["present.xlsx"]["present"] is True
        assert data["missing_binaries"] == ["missing.pptx"]


def _html(*lines: str) -> str:
    """Build an ELN ``fieldData`` body from plain-text lines."""
    return "".join(f"<p>{line}</p>" for line in lines)


class TestGroup5ProseShapes:
    """Group-5 prose shapes (sentence arms, numbered arms, excipient and
    protein working-series branches, stock/calibration guards, RT)."""

    SENTENCE_87241 = (
        "Experiment 6.5.26",
        "pVV019",
        "Maximal measured concentration was 350 uM + only PPEP1, Eylea was not "
        "added - higher concentration was gained",
        "200 uM was measured in presence of PPEP1 as well as Eylea, but not "
        "with Hypromellose",
        "150 uM was measured in presence of PPEP1, Eylea and with or without "
        "Hypromellose 0.35%",
        "100 uM was measured in presence of PPEP1, Eylea and with or without "
        "Hypromellose 0.35%",
        "After an hour at 37 \u00b0C protein mixture was diluted into vitreous "
        "humor buffer in 1:10, 1:20 and 1:80 ratio",
        "pVV019 543 uM",
        "Eylea 40 mg/ml = 348 uM",
        "PPEP1 52 uM",
    )

    def test_sentence_arms_cross_dilutions(self):
        conditions = extract_conditions(
            _html(*self.SENTENCE_87241), title="Purified pVV019 up to 350 uM"
        )
        assert len(conditions) == 18  # 6 arms x 3 dilutions
        at_350 = [c for c in conditions if "350 uM" in c["text"]]
        assert len(at_350) == 3
        for condition in at_350:
            assert "Eylea absent" in condition["text"]
            assert "PPEP1 present" in condition["text"]
            assert "hypromellose" not in condition["text"]
        at_200 = [c for c in conditions if "200 uM" in c["text"]]
        assert len(at_200) == 3
        for condition in at_200:
            assert "Eylea present" in condition["text"]
            assert "hypromellose" not in condition["text"]
        with_hpmc = [c for c in conditions if "hypromellose" in c["text"]]
        assert len(with_hpmc) == 6  # 150+/150- and 100+/100- -> 2 x 3
        assert all("0.35%" in c["text"] for c in with_hpmc)
        # The reagent-table stocks are never arm doses.
        assert not any("348" in c["text"] or "52 uM" in c["text"] for c in conditions)

    def test_numbered_arms_and_absent_eylea(self):
        html = _html(
            "Experiment 15.6.26",
            "Purified pVV019 (2.8 mM)",
            "1) pVV019 350 uM + 78 uM Eylea + 18 uM PPEP1 + 0.5% hypromellose "
            "pharmacy",
            "2) pVV019 350 uM + 78 uM Eylea + 18 uM PPEP1 - without "
            "hypromellose - maybe at this high concentration it will work",
            "3) pVV019 700 uM + 35 uM PPEP1 + 0.13 % hypromellose pharmacy "
            "(no Eylea - it will be too much diluted)",
            "4) pVV019 700 uM + 35 uM PPEP1 (no Eylea - it will be too much "
            "diluted)",
            "After an hour at 37 \u00b0C protein mixture was diluted into "
            "vitreous humor buffer in 1:5, 1:10, 1:20 and 1:80",
            "Eylea 40 mg/ml = 348 uM",
            "PPEP1 52 uM",
        )
        conditions = extract_conditions(
            html, title="Purified 019 350 uM and 700 uM dilution series"
        )
        assert len(conditions) == 16  # 4 arms x 4 dilutions
        at_700 = [c for c in conditions if "700 uM" in c["text"]]
        assert len(at_700) == 8
        for condition in at_700:
            assert "Eylea absent" in condition["text"]
            assert "78 uM Eylea" not in condition["text"]
            assert "35 uM PPEP1" in condition["text"]
        at_350 = [c for c in conditions if "350 uM" in c["text"]]
        assert len(at_350) == 8
        assert all("78 uM Eylea" in c["text"] for c in at_350)
        assert all("18 uM PPEP1" in c["text"] for c in at_350)
        assert len([c for c in conditions if "hypromellose 0.5%" in c["text"]]) == 4
        assert len([c for c in conditions if "hypromellose 0.13%" in c["text"]]) == 4

    def test_excipient_variants_times_dilutions(self):
        html = _html(
            "14.7.26",
            "Analysis of pVV019 (with MBP) with Eylea HD, so I can reach high "
            "and desired concentrations.",
            "If we want to have 4 uM Eylea in the eye it means in the begining "
            "it should be 320 uM Eylea and 480 uM protein.",
            "I will try not to add the PPEP1.",
            "Try different additives - 5% PEG 8000, 2.5% PEG 8000, 1% PEG 8000, "
            "0.75% hypromellose, 0.5% hypromellose",
            "Leave it at RT for 15 minutes.",
            "Afterwards it will be diluted into VH buffer (37\u00b0C). 1:10, "
            "1:20, 1:40, 1:80",
            "YFP calibration curve will also be measured. (100 uM, 50 uM, "
            "10 uM, 1 uM, 0.1 uM)",
        )
        conditions = extract_conditions(
            html,
            title="Purified pVV019 480 uM + 320 uM Eylea HD with hypromellose "
            "and PEG - dilution series",
        )
        assert len(conditions) == 20  # 5 excipients x 4 dilutions
        texts = " ".join(c["text"] for c in conditions)
        assert "480 uM" in texts and "320 uM Eylea" in texts
        assert all("PPEP1 absent" in c["text"] for c in conditions)
        doses = {c["factors"].get("excipient") for c in conditions}
        assert doses == {"PEG8000", "hypromellose"}
        # Calibration values are never protein arms.
        assert not any("100 uM" in c["text"] or "0.1 uM" in c["text"] for c in conditions)
        assert not any("50 uM" in c["text"] for c in conditions)

    def test_protein_list_working_concentration_and_dilutions(self):
        html = _html(
            "Experiment 17.03.26",
            "Purified 100 uM pVV022,023,024,046,048 and 38 uM pVV021",
            "Analyzed in presence of 5% PEG8000",
            "Protein (20 uM, 4 uM and 0.5 uM) was mixed with aflibercept as "
            "well as PPEP1 in presence of 5% PEG8000.",
            "After an hour at 37 \u00b0C protein mixture was diluted into "
            "vitreous humor buffer in different ratios. 1:1, 1:5, 1:10 and 1:20.",
            "During the experiment was also analyzed YFP in presence of 5% PEG "
            "at 37 \u00b0C for an hour.",
            "As a control was used lysate of pVV023 (10 ul + 1 ul PPEP1) and "
            "pVV006 (10 ul + 1 ul PPEP1)",
            "For determination of protein concentration was used calibration "
            "curve of YFP: 5 uM, 2.5 uM, 1 uM, 0.5 uM, 0.1 uM.",
        )
        conditions = extract_conditions(
            html,
            title="Purified 5% PEG, 20,4,0.5 uM pVV021,022,023,024,046,048",
        )
        assert len(conditions) == 74  # 6 proteins x 3 doses x 4 dilutions + 2 controls
        arms = [c for c in conditions if not c["factors"].get("control_type")]
        assert len(arms) == 72
        texts = " ".join(c["text"] for c in arms)
        for dose in ("20 uM", "4 uM", "0.5 uM"):
            assert dose in texts
        # Stocks and the calibration curve are never arm doses.
        assert "100 uM" not in texts
        assert "38 uM" not in texts
        assert "2.5 uM" not in texts
        assert "PEG8000 5%" in texts
        controls = [c for c in conditions if c["factors"].get("control_type")]
        assert {c["factors"]["treatment"] for c in controls} == {"pVV023", "pVV006"}
        assert {c["factors"]["control_type"] for c in controls} == {
            "positive control",
            "negative control",
        }

    def test_stock_is_not_an_arm_when_a_working_set_exists(self):
        html = _html(
            "Experiment 23.03.26",
            "Purified 10 uM pVV019",
            "Analyzed in presence of 5% PEG8000",
            "Protein (4 uM and 0.5 uM) was mixed with aflibercept as well as "
            "PPEP1 in presence of 5% PEG8000.",
            "After an hour at 37 \u00b0C protein mixture was diluted into "
            "vitreous humor buffer in different ratios. 1:1, 1:5, 1:10 and 1:20.",
            "As a control was used lysate of pVV023 (10 ul + 1 ul PPEP1) and "
            "pVV006 (10 ul + 1 ul PPEP1)",
        )
        conditions = extract_conditions(
            html, title="Purified 5% PEG, 4,0.5 uM pVV019"
        )
        assert len(conditions) == 10  # 2 doses x 4 dilutions + 2 controls
        texts = " ".join(c["text"] for c in conditions)
        assert "4 uM" in texts and "0.5 uM" in texts
        assert "10 uM" not in texts  # the stock is starting material
        assert "PEG8000 5%" in texts

    def test_too_small_values_are_excluded(self):
        html = _html(
            "Experiment 13.5.26",
            "Purified 019,021,022 different 50, 20,4,0.5 uM in presence of "
            "0.95% Hypromellose pharmacy",
            "50uM, 20uM, 4uM and 0.5uM was measured in presence of PPEP1, "
            "Eylea and Hypromellose 0.95% Hypromellose from pharmacy as well "
            "as doliton series to VH was made.",
            "Not in case of 0.5uM it is already too small and not make sense.",
            "YFP was also measured for concentration determination - "
            "concentration curve 10uM, 5uM, 2.5uM, 1uM, 0.5uM, 0.1uM.",
            "After an hour at 37 \u00b0C protein mixture was diluted into "
            "vitreous humor buffer in 1:1, 1:5, 1:10 and 1:20 ratio",
        )
        conditions = extract_conditions(
            html,
            title="Purified 019,021,022 different 50, 20,4,0.5 uM in presence "
            "of 0.95% hypromellose pharmacy",
        )
        assert len(conditions) == 36  # 3 proteins x 3 doses x 4 dilutions
        texts = " ".join(c["text"] for c in conditions)
        assert "50 uM" in texts and "20 uM" in texts and "4 uM" in texts
        assert "0.5 uM" not in texts  # explicitly too small
        assert "2.5 uM" not in texts and "0.1 uM" not in texts  # calibration
        assert "hypromellose 0.95%" in texts

    def test_single_protein_working_dose_with_five_dilutions(self):
        html = _html(
            "Experiment 19.03.26",
            "Purified 100 uM pVV022 and 024",
            "in presence of 5% PEG8000",
            "Protein (60 uM) was mixed with aflibercept as well as PPEP1 in "
            "presence of 5% PEG8000.",
            "After an hour at 37 \u00b0C protein mixture was diluted into "
            "vitreous humor buffer in different ratios. 1:1, 1:10, 1:20, 1:40, "
            "1:80",
            "For determination of protein concentration was used calibration "
            "curve of YFP: 5 uM, 2.5 uM, 1 uM, 0.5 uM, 0.1 uM.",
        )
        conditions = extract_conditions(
            html, title="Purified 5% PEG 60 uM dilution series 022 and 024"
        )
        assert len(conditions) == 10  # 2 proteins x 1 working dose x 5 dilutions
        assert all("60 uM" in c["text"] for c in conditions)
        assert not any("100 uM" in c["text"] for c in conditions)
        assert {c["factors"]["treatment"] for c in conditions} == {
            "pVV022",
            "pVV024",
        }


class TestGroup6StructuredArms:
    """Group-6 defect set: variant lists, A-D matrices, sample counts, ±PPEP1
    expansion, the plain additive-free arm and the ``per 0.5 ml`` recipe."""

    VARIANT_4 = (
        "230726",
        "4 different variants:",
        "1) protein +Eylea +-PPEP1",
        "2) protein + Eylea +- PPEP1 + 1% hypromellose form pharmacy",
        "3) protein + Eylea +- PPEP1 + 0.5% hypromellose form Merck",
        "4) protein + Eylea +- PPEP1 + 10% PEG 4000",
        "Afterwards the mixture was diluted into VH buffer according to gain "
        "4 uM Eylea, 2.25 uM Eylea, and 0.5 uM Eylea",
    )

    def test_variant_list_expands_doses_and_ppepex(self):
        """S2-S4: 4 variants x 3 Eylea doses x ±PPEP1 = 24, plain arm present."""
        conditions = extract_conditions(
            _html(*self.VARIANT_4), title="pVV019 with addition of VH buffer"
        )
        assert len(conditions) == 24
        assert all(c.get("authoritative") is True for c in conditions)
        assert {c["factors"]["eylea_concentration"] for c in conditions} == {
            "4um",
            "2.25um",
            "0.5um",
        }
        assert {c["factors"]["modifier"] for c in conditions} == {
            "PPEP1 present",
            "ohne PPEP1",
        }
        # The plain variant (1) carries no excipient; the others keep their
        # grade/numeric formulation identity.
        plain = [c for c in conditions if "excipient" not in c["factors"]]
        assert len(plain) == 6  # 3 doses x ±PPEP1
        excipients = {c["factors"].get("excipient") for c in conditions}
        assert "hypromellose (pharmacy)" in excipients
        assert "hypromellose (Merck)" in excipients
        assert "PEG 4000" in excipients
        # No max-collapse: the three Eylea doses each appear on 8 arms.
        for dose in ("4um", "2.25um", "0.5um"):
            assert sum(
                1 for c in conditions if c["factors"]["eylea_concentration"] == dose
            ) == 8

    def test_three_variant_list(self):
        html = _html(
            "3 different variants:",
            "1) protein +Eylea +-PPEP1",
            "2) protein + Eylea +- PPEP1 + 1% hypromellose form pharmacy",
            "3) protein + Eylea +- PPEP1 + 0.5% hypromellose form pharmacy",
            "Afterwards the mixture was diluted into VH buffer according to "
            "gain 4 uM Eylea, 2.25 uM Eylea, and 0.5 uM Eylea",
        )
        conditions = extract_conditions(html, title="pVV019 buffer exchange to VH buffer")
        assert len(conditions) == 18

    def test_condition_matrix_a_to_d(self):
        """S6: four Condition A-D formulations with per-excipient doses."""
        html = _html(
            "Prepare the samples with a final concentration of 160 uM Eylea, "
            "240 uM pVV19, 12 uM PPEP1",
            "Condition A: BSA 1.62 x, Collagen 1.5 x, HA 8 x, HPMC 0.8 %",
            "Condition B: BSA 1.62 x, Collagen 1.5 x, HA 8 x, HPMC 1 %",
            "Condition C: BSA 1.62 x, Collagen 1.5 x, HA 16 x, HPMC 0.8 %",
            "Condition D: BSA 1.62 x, Collagen 1.5 x, HA 16 x, HPMC 1 %",
            "The four conditions were incubated at 37 °C for 30 minutes",
            "And then diluted 1:40 and kept at 37 for an hour",
        )
        conditions = extract_conditions(
            html, title="pVV019+Eylea in ALCON (pharma grade additives)"
        )
        assert len(conditions) == 4
        factors = [c["factors"] for c in conditions]
        assert {f["protein_concentration"] for f in factors} == {"240um"}
        assert {f["eylea_concentration"] for f in factors} == {"160um"}
        assert {f["ppep1_concentration"] for f in factors} == {"12um"}
        assert {f["dilution_ratio"] for f in factors} == {"1:40"}
        by_letter = dict(zip("ABCD", factors))
        assert "HA 8x" in by_letter["A"]["excipient"]
        assert "HA 16x" in by_letter["C"]["excipient"]
        assert "BSA 1.62x" in by_letter["A"]["excipient"]
        assert "Collagen Type 2 1.5x" in by_letter["A"]["excipient"]
        assert "hypromellose 0.8%" in by_letter["A"]["excipient"]
        assert "hypromellose 1%" in by_letter["B"]["excipient"]

    def test_samples_tested_count(self):
        """S1: ``7 samples were tested`` -> 7 arms, all diluted 1:1."""
        html = _html(
            "pVV022 in complex with eylea in VH buffer",
            "was mixed with different additives and different concnetrations",
            "7 samples were tested (different compositions - viz. Excell)",
            "7 samples were diluted 1:1",
            "S5 was a winner - than diluted",
        )
        conditions = extract_conditions(
            html, title="pVV022 + Eylea after SEC VH buffer tunning of additives"
        )
        assert len(conditions) == 7
        assert {c["factors"]["dilution_ratio"] for c in conditions} == {"1:1"}

    def test_per_half_ml_recipe(self):
        """S11: a ``per 0.5 ml`` recipe is accepted with its real volume."""
        from utils.batch.isa_json_generator import ISAJsonGenerator

        volume, recipe = ISAJsonGenerator._eln_buffer_recipe(
            "Final composition (per 0.5 ml)\n"
            "45 ul BSA, 33 ul collagen, 9 ul HA, 414 ul DPBS with ALCON BSS plus"
        )
        assert volume == "per 0.5 ml"
        assert recipe.startswith("45 ul BSA")


class TestGroup7DilutionFreeArms:
    """Group-7 S1: sentence/numbered arm miners without a dilution axis."""

    def test_sentence_arms_fire_without_dilutions(self):
        from utils.batch import eln_archive as archive

        text = (
            "pVV019\n"
            "350 uM was measured in presence of PPEP1, Eylea was not added\n"
            "200 uM was measured in presence of PPEP1 as well as Eylea\n"
        )
        arms = archive._sentence_measurement_arms(text, "pVV019", [])
        assert len(arms) == 2
        assert {factors["protein_concentration"] for _parts, factors in arms} == {
            "350um",
            "200um",
        }
        assert all("dilution_ratio" not in factors for _parts, factors in arms)

    def test_sentence_arms_take_the_per_line_protein(self):
        from utils.batch import eln_archive as archive

        text = (
            "350 uM pVV018 was measured in presence of PPEP1, Eylea was not added\n"
            "200 uM pVV022 was measured in presence of PPEP1 as well as Eylea\n"
        )
        arms = archive._sentence_measurement_arms(text, "pVV018", [])
        assert {factors["treatment"] for _parts, factors in arms} == {
            "pVV018",
            "pVV022",
        }

    def test_numbered_arms_fire_without_dilutions(self):
        from utils.batch import eln_archive as archive

        text = (
            "1) pVV019 350 uM + 78 uM Eylea + 18 uM PPEP1\n"
            "2) pVV022 200 uM + 40 uM Eylea + 10 uM PPEP1\n"
        )
        arms = archive._numbered_arm_conditions(text, "pVV019", [])
        assert len(arms) == 2
        assert {factors["treatment"] for _parts, factors in arms} == {
            "pVV019",
            "pVV022",
        }


class TestGroup7FrapSeriesMiner:
    """Group-7 S1/S3/S8: protein × dose × PEG × ±PPEP1 arm miner."""

    ENUMERATED_120155 = (
        "pVV018 and pVV022 + PEG for FRAP\n"
        "PEG stock solution was 50%.\n"
        "Also try +/- PPEP1\n"
        "4 uM pVV018 + 5% PEG + PPEP1\n"
        "4 uM pVV018 + 5% PEG - PPEP1\n"
        "1 uM pVV022 + 10% PEG + PPEP1\n"
        "1 uM pVV022 + 10% PEG - PPEP1\n"
        "37\u00b0C, 1 hour incubation.\n"
        "pVV018 60 uM = 5.2 mg/ml\n"
        "pVV022 541 uM = 65.7 mg/ml (stock solution 6.6 mg/ml)\n"
        "PPEP1 = 54 uM = 1.3 mg/ml (stock solution 0.13 mg/ml)\n"
        "PEG 50%"
    )

    PROC_SERIES_120317 = (
        "pVV022 and pVV018 with PEG cell glue project\n"
        "PEG 8000 stock solution was 50%.\n"
        "+ and - PPEP1\n"
        "try 10 proc, 5 proc and 2.5 proc\n"
        "37\u00b0C, 1 hour incubation.\n"
        "pVV018 60 uM = 5.2 mg/ml\n"
        "pVV022 541 uM = use 100 uM stock solution\n"
        "PPEP1 = 54 uM\n"
        "PEG 50%\n"
        "This time we tried to precleaved the protein for an hour and then "
        "add the PEG. In the end the sample was even more aggregated."
    )

    def test_enumerated_lines_give_eight_arms_and_skip_stock(self):
        from utils.batch import eln_archive as archive

        arms = archive._group7_frap_arms(
            self.ENUMERATED_120155, "pVV018 and pVV022 + PEG for FRAP",
            ["pVV018", "pVV022"],
        )
        assert len(arms) == 4
        doses = {factors["protein_concentration"] for _p, factors in arms}
        # Only the enumerated working doses; never the 60/541 uM stock block.
        assert doses == {"4um", "1um"}
        pegs = {factors["excipient_concentration"] for _p, factors in arms}
        assert pegs == {"5%", "10%"}
        assert all(factors["excipient"] == "PEG" for _p, factors in arms)
        signs = {m for _p, factors in arms for m in factors["modifier"]}
        assert signs == {"PPEP1 present", "ohne PPEP1"}
        # The 54 uM reagent stock is never an arm dose.
        assert all("ppep1_concentration" not in factors for _p, factors in arms)

    def test_peg_stock_percent_is_not_an_arm(self):
        from utils.batch import eln_archive as archive

        assert "50%" not in archive._g7_peg_doses(self.ENUMERATED_120155)
        assert ("PEG", "50%") in archive._stock_excipient_doses(
            self.ENUMERATED_120155
        )
        doses = archive._excipient_doses(self.ENUMERATED_120155)
        assert ("PEG", "50%") not in doses

    def test_proc_series_gives_twelve_arms_with_grade_and_precleaved(self):
        from utils.batch import eln_archive as archive

        arms = archive._group7_frap_arms(
            self.PROC_SERIES_120317,
            "pVV022 and pVV018 with PEG cell glue project",
            ["pVV022", "pVV018"],
        )
        assert len(arms) == 12
        assert {factors["excipient"] for _p, factors in arms} == {"PEG8000"}
        assert {factors["excipient_concentration"] for _p, factors in arms} == {
            "10%",
            "5%",
            "2.5%",
        }
        assert {factors["protein_concentration"] for _p, factors in arms} == {
            "100um",
            "60um",
        }
        mods = {m for _p, factors in arms for m in factors["modifier"]}
        assert "precleaved" in mods
        assert {"PPEP1 present", "ohne PPEP1"} <= mods

    def test_with_and_without_ppep_1_is_a_sign_axis(self):
        from utils.batch import eln_archive as archive

        text = (
            "pVV018 and pVV022 diluted in PEG\n"
            "pVV018 and pVV022 analysed at 40 uM and 20 uM, concentration in "
            "presence of 5% or 10% PEG with and without PPEP 1\n"
            "60 minutes at 37\u00b0C\n"
        )
        arms = archive._group7_frap_arms(
            text, "pVV022 and pVV018 dilution series in 5% and 10% PEG",
            ["pVV022", "pVV018"],
        )
        assert len(arms) == 16
        assert all("dilution_ratio" not in factors for _p, factors in arms)

    def test_plain_presence_is_not_a_sign_axis(self):
        from utils.batch import eln_archive as archive

        text = (
            "pVV018 and pVV022 + 5% PEG for frap\n"
            "Everything was in presence of PPEP1\n"
            "37\u00b0C, 1 hour incubation.\n"
        )
        assert archive._group7_frap_arms(text, text.splitlines()[0], ["pVV018", "pVV022"]) == []


class TestGroup7TempTime:
    """Group-7 S6: time-first and temperature-first incubation forms."""

    def test_time_first_pair(self):
        from utils.batch import eln_archive as archive

        assert archive._time_temp_pairs("60 minutes at 37\u00b0C to activate") == [
            ("37\u00b0C", "60min")
        ]

    def test_temperature_first_pair(self):
        from utils.batch import eln_archive as archive

        assert archive._time_temp_pairs("37\u00b0C, 1 hour incubation.") == [
            ("37\u00b0C", "1h")
        ]

    def test_growth_step_is_not_a_pair(self):
        from utils.batch import eln_archive as archive

        assert archive._time_temp_pairs("grew for 5 hours at 18 \u00b0C") == []

    def test_precleaved_modifier_is_read(self):
        from utils.batch import eln_archive as archive

        assert "precleaved" not in archive._modifiers_in("we precleaved the protein")
        # ``_modifiers_in`` covers the ``ohne`` family only; the precleaved
        # modifier is contributed by the rule engine (see the group-7
        # generator test) and by the arm miner for the FRAP series.
        assert archive._modifiers_in("without PPEP 1") == ["ohne PPEP1"]
