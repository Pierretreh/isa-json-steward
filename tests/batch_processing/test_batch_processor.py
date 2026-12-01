"""
Unit tests for BatchProcessor component.
"""

import json
import sys
import threading

import pytest

from utils.batch.batch_processor import (
    BatchProcessingResult,
    BatchProcessor,
    _console_safe,
    _harden_console_streams,
    main,
)


@pytest.mark.unit
@pytest.mark.batch_component
class TestBatchProcessor:
    """Tests for BatchProcessor class."""

    def test_initialization(self, batch_processor):
        """Test batch processor initialization."""
        assert isinstance(batch_processor, BatchProcessor)
        assert batch_processor.investigation_id == "test_inv"

    def test_initialization_with_reference_investigation(self):
        """Test batch processor initialization with a reference investigation."""
        processor = BatchProcessor(
            investigation_id="test_inv",
            reference_investigation="/path/to/reference/investigation.json",
        )

        assert processor.investigation_id == "test_inv"
        assert processor.reference_investigation == "/path/to/reference/investigation.json"


@pytest.mark.unit
class TestBindProfileOption:
    """Profile binding is opt-in and off by default (byte-preserving)."""

    def test_default_is_off(self):
        assert BatchProcessor().bind_profile is False

    def test_cli_flag_is_opt_in(self):
        from utils.batch.batch_processor import build_arg_parser

        parser = build_arg_parser()
        base = ["--data-root", ".", "--output-dir", "out"]
        assert parser.parse_args(base).bind_profile is False
        assert parser.parse_args(base + ["--bind-profile"]).bind_profile is True


