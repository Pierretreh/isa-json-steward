"""Neutral regression tests for profile-extensibility fixes in the core.

These pin the profile-agnostic fixes that were established while bringing up
a second profile (tile-suffix stripping, configured file indicators, profile
assay keywords, metadata-XML sidecar routing, path-scoped organizer matching,
mass-concentration units, identical-copy detection, sidecar-directory
markers and profile public-release dates).  They run against the committed
neutral fixture profile only — no external profile directory.
"""

import json
from pathlib import Path

import pytest

from utils.batch.experiment_classifier import ExperimentClassifier
from utils.batch.factor_rules import _name_variants
from utils.batch.file_organizer import FileOrganizer
from utils.batch.folder_scanner import FileInventory
from utils.batch.format_converter import ConversionResult, FormatConverter
from utils.batch.isa_json_generator import ISAJsonGenerator, _factor_type_for

pytestmark = pytest.mark.unit


class TestTileSuffixStripping:
    """Channel-split tile suffixes must not look like new conditions."""

    def test_y_range_suffix_is_stripped(self):
        assert _name_variants("sample 500_c0x0-1388y0-1040.tif")[0] == "sample 500"

    def test_plain_suffix_is_stripped(self):
        assert _name_variants("series 1 zu 100_1_c0x0-1388y0.tif")[0] == ("series 1 zu 100_1")


class TestGenericFileIndicators:
    """Configured indicators (e.g. ``.csv``) are counted."""

    def test_csv_indicator_counted(self, neutral_profile):
        classifier = ExperimentClassifier()
        inventory = FileInventory(
            czi_files=["E1_measurement_1.czi"],
            other_files=["E1_measurement_1.csv"],
        )
        result = classifier.classify_from_files(inventory)
        # measurement lists [".czi", ".csv"] -> 2/2 beats microscopy (1/2).
        assert result.type_name == "measurement"


class TestProfileAssayKeywords:
    """A profile-defined type beats the generic microscopy fallback."""

    def test_generator_assay_set_uses_profile_keyword(self, neutral_profile):
        keys = ISAJsonGenerator._detect_assay_set_from_files(
            ["E1_measurement_1.czi", "E1_measurement_1.csv"],
            ["sub"],
            "ELN1_x",
        )
        assert keys == ["measurement"]

    def test_png_only_stays_microscopy(self, neutral_profile):
        keys = ISAJsonGenerator._detect_assay_set_from_files(
            ["20260804_susp_01c1.png"], ["20260804_Suspension_1"], "ELN1_x"
        )
        assert keys == ["microscopy"]


class TestMetadataXmlComments:
    """Sidecar XMLs are linked as comments; leftovers are listed on the assay."""

    def test_sidecar_linked_and_leftover_listed(self, tmp_path, neutral_profile):
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "img.tif").write_bytes(b"II*\x00stub")
        (tmp_path / "sub" / "img.tif_metadata.xml").write_bytes(b"<x/>")
        (tmp_path / "doc_book.xml").write_bytes(b"<x/>")
        generator = ISAJsonGenerator()
        inventory = FileInventory(
            tiff_files=["sub/img.tif"],
            xml_files=["sub/img.tif_metadata.xml", "doc_book.xml"],
        )
        assay_comments = []
        data_files = generator._create_data_files(
            inventory,
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
            assay_comments=assay_comments,
        )
        by_name = {data_file["name"]: data_file for data_file in data_files}
        assert "sub/img.tif" in by_name
        sidecar_comments = [
            comment
            for comment in by_name["sub/img.tif"]["comments"]
            if comment["name"] == "Metadata file"
        ]
        assert sidecar_comments
        assert sidecar_comments[0]["value"] == "img.tif_metadata.xml"
        leftover = [
            comment for comment in assay_comments if comment["name"] == "Metadata XML files"
        ]
        assert leftover and leftover[0]["value"] == "doc_book.xml"


