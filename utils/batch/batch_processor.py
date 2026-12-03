"""
Batch processor for the ISA-JSON Data Steward 7-stage pipeline.

This module orchestrates the entire batch processing pipeline:
1. Scan experiment folders
2. Classify experiments
3. Extract metadata
4. Convert file formats
5. Generate ISA-JSON
6. Organize files
7. Validate results

It can be run from the command line::

    python -m utils.batch.batch_processor --data-root ./data --output-dir ./output
"""

import argparse
import json
import logging
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from utils.batch.experiment_classifier import ExperimentClassifier
from utils.batch.file_organizer import FileOrganizer
from utils.batch.folder_scanner import (
    FolderMetadata,
    FolderScanner,
    FolderSelectionError,
    resolve_folder_selection,
)
from utils.batch.format_converter import ConversionResult, FormatConverter
from utils.batch.isa_json_generator import ISAJsonGenerator
from utils.batch.metadata_extractor import MetadataExtractor
from utils.batch.validation_layers import DEFAULT_LAYERS, LAYER_NAMES, ValidationEngine
from utils.batch.validator import DataFileValidator, ISAJsonValidator, MetadataValidator
from utils.config_loader import get_profile
from utils.input_detection import detect_input, format_detection
from utils.profile_binding import write_binding

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@dataclass
class BatchProcessingResult:
    """Result of batch processing operation."""

    total_experiments: int
    successful_experiments: int
    failed_experiments: int
    total_files: int
    converted_files: int
    failed_conversions: int
    validation_passed: bool
    processing_time_seconds: float
    # Whether the Stage-7 validation actually ran.  ``validation_passed``
    # defaults to True so that a SKIPPED validation does not masquerade as
    # a PASSED one in the processing report / summary.
    validation_ran: bool = False
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    info: List[str] = field(default_factory=list)
    # Structured per-experiment classification (D5, backward-compatible:
    # defaults to an empty dict for CLI and existing callers).
    classifications: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Structured per-layer validation outcome (additive, backward-compatible:
    # None when validation was skipped or an older code path produced the result).
    validation_report: Optional[Dict[str, Any]] = None
    # GAP-3: folder-selection traceability (additive, backward-compatible:
    # empty lists when no --folders/--exclude-folders selection was made).
    selected_folders: List[str] = field(default_factory=list)
    unknown_folders: List[str] = field(default_factory=list)


class BatchProcessor:
    """Batch processor orchestrating the 7-stage ISA-JSON pipeline."""

    def __init__(
        self,
        investigation_id: str = "inv_default",
        reference_investigation: Optional[str] = None,
        templates_root: Optional[str] = None,
        investigation_title: Optional[str] = None,
        investigation_description: Optional[str] = None,
        investigation_partner: Optional[str] = None,
        experiment_pattern: Optional[str] = None,
        attachment_ledger_schema: Optional[str] = None,
        bind_profile: bool = False,
        link_output: bool = True,
        folders: Optional[List[str]] = None,
    ):
        """
        Initialize the batch processor.

        Args:
            investigation_id: Investigation identifier
            reference_investigation: Optional reference investigation (a direct
                ``<investigation_id>.json`` path or the
                ``<dir>/<investigation_id>/<investigation_id>.json`` layout)
                whose materials are referenced by the new studies.
            templates_root: Optional assay-templates directory (the active
                profile's ``templates/assay_templates``). When provided, the
                classifier and ISA-JSON generator resolve templates from the
                profile; otherwise the built-in default location is used.
            investigation_title: Optional investigation title override (the
                default is ``"{investigation_id} Investigation"``).
            investigation_description: Optional investigation-description
                override.
            investigation_partner: Optional partner label written into the
                investigation comments (``Partner: …``).
            experiment_pattern: Optional experiment-folder name pattern
                override, threaded into :class:`FolderScanner` (default: the
                profile's ``experiment_folder.pattern``).
            attachment_ledger_schema: Optional schema id for the ELN attachment
                ledger (from the active profile's ``schemas`` block).  Resolved
                by the caller on the main thread; neutral when omitted.
            bind_profile: When *True*, write the active profile identity into
                the generated investigation JSON (``"profile"`` block).  Off by
                default so re-runs and behaviour-preserving conversions stay
                byte-identical; enable it explicitly (CLI ``--bind-profile``)
                for new data that should record its owning profile.
            link_output: When *False*, skip the GAP-7 registration/junction link
                of the output directory into ``investigations/``.  Useful for
                scratch/demo output written with ``--output-dir`` elsewhere
                (CLI ``--no-link-output``).  The output directory, manifests and
                processing report are still written.
           folders: Optional **explicit** folder names that bypass the
               experiment pattern entirely (the GUI uses this for materialized
               ELN staging folders, whose ``<docId>_<slug>`` names usually do
               not match the profile/default pattern).  ``None`` keeps the
               historical pattern-based scan.  A per-call ``folders`` argument
               to :meth:`process_batch` overrides this value.
        """
        self.investigation_id = investigation_id
        self.reference_investigation = reference_investigation
        self.investigation_title = investigation_title
        self.investigation_description = investigation_description
        self.investigation_partner = investigation_partner
        self.experiment_pattern = experiment_pattern
        self.bind_profile = bind_profile
        self.link_output = link_output
        self.folders = list(folders) if folders else None
        self.logger = logging.getLogger(__name__)

        # Initialize components
        self.scanner: Optional[FolderScanner] = None  # Will be initialized with data_root
        template_root = templates_root or "templates/assay_templates"
        self.classifier = ExperimentClassifier(template_root)
        self.metadata_extractor = MetadataExtractor()
        self.format_converter = FormatConverter()
        self.isa_generator = ISAJsonGenerator(template_root)
        self.file_organizer = FileOrganizer(
            investigation_id,
            attachment_ledger_schema=attachment_ledger_schema
            or "isa-steward/eln-attachment-ledger/1",
        )
        self.isa_validator = ISAJsonValidator()
        self.file_validator = DataFileValidator()
        self.metadata_validator = MetadataValidator()

    def process_batch(
        self,
        data_root: str,
        output_dir: str,
        skip_conversion: bool = False,
        skip_validation: bool = False,
        cancel_event: Optional[threading.Event] = None,
        validation_layers: Optional[Any] = None,
        enable_ols: bool = False,
        folder_names: Optional[List[str]] = None,
        exclude_folder_names: Optional[List[str]] = None,
        folders: Optional[List[str]] = None,
    ) -> BatchProcessingResult:
        """
        Process a batch of experiment folders.

        Args:
            data_root: Root directory containing experiment folders
            output_dir: Output directory for processed data
            skip_conversion: Skip file format conversion
            skip_validation: Skip validation step
            cancel_event: Optional ``threading.Event``; when set, the pipeline
                stops before the next stage (checked between Steps 1..7).
                Defaults to ``None`` (no cancellation), keeping the CLI
                signature behavior unchanged.
            validation_layers: Optional list of validation-layer names to run
                in Stage 7 (subset of ``schema, semantic, data_file,
                template, shacl, owl, ols``).  ``None`` = the default set —
                all six core layers, **except** the optional ``ols`` layer
                (see ``utils/batch/validation_layers.py``).
            enable_ols: Explicitly enable the optional, network-dependent
                OLS (EBI Ontology Lookup Service) layer.  Default ``False`` —
                OLS is only run when this is true *and* ``ols`` is present in
                ``validation_layers`` (or the default set is requested with
                ``enable_ols=True``).
            folder_names: Optional folder-selection inclusion specs (GAP-3;
                exact folder name or the pattern's capture-group id).
            exclude_folder_names: Optional folder-selection exclusion specs.
            folders: Optional **explicit** folder names that bypass the
                experiment pattern entirely (materialized ELN staging).  Takes
                precedence over *folder_names*; ``None`` falls back to
                ``self.folders`` and then the historical pattern-based scan.

        Returns:
            BatchProcessingResult object
        """
        start_time = datetime.now()

        result = BatchProcessingResult(
            total_experiments=0,
            successful_experiments=0,
            failed_experiments=0,
            total_files=0,
            converted_files=0,
            failed_conversions=0,
            validation_passed=True,
            processing_time_seconds=0,
        )

        try:
            # Step 1: Scan experiment folders
            self.logger.info("=" * 60)
            self.logger.info("Step 1: Scanning experiment folders")
            self.logger.info("=" * 60)

            scanner = FolderScanner(data_root, experiment_pattern=self.experiment_pattern)
            self.scanner = scanner
            selected_folder_names: List[str] = []
            explicit_folders = [
                str(name)
                for name in (folders if folders is not None else self.folders) or []
                if str(name).strip()
            ]
            if explicit_folders:
                # Explicit-folder path (materialized ELN staging): bypass the
                # experiment pattern and convert exactly these folders.  An
                # unknown name still aborts in Stage 1 so nothing half-converts.
                self.logger.info("Explicit folder selection: %s", ", ".join(explicit_folders))
                try:
                    experiments = scanner.scan_experiments(explicit_folders=explicit_folders)
                except FolderSelectionError as exc:
                    result.unknown_folders = list(exc.unknown)
                    for name in exc.unknown:
                        suggestions = exc.suggestions.get(name) or []
                        self.logger.error(
                            "Unknown experiment folder: %s (closest matches: %s)",
                            name,
                            ", ".join(suggestions) if suggestions else "none",
                        )
                    result.errors.append(
                        f"Unknown experiment folder(s): {', '.join(exc.unknown)} "
                        f"(closest matches: "
                        f"{', '.join(s for n in exc.unknown for s in exc.suggestions.get(n, []))})"
                    )
                    result.errors.append("No experiment folders were converted.")
                    return result
                selected_folder_names = [exp.experiment_name for exp in experiments]
                result.selected_folders = selected_folder_names
            elif folder_names or exclude_folder_names:
                # GAP-3: folder selection.  Unknown specs raise
                # FolderSelectionError here (Stage 1) so that NOTHING is
                # converted — the error is surfaced with closest matches.
                try:
                    experiments = scanner.scan_experiments(
                        folder_names=folder_names,
                        exclude_folder_names=exclude_folder_names,
                    )
                except FolderSelectionError as exc:
                    result.unknown_folders = list(exc.unknown)
                    for name in exc.unknown:
                        suggestions = exc.suggestions.get(name) or []
                        self.logger.error(
                            "Unknown experiment folder: %s (closest matches: %s)",
                            name,
                            ", ".join(suggestions) if suggestions else "none",
                        )
                    result.errors.append(
                        f"Unknown experiment folder(s): {', '.join(exc.unknown)} "
                        f"(closest matches: "
                        f"{', '.join(s for n in exc.unknown for s in exc.suggestions.get(n, []))})"
                    )
                    result.errors.append("No experiment folders were converted.")
                    return result
                selected_folder_names = [exp.experiment_name for exp in experiments]
                result.selected_folders = selected_folder_names
            else:
                experiments = scanner.scan_experiments()
            result.total_experiments = len(experiments)
            result.info.append(f"Found {len(experiments)} experiment folders")

            if not experiments:
                result.errors.append("No experiment folders found")
                return result

            if self._check_cancel(result, cancel_event):
                return result

            # Step 2: Classify experiments
            self.logger.info("\n" + "=" * 60)
            self.logger.info("Step 2: Classifying experiments")
            self.logger.info("=" * 60)

            classification_results = self._classify_experiments(experiments)
            result.info.extend(classification_results["info"])
            result.classifications = dict(classification_results.get("classifications", {}))

            if self._check_cancel(result, cancel_event):
                return result

            # Step 3: Extract metadata
            self.logger.info("\n" + "=" * 60)
            self.logger.info("Step 3: Extracting metadata")
            self.logger.info("=" * 60)

            metadata_results = self._extract_metadata(experiments)
            result.total_files = metadata_results["total_files"]
            result.info.extend(metadata_results["info"])

            if self._check_cancel(result, cancel_event):
                return result

            # Step 4: Convert file formats
            conversion_results = []
            if not skip_conversion:
                self.logger.info("\n" + "=" * 60)
                self.logger.info("Step 4: Converting file formats")
                self.logger.info("=" * 60)

                conversion_results = self._convert_files(
                    data_root, output_dir, include_folders=selected_folder_names
                )
                result.converted_files = len([r for r in conversion_results if r.success])
                result.failed_conversions = len([r for r in conversion_results if not r.success])
                result.info.append(f"  Total files: {len(conversion_results)}")
                result.info.append(f"  Successful: {result.converted_files}")
                result.info.append(f"  Failed: {result.failed_conversions}")
            else:
                self.logger.info("\nSkipping file conversion")

            if self._check_cancel(result, cancel_event):
                return result

            # Step 5: Generate ISA-JSON (one study per experiment)
            self.logger.info("\n" + "=" * 60)
            self.logger.info("Step 5: Generating ISA-JSON (per-experiment studies)")
            self.logger.info("=" * 60)

            # Investigation metadata: explicit CLI/API values win over the
            # historical ``"{id} Investigation"`` defaults.  The optional
            # partner label is consumed by the generator's investigation
            # comments (``Partner: …``).
            self.isa_generator.investigation_partner = self.investigation_partner
            investigation = self.isa_generator.generate_investigation(
                experiments=experiments,
                investigation_id=self.investigation_id,
                investigation_title=(
                    self.investigation_title or f"{self.investigation_id} Investigation"
                ),
                investigation_description=(
                    self.investigation_description or f"Investigation for {self.investigation_id}"
                ),
            )

            # Use lightweight investigation dict (study references only)
            investigation_dict = self.isa_generator._investigation_to_dict_lightweight(
                investigation
            )
            result.info.append(
                f"Generated investigation with {len(investigation.studies)} studies (one per experiment)"  # noqa: E501
            )

            if self._check_cancel(result, cancel_event):
                return result

            # Step 6: Organize files
            self.logger.info("\n" + "=" * 60)
            self.logger.info("Step 6: Organizing files")
            self.logger.info("=" * 60)

            # Add material references if a reference investigation was provided
            if self.reference_investigation:
                investigation_dict = self.file_organizer.create_material_references(
                    investigation_dict, self.reference_investigation
                )
                result.info.append("Added material references from the reference investigation")

            # Build full study dicts for file organization and saving
            full_studies = [self.isa_generator._study_to_dict(s) for s in investigation.studies]
            full_investigation_dict = dict(investigation_dict)
            full_investigation_dict["studies"] = full_studies

            # Opt-in profile binding: record the active profile identity on
            # the investigation JSON.  Never written by default so existing
            # behaviour (and the real-conversion byte diff) is unchanged.
            if self.bind_profile:
                write_binding(full_investigation_dict, get_profile().get_profile_identity())
                result.info.append("Bound investigation to the active profile")

            # Organize files: saves lightweight investigation JSON, per-study JSONs,
            # and copies original/converted files into study subfolders
            inv_path = self.file_organizer.organize_investigation(
                conversion_results, output_dir, full_investigation_dict, data_root=data_root
            )

            # Create directory manifest
            manifest = self.file_organizer.create_directory_manifest(inv_path)
            result.info.append(f"Organized files to {inv_path}")
            result.info.append(f"Total files: {manifest['file_count']}")
            result.info.append(f"Total size: {manifest['total_size_bytes'] / (1024*1024):.2f} MB")

            # GAP-7: auto-link the batch output into the investigations root
            # (see _register_investigation_link).  Opt out with
            # ``--no-link-output`` / ``BatchProcessor(link_output=False)``.
            if self.link_output:
                self._register_investigation_link(inv_path, result)
            else:
                result.info.append("Skipped investigation link registration (--no-link-output)")

            if self._check_cancel(result, cancel_event):
                return result

            # Step 7: Validate results (layered engine — see
            # utils/batch/validation_layers.py).  Layers run in canonical
            # order; the flat errors/warnings/info are aggregated exactly as
            # before so existing consumers keep working.
            if not skip_validation:
                self.logger.info("\n" + "=" * 60)
                self.logger.info("Step 7: Validating results")
                self.logger.info("=" * 60)
                result.validation_ran = True

                # DEFECT-1: organize_investigation() returns the investigation
                # DIRECTORY; the validators need the JSON FILE inside it
                # ({inv_id}.json).  Resolve it here — the manifest above keeps
                # using the directory.
                investigation_file = self._resolve_investigation_file(inv_path)
                validation_results, validation_report_dict = self._validate_results(
                    investigation_file,
                    validation_layers=validation_layers,
                    enable_ols=enable_ols,
                    classifications=result.classifications,
                )
                result.validation_passed = validation_results["passed"]
                result.validation_report = validation_report_dict
                result.errors.extend(validation_results["errors"])
                result.warnings.extend(validation_results["warnings"])
                result.info.extend(validation_results["info"])
                for layer in validation_report_dict["layers"]:
                    self.logger.info(
                        "  [%s] %s (%s)"
                        % (layer["layer"], layer["status"].upper(), layer["validator"])
                    )
            else:
                self.logger.info("\nSkipping validation")

            # Calculate success rate
            result.successful_experiments = result.total_experiments - result.failed_experiments

        except Exception as e:
            result.errors.append(f"Batch processing failed: {e}")
            self.logger.error(f"Batch processing error: {e}", exc_info=True)

        finally:
            # Calculate processing time
            end_time = datetime.now()
            result.processing_time_seconds = (end_time - start_time).total_seconds()

            # Save processing report — ALWAYS written (even when a stage
            # crashed), so the run outcome is inspectable after the fact.
            try:
                self._save_processing_report(result, output_dir)
            except Exception as report_err:  # noqa: BLE001 - report must never mask the run result
                self.logger.error(f"Could not save processing report: {report_err}", exc_info=True)

        # Log summary
        self._log_summary(result)

        return result

    def _resolve_investigation_file(self, investigation_path: str) -> str:
        """Resolve an investigation path to its ISA-JSON file.

        ``FileOrganizer.organize_investigation`` returns the investigation
        *directory*; the validators (``ISAJsonValidator`` / ``DataFileValidator``)
        must ``open()`` the JSON file inside it.  Resolution order for a
        directory: ``{investigation_id}.json``, then ``investigation.json``,
        then the first sorted ``*.json``.  File paths pass through unchanged;
        unresolvable input is returned as-is (the validators then report a
        clean "file not found" instead of a ``PermissionError``).
        """
        path = Path(investigation_path)
        if path.is_file():
            return investigation_path
        if path.is_dir():
            for candidate in (
                path / f"{self.investigation_id}.json",
                path / "investigation.json",
            ):
                if candidate.is_file():
                    return str(candidate)
            json_files = sorted(path.glob("*.json"))
            if json_files:
                return str(json_files[0])
        return investigation_path

    def _register_investigation_link(self, inv_path: str, result: BatchProcessingResult) -> None:
        """GAP-7: auto-link the batch output into the investigations root.

        When the organized output lands OUTSIDE
        ``DirectoryManager().get_investigations_root()``, register it via
        ``register_investigation_link()`` so ``DirectoryManager``-based
        consumers (``list_investigations()``, the GUI pages) can see
        investigations created by the batch pipeline.  Non-fatal: any
        failure is recorded in ``result.warnings`` and never breaks the run.
        Skipped when ``inv_path`` does not exist.

        Args:
            inv_path: The organized investigation output directory.
            result: The in-progress result object (annotated on success/failure).
        """
        inv_out = Path(inv_path)
        if not inv_out.exists():
            self.logger.warning(
                f"Investigation output path missing, skipping link registration: {inv_out}"
            )
            return
        try:
            from utils.directory_manager import DirectoryManager

            dm = DirectoryManager()
            inv_root = Path(dm.get_investigations_root()).resolve()
            inv_out = inv_out.resolve()
            if inv_root not in inv_out.parents:
                linked = dm.register_investigation_link(self.investigation_id, str(inv_out))
                if linked is not None:
                    result.info.append(f"Registered investigation link: {linked}")
        except Exception as e:  # noqa: BLE001 - link registration must never break the run
            result.warnings.append(f"Could not register investigation link: {e}")

    def _check_cancel(self, result: BatchProcessingResult, cancel_event) -> bool:
        """Check the optional cancel event between pipeline stages.

        Args:
            result: The in-progress result object (annotated on cancellation).
            cancel_event: Optional ``threading.Event`` (or ``None``).

        Returns:
            True if the pipeline should stop before the next stage.
        """
        if cancel_event is not None and cancel_event.is_set():
            result.errors.append("Pipeline cancelled by user")
            self.logger.warning("Pipeline cancelled by user")
            return True
        return False

    def _classify_experiments(self, experiments: List[FolderMetadata]) -> Dict[str, Any]:
        """
        Classify all experiments.

        Args:
            experiments: List of experiment metadata

        Returns:
            Dictionary with classification results
        """
        results: Dict[str, Any] = {"info": [], "classifications": {}}

        for exp in experiments:
            try:
                exp_type = self.classifier.classify_experiment(exp)
                results["classifications"][exp.experiment_id] = {
                    "type": exp_type.type_name,
                    "template": exp_type.assay_template,
                    "confidence": exp_type.confidence,
                }
                results["info"].append(
                    f"  {exp.experiment_id}: {exp_type.type_name} "
                    f"({exp_type.confidence:.2f} confidence)"
                )
            except Exception as e:
                results["info"].append(f"  {exp.experiment_id}: Classification failed - {e}")

        return results

    def _extract_metadata(self, experiments: List[FolderMetadata]) -> Dict[str, Any]:
        """
        Extract metadata from all experiments.

        Args:
            experiments: List of experiment metadata

        Returns:
            Dictionary with metadata extraction results
        """
        results: Dict[str, Any] = {"info": [], "total_files": 0}

        for exp in experiments:
            try:
                metadata = self.metadata_extractor.extract_all_metadata(exp.folder_path)
                file_count = len(metadata.files)
                results["total_files"] += file_count
                results["info"].append(
                    f"  {exp.experiment_id}: Extracted metadata for {file_count} files"
                )
            except Exception as e:
                results["info"].append(f"  {exp.experiment_id}: Metadata extraction failed - {e}")

        return results

    def _convert_files(
        self,
        data_root: str,
        output_dir: str,
        include_folders: Optional[List[str]] = None,
    ) -> List[ConversionResult]:
        """
        Convert all files in the data root.

        Args:
            data_root: Root directory containing files
            output_dir: Output directory for converted files
            include_folders: Optional folder names (relative to ``data_root``)
                restricting the conversion scope (GAP-3).  ``None``/empty =
                convert the whole data root (current behavior).

        Returns:
            List of conversion results
        """
        conversion_dir = f"{output_dir}/converted"
        conversion_results = self.format_converter.batch_convert_folder(
            data_root, conversion_dir, include_folders=include_folders
        )

        _results = {  # noqa: F841
            "info": [
                f"  Total files: {len(conversion_results)}",
                f"  Successful: {len([r for r in conversion_results if r.success])}",
                f"  Failed: {len([r for r in conversion_results if not r.success])}",
            ]
        }

        return conversion_results

    def _validate_results(
        self,
        investigation_path: str,
        validation_layers: Optional[List[str]] = None,
        enable_ols: bool = False,
        classifications: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """
        Validate the processed investigation via the layered engine.

        Args:
            investigation_path: Path to investigation JSON file
            validation_layers: Optional layer subset (see ``process_batch``).
            enable_ols: Enable the optional OLS layer (see ``process_batch``).
            classifications: Per-experiment classifications for the template
                layer (defaults to ``{}``).

        Returns:
            Tuple of (flat dict with ``passed/errors/warnings/info``,
            the serializable ``validation`` report block).
        """
        profile = self._active_profile()
        enabled = self._resolve_enabled_layers(validation_layers, enable_ols, profile)

        shapes_file: Optional[str] = None
        cache_dir: Optional[str] = None
        max_parse_bytes = 50 * 1024 * 1024
        if profile is not None:
            try:
                vconfig = profile.get_validation_config()
                shapes_raw = (vconfig.get("shacl") or {}).get("shapes_file")
                if shapes_raw:
                    shapes_file = str(Path(profile.get_profile_root()) / shapes_raw)
                semantic_raw = vconfig.get("semantic") or {}
                if semantic_raw.get("cache_dir"):
                    cache_dir = str(Path(profile.get_profile_root()) / semantic_raw["cache_dir"])
                if semantic_raw.get("max_parse_mb"):
                    max_parse_bytes = int(semantic_raw["max_parse_mb"]) * 1024 * 1024
            except Exception:  # noqa: BLE001 - malformed config → code defaults
                pass

        engine = ValidationEngine(
            templates_root=str(self.classifier.templates_root) if self.classifier else None,
            classifications=classifications or {},
            enabled_layers=enabled,
            profile=profile,
            shapes_file=shapes_file,
            cache_dir=cache_dir,
            max_parse_bytes=max_parse_bytes,
            ols_enabled=enable_ols and "ols" in enabled,
        )
        self.logger.info("  Running validation layers: %s", ", ".join(engine.enabled_layers))
        report = engine.run(investigation_path)

        flat = report.flat()
        report_dict = report.to_dict()
        report_dict["enabled_layers"] = list(engine.enabled_layers)
        return flat, report_dict

    @staticmethod
    def _active_profile() -> Optional[Any]:
        """Return the active :class:`ProfileLoader` (or ``None`` if it cannot
        be resolved — the engine then degrades the profile-dependent layers
        to ``skipped`` with an info note)."""
        try:
            from utils.config_loader import get_profile

            return get_profile()
        except Exception:  # noqa: BLE001 - profile resolution must never crash Stage 7
            return None

    @staticmethod
    def _resolve_enabled_layers(
        validation_layers: Optional[Any],
        enable_ols: bool,
        profile: Optional[Any],
    ) -> List[str]:
        """Compute the enabled layer set, honoring profile config defaults.

        Args:
            validation_layers: Optional explicit layer selection — a list of
                names or a comma-separated string (e.g. from the GUI's
                ``BatchConfig.validation_layers``); validated against
                ``LAYER_NAMES``.
            enable_ols: When true, the optional ``ols`` layer is added.
            profile: Optional :class:`ProfileLoader` for the profile-level
                default layer set.

        Returns:
            The enabled layer names in canonical order.
        """
        if validation_layers is None:
            explicit = None  # unset → profile/code default below
        else:
            if isinstance(validation_layers, str):
                validation_layers = validation_layers.split(",")
            explicit = [name.strip() for name in (validation_layers or []) if str(name).strip()]
        if explicit is not None:
            # An explicit selection (possibly empty → no layers run).
            enabled = [name for name in LAYER_NAMES if name in explicit]
            unknown = [name for name in explicit if name not in LAYER_NAMES]
            if unknown:
                raise ValueError(
                    f"unknown validation layer(s): {', '.join(unknown)}; "
                    f"valid layers: {', '.join(LAYER_NAMES)}"
                )
            if enable_ols and "ols" not in enabled:
                enabled = [name for name in LAYER_NAMES if name in enabled or name == "ols"]
            return enabled

        if profile is not None:
            try:
                raw = profile.get_validation_config().get("layers")
                if isinstance(raw, list) and raw:
                    names = [str(name).strip() for name in raw if str(name).strip()]
                    enabled = [name for name in LAYER_NAMES if name in names]
                    if enable_ols and "ols" not in enabled:
                        enabled = [name for name in LAYER_NAMES if name in enabled or name == "ols"]
                    if enabled:
                        return enabled
            except Exception:  # noqa: BLE001 - malformed config → code defaults
                pass
        enabled = list(DEFAULT_LAYERS)
        if enable_ols and "ols" not in enabled:
            enabled = [name for name in LAYER_NAMES if name in enabled or name == "ols"]
        return enabled

    def _save_processing_report(self, result: BatchProcessingResult, output_dir: str):
        """
        Save a processing report.

        Args:
            result: Batch processing result
            output_dir: Output directory
        """
        run_study_ids = sorted(
            {
                key if str(key).startswith("study_") else f"study_{key}"
                for key in (result.classifications or {})
            }
        )
        report = {
            "processing_date": datetime.now().isoformat(),
            "investigation_id": self.investigation_id,
            # The report describes THIS run; the cumulative block describes
            # what is now on disk (Group-2 defect 12: the per-run manifest was
            # mistaken for the investigation's totals).
            "run_scope": "incremental",
            "run_study_ids": run_study_ids,
            "cumulative": self._cumulative_totals(Path(output_dir) / self.investigation_id),
            "summary": {
                "total_experiments": result.total_experiments,
                "successful_experiments": result.successful_experiments,
                "failed_experiments": result.failed_experiments,
                "total_files": result.total_files,
                "converted_files": result.converted_files,
                "failed_conversions": result.failed_conversions,
                "validation_passed": result.validation_passed,
                "validation_ran": result.validation_ran,
                "processing_time_seconds": result.processing_time_seconds,
            },
            "errors": result.errors,
            "warnings": result.warnings,
            "info": result.info,
        }

        # Additive per-layer validation block (absent when validation was
        # skipped — backward compatible with existing report consumers).
        if result.validation_report is not None:
            report["validation"] = result.validation_report
            # Compact counts + warning samples, so a warning-only layer (e.g. a
            # ``template`` layer that checked N assays and raised M warnings)
            # is visible at a glance instead of reading as an empty pass.
            report["validation_summary"] = self._validation_summary(result.validation_report)

        report_path = Path(output_dir) / "processing_report.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)

        self.logger.info(f"Saved processing report to {report_path}")

    @staticmethod
    def _validation_summary(validation_report: Dict[str, Any]) -> Dict[str, Any]:
        """Compact per-layer counts + warning samples for ``processing_report.json``.

        The full ``validation`` block keeps every warning line (auditability);
        this summary surfaces *how much was checked* and *what was found* —
        counts plus the first 10 warning lines per layer, and the layer's own
        ``details`` (e.g. ``assays_checked`` for the template layer).
        """
        summary: Dict[str, Any] = {
            "passed": validation_report.get("passed"),
            "skipped_layers": list(validation_report.get("skipped_layers") or []),
            "layers": [],
            "error_total": 0,
            "warning_total": 0,
        }
        for layer in validation_report.get("layers") or []:
            if not isinstance(layer, dict):
                continue
            warnings = list(layer.get("warnings") or [])
            errors = list(layer.get("errors") or [])
            summary["layers"].append(
                {
                    "layer": layer.get("layer"),
                    "status": layer.get("status"),
                    "blocking": layer.get("blocking"),
                    "errors": len(errors),
                    "warnings": len(warnings),
                    "warning_samples": warnings[:10],
                    "details": dict(layer.get("details") or {}),
                }
            )
            summary["error_total"] += len(errors)
            summary["warning_total"] += len(warnings)
        return summary

    @staticmethod
    def _cumulative_totals(investigation_dir: Path) -> Dict[str, Any]:
        """Return on-disk investigation totals (all studies, not just this run)."""
        totals: Dict[str, Any] = {
            "studies": 0,
            "samples": 0,
            "assays": 0,
            "data_files": 0,
            "attachments_copied": 0,
            "study_ids": [],
        }
        studies_dir = Path(investigation_dir) / "studies"
        if not studies_dir.is_dir():
            return totals
        for study_file in sorted(studies_dir.glob("*/study.json")):
            try:
                with open(study_file, "r", encoding="utf-8") as handle:
                    study = json.load(handle)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(study, dict):
                continue
            study_id = str(study.get("identifier") or study_file.parent.name)
            totals["study_ids"].append(study_id)
            totals["studies"] += 1
            totals["samples"] += len((study.get("materials") or {}).get("samples") or [])
            totals["assays"] += len(study.get("assays") or [])
            for assay in study.get("assays") or []:
                totals["data_files"] += len(assay.get("dataFiles") or [])
            ledger = study_file.parent / "eln" / "attachment_ledger.json"
            if ledger.is_file():
                try:
                    with open(ledger, "r", encoding="utf-8") as handle:
                        ledger_data = json.load(handle)
                except (OSError, json.JSONDecodeError):
                    ledger_data = {}
                totals["attachments_copied"] += len(ledger_data.get("copied") or [])
        return totals

    def _log_summary(self, result: BatchProcessingResult):
        """
        Log a summary of the batch processing.

        Args:
            result: Batch processing result
        """
        self.logger.info("\n" + "=" * 60)
        self.logger.info("BATCH PROCESSING SUMMARY")
        self.logger.info("=" * 60)
        self.logger.info(f"Total experiments: {result.total_experiments}")
        self.logger.info(f"Successful: {result.successful_experiments}")
        self.logger.info(f"Failed: {result.failed_experiments}")
        self.logger.info(f"Total files: {result.total_files}")
        self.logger.info(f"Converted files: {result.converted_files}")
        self.logger.info(f"Failed conversions: {result.failed_conversions}")
        if result.validation_ran:
            self.logger.info(f"Validation: {'PASSED' if result.validation_passed else 'FAILED'}")
        else:
            self.logger.info("Validation: SKIPPED")
        self.logger.info(f"Processing time: {result.processing_time_seconds:.2f} seconds")

        if result.errors:
            self.logger.warning(f"\nErrors ({len(result.errors)}):")
            for error in result.errors:
                self.logger.warning(f"  - {error}")

        if result.warnings:
            self.logger.info(f"\nWarnings ({len(result.warnings)}):")
            for warning in result.warnings[:10]:  # Show first 10 warnings
                self.logger.info(f"  - {warning}")
            if len(result.warnings) > 10:
                self.logger.info(f"  ... and {len(result.warnings) - 10} more warnings")

        self.logger.info("=" * 60)


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser for the batch processor.

    Returns:
        A configured ``ArgumentParser`` instance.
    """
    parser = argparse.ArgumentParser(
        prog="isa-json-steward-batch",
        description=(
            "ISA-JSON Data Steward — run the 7-stage batch pipeline "
            "(scan → classify → extract → convert → generate → organize → validate)."
        ),
    )
    parser.add_argument(
        "--data-root",
        required=True,
        help="Root directory containing experiment folders",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help=(
            "Output directory for the processed investigation (required unless "
            "--detect-only is used)"
        ),
    )
    parser.add_argument(
        "--profile",
        default=None,
        help=(
            "Path to a domain profile directory (config/ + templates/ + ontologies/). "
            "Defaults to the built-in profile."
        ),
    )
    parser.add_argument(
        "--investigation-id",
        default=None,
        help="Investigation identifier (default: from the profile's investigation defaults)",
    )
    parser.add_argument(
        "--investigation-title",
        default=None,
        help="Investigation title (default: '<investigation-id> Investigation')",
    )
    parser.add_argument(
        "--investigation-description",
        default=None,
        help="Investigation description (default: 'Investigation for <investigation-id>')",
    )
    parser.add_argument(
        "--partner",
        default=None,
        help="Partner label written to the investigation comments ('Partner: …')",
    )
    parser.add_argument(
        "--experiment-pattern",
        default=None,
        metavar="REGEX",
        help=(
            "Experiment-folder name regex override (default: the profile's "
            "experiment_folder.pattern, e.g. ^E(\\d+))."
        ),
    )
    parser.add_argument(
        "--reference-investigation",
        default=None,
        help=(
            "Optional reference investigation for material references: a direct "
            "investigation JSON path or <dir>/<investigation_id>/"
            "<investigation_id>.json."
        ),
    )
    parser.add_argument(
        "--skip-conversion",
        action="store_true",
        help="Skip the file format conversion stage",
    )
    parser.add_argument(
        "--skip-validation",
        action="store_true",
        help="Skip the validation stage",
    )
    parser.add_argument(
        "--folders",
        nargs="+",
        default=None,
        metavar="FOLDER",
        help=(
            "Process ONLY these experiment folders (case-insensitive exact "
            "folder name, or E-number like E105 matching the experiment id). "
            "Unknown names abort with closest matches and nothing is converted."
        ),
    )
    parser.add_argument(
        "--exclude-folders",
        nargs="+",
        default=None,
        metavar="FOLDER",
        help="Exclude these experiment folders (same matching rules as --folders).",
    )
    parser.add_argument(
        "--validation-layers",
        default=None,
        help=(
            "Comma-separated subset of validation layers to run in stage 7 "
            f"(valid: {', '.join(LAYER_NAMES)}). Default: all core layers "
            f"({', '.join(DEFAULT_LAYERS)}); the optional network-dependent "
            "'ols' layer is OFF unless listed here AND --enable-ols is given."
        ),
    )
    parser.add_argument(
        "--enable-ols",
        action="store_true",
        help=(
            "Enable the OPTIONAL OLS (EBI Ontology Lookup Service) layer — "
            "network-dependent, slower than local lookup; intended for users "
            "who have not downloaded the reference ontologies. Skips "
            "gracefully when the network/OLS is unavailable."
        ),
    )
    parser.add_argument(
        "--bind-profile",
        action="store_true",
        help=(
            "Write the active profile identity into the generated investigation "
            "JSON ('profile' block). Off by default to keep conversions and "
            "re-runs byte-identical."
        ),
    )
    parser.add_argument(
        "--no-link-output",
        action="store_true",
        help=(
            "Do NOT register the output directory in investigations/ (skip the "
            "junction/symlink). Useful for scratch or demo output written with "
            "--output-dir elsewhere; the output, manifests and report are still "
            "written."
        ),
    )
    parser.add_argument(
        "--detect-only",
        action="store_true",
        help=(
            "Inspect --data-root and report what kind of input it is, then exit "
            "without running the pipeline."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="With --detect-only, print the detection result as JSON instead of text",
    )
    return parser


def _console_safe(text: str) -> str:
    """Replace console-unsafe characters so ``print`` cannot raise.

    DEFECT-2: on a cp1252 console, printing ``✓``/``✗`` raises
    ``UnicodeEncodeError`` after a successful run.  The helper inspects the
    live ``sys.stdout`` encoding (fallback: utf-8) and only rewrites the
    text when it actually cannot be encoded:
    ``✓`` → ``[OK]``, ``✗`` → ``[FAIL]``, ``—`` → ``-``, ``·`` → ``,``.
    """
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
        return text
    except (UnicodeEncodeError, LookupError, AttributeError):
        return (
            text.replace("\u2713", "[OK]")
            .replace("\u2717", "[FAIL]")
            .replace("\u2014", "-")
            .replace("\u00b7", ",")
        )


def _harden_console_streams() -> None:
    """Best-effort switch of stdout/stderr to UTF-8 (non-fatal).

    Hardening for DEFECT-2: after this, untranslatable characters are
    replaced instead of raising ``UnicodeEncodeError`` on ``print``.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - reconfigure is optional hardening
            pass


def main(argv: Optional[List[str]] = None) -> int:
    """Run the batch processor CLI.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code: 0 on success, 1 otherwise.
    """
    from utils.config_loader import ProfileConfigError, get_profile, set_profile

    args = build_arg_parser().parse_args(argv)

    # DEFECT-2 hardening: keep banner prints from crashing on cp1252 consoles.
    _harden_console_streams()

    # --detect-only: report the input kind and exit before touching the pipeline.
    if args.json and not args.detect_only:
        print("--json requires --detect-only.", file=sys.stderr)
        return 2
    if args.detect_only:
        detection_profile = None
        try:
            if args.profile:
                detection_profile = set_profile(args.profile)
                detection_profile.profile  # force resolution / validation
            else:
                detection_profile = get_profile()
        except Exception as exc:  # noqa: BLE001 - detection works without a profile
            print(f"Profile warning: {exc}", file=sys.stderr)
            detection_profile = None
        detection = detect_input(
            args.data_root,
            profile=detection_profile,
            experiment_pattern=args.experiment_pattern,
        )
        if args.json:
            print(json.dumps(detection.to_dict(), indent=2))
        else:
            print(_console_safe(format_detection(detection, verbose=True)))
        return 0

    if not args.output_dir:
        print("--output-dir is required unless --detect-only is used.", file=sys.stderr)
        return 1

    # Activate the profile (defaults to the built-in profile when omitted).
    profile = set_profile(args.profile) if args.profile else get_profile()
    # Force resolution of profile.json (namespace, min_core_version check)
    # and log which files were served from core defaults, if any.
    try:
        profile.profile
        profile.log_profile_load_summary()
        defaults = profile.get_investigation_defaults()
    except ProfileConfigError as exc:
        print(f"Profile error: {exc}", file=sys.stderr)
        return 1
    inv_id = args.investigation_id or defaults.get("investigation_id", "inv_default")
    templates_root = str(profile.get_templates_root() / "assay_templates")
    experiment_pattern = args.experiment_pattern or None

    processor_name = defaults.get("processor_name", "ISA-JSON Data Steward")

    print("=" * 60)
    print(processor_name)
    print("=" * 60)
    print(f"Data root:          {args.data_root}")
    print(f"Output directory:   {args.output_dir}")
    print(f"Investigation:      {inv_id}")
    if args.investigation_title:
        print(f"Investigation title:{args.investigation_title}")
    if args.partner:
        print(f"Partner:            {args.partner}")
    if experiment_pattern:
        print(f"Experiment pattern: {experiment_pattern}")
    print(f"Profile:            {profile.get_config_dir()}")
    print(f"Templates:          {templates_root}")
    print(f"Skip conversion:    {args.skip_conversion}")
    print(f"Skip validation:    {args.skip_validation}")
    if args.no_link_output:
        print("Link output:        False (not registered in investigations/)")
    if args.validation_layers:
        print(f"Validation layers:  {args.validation_layers}")
    if args.enable_ols:
        print("Enable OLS (opt):   True (optional, network-dependent)")
    if args.reference_investigation:
        print(f"Reference inv.:     {args.reference_investigation}")
    if args.folders:
        print(f"Folders:            {', '.join(args.folders)}")
    if args.exclude_folders:
        print(f"Exclude folders:    {', '.join(args.exclude_folders)}")
    print("=" * 60)
    print()

    # Input detection: one concise line (plus warnings) before the pipeline.
    detection = detect_input(
        args.data_root,
        profile=profile,
        experiment_pattern=experiment_pattern,
    )
    print("Input detection:    " + _console_safe(detection.message))
    for warning in detection.warnings:
        print("  Warning:          " + _console_safe(warning))
    if detection.kind == "researchspace_eln":
        print(
            "  WARNING:          ResearchSpace ELN archive detected - materialize it "
            "with `python -m utils.batch.eln_archive` before batch conversion."
        )
    if detection.kind == "eln_staging":
        print(
            "  HINT:             Materialized ELN staging detected - run with "
            "`--experiment-pattern` matching these folders (or leave the "
            "profile/default pattern)."
        )
    print()

    # GAP-3 pre-flight: resolve the folder selection BEFORE any stage runs so
    # an unknown/typo'd name aborts with closest matches and nothing converts.
    if args.folders or args.exclude_folders:
        try:
            selected, unknown, suggestions = resolve_folder_selection(
                args.data_root,
                experiment_pattern or profile.get_experiment_folder_pattern()[0],
                folder_names=args.folders,
                exclude_folder_names=args.exclude_folders,
            )
            if unknown:
                # resolve_folder_selection returns unknown specs instead of
                # raising; fold them into the FolderSelectionError handler
                # below so the pre-flight aborts BEFORE any stage runs
                # (GAP-3 contract).
                raise FolderSelectionError(unknown, suggestions)
        except FolderSelectionError as exc:
            for name in exc.unknown:
                matches = exc.suggestions.get(name) or []
                print(
                    f"Unknown experiment folder: {name} "
                    f"(closest matches: {', '.join(matches) if matches else 'none'})",
                    file=sys.stderr,
                )
            print(
                "Selection failed - no experiment folders were converted.",
                file=sys.stderr,
            )
            return 1
        print(
            f"Folder selection:   {len(selected)} folder(s) -> "
            + ", ".join(p.name for p in selected)
        )

    processor = BatchProcessor(
        investigation_id=inv_id,
        reference_investigation=args.reference_investigation,
        templates_root=templates_root,
        investigation_title=args.investigation_title,
        investigation_description=args.investigation_description,
        investigation_partner=args.partner,
        experiment_pattern=experiment_pattern,
        attachment_ledger_schema=profile.get_schema(
            "eln_attachment_ledger", "isa-steward/eln-attachment-ledger/1"
        ),
        bind_profile=args.bind_profile,
        link_output=not args.no_link_output,
    )

    # Parse and validate the optional layer selection (argparse error on unknown names).
    validation_layers: Optional[List[str]] = None
    if args.validation_layers:
        from utils.batch.validation_layers import parse_layer_names

        validation_layers = parse_layer_names(args.validation_layers)

    result = processor.process_batch(
        data_root=args.data_root,
        output_dir=args.output_dir,
        skip_conversion=args.skip_conversion,
        skip_validation=args.skip_validation,
        validation_layers=validation_layers,
        enable_ols=args.enable_ols,
        folder_names=args.folders,
        exclude_folder_names=args.exclude_folders,
    )

    if result.validation_passed and result.failed_experiments == 0 and not result.errors:
        print("\n" + _console_safe("✓ Batch processing completed successfully!"))
        return 0
    print("\n" + _console_safe("✗ Batch processing completed with errors!"))
    return 1


if __name__ == "__main__":
    sys.exit(main())
