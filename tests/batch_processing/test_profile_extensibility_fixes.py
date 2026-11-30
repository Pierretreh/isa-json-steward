"""Regression tests for the generic core fixes made in the GLUE subset loop.

Each class pins one profile-agnostic fix (defect -> fix reference in the
GLUE convert->analyze->fix defect log):

* C1  ``_name_variants`` strips the real channel-split tile suffix
      (``_c0x0-1388y0-1040``), so its ``1040`` can no longer leak into
      factor extraction as a phantom concentration.
* C2a ``ExperimentClassifier.classify_from_files`` counts *configured* file
      indicators generically (``.csv``/``.png``/... were silently ignored).
* C2b profile-defined assay types (e.g. ``frap``) can win over the generic
      ``microscopy`` fallback in both assay-set classifiers.
* C3  ``_create_data_files`` links ``*_metadata.xml`` sidecars as comments
      and lists leftover metadata XMLs on the assay (nothing silently
      dropped from the ISA-JSON).
* C4  ``FileOrganizer._organize_study_files`` matches conversion results by
      path suffix (data-file names carry subfolder-relative paths) and keeps
      sidecar/metadata-document artifacts in the study tree.
* C5  mass concentrations (``500ug/ml``) get the UO microgram-per-milliliter
      unit instead of the blanket micromolar default.
* C6  the Fix-9 "Also collected (identical copies)" comment renders (the
      in-loop lookup could never see duplicates recorded later).
* C7  ``_public_release_date()`` honours
      ``investigation_defaults.public_release_date``.
* C8  ``_is_sidecar_dir_name()`` strips a trailing export marker from
      ``*_files`` dir names, so channel-split tiles inside
      ``Medium.tif_files (genommen)`` survive the GAP-4 pyramidal-tile
      skip (GLUE full-run defect).
* C12 identical-copy dedup keys on content SHA-256, not just
      (basename, size): the real Billard data has same-named, same-sized
      files with different bytes (``grüner Kanal.tif`` per folder), which
      the stub run's unique-size padding had masked.
* C13 ``.tif_metadata.xml`` sidecars are matched/linked by full
      experiment-relative path in both the generator and the organizer;
      the bare-basename fallback had put another folder's acquisition
      metadata under a same-named image.
* C14 ``FileOrganizer._organize_study_files`` scopes the global
      conversion-result list to the study's own experiment folder: F2/F3
      share identical relative subpaths, so an unscoped suffix match copied
      F2's bytes into study_F3.
"""

import json
from pathlib import Path

import pytest

from utils.batch.factor_rules import FactorRulesExtractor, _name_variants
from utils.batch.file_organizer import FileOrganizer
from utils.batch.format_converter import ConversionResult
from utils.batch.folder_scanner import FileInventory

REPO_ROOT = Path(__file__).resolve().parents[2]
GLUE_PROFILE = REPO_ROOT / "glue-profile"


@pytest.fixture
def glue_profile():
    """Activate the committed glue-profile for the duration of the test."""
    from utils.config_loader import set_profile

    set_profile(str(GLUE_PROFILE))
    return GLUE_PROFILE


class TestTileSuffixStripping:
    """C1: channel-split tile suffixes must not look like new conditions."""

    @pytest.mark.unit
    def test_tile_suffix_with_y_range_is_stripped(self):
        variants = _name_variants("pVV022 500_c0x0-1388y0-1040.tif")
        assert variants[0] == "pVV022 500"

    @pytest.mark.unit
    def test_tile_suffix_plain_is_stripped(self):
        variants = _name_variants("FUSN 1 zu 100_1_c0x0-1388y0.tif")
        assert variants[0] == "FUSN 1 zu 100_1"

    @pytest.mark.unit
    def test_no_phantom_concentration_from_tile_numbers(self, glue_profile):
        from utils.config_loader import get_profile

        rules = get_profile().get_factor_extraction_rules()
        ext = FactorRulesExtractor(rules)
        result = ext.extract(
            "F1_HUVEC_Calcein_pVV022_PPEP1_24h,3h,1h_n1",
            ["pVV022 500_c0x0-1388y0-1040.tif", "pVV022 500.tif"],
            ["n=1", "n1_HUVEC_3h", "pVV022 500.tif_files"],
        )
        assert result is not None
        factor_values, _combos = result
        assert factor_values["concentration"] == {"500ug/ml"}
        assert not any("1040" in c for c in factor_values["concentration"])