class TestOrganizerPathMatching:
    """Converted/metadata artifacts of path-named data files stay in the tree."""

    def test_converted_and_sidecar_copies_land(self, tmp_path):
        src_dir = tmp_path / "data" / "exp" / "sub"
        src_dir.mkdir(parents=True)
        (src_dir / "a.tif").write_bytes(b"II*\x00stub")
        (src_dir / "a.tif_metadata.xml").write_bytes(b"<x/>")
        out = tmp_path / "out"
        converted_src = tmp_path / "converted"
        converted_src.mkdir()
        tiff_target = converted_src / "a.tif"
        tiff_target.write_bytes(b"II*\x00converted")
        tiff_meta = converted_src / "a_metadata.json"
        tiff_meta.write_text("{}", encoding="utf-8")
        xml_target = converted_src / "a.tif_metadata.json"
        xml_target.write_text("{}", encoding="utf-8")

        results = [
            ConversionResult(
                source_file=str(src_dir / "a.tif"),
                target_file=str(tiff_target),
                success=True,
                conversion_type="copy",
                metadata_file=str(tiff_meta),
            ),
            ConversionResult(
                source_file=str(src_dir / "a.tif_metadata.xml"),
                target_file=str(xml_target),
                success=True,
                conversion_type="xml_to_json",
            ),
        ]
        organizer = FileOrganizer("inv_test")
        original_path = out / "original"
        converted_path = out / "converted"
        original_path.mkdir(parents=True)
        converted_path.mkdir(parents=True)
        organizer._organize_study_files(
            results,
            [{"name": "sub/a.tif", "comments": []}],
            original_path,
            converted_path,
            data_root=None,
            experiment_folder="exp",
        )
        assert (original_path / "sub" / "a.tif").exists()
        assert (original_path / "sub" / "a.tif_metadata.xml").exists()
        # Converted artifacts MIRROR the source subfolder (``files/converted/
        # <relative subpath>/<name>``) so same-named outputs from different
        # subfolders cannot overwrite each other.
        assert (converted_path / "sub" / "a.tif").exists()
        assert (converted_path / "sub" / "a_metadata.json").exists()
        assert (converted_path / "sub" / "a.tif_metadata.json").exists()

    def test_same_named_converted_outputs_do_not_collide(self, tmp_path):
        """Two ``Image.xml`` in different subfolders keep distinct converted JSON."""
        src = tmp_path / "data" / "exp"
        for sub in ("t1", "t2"):
            (src / sub).mkdir(parents=True)
            (src / sub / "Image.xml").write_text(f"<{sub}/>", encoding="utf-8")
        converted_src = tmp_path / "converted"
        targets = {}
        for sub, payload in (("t1", '{"v": 1}'), ("t2", '{"v": 2}')):
            (converted_src / sub).mkdir(parents=True)
            target = converted_src / sub / "Image.json"
            target.write_text(payload, encoding="utf-8")
            targets[sub] = target

        results = [
            ConversionResult(
                source_file=str(src / sub / "Image.xml"),
                target_file=str(targets[sub]),
                success=True,
                conversion_type="xml_to_json",
            )
            for sub in ("t1", "t2")
        ]
        organizer = FileOrganizer("inv_test")
        original_path = tmp_path / "out" / "original"
        converted_path = tmp_path / "out" / "converted"
        original_path.mkdir(parents=True)
        converted_path.mkdir(parents=True)
        organizer._organize_study_files(
            results,
            [{"name": "t1/Image.xml"}, {"name": "t2/Image.xml"}],
            original_path,
            converted_path,
            data_root=None,
            experiment_folder="exp",
        )

        assert (converted_path / "t1" / "Image.json").read_text(encoding="utf-8") == '{"v": 1}'
        assert (converted_path / "t2" / "Image.json").read_text(encoding="utf-8") == '{"v": 2}'


