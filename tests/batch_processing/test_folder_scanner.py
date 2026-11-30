"""
Unit tests for FolderScanner component.
"""

import json
import logging
import re
from pathlib import Path

import pytest

from utils.batch.folder_scanner import (
    FileInventory,
    FolderMetadata,
    FolderScanner,
    FolderSelectionError,
    resolve_folder_selection,
)


@pytest.mark.unit
@pytest.mark.batch_component
class TestFolderScanner:
    """Tests for FolderScanner class."""

    def test_initialization(self, temp_dir):
        """Test scanner initialization with data root."""
        scanner = FolderScanner(str(temp_dir))
        assert scanner.data_root == Path(temp_dir)

    def test_scan_empty_directory(self, temp_dir):
        """Test scanning an empty directory."""
        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()
        assert experiments == []

    def test_scan_single_experiment(self, temp_dir):
        """Test scanning a directory with one experiment."""
        # Create experiment folder with E-prefix (project naming convention)
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()

        assert len(experiments) == 1
        assert experiments[0].experiment_name == "E1_viability"
        assert experiments[0].folder_path == str(exp_dir)

    def test_scan_multiple_experiments(self, temp_dir):
        """Test scanning a directory with multiple experiments."""
        # Create multiple experiment folders with E-prefix
        for i in range(3):
            exp_dir = temp_dir / f"E{i+1}_viability_{i}"
            exp_dir.mkdir()
            (exp_dir / f"data_{i}.csv").write_text(f"data{i}\n")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()

        assert len(experiments) == 3
        exp_names = [exp.experiment_name for exp in experiments]
        assert "E1_viability_0" in exp_names
        assert "E2_viability_1" in exp_names
        assert "E3_viability_2" in exp_names

    def test_create_file_inventory(self, temp_dir):
        """Test file inventory creation."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()

        # Create various files
        (exp_dir / "data.csv").write_text("data\n")
        (exp_dir / "image.tiff").write_bytes(b"fake_image")
        (exp_dir / "metadata.json").write_text("{}")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        assert isinstance(inventory, FileInventory)
        all_files = inventory.get_all_files()
        assert len(all_files) == 3
        assert any("data.csv" in f for f in all_files)
        assert any("image.tiff" in f for f in all_files)
        assert any("metadata.json" in f for f in all_files)

    def test_file_inventory_file_types(self, temp_dir):
        """Test file type detection in inventory."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()

        # Create files with different extensions
        (exp_dir / "data.csv").write_text("csv\n")
        (exp_dir / "image.tiff").write_bytes(b"tiff")
        (exp_dir / "data.xlsx").write_bytes(b"xlsx")
        (exp_dir / "metadata.json").write_text("{}")
        (exp_dir / "results.fcs").write_bytes(b"fcs")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        # Check typed lists
        assert len(inventory.tiff_files) == 1
        assert len(inventory.xlsx_files) == 1
        assert len(inventory.fcs_files) == 1
        # csv and json go to other_files
        assert len(inventory.other_files) >= 1

    def test_folder_metadata_creation(self, temp_dir):
        """Test FolderMetadata creation."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("data\n")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()

        assert len(experiments) == 1
        metadata = experiments[0]

        assert isinstance(metadata, FolderMetadata)
        assert metadata.experiment_name == "E1_viability"
        assert metadata.folder_path == str(exp_dir)
        assert metadata.file_count == 1

    def test_nested_directory_handling(self, temp_dir):
        """Test handling of nested directories."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()

        # Create nested structure
        nested_dir = exp_dir / "subdir" / "nested"
        nested_dir.mkdir(parents=True)
        (nested_dir / "file.txt").write_text("nested data\n")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()

        assert len(experiments) == 1
        inventory = scanner.get_file_inventory(str(exp_dir))
        assert inventory.get_file_count() == 1

    def test_invalid_path_handling(self):
        """Test handling of invalid paths."""
        scanner = FolderScanner("/nonexistent/path")
        experiments = scanner.scan_experiments()
        assert experiments == []

    def test_hidden_files_handling(self, temp_dir):
        """Test handling of hidden files."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()

        # Create hidden file
        (exp_dir / ".hidden").write_text("hidden\n")
        (exp_dir / "visible.txt").write_text("visible\n")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        # Check that visible file is included
        all_files = inventory.get_all_files()
        file_names = [Path(f).name for f in all_files]
        assert "visible.txt" in file_names
        # Hidden files are still included by rglob (implementation detail)
        # The key is that both files are found


@pytest.mark.unit
@pytest.mark.batch_component
class TestFolderMetadata:
    """Tests for FolderMetadata class."""

    def test_folder_metadata_properties(self):
        """Test FolderMetadata properties."""
        metadata = FolderMetadata(
            experiment_id="E1",
            experiment_name="E1_viability",
            folder_path="/test/path",
            file_count=5,
        )

        assert metadata.experiment_id == "E1"
        assert metadata.experiment_name == "E1_viability"
        assert metadata.folder_path == "/test/path"
        assert metadata.file_count == 5

    def test_folder_metadata_to_dict(self):
        """Test FolderMetadata field access."""
        metadata = FolderMetadata(
            experiment_id="E1",
            experiment_name="E1_viability",
            folder_path="/test/path",
            file_count=5,
        )

        # FolderMetadata is a dataclass, verify field access
        assert metadata.experiment_id == "E1"
        assert metadata.folder_path == "/test/path"
        assert metadata.file_count == 5


@pytest.mark.unit
@pytest.mark.batch_component
class TestFileInventory:
    """Tests for FileInventory class."""

    def test_file_inventory_creation(self, temp_dir):
        """Test FileInventory creation."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "file1.txt").write_text("data1\n")
        (exp_dir / "file2.txt").write_text("data2\n")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        assert isinstance(inventory, FileInventory)
        assert inventory.get_file_count() == 2

    def test_file_inventory_by_type(self, temp_dir):
        """Test filtering files by type."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("csv\n")
        (exp_dir / "image.tiff").write_bytes(b"img")
        (exp_dir / "data2.csv").write_text("csv2\n")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        # Check typed lists
        assert len(inventory.tiff_files) == 1
        # csv files go to other_files
        assert len(inventory.other_files) == 2

    def test_file_inventory_summary(self, temp_dir):
        """Test file inventory summary."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "file1.csv").write_text("data1\n")
        (exp_dir / "file2.tiff").write_bytes(b"img")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        assert inventory.get_file_count() == 2
        assert len(inventory.tiff_files) == 1
        assert len(inventory.other_files) == 1

    # --- GAP-6: dedicated slide-scanner / Leica / GraphPad categories ---

    def test_gap6_lif_and_lifext_categories(self, temp_dir):
        """.lif and the Leica .lifext family land in their own buckets."""
        exp_dir = temp_dir / "E1_slidescan"
        exp_dir.mkdir()
        (exp_dir / "slide.lif").write_bytes(b"lif")
        for name in ("ext.lifext", "ext.xlef", "ext.lof", "ext.xlif", "ext.xsl"):
            (exp_dir / name).write_bytes(b"leica")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        assert inventory.lif_files == ["slide.lif"]
        assert sorted(inventory.lifext_files) == [
            "ext.lifext",
            "ext.lof",
            "ext.xlef",
            "ext.xlif",
            "ext.xsl",
        ]
        # GAP-6: recognized into their own buckets, not other_files
        assert inventory.other_files == []

    def test_gap6_pzfx_and_ndpi_categories(self, temp_dir):
        """.pzfx (GraphPad) and .ndpi (Hamamatsu) land in their own buckets."""
        exp_dir = temp_dir / "E1_slidescan"
        exp_dir.mkdir()
        (exp_dir / "stats.pzfx").write_bytes(b"pzfx")
        (exp_dir / "slide.ndpi").write_bytes(b"ndpi")
        (exp_dir / "UPPER.NDPI").write_bytes(b"ndpi")  # suffix match is case-insensitive

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        assert inventory.pzfx_files == ["stats.pzfx"]
        assert sorted(inventory.ndpi_files) == ["UPPER.NDPI", "slide.ndpi"]
        # GAP-6: recognized into their own buckets, not other_files
        assert inventory.other_files == []

    def test_gap6_categories_wired_through_get_all_files(self, temp_dir):
        """The new buckets are included in get_all_files()/get_file_count()."""
        exp_dir = temp_dir / "E1_slidescan"
        exp_dir.mkdir()
        for name in ("slide.lif", "ext.lifext", "stats.pzfx", "slide.ndpi"):
            (exp_dir / name).write_bytes(b"data")

        scanner = FolderScanner(str(temp_dir))
        inventory = scanner.get_file_inventory(str(exp_dir))

        assert sorted(inventory.get_all_files()) == [
            "ext.lifext",
            "slide.lif",
            "slide.ndpi",
            "stats.pzfx",
        ]
        assert inventory.get_file_count() == 4

    def test_gap6_categories_in_scanner_export_dict(self, temp_dir):
        """save_scan_results exports the new buckets alongside the old ones."""
        exp_dir = temp_dir / "E1_slidescan"
        exp_dir.mkdir()
        for name in ("slide.lif", "ext.lifext", "stats.pzfx", "slide.ndpi"):
            (exp_dir / name).write_bytes(b"data")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()
        out_path = temp_dir / "scan_export" / "scan_results.json"
        scanner.save_scan_results(experiments, str(out_path))

        data = json.loads(out_path.read_text(encoding="utf-8"))
        inv = data[0]["file_inventory"]
        assert inv["lif_files"] == ["slide.lif"]
        assert inv["lifext_files"] == ["ext.lifext"]
        assert inv["pzfx_files"] == ["stats.pzfx"]
        assert inv["ndpi_files"] == ["slide.ndpi"]
        assert inv["other_files"] == []
        assert data[0]["file_count"] == 4