class TestGenericFileIndicators:
    """C2a: configured indicators like ".csv" must be counted."""

    @pytest.mark.unit
    def test_csv_indicator_counted(self, glue_profile):
        from utils.batch.experiment_classifier import ExperimentClassifier

        clf = ExperimentClassifier()
        inventory = FileInventory(
            czi_files=["E8_FRAP_1.czi"],
            other_files=["E8_1.csv"],
        )
        result = clf.classify_from_files(inventory)
        # frap lists [".czi", ".csv"] -> 2/2 = 1.0 beats microscopy (1/2).
        assert result.type_name == "frap"


class TestProfileAssayKeywords:
    """C2b: profile-defined types beat the generic microscopy fallback."""

    @pytest.mark.unit
    def test_classifier_assay_set_frap(self, glue_profile):
        from utils.batch.experiment_classifier import ExperimentClassifier

        keys = ExperimentClassifier().classify_assay_set_from_files(
            ["E8_FRAP_1.czi", "E8_1.csv"], ["20260814_E8_1"], "doc_FRAP-119218"
        )
        assert keys == ["frap"]

    @pytest.mark.unit
    def test_generator_assay_set_frap(self, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        keys = ISAJsonGenerator._detect_assay_set_from_files(
            ["E8_FRAP_1.czi", "E8_1.csv"], ["20260814_E8_1"], "doc_FRAP-119218"
        )
        assert keys == ["frap"]

    @pytest.mark.unit
    def test_png_only_stays_microscopy_without_profile_keyword(self, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        keys = ISAJsonGenerator._detect_assay_set_from_files(
            ["20260804_susp_black_s01c1.png"], ["20260804_Suspension_1"], "doc_x"
        )
        assert keys == ["microscopy"]


class TestMetadataXmlComments:
    """C3: sidecar XMLs are linked as comments; leftovers listed on the assay."""

    @pytest.mark.unit
    def test_sidecar_linked_and_leftover_listed(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "img.tif").write_bytes(b"II*\x00stub")
        (tmp_path / "sub" / "img.tif_metadata.xml").write_bytes(b"<x/>")
        (tmp_path / "doc_book.xml").write_bytes(b"<x/>")
        gen = ISAJsonGenerator()
        inventory = FileInventory(
            tiff_files=["sub/img.tif"],
            xml_files=["sub/img.tif_metadata.xml", "doc_book.xml"],
        )
        assay_comments = []
        data_files = gen._create_data_files(
            inventory,
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
            assay_comments=assay_comments,
        )
        by_name = {d["name"]: d for d in data_files}
        assert "sub/img.tif" in by_name
        sidecar_comments = [
            c for c in by_name["sub/img.tif"]["comments"] if c["name"] == "Metadata file"
        ]
        assert sidecar_comments and sidecar_comments[0]["value"] == "img.tif_metadata.xml"
        leftover = [c for c in assay_comments if c["name"] == "Metadata XML files"]
        assert leftover and leftover[0]["value"] == "doc_book.xml"


class TestOrganizerPathMatching:
    """C4: converted/metadata artifacts of path-named data files stay in the tree."""

    @pytest.mark.unit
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
        org = FileOrganizer("inv_test")
        original_path = out / "original"
        converted_path = out / "converted"
        original_path.mkdir(parents=True)
        converted_path.mkdir(parents=True)
        org._organize_study_files(
            results,
            [{"name": "sub/a.tif", "comments": []}],
            original_path,
            converted_path,
            data_root=None,
            experiment_folder="exp",
        )
        assert (original_path / "sub" / "a.tif").exists()
        assert (original_path / "sub" / "a.tif_metadata.xml").exists()
        assert (converted_path / "a.tif").exists()
        assert (converted_path / "a_metadata.json").exists()
        assert (converted_path / "a.tif_metadata.json").exists()


class TestMassConcentrationUnits:
    """C5: ug/ml values must not be labelled micromolar."""

    @pytest.mark.unit
    def test_unit_term_for_mass_concentration(self):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        term = ISAJsonGenerator._unit_term_for_value("500ug/ml")
        assert term["annotationValue"] == "microgram per milliliter"
        assert term["termAccession"].endswith("UO_0000274")

    @pytest.mark.unit
    def test_molar_units_unchanged(self):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        assert (
            ISAJsonGenerator._unit_term_for_value("15mm")["annotationValue"] == "millimolar"
        )
        assert (
            ISAJsonGenerator._unit_term_for_value("5um")["annotationValue"] == "micromolar"
        )
        assert ISAJsonGenerator._unit_term_for_value("68%")["annotationValue"] == "percent"

    @pytest.mark.unit
    def test_combo_concentration_display(self):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        assert ISAJsonGenerator._format_combo_concentration("500ug/ml") == "500 µg/ml"
        assert ISAJsonGenerator._format_combo_concentration("15mm") == "15 mM"


class TestIdenticalCopiesComment:
    """C6: the Fix-9 identical-copies note renders after the loop."""

    @pytest.mark.unit
    def test_extra_copies_noted(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        (tmp_path / "d1").mkdir()
        (tmp_path / "d2").mkdir()
        payload = b"identical-bytes"
        (tmp_path / "d1" / "gruener.tif").write_bytes(payload)
        (tmp_path / "d2" / "gruener.tif").write_bytes(payload)
        gen = ISAJsonGenerator()
        inventory = FileInventory(
            tiff_files=["d1/gruener.tif", "d2/gruener.tif"],
        )
        data_files = gen._create_data_files(
            inventory, "assay_x", "microscopy", folder_root=tmp_path
        )
        assert len(data_files) == 1
        copies = [
            c
            for c in data_files[0]["comments"]
            if c["name"] == "Also collected (identical copies)"
        ]
        assert copies and "d2/gruener.tif" in copies[0]["value"]


class TestRealContentIdentity:
    """C12: same name+size but different bytes must NOT be collapsed."""

    @pytest.mark.unit
    def test_same_name_size_different_bytes_not_collapsed(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        (tmp_path / "d1").mkdir()
        (tmp_path / "d2").mkdir()
        # Same basename, same size, different content (real Billard channel
        # exports look exactly like this).
        (tmp_path / "d1" / "gruener.tif").write_bytes(b"AAAA")
        (tmp_path / "d2" / "gruener.tif").write_bytes(b"BBBB")
        gen = ISAJsonGenerator()
        inventory = FileInventory(
            tiff_files=["d1/gruener.tif", "d2/gruener.tif"],
        )
        data_files = gen._create_data_files(
            inventory, "assay_x", "microscopy", folder_root=tmp_path
        )
        assert {d["name"] for d in data_files} == {"d1/gruener.tif", "d2/gruener.tif"}
        assert not any(
            c["name"] == "Also collected (identical copies)"
            for d in data_files
            for c in d["comments"]
        )

    @pytest.mark.unit
    def test_same_name_same_bytes_still_collapsed(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        (tmp_path / "d1").mkdir()
        (tmp_path / "d2").mkdir()
        payload = b"identical-bytes"
        (tmp_path / "d1" / "gruener.tif").write_bytes(payload)
        (tmp_path / "d2" / "gruener.tif").write_bytes(payload)
        gen = ISAJsonGenerator()
        data_files = gen._create_data_files(
            FileInventory(tiff_files=["d1/gruener.tif", "d2/gruener.tif"]),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
        )
        assert len(data_files) == 1
        copies = [
            c
            for c in data_files[0]["comments"]
            if c["name"] == "Also collected (identical copies)"
        ]
        assert copies and "d2/gruener.tif" in copies[0]["value"]


class TestSidecarPathRouting:
    """C13: same-basename sidecars are linked/routed per folder, not globally."""

    @pytest.mark.unit
    def test_generator_links_each_sidecar_without_leftovers(
        self, tmp_path, glue_profile
    ):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        for folder in ("d1", "d2"):
            (tmp_path / folder).mkdir()
            (tmp_path / folder / "img.tif").write_bytes(f"tiff-{folder}".encode())
            (tmp_path / folder / "img.tif_metadata.xml").write_bytes(
                f"<meta>{folder}</meta>".encode()
            )
        gen = ISAJsonGenerator()
        assay_comments = []
        data_files = gen._create_data_files(
            FileInventory(
                tiff_files=["d1/img.tif", "d2/img.tif"],
                xml_files=[
                    "d1/img.tif_metadata.xml",
                    "d2/img.tif_metadata.xml",
                ],
            ),
            "assay_x",
            "microscopy",
            folder_root=tmp_path,
            assay_comments=assay_comments,
        )
        assert len(data_files) == 2
        for df in data_files:
            links = [c for c in df["comments"] if c["name"] == "Metadata file"]
            assert links and links[0]["value"] == "img.tif_metadata.xml"
        # Both sidecars are accounted for, so nothing is listed as leftover.
        assert not [c for c in assay_comments if c["name"] == "Metadata XML files"]

    @pytest.mark.unit
    def test_organizer_routes_matching_sidecar_bytes(self, tmp_path):
        exp = tmp_path / "data" / "exp"
        src = {}
        for folder, payload in (("d1", b"TIFF-A"), ("d2", b"TIFF-B")):
            d = exp / folder
            d.mkdir(parents=True)
            (d / "a.tif").write_bytes(payload)
            (d / "a.tif_metadata.xml").write_bytes(
                f"<meta>{folder}</meta>".encode()
            )
            src[folder] = d

        results = []
        for d in src.values():
            results.append(
                ConversionResult(
                    source_file=str(d / "a.tif"),
                    target_file="",
                    success=True,
                    conversion_type="copy",
                )
            )
            results.append(
                ConversionResult(
                    source_file=str(d / "a.tif_metadata.xml"),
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
        assert (
            original_path / "d1" / "a.tif_metadata.xml"
        ).read_bytes() == b"<meta>d1</meta>"
        assert (
            original_path / "d2" / "a.tif_metadata.xml"
        ).read_bytes() == b"<meta>d2</meta>"

    @pytest.mark.unit
    def test_results_scoped_to_experiment_folder(self, tmp_path):
        root = tmp_path / "data"
        for exp, payload in (("expA", b"TIFF-A"), ("expB", b"TIFF-B")):
            d = root / exp / "1h"
            d.mkdir(parents=True)
            (d / "a.tif").write_bytes(payload)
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
        # Must be expB's bytes, never expA's (they share the relative path).
        assert (original_path / "1h" / "a.tif").read_bytes() == b"TIFF-B"


class TestPublicReleaseDate:
    """C7: profile-configured public release date silences empty-date warnings."""

    @pytest.mark.unit
    def test_profile_value_used(self, glue_profile):
        from utils.batch.isa_json_generator import _public_release_date

        assert _public_release_date() == "2026-11-23"

    @pytest.mark.unit
    def test_default_stays_empty(self):
        from utils.batch.isa_json_generator import _public_release_date

        assert _public_release_date() == ""


class TestGlueProfileRules:
    """Pin the glue-profile factor behaviour established in the subset loop."""

    @pytest.mark.unit
    def test_label_factors_are_clean(self, glue_profile):
        from utils.config_loader import get_profile

        rules = get_profile().get_factor_extraction_rules()
        ext = FactorRulesExtractor(rules)
        result = ext.extract(
            "F2_HUVEC_Calcein_pVV022_PPEP1_CTX_24h,3h,1h_n2",
            ["CTX_pVV022 100.tif", "CTX_pVV022 100_c0x0-1388y0-1040.tif"],
            ["3h", "CTX_pVV022 100.tif_files"],
        )
        assert result is not None
        factor_values, _combos = result
        assert factor_values["treatment"] == {"CTX", "Calcein", "PPEP1"}
        assert factor_values["protein_variant"] == {"pVV022"}
        assert factor_values["concentration"] == {"100ug/ml"}
        assert factor_values["time_point"] == {"24h", "3h", "1h"}
        assert factor_values["replicate"] == {"2"}
        assert factor_values["cell_line"] == {"HUVEC"}

    @pytest.mark.unit
    def test_frap_names_yield_frap_experiment_only(self, glue_profile):
        from utils.config_loader import get_profile

        rules = get_profile().get_factor_extraction_rules()
        ext = FactorRulesExtractor(rules)
        result = ext.extract(
            "doc_FRAP-119218",
            ["E8_FRAP_1.czi", "E8_PRE_1 rightone.czi", "E8_1.csv"],
            ["20260814_E8_1791367093719"],
        )
        assert result is not None
        factor_values, combos = result
        assert factor_values == {"frap_experiment": {"E8"}}
        assert combos == [{"frap_experiment": "E8"}]

    @pytest.mark.unit
    def test_seeded_names_extract_nothing(self, glue_profile):
        """22vs24 / s01c1 channel names must not spawn factors."""
        from utils.config_loader import get_profile

        rules = get_profile().get_factor_extraction_rules()
        ext = FactorRulesExtractor(rules)
        result = ext.extract(
            "doc_Seeded-cells-vs-Suspension-cells-118966",
            ["20260804_Seeded ceels_22vs24_s01c1.png", "20260804_susp_black_s01c1-2.png"],
            ["20260804_Suspension_1790849793849", "20260806_Seeded_1790849836498"],
        )
        assert result is None

    @pytest.mark.unit
    def test_rules_json_parses(self, glue_profile):
        rules_path = GLUE_PROFILE / "config" / "factor_extraction_rules.json"
        data = json.loads(rules_path.read_text(encoding="utf-8"))
        names = [r.get("name") for r in data["rules"]]
        assert "glue_general" in names and "glue_frap" in names
        # protein variants must not masquerade as treatments (the mapper
        # deliberately routes "recognised treatment without sample" files to
        # unassigned).
        assert not any(k.startswith("pVV") for k in data["factor_aliases"]["treatment"])


class TestSidecarDirMarkerStrip:
    """C8: ``*_files (genommen)`` dirs still count as sidecar dirs."""

    @pytest.mark.unit
    def test_tiles_inside_marked_sidecar_dir_are_kept(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        sub = tmp_path / "Medium.tif_files (genommen)"
        sub.mkdir()
        (sub / "Medium.tif").write_bytes(b"II*\x00stub")
        (sub / "Medium_c0x0-1388y0-1040.tif").write_bytes(b"II*\x00stub")
        (sub / "Medium_c1x0-1388y0-1040.tif").write_bytes(b"II*\x00stub")
        gen = ISAJsonGenerator()
        inventory = FileInventory(
            tiff_files=[
                "Medium.tif_files (genommen)/Medium.tif",
                "Medium.tif_files (genommen)/Medium_c0x0-1388y0-1040.tif",
                "Medium.tif_files (genommen)/Medium_c1x0-1388y0-1040.tif",
            ],
        )
        data_files = gen._create_data_files(
            inventory, "assay_x", "microscopy", folder_root=tmp_path
        )
        assert sorted(f["name"] for f in data_files) == [
            "Medium.tif_files (genommen)/Medium.tif",
            "Medium.tif_files (genommen)/Medium_c0x0-1388y0-1040.tif",
            "Medium.tif_files (genommen)/Medium_c1x0-1388y0-1040.tif",
        ]

    @pytest.mark.unit
    def test_top_level_tiles_still_skipped(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        (tmp_path / "x_c0x0-1388y0-1040.tif").write_bytes(b"II*\x00stub")
        (tmp_path / "x.tif").write_bytes(b"II*\x00stub")
        gen = ISAJsonGenerator()
        inventory = FileInventory(
            tiff_files=["x_c0x0-1388y0-1040.tif", "x.tif"],
        )
        data_files = gen._create_data_files(
            inventory, "assay_x", "microscopy", folder_root=tmp_path
        )
        assert [f["name"] for f in data_files] == ["x.tif"]


class TestSubsumedContextlessDrop:
    """C9: unmapped strict-subset combos are dropped, mapped samples stay.

    A bare sidecar-dir label ("PP 1.tif_files") scanned without folder
    context yields a combo that is a strict factor subset of the mapped
    "PP 1 @1h @n=1 @HUVEC" combo.  With several concentrations the
    dual-concentration keep would resurrect the context-less duplicates;
    the subsumption check drops them instead (GLUE full-run defect).
    """

    @pytest.mark.unit
    def test_contextless_duplicates_are_dropped(self, tmp_path, glue_profile):
        from utils.batch.isa_json_generator import ISAJsonGenerator

        exp = tmp_path / "F9_HUVEC_1h_n1"
        for label in ("PP 1", "PP 10"):
            sub = exp / "n1_HUVEC_1h" / f"{label}.tif_files"
            sub.mkdir(parents=True)
            (sub / f"{label}.tif").write_bytes(b"II*\x00stub")
        gen = ISAJsonGenerator()
        investigation = gen.generate_investigation(
            [exp], "inv_test", "T", "D"
        )
        study = investigation.studies[0]
        samples = study.materials["samples"]
        # Two real conditions survive (one per concentration) and none of
        # them is context-less.
        assert len(samples) == 2
        for s in samples:
            cats = {
                (fv.get("category") or {}).get("@id", "").rsplit("/", 1)[-1]
                for fv in s.get("factorValues") or []
            }
            assert "time_point" in cats, f"context-less sample survived: {s}"

    @pytest.mark.unit
    def test_sibling_concentrations_not_subsumed(self, tmp_path, glue_profile):
        """Real concentration siblings differ in a value -> never strict subsets."""
        from utils.batch.isa_json_generator import ISAJsonGenerator

        exp = tmp_path / "F9_HUVEC_1h_n1"
        for label in ("PP 1", "PP 10"):
            sub = exp / "n1_HUVEC_1h" / f"{label}.tif_files"
            sub.mkdir(parents=True)
            (sub / f"{label}.tif").write_bytes(b"II*\x00stub")
        gen = ISAJsonGenerator()
        investigation = gen.generate_investigation(
            [exp], "inv_test", "T", "D"
        )
        concs = set()
        for s in investigation.studies[0].materials["samples"]:
            for fv in s.get("factorValues") or []:
                if (fv.get("category") or {}).get("@id", "").endswith("/concentration"):
                    concs.add((fv.get("value") or {}).get("annotationValue"))
        assert concs == {"1", "10"}


class TestFullLabelDiversity:
    """C10/C11: F3/F4 label variants (PP10, CTX+22, 22-100, FRAP gating)."""

    @pytest.mark.unit
    def test_pp10_glued_yields_pp_at_10(self, glue_profile):
        from utils.config_loader import get_profile

        ext = FactorRulesExtractor(get_profile().get_factor_extraction_rules())
        result = ext.extract(
            "F3_HUVEC_Calcein_pVV022_PPEP1_CTX_24h,3h,1h_n3",
            ["1h/PP10.tif_files/PP10.czi"],
            ["1h", "PP10.tif_files"],
        )
        assert result is not None
        combos = result[1]
        assert {"treatment": "PP", "concentration": "10ug/ml", "time_point": "1h"} in combos

    @pytest.mark.unit
    def test_ctx_plus_22_yields_variant_not_concentration(self, glue_profile):
        from utils.config_loader import get_profile

        ext = FactorRulesExtractor(get_profile().get_factor_extraction_rules())
        result = ext.extract(
            "F3_HUVEC_Calcein_pVV022_PPEP1_CTX_24h,3h,1h_n3",
            ["1h/CTX+22.tif_files/CTX+22.czi"],
            ["1h", "CTX+22.tif_files"],
        )
        assert result is not None
        combos = result[1]
        ctx_variant = [
            c for c in combos
            if c.get("treatment") == "CTX" and c.get("protein_variant") == "pVV022"
        ]
        assert ctx_variant, combos
        for c in combos:
            if c.get("treatment") == "CTX" and c.get("protein_variant") == "pVV022":
                assert "concentration" not in c

    @pytest.mark.unit
    def test_22_dose_label_maps_to_variant_sample(self, glue_profile):
        from utils.config_loader import get_profile

        ext = FactorRulesExtractor(get_profile().get_factor_extraction_rules())
        result = ext.extract(
            "F3_HUVEC_Calcein_pVV022_PPEP1_CTX_24h,3h,1h_n3",
            ["1h/22 100.tif_files/22 100.czi"],
            ["1h", "22 100.tif_files"],
        )
        assert result is not None
        assert {
            "protein_variant": "pVV022",
            "concentration": "100ug/ml",
            "time_point": "1h",
        } in result[1]

    @pytest.mark.unit
    def test_glued_tokens_map_to_glued_samples(self, glue_profile):
        """'PP10' / '22 100' files bind to the PP-10 / pVV022-100 samples."""
        from utils.config_loader import get_profile

        ext = FactorRulesExtractor(get_profile().get_factor_extraction_rules())

        def sample(name, factors):
            return {
                "@id": f"#sample/{name}",
                "name": f"Sample_{name}",
                "factorValues": [
                    {"category": {"@id": f"#factor/{k}"},
                     "value": {"annotationValue": v}}
                    for k, v in factors.items()
                ],
            }

        samples = [
            sample(
                "PP_1_1h",
                {"treatment": "PP", "concentration": "1", "time_point": "1h"},
            ),
            sample(
                "PP_10_1h",
                {"treatment": "PP", "concentration": "10", "time_point": "1h"},
            ),
            sample(
                "PP_100_1h",
                {"treatment": "PP", "concentration": "100", "time_point": "1h"},
            ),
            sample("pVV022_100_1h", {"protein_variant": "pVV022",
                                     "concentration": "100", "time_point": "1h"}),
        ]
        assert ext.map_file_to_sample(
            "1h/PP10.tif_files/PP10.czi", samples, ext.aliases
        ) == "#sample/PP_10_1h"
        assert ext.map_file_to_sample(
            "1h/22 100.tif_files/22 100.czi", samples, ext.aliases
        ) == "#sample/pVV022_100_1h"

    @pytest.mark.unit
    def test_facs_well_codes_do_not_spawn_frap_samples(self, glue_profile):
        """'Experiment_Group_E2' well codes are not FRAP experiment ids."""
        from utils.config_loader import get_profile

        ext = FactorRulesExtractor(get_profile().get_factor_extraction_rules())
        result = ext.extract(
            "doc_FACS-analysis-118369",
            ["20260731_1/FM_20260731_Experiment_Group_E2.fcs"],
            ["20260731_1"],
        )
        combos = result[1] if result else []
        assert not any("frap_experiment" in c for c in combos), combos