class TestRelocatableManifests:
    """Placed investigations must not embed absolute/tmp paths in manifests."""

    def test_conversion_manifest_paths_are_relative(self, tmp_path):
        data_root = tmp_path / "data_root"
        (data_root / "exp1" / "sub").mkdir(parents=True)
        (data_root / "exp1" / "sub" / "a.txt").write_text("x", encoding="utf-8")
        output = tmp_path / "out" / "converted"

        converter = FormatConverter()
        converter.batch_convert_folder(str(data_root), str(output))
        manifest = converter.get_conversion_manifest(str(output))

        assert manifest is not None
        assert manifest["path_scheme"] == "relative"
        assert manifest["source_root"] == "data_root"
        assert manifest["output_root"] == "converted"
        blob = json.dumps(manifest)
        assert str(tmp_path) not in blob
        assert "C:" not in blob
        entry = manifest["conversions"][0]
        assert not Path(entry["source"]).is_absolute()
        assert entry["source"] == "exp1/sub/a.txt"
        assert entry["target"].startswith("original/exp1/")

    def test_directory_manifest_is_relative(self, tmp_path):
        investigation = tmp_path / "inv_x"
        (investigation / "studies" / "study_E1").mkdir(parents=True)
        (investigation / "inv_x.json").write_text("{}", encoding="utf-8")

        manifest = FileOrganizer("inv_x").create_directory_manifest(str(investigation))

        assert manifest["investigation_path"] == "."
        assert manifest["path_scheme"] == "relative-to-investigation-root"
        assert manifest["investigation_dirname"] == "inv_x"
        assert str(tmp_path) not in json.dumps(manifest)


class TestFactorTypeOntologyTerms:
    """ELN non-chemical factors must not be typed as CHEBI "chemical substance".

    Non-ELN records deliberately keep the historic CHEBI mapping: the real
    non-ELN conversion baseline is byte-stable against it (see
    ``_factor_type_for``), so the ELN-only vocabulary must not leak into
    non-ELN runs.
    """

    def test_eln_time_point_uses_efo_timepoint(self):
        term = _factor_type_for("time_point", eln_mode=True)
        assert term["termSource"] == "EFO"
        assert term["termAccession"] == "http://www.ebi.ac.uk/efo/EFO_0000724"
        assert term["annotationValue"] == "timepoint"

    def test_non_eln_time_point_keeps_chemical_substance(self):
        # Regression guard for the real non-ELN conversion baseline: non-ELN
        # records keep the historic CHEBI mapping.
        term = _factor_type_for("time_point")
        assert term["termSource"] == "CHEBI"
        assert term["termAccession"] == "http://purl.obolibrary.org/obo/CHEBI_59999"
        assert term["annotationValue"] == "chemical substance"

    def test_eln_replicate_uses_efo_replicate(self):
        term = _factor_type_for("replicate", eln_mode=True)
        assert term["termSource"] == "EFO"
        assert term["termAccession"] == "http://www.ebi.ac.uk/efo/EFO_0000683"
        assert term["annotationValue"] == "replicate"

    def test_eln_cell_line_uses_efo_cell_type(self):
        term = _factor_type_for("cell_line", eln_mode=True)
        assert term["termSource"] == "EFO"
        assert term["termAccession"] == "http://www.ebi.ac.uk/efo/EFO_0000324"

    def test_treatment_keeps_chemical_substance(self):
        term = _factor_type_for("treatment")
        assert term["annotationValue"] == "chemical substance"
        assert term["termSource"] == "CHEBI"
        assert term["termAccession"] == "http://purl.obolibrary.org/obo/CHEBI_59999"

    def test_protein_variant_keeps_chemical_substance_default(self):
        # A protein is still a chemical entity (CHEBI), not a time/replicate term.
        term = _factor_type_for("protein_variant")
        assert term["termSource"] == "CHEBI"
        assert term["termAccession"] == "http://purl.obolibrary.org/obo/CHEBI_59999"

    def test_concentration_unchanged(self):
        term = _factor_type_for("concentration")
        assert term["termSource"] == "PATO"
        assert term["termAccession"] == "http://purl.obolibrary.org/obo/PATO_0000033"


class TestMassConcentrationUnits:
    """``ug/ml`` values must not be labelled micromolar."""

    def test_unit_term_for_mass_concentration(self):
        term = ISAJsonGenerator._unit_term_for_value("500ug/ml")
        assert term["annotationValue"] == "microgram per milliliter"
        assert term["termAccession"].endswith("UO_0000274")

    def test_molar_units_unchanged(self):
        assert ISAJsonGenerator._unit_term_for_value("15mm")["annotationValue"] == "millimolar"
        assert ISAJsonGenerator._unit_term_for_value("5um")["annotationValue"] == "micromolar"
        assert ISAJsonGenerator._unit_term_for_value("68%")["annotationValue"] == "percent"

    def test_combo_concentration_display(self):
        assert ISAJsonGenerator._format_combo_concentration("500ug/ml") == "500 µg/ml"
        assert ISAJsonGenerator._format_combo_concentration("15mm") == "15 mM"