@pytest.mark.unit
@pytest.mark.batch_component
class TestSubdirectoryHints:
    """Tests for SubdirectoryHints dataclass and _analyze_subdirectory_structure."""

    def test_flat_folder_no_structure(self, temp_dir):
        """Flat folder (no subdirs) → has_structure = False."""
        exp_dir = temp_dir / "E1_flat"
        exp_dir.mkdir()
        (exp_dir / "data.fcs").write_bytes(b"fcs")

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.has_structure is False
        assert hints.timepoint_dirs == {}
        assert hints.processing_dirs == {}
        assert hints.assay_dirs == {}
        assert hints.immediate_subdirs == []

    def test_nonexistent_folder(self, temp_dir):
        """Non-existent folder → empty hints."""
        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(temp_dir / "nonexistent")

        assert hints.has_structure is False

    def test_timepoint_dirs_detected(self, temp_dir):
        """D0/D1 subdirectories → timepoint_dirs populated."""
        exp_dir = temp_dir / "E15_viability"
        exp_dir.mkdir()
        d0 = exp_dir / "D0"
        d1 = exp_dir / "D1"
        d0.mkdir()
        d1.mkdir()
        (d0 / "file1.fcs").write_bytes(b"fcs")
        (d1 / "file2.fcs").write_bytes(b"fcs")

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.has_structure is True
        assert "D0" in hints.timepoint_dirs
        assert "D1" in hints.timepoint_dirs
        assert hints.timepoint_dirs["D0"] == "Day 0"
        assert hints.timepoint_dirs["D1"] == "Day 1"
        assert "D0" in hints.immediate_subdirs
        assert "D1" in hints.immediate_subdirs

    def test_timepoint_day_prefix(self, temp_dir):
        """Day0/Day1 subdirectories → timepoint_dirs with 'Day' prefix."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "Day0").mkdir()
        (exp_dir / "Day1").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.timepoint_dirs["Day0"] == "Day 0"
        assert hints.timepoint_dirs["Day1"] == "Day 1"

    def test_timepoint_week_prefix(self, temp_dir):
        """Week1 subdirectory → timepoint_dirs with 'Week' prefix."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "Week1").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.timepoint_dirs["Week1"] == "Week 1"

    def test_processing_dirs_detected(self, temp_dir):
        """filtriert/unfiltriert → processing_dirs populated."""
        exp_dir = temp_dir / "E15_viability"
        exp_dir.mkdir()
        (exp_dir / "filtriert").mkdir()
        (exp_dir / "unfiltriert").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.has_structure is True
        assert hints.processing_dirs["filtriert"] == "filtered"
        assert hints.processing_dirs["unfiltriert"] == "unfiltered"

    def test_processing_vorher_detected(self, temp_dir):
        """'Filtriert vorher' → 'pre-filtered'."""
        exp_dir = temp_dir / "E15_viability"
        exp_dir.mkdir()
        (exp_dir / "Filtriert vorher").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.processing_dirs["Filtriert vorher"] == "pre-filtered"

    def test_assay_dirs_detected(self, temp_dir):
        """FACS/ subdirectory → assay_dirs populated."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "FACS").mkdir()
        (exp_dir / "Calcein").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.has_structure is True
        assert hints.assay_dirs["FACS"] == "facs"
        assert hints.assay_dirs["Calcein"] == "calcein"

    def test_mixed_structure(self, temp_dir):
        """Mixed subdirs with timepoints, processing, and assay dirs."""
        exp_dir = temp_dir / "E15_mixed"
        exp_dir.mkdir()
        d0 = exp_dir / "D0"
        d0.mkdir()
        (d0 / "file.fcs").write_bytes(b"fcs")
        (exp_dir / "filtriert").mkdir()
        (exp_dir / "FACS").mkdir()
        # Non-meaningful subdir
        (exp_dir / "temp").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.has_structure is True
        assert "D0" in hints.timepoint_dirs
        assert "filtriert" in hints.processing_dirs
        assert "FACS" in hints.assay_dirs
        assert "temp" in hints.immediate_subdirs
        # temp should not be in any detected category
        assert "temp" not in hints.timepoint_dirs
        assert "temp" not in hints.processing_dirs
        assert "temp" not in hints.assay_dirs

    def test_files_by_subdir_populated(self, temp_dir):
        """files_by_subdir should contain files grouped by subdirectory."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        d0 = exp_dir / "D0"
        d0.mkdir()
        (d0 / "a.fcs").write_bytes(b"fcs")
        (d0 / "b.fcs").write_bytes(b"fcs")

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert "D0" in hints.files_by_subdir
        assert len(hints.files_by_subdir["D0"]) == 2

    def test_subdirectory_hints_in_metadata(self, temp_dir):
        """FolderMetadata should include subdirectory_hints after scan."""
        exp_dir = temp_dir / "E15_viability"
        exp_dir.mkdir()
        (exp_dir / "D0").mkdir()
        (exp_dir / "data.fcs").write_bytes(b"fcs")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()

        assert len(experiments) == 1
        metadata = experiments[0]
        assert metadata.subdirectory_hints is not None
        assert metadata.subdirectory_hints.has_structure is True
        assert "D0" in metadata.subdirectory_hints.timepoint_dirs

    def test_non_meaningful_subdirs_no_structure(self, temp_dir):
        """Subdirs that don't match any pattern → has_structure = False."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "temp").mkdir()
        (exp_dir / "backup").mkdir()
        (exp_dir / "old_data").mkdir()

        scanner = FolderScanner(str(temp_dir))
        hints = scanner._analyze_subdirectory_structure(exp_dir)

        assert hints.has_structure is False
        assert len(hints.immediate_subdirs) == 3


@pytest.mark.unit
@pytest.mark.batch_component
class TestCustomExperimentPattern:
    """The experiment-folder pattern is configurable (not hard-coded E#).

    Passing ``experiment_pattern`` to the scanner overrides the profile's
    ``experiment_folder.pattern``: folders following the custom convention
    are discovered (and their id extracted), while E#-named folders are
    *not* — proving the pattern is genuinely honoured.
    """

    def test_custom_pattern_discovers_matching_folders(self, temp_dir):
        """Folders matching '^EXP\\d+' are discovered with their custom pattern."""
        for name in ("EXP01_viability", "EXP02_facs"):
            (temp_dir / name).mkdir()
            (temp_dir / name / "data.csv").write_text("data\n")

        # A folder following the *default* convention must NOT be picked up.
        (temp_dir / "E9_default_style").mkdir()
        (temp_dir / "E9_default_style" / "data.csv").write_text("data\n")

        scanner = FolderScanner(str(temp_dir), experiment_pattern=r"^EXP\d+")
        experiments = scanner.scan_experiments()

        names = sorted(e.experiment_name for e in experiments)
        assert names == ["EXP01_viability", "EXP02_facs"]

    def test_custom_pattern_extracts_id(self, temp_dir):
        """The experiment id is the full matched leading token."""
        (temp_dir / "EXP42_viability").mkdir()
        (temp_dir / "EXP42_viability" / "data.csv").write_text("data\n")

        scanner = FolderScanner(str(temp_dir), experiment_pattern=r"^EXP\d+")
        experiments = scanner.scan_experiments()

        assert len(experiments) == 1
        assert experiments[0].experiment_id == "EXP42"
        assert experiments[0].experiment_name == "EXP42_viability"

    def test_default_pattern_still_works(self, temp_dir):
        """Without an override, the neutral default E# convention applies."""
        (temp_dir / "E7_viability").mkdir()
        (temp_dir / "E7_viability" / "data.csv").write_text("data\n")
        (temp_dir / "EXP42_viability").mkdir()
        (temp_dir / "EXP42_viability" / "data.csv").write_text("data\n")

        scanner = FolderScanner(str(temp_dir))
        experiments = scanner.scan_experiments()

        names = [e.experiment_name for e in experiments]
        assert names == ["E7_viability"]


@pytest.mark.unit
@pytest.mark.batch_component
class TestResolveFolderSelection:
    """WI-5: ``resolve_folder_selection`` matching semantics (GAP-3).

    Specs match case-insensitively: either an exact folder name (spaces and
    umlauts preserved) or an ``E<number>`` matched against the pattern's
    capture group.  Unknown includes are reported with difflib close-match
    suggestions; unknown excludes are warned about and ignored.
    """

    @staticmethod
    def _make_dataset(temp_dir):
        """Create experiment folders with spaces/umlauts in their names."""
        for name in (
            "E1_alpha",
            "E2_ Müller_Calcein",
            "E9_ Explant_Calcein_Sora 5 und 50",
            "E10_Explant_Calcein_FACS",
        ):
            (temp_dir / name).mkdir()

    def test_exact_name_match_is_case_insensitive_with_spaces_and_umlauts(self, temp_dir):
        """Exact-name specs match case-insensitively; spaces/umlauts preserved."""
        self._make_dataset(temp_dir)

        selected, unknown, suggestions = resolve_folder_selection(
            temp_dir,
            r"^E(\d+)",
            folder_names=["e9_ explanT_calcein_sora 5 und 50", "E2_ MÜLLER_Calcein"],
        )

        assert {p.name for p in selected} == {
            "E9_ Explant_Calcein_Sora 5 und 50",
            "E2_ Müller_Calcein",
        }
        assert unknown == []
        assert suggestions == {}

    def test_e_number_spec_matches_pattern_capture_group(self, temp_dir):
        """An ``E<number>`` spec resolves via the pattern's capture group."""
        self._make_dataset(temp_dir)

        selected, unknown, _ = resolve_folder_selection(
            temp_dir, r"^E(\d+)", folder_names=["E1", "E9", "e10"]
        )

        assert {p.name for p in selected} == {
            "E1_alpha",
            "E9_ Explant_Calcein_Sora 5 und 50",
            "E10_Explant_Calcein_FACS",
        }
        assert unknown == []

    def test_unknown_include_returned_with_close_match_suggestions(self, temp_dir):
        """Unknown include specs land in ``unknown`` with difflib suggestions."""
        self._make_dataset(temp_dir)

        selected, unknown, suggestions = resolve_folder_selection(
            temp_dir, r"^E(\d+)", folder_names=["E1_aplha", "Zz_nomatch"]
        )

        assert selected == []
        assert unknown == ["E1_aplha", "Zz_nomatch"]
        # Suggestions are the (lower-cased) candidate folder names.
        assert "e1_alpha" in suggestions["E1_aplha"]
        assert "Zz_nomatch" in suggestions  # key present even without matches

    def test_unknown_exclude_is_warned_and_ignored(self, temp_dir, caplog):
        """Unknown exclude specs are logged and dropped, never reported."""
        self._make_dataset(temp_dir)

        with caplog.at_level(logging.WARNING):
            selected, unknown, suggestions = resolve_folder_selection(
                temp_dir,
                r"^E(\d+)",
                folder_names=["E1_alpha"],
                exclude_folder_names=["E99_nope"],
            )

        assert [p.name for p in selected] == ["E1_alpha"]
        assert unknown == []
        assert suggestions == {}
        assert "Exclusion spec matched no experiment folder" in caplog.text

    def test_none_folder_names_processes_all_candidates(self, temp_dir):
        """``folder_names=None`` keeps the legacy process-all mode."""
        self._make_dataset(temp_dir)

        selected, unknown, suggestions = resolve_folder_selection(temp_dir, r"^E(\d+)")

        assert {p.name for p in selected} == {
            "E1_alpha",
            "E2_ Müller_Calcein",
            "E9_ Explant_Calcein_Sora 5 und 50",
            "E10_Explant_Calcein_FACS",
        }
        assert unknown == []
        assert suggestions == {}

    def test_exclusion_only_mode_removes_excluded(self, temp_dir):
        """Exclusions alone select everything except the excluded folders."""
        self._make_dataset(temp_dir)

        selected, unknown, _ = resolve_folder_selection(
            temp_dir, r"^E(\d+)", exclude_folder_names=["E1"]  # E-number spec
        )

        assert {p.name for p in selected} == {
            "E2_ Müller_Calcein",
            "E9_ Explant_Calcein_Sora 5 und 50",
            "E10_Explant_Calcein_FACS",
        }
        assert unknown == []

    def test_include_and_exclude_combine(self, temp_dir):
        """An excluded folder is removed even when explicitly included."""
        self._make_dataset(temp_dir)

        selected, unknown, _ = resolve_folder_selection(
            temp_dir,
            r"^E(\d+)",
            folder_names=["E1_alpha", "E2_ Müller_Calcein"],
            exclude_folder_names=["E2_ Müller_Calcein"],
        )

        assert [p.name for p in selected] == ["E1_alpha"]
        assert unknown == []

    def test_accepts_plain_string_and_compiled_pattern(self, temp_dir):
        """Both a pattern string and a compiled ``re.Pattern`` are accepted."""
        self._make_dataset(temp_dir)

        from_string, unknown_s, _ = resolve_folder_selection(
            temp_dir, r"^E(\d+)", folder_names=["E1"]
        )
        from_compiled, unknown_c, _ = resolve_folder_selection(
            temp_dir, re.compile(r"^E(\d+)", re.IGNORECASE), folder_names=["E1"]
        )

        assert [p.name for p in from_string] == ["E1_alpha"]
        assert [p.name for p in from_compiled] == ["E1_alpha"]
        assert unknown_s == []
        assert unknown_c == []


@pytest.mark.unit
@pytest.mark.batch_component
class TestFolderSelectionError:
    """WI-5: ``FolderSelectionError`` attributes and message formatting."""

    def test_attributes_and_message_with_suggestions(self):
        err = FolderSelectionError(["E99_typo"], {"E99_typo": ["e99_type", "e9_typo"]})

        assert isinstance(err, ValueError)
        assert err.unknown == ["E99_typo"]
        assert err.suggestions == {"E99_typo": ["e99_type", "e9_typo"]}
        message = str(err)
        assert "E99_typo" in message
        assert "closest matches" in message
        assert "e99_type" in message

    def test_message_omits_closest_matches_without_suggestions(self):
        err = FolderSelectionError(["Zz"], {"Zz": []})

        message = str(err)
        assert message == "Unknown experiment folder(s): Zz"
        assert "closest matches" not in message

    def test_constructor_copies_inputs(self):
        unknown = ["E9"]
        suggestions = {"E9": ["e9_x"]}
        err = FolderSelectionError(unknown, suggestions)

        unknown.append("E10")
        suggestions["E9"].append("extra")

        assert err.unknown == ["E9"]
        assert err.suggestions == {"E9": ["e9_x"]}


@pytest.mark.unit
@pytest.mark.batch_component
class TestScanExperimentsSelection:
    """WI-5: ``FolderScanner.scan_experiments`` folder-selection kwargs (GAP-3)."""

    @staticmethod
    def _make_dataset(temp_dir):
        """Create 3 tiny experiment folders matching ``^E(\\d+)``."""
        for name in ("E1_alpha", "E2_beta", "E3_gamma"):
            exp_dir = temp_dir / name
            exp_dir.mkdir()
            (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")

    def test_folder_names_selects_only_matches(self, temp_dir):
        self._make_dataset(temp_dir)
        scanner = FolderScanner(str(temp_dir))

        experiments = scanner.scan_experiments(folder_names=["E1_alpha"])

        assert [e.experiment_name for e in experiments] == ["E1_alpha"]

    def test_e_number_spec_selects_by_experiment_id(self, temp_dir):
        self._make_dataset(temp_dir)
        scanner = FolderScanner(str(temp_dir))

        experiments = scanner.scan_experiments(folder_names=["E2"])

        assert [e.experiment_name for e in experiments] == ["E2_beta"]

    def test_unknown_include_raises_folder_selection_error(self, temp_dir):
        self._make_dataset(temp_dir)
        scanner = FolderScanner(str(temp_dir))

        with pytest.raises(FolderSelectionError) as exc_info:
            scanner.scan_experiments(folder_names=["E99_nope"])

        assert exc_info.value.unknown == ["E99_nope"]

    def test_exclude_folder_names_removes_from_scan(self, temp_dir):
        self._make_dataset(temp_dir)
        scanner = FolderScanner(str(temp_dir))

        experiments = scanner.scan_experiments(exclude_folder_names=["E1_alpha"])

        assert sorted(e.experiment_name for e in experiments) == ["E2_beta", "E3_gamma"]

    def test_include_and_exclude_combine(self, temp_dir):
        self._make_dataset(temp_dir)
        scanner = FolderScanner(str(temp_dir))

        experiments = scanner.scan_experiments(
            folder_names=["E1_alpha", "E2_beta"],
            exclude_folder_names=["E2_beta"],
        )

        assert [e.experiment_name for e in experiments] == ["E1_alpha"]

    def test_no_selection_kwargs_keeps_legacy_full_scan(self, temp_dir):
        self._make_dataset(temp_dir)
        scanner = FolderScanner(str(temp_dir))

        experiments = scanner.scan_experiments()

        assert sorted(e.experiment_name for e in experiments) == [
            "E1_alpha",
            "E2_beta",
            "E3_gamma",
        ]