class TestReferenceInvestigation:
    """The reference investigation accepts a JSON path or the folder layout."""

    def test_direct_json_path(self, tmp_path):
        from utils.batch.file_organizer import FileOrganizer

        ref = tmp_path / "investigations" / "inv_ref" / "inv_ref.json"
        ref.parent.mkdir(parents=True)
        ref.write_text(json.dumps({"studies": []}), encoding="utf-8")

        assert FileOrganizer._resolve_reference_investigation(str(ref)) == ref

    def test_investigation_directory_layout(self, tmp_path):
        from utils.batch.file_organizer import FileOrganizer

        ref_dir = tmp_path / "investigations" / "inv_ref"
        ref_dir.mkdir(parents=True)
        ref = ref_dir / "inv_ref.json"
        ref.write_text(json.dumps({"studies": []}), encoding="utf-8")

        assert FileOrganizer._resolve_reference_investigation(str(ref_dir)) == ref

    def test_material_references_use_the_reference_id(self, tmp_path):
        from utils.batch.file_organizer import FileOrganizer

        ref = tmp_path / "inv_ref" / "inv_ref.json"
        ref.parent.mkdir(parents=True)
        ref.write_text(
            json.dumps(
                {
                    "studies": [
                        {
                            "identifier": "study_1",
                            "materials": {
                                "sources": [{"name": "source-a"}],
                                "samples": [{"name": "sample-a"}],
                            },
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        investigation = {"studies": [{"identifier": "study_new"}]}

        updated = FileOrganizer().create_material_references(investigation, str(ref))

        refs = updated["studies"][0]["materialReferences"]
        assert [entry["materialType"] for entry in refs] == ["source", "sample"]
        assert {entry["investigationId"] for entry in refs} == {"inv_ref"}

    def test_process_batch_empty_directory(self, batch_processor, temp_dir):
        """Test processing batch with empty directory."""
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        assert isinstance(result, BatchProcessingResult)
        assert result.total_experiments == 0
        assert result.successful_experiments == 0

    def test_process_batch_single_experiment(self, batch_processor, temp_dir):
        """Test processing batch with single experiment."""
        # Create experiment folder with E-prefix (project naming convention)
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        assert isinstance(result, BatchProcessingResult)
        assert result.total_experiments == 1

    def test_process_batch_multiple_experiments(self, batch_processor, temp_dir):
        """Test processing batch with multiple experiments."""
        # Create multiple experiment folders with E-prefix
        for i in range(3):
            exp_dir = temp_dir / f"E{i+1}_viability_{i}"
            exp_dir.mkdir()
            (exp_dir / f"data_{i}.csv").write_text(f"data{i}\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        assert isinstance(result, BatchProcessingResult)
        assert result.total_experiments == 3

    def test_process_batch_skip_conversion(self, batch_processor, temp_dir):
        """Test processing batch with conversion skipped."""
        exp_dir = temp_dir / "test_exp"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("data\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        assert result.converted_files == 0

    def test_process_batch_skip_validation(self, batch_processor, temp_dir):
        """Test processing batch with validation skipped."""
        exp_dir = temp_dir / "test_exp"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("data\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        # When validation is skipped, validation_passed should be True by default
        assert result.validation_passed is True

    def test_process_batch_with_conversion(self, batch_processor, temp_dir):
        """Test processing batch with conversion enabled."""
        exp_dir = temp_dir / "test_exp"
        exp_dir.mkdir()
        # Create a file that might need conversion
        (exp_dir / "image.tiff").write_bytes(b"fake_tiff")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=False,
            skip_validation=True,
        )

        assert isinstance(result, BatchProcessingResult)
        # Conversion results depend on FormatConverter implementation

    def test_process_batch_creates_investigation_file(self, batch_processor, temp_dir):
        """Test that batch processing creates investigation file."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("data\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        # Check if investigation file was created
        # File organizer saves as {output_dir}/{investigation_id}/{investigation_id}.json
        inv_files = list(output_dir.glob("**/*.json"))
        assert len(inv_files) > 0

    def test_process_batch_populates_classifications(self, batch_processor, temp_dir):
        """Test that per-experiment classifications are captured (D5)."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("data\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        assert result.classifications, "expected at least one classification"
        entry = result.classifications["E1"]
        assert "type" in entry
        assert "template" in entry
        assert "confidence" in entry

    def test_process_batch_cancel_event_short_circuits(self, batch_processor, temp_dir):
        """Test that a pre-set cancel_event stops the run before Step 2 (D5)."""
        exp_dir = temp_dir / "E1_viability"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("data\n")

        output_dir = temp_dir / "output"
        output_dir.mkdir()

        cancel_event = threading.Event()
        cancel_event.set()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
            cancel_event=cancel_event,
        )

        assert "Pipeline cancelled by user" in result.errors
        assert result.classifications == {}
        # The run stopped before Step 6/7, so no study JSON was written — but
        # the processing report is ALWAYS saved (even on cancellation) so the
        # run outcome is inspectable after the fact.
        report_path = output_dir / "processing_report.json"
        assert report_path.exists()
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
        assert "Pipeline cancelled by user" in report["errors"]
        assert report["summary"]["validation_ran"] is False


@pytest.mark.unit
@pytest.mark.batch_component
class TestBatchProcessingResult:
    """Tests for BatchProcessingResult dataclass."""

    def test_batch_processing_result_creation(self):
        """Test BatchProcessingResult creation."""
        result = BatchProcessingResult(
            total_experiments=5,
            successful_experiments=4,
            failed_experiments=1,
            total_files=10,
            converted_files=8,
            failed_conversions=2,
            validation_passed=True,
            processing_time_seconds=10.5,
        )

        assert result.total_experiments == 5
        assert result.successful_experiments == 4
        assert result.failed_experiments == 1
        assert result.total_files == 10
        assert result.converted_files == 8
        assert result.failed_conversions == 2
        assert result.validation_passed is True
        assert result.processing_time_seconds == 10.5

    def test_batch_processing_result_with_errors(self):
        """Test BatchProcessingResult with errors."""
        result = BatchProcessingResult(
            total_experiments=1,
            successful_experiments=0,
            failed_experiments=1,
            total_files=0,
            converted_files=0,
            failed_conversions=0,
            validation_passed=False,
            processing_time_seconds=1.0,
            errors=["File not found", "Invalid format"],
        )

        assert len(result.errors) == 2
        assert "File not found" in result.errors
        assert result.validation_passed is False

    def test_batch_processing_result_with_warnings(self):
        """Test BatchProcessingResult with warnings."""
        result = BatchProcessingResult(
            total_experiments=1,
            successful_experiments=1,
            failed_experiments=0,
            total_files=1,
            converted_files=1,
            failed_conversions=0,
            validation_passed=True,
            processing_time_seconds=1.0,
            warnings=["Low confidence classification"],
        )

        assert len(result.warnings) == 1
        assert "Low confidence classification" in result.warnings

    def test_batch_processing_result_with_info(self):
        """Test BatchProcessingResult with info messages."""
        result = BatchProcessingResult(
            total_experiments=1,
            successful_experiments=1,
            failed_experiments=0,
            total_files=1,
            converted_files=1,
            failed_conversions=0,
            validation_passed=True,
            processing_time_seconds=1.0,
            info=["Processing started", "Processing completed"],
        )

        assert len(result.info) == 2
        assert "Processing started" in result.info


def _make_result() -> BatchProcessingResult:
    """Minimal BatchProcessingResult for direct method tests."""
    return BatchProcessingResult(
        total_experiments=0,
        successful_experiments=0,
        failed_experiments=0,
        total_files=0,
        converted_files=0,
        failed_conversions=0,
        validation_passed=True,
        processing_time_seconds=0,
    )


@pytest.mark.unit
@pytest.mark.batch_component
class TestCliFolderSelection:
    """CLI ``main()`` folder-selection pre-flight (GAP-3).

    Regression tests reproducing GAP-3 CLI crash (re.compile(list) TypeError):
    the pre-flight used to pass ``args.folders`` as ``experiment_pattern``
    (so ``re.compile`` received a list/None and crashed) and joined
    ``list[Path]`` with ``", ".join(...)`` (second TypeError).
    """

    @staticmethod
    def _make_dataset(temp_dir):
        """Create 3 tiny experiment folders matching ``^E(\\d+)``."""
        for name in ("E1_alpha", "E2_beta", "E3_gamma"):
            exp_dir = temp_dir / name
            exp_dir.mkdir()
            (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")

    def test_known_folders_prints_selection_summary(self, temp_dir, capsys):
        """--folders with a known folder succeeds (GAP-3 CLI crash guard)."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--folders",
                "E1_alpha",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 0
        # Proves bug 2 fixed: folder NAMES are printed, not Path reprs.
        assert "Folder selection:   1 folder(s) -> E1_alpha" in captured.out

    def test_unknown_folder_aborts_before_any_stage(self, temp_dir, capsys):
        """Unknown --folders aborts with closest matches (GAP-3 crash guard)."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--folders",
                "E99_typo",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 1
        assert "Unknown experiment folder" in captured.err
        assert "E99_typo" in captured.err
        assert "closest matches" in captured.err
        # Pre-flight abort contract: nothing runs, no selection summary.
        assert "Folder selection" not in captured.out
        assert not (output_dir / "processing_report.json").exists()

    def test_unknown_folder_typo_prints_closest_match_suggestion(self, temp_dir, capsys):
        """A typo'd folder name gets a closest-match suggestion (GAP-3)."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--folders",
                "E1_aplha",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 1
        assert "Unknown experiment folder" in captured.err
        assert "e1_alpha" in captured.err

    def test_exclude_folders_alone_selects_remaining(self, temp_dir, capsys):
        """--exclude-folders without --folders works (GAP-3 crash guard)."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--exclude-folders",
                "E1",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 0
        assert "Folder selection:   2 folder(s) -> E2_beta, E3_gamma" in captured.out


@pytest.mark.unit
@pytest.mark.batch_component
class TestGap7LinkRegistration:
    """WI-3: ``BatchProcessor._register_investigation_link`` (GAP-7 wiring).

    The GAP-7 block imports ``DirectoryManager`` function-locally, so
    monkeypatching ``utils.directory_manager.DirectoryManager`` intercepts it.
    """

    @staticmethod
    def _stub_dm(monkeypatch, inv_root, on_register=None):
        """Patch ``utils.directory_manager.DirectoryManager`` with a recording stub.

        Args:
            inv_root: Path returned by ``get_investigations_root()``.
            on_register: Optional callable invoked instead of the default
                (returns ``inv_root / investigation_id``); use it to raise.

        Returns:
            The shared ``calls`` list of ``(investigation_id, target_path)``.
        """
        import utils.directory_manager as dm_module

        calls = []

        class StubDirectoryManager:
            def get_investigations_root(self):
                return inv_root

            def register_investigation_link(self, investigation_id, target_path):
                calls.append((investigation_id, target_path))
                if on_register is not None:
                    return on_register(investigation_id, target_path)
                return inv_root / investigation_id

        monkeypatch.setattr(dm_module, "DirectoryManager", StubDirectoryManager)
        return calls

    def test_link_registered_when_output_outside_root(self, batch_processor, temp_dir, monkeypatch):
        """Output outside the investigations root is linked and traced in result.info."""
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()
        inv_path = temp_dir / "external" / "test_inv"
        inv_path.mkdir(parents=True)

        calls = self._stub_dm(monkeypatch, inv_root)

        result = _make_result()
        batch_processor._register_investigation_link(str(inv_path), result)

        assert calls == [("test_inv", str(inv_path.resolve()))]
        assert any("Registered investigation link" in line for line in result.info)
        assert result.warnings == []

    def test_skipped_when_output_inside_root(self, batch_processor, temp_dir, monkeypatch):
        """Output inside the investigations root is not re-linked (no duplicate)."""
        inv_root = temp_dir / "investigations"
        inv_path = inv_root / "test_inv"
        inv_path.mkdir(parents=True)

        calls = self._stub_dm(monkeypatch, inv_root)

        result = _make_result()
        batch_processor._register_investigation_link(str(inv_path), result)

        assert calls == []
        assert result.info == []
        assert result.warnings == []

    def test_register_failure_warns_without_breaking_run(
        self, batch_processor, temp_dir, monkeypatch
    ):
        """A failing register_investigation_link becomes a warning, never an exception."""
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()
        inv_path = temp_dir / "external" / "test_inv"
        inv_path.mkdir(parents=True)

        def _raise(investigation_id, target_path):
            raise RuntimeError("simulated link failure")

        self._stub_dm(monkeypatch, inv_root, on_register=_raise)

        result = _make_result()
        batch_processor._register_investigation_link(str(inv_path), result)  # must not raise

        assert any("Could not register investigation link" in w for w in result.warnings)
        assert result.info == []

    def test_missing_inv_path_is_skipped(self, batch_processor, temp_dir, monkeypatch):
        """A non-existent inv_path is skipped before any link attempt."""
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()

        calls = self._stub_dm(monkeypatch, inv_root)

        result = _make_result()
        batch_processor._register_investigation_link(str(temp_dir / "does_not_exist"), result)

        assert calls == []
        assert result.info == []
        assert result.warnings == []


@pytest.mark.unit
@pytest.mark.batch_component
class TestProcessBatchFolderSelection:
    """WI-5: ``process_batch`` folder-selection result fields (GAP-3).

    ``BatchProcessingResult.selected_folders`` records the chosen experiment
    folder names; ``unknown_folders`` is populated when the run aborts on an
    unknown include spec (nothing is processed).
    """

    @staticmethod
    def _make_dataset(temp_dir):
        """Create 3 tiny experiment folders matching ``^E(\\d+)``."""
        for name in ("E1_alpha", "E2_beta", "E3_gamma"):
            exp_dir = temp_dir / name
            exp_dir.mkdir()
            (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")

    def test_known_include_populates_selected_folders(self, batch_processor, temp_dir):
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
            folder_names=["E1_alpha"],
        )

        assert result.selected_folders == ["E1_alpha"]
        assert result.unknown_folders == []
        assert result.total_experiments == 1

    def test_include_by_e_number_populates_selected_folders(self, batch_processor, temp_dir):
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
            folder_names=["E2"],
        )

        assert result.selected_folders == ["E2_beta"]
        assert result.total_experiments == 1

    def test_exclude_populates_selected_folders(self, batch_processor, temp_dir):
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
            exclude_folder_names=["E1_alpha"],
        )

        assert sorted(result.selected_folders) == ["E2_beta", "E3_gamma"]
        assert result.unknown_folders == []
        assert result.total_experiments == 2

    def test_unknown_include_aborts_with_unknown_folders(self, batch_processor, temp_dir):
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        result = batch_processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
            folder_names=["E99_nope"],
        )

        assert result.unknown_folders == ["E99_nope"]
        assert result.selected_folders == []
        assert result.total_experiments == 0
        assert any("Unknown experiment folder(s): E99_nope" in e for e in result.errors)
        assert "No experiment folders were converted." in result.errors
        # Pre-flight abort: nothing is processed, but the report is still
        # written (finally-block guarantee) and reflects the abort.
        report_path = output_dir / "processing_report.json"
        assert report_path.exists()
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
        assert any("Unknown experiment folder(s): E99_nope" in e for e in report["errors"])
        assert report["summary"]["validation_ran"] is False


@pytest.mark.unit
@pytest.mark.batch_component
class TestResolveInvestigationFile:
    """WI-7: ``BatchProcessor._resolve_investigation_file`` (DEFECT-1 regression).

    Pre-fix, the investigation *directory* was handed to the validators
    (``Permission denied: 'investigations\\inv_example'``).  The resolver must
    return the JSON *file* inside a directory, pass file paths through
    unchanged, and return unresolvable input as-is (so the validators then
    report a clean "file not found").
    """

    def test_directory_with_investigation_id_json_wins(self, batch_processor, temp_dir):
        inv_dir = temp_dir / "test_inv"
        inv_dir.mkdir()
        (inv_dir / "test_inv.json").write_text("{}")
        (inv_dir / "investigation.json").write_text("{}")
        (inv_dir / "other.json").write_text("{}")

        resolved = batch_processor._resolve_investigation_file(str(inv_dir))

        assert resolved == str(inv_dir / "test_inv.json")

    def test_directory_falls_back_to_investigation_json(self, batch_processor, temp_dir):
        inv_dir = temp_dir / "test_inv"
        inv_dir.mkdir()
        (inv_dir / "investigation.json").write_text("{}")
        (inv_dir / "aaa.json").write_text("{}")
        (inv_dir / "zzz.json").write_text("{}")

        resolved = batch_processor._resolve_investigation_file(str(inv_dir))

        assert resolved == str(inv_dir / "investigation.json")

    def test_directory_falls_back_to_first_sorted_json(self, batch_processor, temp_dir):
        inv_dir = temp_dir / "test_inv"
        inv_dir.mkdir()
        (inv_dir / "zzz.json").write_text("{}")
        (inv_dir / "aaa.json").write_text("{}")
        (inv_dir / "mmm.json").write_text("{}")

        resolved = batch_processor._resolve_investigation_file(str(inv_dir))

        assert resolved == str(inv_dir / "aaa.json")

    def test_file_path_passes_through_unchanged(self, batch_processor, temp_dir):
        json_file = temp_dir / "any_investigation.json"
        json_file.write_text("{}")

        resolved = batch_processor._resolve_investigation_file(str(json_file))

        assert resolved == str(json_file)

    def test_non_json_file_path_passes_through_unchanged(self, batch_processor, temp_dir):
        txt_file = temp_dir / "notes.txt"
        txt_file.write_text("notes")

        resolved = batch_processor._resolve_investigation_file(str(txt_file))

        assert resolved == str(txt_file)

    def test_directory_without_json_returns_input_as_is(self, batch_processor, temp_dir):
        inv_dir = temp_dir / "test_inv"
        inv_dir.mkdir()
        (inv_dir / "notes.txt").write_text("notes")

        resolved = batch_processor._resolve_investigation_file(str(inv_dir))

        assert resolved == str(inv_dir)

    def test_missing_path_returns_input_as_is(self, batch_processor, temp_dir):
        missing = temp_dir / "missing_inv.json"

        resolved = batch_processor._resolve_investigation_file(str(missing))

        assert resolved == str(missing)


class _FakeConsoleStream:
    """Minimal ``sys.stdout`` stand-in with a fixed, strict text encoding.

    ``write`` encodes strictly like a real narrow console (cp1252/ascii),
    so any unrewritten console-unsafe character surfaces as a
    ``UnicodeEncodeError`` exactly like DEFECT-2 did.
    """

    def __init__(self, encoding: str = "cp1252"):
        self.encoding = encoding
        self.written = []

    def write(self, text):
        text.encode(self.encoding)  # strict — like a real narrow console
        self.written.append(text)
        return len(text)

    def flush(self):
        pass


@pytest.mark.unit
@pytest.mark.batch_component
class TestConsoleSafety:
    """WI-7: ``_console_safe`` / ``_harden_console_streams`` (DEFECT-2 regression).

    Pre-fix, printing ``✓``/``✗`` raised ``UnicodeEncodeError: '\u2717'`` on
    cp1252 consoles after a successful run.
    """

    @pytest.mark.parametrize("encoding", ["cp1252", "ascii"])
    def test_maps_unsafe_chars_when_stream_cannot_encode(self, monkeypatch, encoding):
        monkeypatch.setattr(sys, "stdout", _FakeConsoleStream(encoding))

        result = _console_safe("✓ ok ✗ bad — dash · dot")

        assert result == "[OK] ok [FAIL] bad - dash , dot"

    def test_cp1252_encodable_text_passes_through(self, monkeypatch):
        # '—' and '·' ARE cp1252-encodable; with nothing failing the text stays.
        monkeypatch.setattr(sys, "stdout", _FakeConsoleStream("cp1252"))

        assert _console_safe("dash — dot ·") == "dash — dot ·"

    def test_utf8_stream_passes_through(self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _FakeConsoleStream("utf-8"))

        text = "✓ ok ✗ bad — dash · dot"
        assert _console_safe(text) == text

    def test_missing_stream_encoding_falls_back_to_utf8(self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", object())  # no ``encoding`` attribute

        assert _console_safe("✓ ok") == "✓ ok"

    def test_harden_console_streams_reconfigures_streams(self, monkeypatch):
        class _RecordingStream:
            def __init__(self):
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        out, err = _RecordingStream(), _RecordingStream()
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)

        _harden_console_streams()  # must not raise

        assert out.calls == [{"encoding": "utf-8", "errors": "replace"}]
        assert err.calls == [{"encoding": "utf-8", "errors": "replace"}]

    def test_harden_console_streams_tolerates_missing_reconfigure(self, monkeypatch):
        # Mirrors the function's own guard: ``reconfigure`` is optional hardening.
        monkeypatch.setattr(sys, "stdout", _FakeConsoleStream("cp1252"))
        monkeypatch.setattr(sys, "stderr", _FakeConsoleStream("cp1252"))

        _harden_console_streams()  # must not raise

    def test_harden_console_streams_tolerates_failing_reconfigure(self, monkeypatch):
        class _FailingStream:
            def reconfigure(self, **kwargs):
                raise OSError("simulated reconfigure failure")

        monkeypatch.setattr(sys, "stdout", _FailingStream())
        monkeypatch.setattr(sys, "stderr", _FailingStream())

        _harden_console_streams()  # must not raise

    def test_main_completes_on_narrow_console(self, temp_dir, monkeypatch):
        """A full ``main()`` run must survive a cp1252 console (DEFECT-2)."""
        exp_dir = temp_dir / "E1_alpha"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")
        output_dir = temp_dir / "output"
        output_dir.mkdir()

        fake_out = _FakeConsoleStream("cp1252")  # no reconfigure — hardening no-ops
        monkeypatch.setattr(sys, "stdout", fake_out)

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
            ]
        )

        written = "".join(fake_out.written)
        assert exit_code == 0
        assert "[OK]" in written
        assert "✓" not in written


@pytest.mark.unit
@pytest.mark.batch_component
class TestNoLinkOutput:
    """GAP-7 opt-out: ``--no-link-output`` / ``BatchProcessor(link_output=False)``.

    The output directory, manifests and processing report are always written;
    only the registration/junction link into ``investigations/`` is skipped.
    """

    @staticmethod
    def _make_dataset(temp_dir):
        """Create one tiny experiment folder matching ``^E(\\d+)``."""
        exp_dir = temp_dir / "E1_alpha"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")

    @staticmethod
    def _record_links(monkeypatch, inv_root):
        """Patch ``utils.directory_manager.DirectoryManager`` with a recording stub."""
        import utils.directory_manager as dm_module

        calls = []

        class StubDirectoryManager:
            def get_investigations_root(self):
                return inv_root

            def register_investigation_link(self, investigation_id, target_path):
                calls.append((investigation_id, target_path))
                return inv_root / investigation_id

        monkeypatch.setattr(dm_module, "DirectoryManager", StubDirectoryManager)
        return calls

    def test_default_is_link_output(self):
        assert BatchProcessor().link_output is True

    def test_cli_flag_is_opt_out(self):
        from utils.batch.batch_processor import build_arg_parser

        parser = build_arg_parser()
        base = ["--data-root", ".", "--output-dir", "out"]
        assert parser.parse_args(base).no_link_output is False
        assert parser.parse_args(base + ["--no-link-output"]).no_link_output is True

    def test_process_batch_link_output_false_skips_registration(self, temp_dir, monkeypatch):
        """The API opt-out registers no link and records the skip in result.info."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()
        calls = self._record_links(monkeypatch, inv_root)

        processor = BatchProcessor(investigation_id="test_inv", link_output=False)
        result = processor.process_batch(
            data_root=str(temp_dir),
            output_dir=str(output_dir),
            skip_conversion=True,
            skip_validation=True,
        )

        assert result.errors == []
        assert calls == []
        assert any("Skipped investigation link registration" in line for line in result.info)
        assert (output_dir / "processing_report.json").is_file()

    def test_cli_run_skips_link_when_disabled(self, temp_dir, monkeypatch, capsys):
        """``--no-link-output`` writes the output but registers no link."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()
        calls = self._record_links(monkeypatch, inv_root)

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--no-link-output",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 0
        assert calls == []
        assert "Link output:        False" in captured.out
        assert (output_dir / "processing_report.json").is_file()
        assert any(path.is_dir() for path in output_dir.iterdir())

    def test_cli_run_still_registers_link_by_default(self, temp_dir, monkeypatch):
        """Without the flag the historical GAP-7 link is still registered."""
        self._make_dataset(temp_dir)
        output_dir = temp_dir / "output"
        output_dir.mkdir()
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()
        calls = self._record_links(monkeypatch, inv_root)

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
            ]
        )

        assert exit_code == 0
        assert len(calls) == 1

    def test_cli_experiment_pattern_reaches_the_pipeline(self, temp_dir, monkeypatch, capsys):
        """``--experiment-pattern`` selects folders outside the neutral default."""
        exp_dir = temp_dir / "EXP1_alpha"
        exp_dir.mkdir()
        (exp_dir / "data.csv").write_text("col1,col2\nval1,val2\n")
        output_dir = temp_dir / "output"
        output_dir.mkdir()
        inv_root = temp_dir / "investigations"
        inv_root.mkdir()
        self._record_links(monkeypatch, inv_root)

        exit_code = main(
            [
                "--data-root",
                str(temp_dir),
                "--output-dir",
                str(output_dir),
                "--skip-conversion",
                "--skip-validation",
                "--no-link-output",
                "--experiment-pattern",
                r"^EXP(\d+)",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 0
        assert "Experiment pattern: ^EXP(\\d+)" in captured.out