class TestIdenticalCopiesComment:
    """The identical-copies note renders after the dedup loop."""

    def test_extra_copies_noted(self, tmp_path, neutral_profile):
        (tmp_path / "d1").mkdir()
        (tmp_path / "d2").mkdir()
        payload = b"identical-bytes"
        (tmp_path / "d1" / "gray.tif").write_bytes(payload)
        (tmp_path / "d2" / "gray.tif").write_bytes(payload)
        generator = ISAJsonGenerator()
        data_files = generator._create_data_files(
            FileInventory(tiff_files=["d1/gray.tif", "d2/gray.tif"]),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
        )
        assert len(data_files) == 1
        copies = [
            comment
            for comment in data_files[0]["comments"]
            if comment["name"] == "Also collected (identical copies)"
        ]
        assert copies and "d2/gray.tif" in copies[0]["value"]


class TestRealContentIdentity:
    """Same name+size but different bytes must NOT be collapsed."""

    def test_same_name_size_different_bytes_not_collapsed(self, tmp_path, neutral_profile):
        (tmp_path / "d1").mkdir()
        (tmp_path / "d2").mkdir()
        (tmp_path / "d1" / "gray.tif").write_bytes(b"AAAA")
        (tmp_path / "d2" / "gray.tif").write_bytes(b"BBBB")
        generator = ISAJsonGenerator()
        data_files = generator._create_data_files(
            FileInventory(tiff_files=["d1/gray.tif", "d2/gray.tif"]),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
        )
        assert {data_file["name"] for data_file in data_files} == {
            "d1/gray.tif",
            "d2/gray.tif",
        }
        assert not any(
            comment["name"] == "Also collected (identical copies)"
            for data_file in data_files
            for comment in data_file["comments"]
        )


class TestSidecarPathRouting:
    """Same-basename sidecars are linked/routed per folder, not globally."""

    def test_generator_links_each_sidecar_without_leftovers(self, tmp_path, neutral_profile):
        for folder in ("d1", "d2"):
            (tmp_path / folder).mkdir()
            (tmp_path / folder / "img.tif").write_bytes(f"tiff-{folder}".encode())
            (tmp_path / folder / "img.tif_metadata.xml").write_bytes(
                f"<meta>{folder}</meta>".encode()
            )
        generator = ISAJsonGenerator()
        assay_comments = []
        data_files = generator._create_data_files(
            FileInventory(
                tiff_files=["d1/img.tif", "d2/img.tif"],
                xml_files=["d1/img.tif_metadata.xml", "d2/img.tif_metadata.xml"],
            ),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
            assay_comments=assay_comments,
        )
        assert len(data_files) == 2
        for data_file in data_files:
            links = [
                comment for comment in data_file["comments"] if comment["name"] == "Metadata file"
            ]
            assert links and links[0]["value"] == "img.tif_metadata.xml"
        assert not [c for c in assay_comments if c["name"] == "Metadata XML files"]

    def test_organizer_routes_matching_sidecar_bytes(self, tmp_path):
        exp = tmp_path / "data" / "exp"
        sources = {}
        for folder, payload in (("d1", b"TIFF-A"), ("d2", b"TIFF-B")):
            directory = exp / folder
            directory.mkdir(parents=True)
            (directory / "a.tif").write_bytes(payload)
            (directory / "a.tif_metadata.xml").write_bytes(f"<meta>{folder}</meta>".encode())
            sources[folder] = directory

        results = []
        for directory in sources.values():
            results.append(
                ConversionResult(
                    source_file=str(directory / "a.tif"),
                    target_file="",
                    success=True,
                    conversion_type="copy",
                )
            )
            results.append(
                ConversionResult(
                    source_file=str(directory / "a.tif_metadata.xml"),
                    target_file="",
                    success=True,
                    conversion_type="xml_to_json",
                )
            )

        out = tmp_path / "out"
        original_path = out / "original"
        converted_path = out / "converted"
        original_path.mkdir(parents=True)
        converted_path.mkdir(parents=True)
        FileOrganizer("inv_test")._organize_study_files(
            results,
            [{"name": "d1/a.tif", "comments": []}, {"name": "d2/a.tif", "comments": []}],
            original_path,
            converted_path,
            data_root=None,
            experiment_folder="exp",
        )
        assert (original_path / "d1" / "a.tif").read_bytes() == b"TIFF-A"
        assert (original_path / "d2" / "a.tif").read_bytes() == b"TIFF-B"
        assert (original_path / "d1" / "a.tif_metadata.xml").read_bytes() == (b"<meta>d1</meta>")
        assert (original_path / "d2" / "a.tif_metadata.xml").read_bytes() == (b"<meta>d2</meta>")

    def test_results_scoped_to_experiment_folder(self, tmp_path):
        root = tmp_path / "data"
        for exp, payload in (("expA", b"TIFF-A"), ("expB", b"TIFF-B")):
            directory = root / exp / "1h"
            directory.mkdir(parents=True)
            (directory / "a.tif").write_bytes(payload)
        results = [
            ConversionResult(
                source_file=str(root / exp / "1h" / "a.tif"),
                target_file="",
                success=True,
                conversion_type="copy",
            )
            for exp in ("expA", "expB")
        ]
        out = tmp_path / "out"
        original_path = out / "original"
        converted_path = out / "converted"
        original_path.mkdir(parents=True)
        converted_path.mkdir(parents=True)
        FileOrganizer("inv_test")._organize_study_files(
            results,
            [{"name": "1h/a.tif", "comments": []}],
            original_path,
            converted_path,
            data_root=None,
            experiment_folder="expB",
        )
        assert (original_path / "1h" / "a.tif").read_bytes() == b"TIFF-B"


class TestPublicReleaseDate:
    """A profile-configured release date is honoured; the default stays empty."""

    def test_profile_value_used(self, neutral_profile):
        from utils.batch.isa_json_generator import _public_release_date

        assert _public_release_date() == "2030-01-01"

    def test_default_stays_empty(self):
        from utils.batch.isa_json_generator import _public_release_date

        assert _public_release_date() == ""


class TestSidecarDirMarkerStrip:
    """``*_files (genommen)`` dirs still count as sidecar dirs."""

    def test_tiles_inside_marked_sidecar_dir_are_kept(self, tmp_path, neutral_profile):
        sub = tmp_path / "Medium.tif_files (genommen)"
        sub.mkdir()
        (sub / "Medium.tif").write_bytes(b"II*\x00stub")
        (sub / "Medium_c0x0-1388y0-1040.tif").write_bytes(b"II*\x00stub")
        (sub / "Medium_c1x0-1388y0-1040.tif").write_bytes(b"II*\x00stub")
        generator = ISAJsonGenerator()
        data_files = generator._create_data_files(
            FileInventory(
                tiff_files=[
                    "Medium.tif_files (genommen)/Medium.tif",
                    "Medium.tif_files (genommen)/Medium_c0x0-1388y0-1040.tif",
                    "Medium.tif_files (genommen)/Medium_c1x0-1388y0-1040.tif",
                ]
            ),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
        )
        assert sorted(data_file["name"] for data_file in data_files) == [
            "Medium.tif_files (genommen)/Medium.tif",
            "Medium.tif_files (genommen)/Medium_c0x0-1388y0-1040.tif",
            "Medium.tif_files (genommen)/Medium_c1x0-1388y0-1040.tif",
        ]

    def test_top_level_tiles_still_skipped(self, tmp_path, neutral_profile):
        (tmp_path / "x_c0x0-1388y0-1040.tif").write_bytes(b"II*\x00stub")
        (tmp_path / "x.tif").write_bytes(b"II*\x00stub")
        generator = ISAJsonGenerator()
        data_files = generator._create_data_files(
            FileInventory(tiff_files=["x_c0x0-1388y0-1040.tif", "x.tif"]),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
        )
        assert [data_file["name"] for data_file in data_files] == ["x.tif"]
