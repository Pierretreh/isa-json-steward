"""
File Organizer for organizing converted files into ISA-JSON structure.

This module organizes converted files into the proper directory structure
for ISA-JSON format, ensuring files are placed in the correct locations.
"""

import json
import logging
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.batch.format_converter import ConversionResult

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def copy2_with_retry(
    source: "Path | str",
    dest: "Path | str",
    retries: int = 3,
    delay: float = 0.5,
    log: Optional[logging.Logger] = None,
) -> bool:
    """
    Copy a file with ``shutil.copy2``, retrying on ``PermissionError``.

    NTFS reparse-point / antivirus locks can make a file briefly
    unreadable; instead of aborting the whole run, try opening the file
    ``retries`` times with a short sleep between attempts.

    Args:
        source: Source file path
        dest: Destination file path
        retries: Number of attempts (>= 1)
        delay: Seconds to sleep between attempts (grows linearly)
        log: Optional logger; errors are logged here (module logger by default)

    Returns:
        True if the copy succeeded, False if all attempts failed
    """
    log = log or logger
    dest_path = Path(dest)
    # Ensure the destination parent exists up front: file names may be
    # subfolder-relative (e.g. ``FACS/sample.fcs``) and the parent tree is
    # not always created by the caller before the copy is attempted.
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log.warning("Could not create destination parent %s: %s", dest_path.parent, e)
    for attempt in range(1, max(1, retries) + 1):
        try:
            shutil.copy2(source, dest)
            return True
        except PermissionError as e:
            if attempt < retries:
                log.warning(
                    "PermissionError copying %s -> %s (attempt %d/%d), retrying: %s",
                    source,
                    dest,
                    attempt,
                    retries,
                    e,
                )
                time.sleep(delay * attempt)
            else:
                log.error(
                    "Giving up on copying %s -> %s after %d attempts: %s",
                    source,
                    dest,
                    retries,
                    e,
                )
        except FileNotFoundError as e:
            # WinError 3: a parent directory of the destination was missing
            # (e.g. a subfolder-relative file name).  Retry briefly — the
            # caller creates parents, but a concurrent organizer pass may
            # still be racing on the same tree.
            if attempt < retries:
                log.warning(
                    "FileNotFoundError copying %s -> %s (attempt %d/%d), retrying: %s",
                    source,
                    dest,
                    attempt,
                    retries,
                    e,
                )
                time.sleep(delay * attempt)
            else:
                log.error(
                    "Giving up on copying %s -> %s after %d attempts: %s",
                    source,
                    dest,
                    retries,
                    e,
                )
        except OSError as e:
            log.error("Error copying %s -> %s: %s", source, dest, e)
            return False
    return False


class FileOrganizer:
    """Organizer for converted files into ISA-JSON structure."""

    def __init__(
        self,
        investigation_id: str = "inv_default",
        attachment_ledger_schema: str = "isa-steward/eln-attachment-ledger/1",
    ):
        """
        Initialize the file organizer.

        Args:
            investigation_id: Investigation identifier
            attachment_ledger_schema: Schema id written into each study's
                ``eln/attachment_ledger.json`` (from the active profile's
                ``schemas.eln_attachment_ledger``; neutral by default).
        """
        self.investigation_id = investigation_id
        self.attachment_ledger_schema = attachment_ledger_schema
        self.logger = logging.getLogger(__name__)

    def organize_investigation(
        self,
        conversion_results: List[ConversionResult],
        output_dir: str,
        investigation_json: Dict[str, Any],
        data_root: Optional[str] = None,
    ) -> str:
        """
        Organize all files for an investigation into ISA-JSON structure.

        Creates a lightweight investigation JSON (with study references only)
        and per-study subfolders with full study.json and files/original/
        and files/converted/ directories.

        The investigation_json may contain full study data (with assays, materials,
        etc.) or lightweight references. This method splits them appropriately:
        - Investigation JSON gets lightweight study references
        - Each study's full data is saved in its own study.json

        Args:
            conversion_results: List of conversion results
            output_dir: Output directory for organized files
            investigation_json: ISA-JSON investigation data (may have full studies)
            data_root: Root directory of source data files for copying

        Returns:
            Path to organized investigation directory
        """
        output_path = Path(output_dir)
        investigation_path = output_path / self.investigation_id

        # Create investigation directory
        investigation_path.mkdir(parents=True, exist_ok=True)

        # Build lightweight investigation JSON (study references only)
        studies = investigation_json.get("studies", [])
        lightweight_studies = []
        for study in studies:
            lightweight_studies.append(
                {
                    "@id": study.get("@id", ""),
                    "filename": study.get("filename", ""),
                    "identifier": study.get("identifier", ""),
                    "title": study.get("title", ""),
                    "description": study.get("description", ""),
                    "submissionDate": study.get("submissionDate", ""),
                    "publicReleaseDate": study.get("publicReleaseDate", ""),
                }
            )

        lightweight_inv = dict(investigation_json)
        lightweight_inv["studies"] = lightweight_studies

        # Save lightweight investigation JSON.  Merge with an existing index
        # first: incremental runs (e.g. E1-E10 followed by E11-E25) must not
        # orphan the previous run's study references.
        investigation_file = investigation_path / f"{self.investigation_id}.json"
        lightweight_inv["studies"] = self._merge_study_references(
            investigation_file, lightweight_studies, investigation_path / "studies"
        )
        with open(investigation_file, "w", encoding="utf-8") as f:
            json.dump(lightweight_inv, f, indent=2, default=str)

        self.logger.info(f"Saved lightweight investigation JSON to {investigation_file}")

        # Organize files for each study (using full study data)
        for study in studies:
            self._organize_study(conversion_results, investigation_path, study, data_root=data_root)

        # Post-organize parity assertion (Group-2 defect 10): every dataFile and
        # every ledger ``copied`` entry must exist on disk.  A mismatch is
        # logged and recorded in ``file_parity.json`` (never silently ignored).
        self.verify_study_files(investigation_path, studies)

        # Final layout: everything study-related lives in the study folder.
        # The converter's staging tree (``<output_dir>/converted``) is a
        # transient copy of the originals/converted files — now that every
        # study has its own ``files/original`` + ``files/converted`` (plus
        # the metadata sidecars), move the audit manifest into the
        # investigation and remove the staging tree so no duplicate copies
        # remain.
        self._finalize_layout(output_path, investigation_path)

        return str(investigation_path)

    def verify_study_files(
        self, investigation_path: Path, studies: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Assert every dataFile / ledger-copied attachment exists on disk.

        Runs after organization (Group-2 defect 10: ledgers claimed ``copied``
        while ``eln/attachments/`` was empty for some studies).  Writes
        ``file_parity.json`` at the investigation root and logs each miss, so
        a silent copy failure is surfaced instead of trusted.
        """
        inv = Path(investigation_path)
        missing: List[Dict[str, str]] = []
        checked = 0
        for study in studies:
            if not isinstance(study, dict):
                continue
            sid = str(study.get("identifier") or str(study.get("@id", "")).rsplit("/", 1)[-1])
            study_path = inv / "studies" / sid
            if not study_path.is_dir():
                continue
            present_names = {p.name for p in study_path.rglob("*") if p.is_file()}
            data_names: set = set()
            for assay in study.get("assays") or []:
                for data_file in assay.get("dataFiles") or []:
                    if isinstance(data_file, dict):
                        name = data_file.get("name") or data_file.get("filename")
                        if name:
                            data_names.add(str(name))
            for name in sorted(data_names):
                checked += 1
                # A dataFile name is folder-relative: inline images live in
                # ``files/original/``, attachment binaries in
                # ``eln/attachments/`` and ``files/original/attachments/``.
                # Check those exact locations first, then fall back to the
                # basename (legacy inventories).
                rel = Path(name.replace("\\", "/"))
                candidates = (
                    study_path / "files" / "original" / rel,
                    study_path / "files" / "converted" / rel,
                    study_path / "eln" / rel,
                )
                if not any(candidate.is_file() for candidate in candidates):
                    if rel.name not in present_names:
                        missing.append({"study": sid, "kind": "dataFile", "name": name})
            ledger_path = study_path / "eln" / "attachment_ledger.json"
            if ledger_path.is_file():
                try:
                    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    ledger = {}
                # The ledger stores per-attachment records with
                # ``present``/``copied`` flags (Group-4 defect S1: the old
                # check read a ``copied`` *list* that never existed, so the
                # attachment half of the parity contract was dead code).
                attachment_names: List[str] = []
                for record in ledger.get("attachments") or []:
                    if not isinstance(record, dict):
                        continue
                    if record.get("copied") or record.get("present"):
                        file_name = record.get("fileName") or record.get("name")
                        if file_name:
                            attachment_names.append(str(file_name))
                for name in ledger.get("copied") or []:
                    if isinstance(name, str):
                        attachment_names.append(name)
                for name in attachment_names:
                    checked += 1
                    target = study_path / "eln" / "attachments" / name
                    if not target.is_file():
                        missing.append({"study": sid, "kind": "attachment", "name": str(name)})
        result = {"ok": not missing, "checked": checked, "missing": missing}
        try:
            (inv / "file_parity.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        except OSError as exc:  # pragma: no cover - defensive
            self.logger.warning("Could not write file parity report: %s", exc)
        for item in missing:
            self.logger.warning("Missing %s for %s: %s", item["kind"], item["study"], item["name"])
        return result

    def _finalize_layout(self, output_path: Path, investigation_path: Path) -> None:
        """Collapse the converter's staging tree into the investigation.

        ``FormatConverter.batch_convert_folder`` writes a staging tree at
        ``<output_dir>/converted`` (``original/``, ``converted/`` and
        ``conversion_manifest.json``).  That tree is a transient working
        copy: every study already owns its files in
        ``studies/<id>/files/original|converted`` (including the metadata
        sidecars).  Moving the manifest into the investigation keeps the
        audit trail while the staging tree itself is removed, so the final
        layout has no duplicate copies:

            investigations/
              <investigation_id>/
                <investigation_id>.json
                conversion_manifest.json
                directory_manifest.json
                studies/<id>/study.json + files/...
        """
        staging = output_path / "converted"
        manifest = staging / "conversion_manifest.json"
        if manifest.exists():
            try:
                shutil.copy2(manifest, investigation_path / "conversion_manifest.json")
                self.logger.info(
                    "Moved conversion manifest to %s",
                    investigation_path / "conversion_manifest.json",
                )
            except OSError as e:
                self.logger.warning(f"Could not move conversion manifest: {e}")
        if staging.exists():
            try:
                shutil.rmtree(staging)
                self.logger.info(f"Removed staging tree {staging}")
            except OSError as e:
                self.logger.warning(f"Could not remove staging tree {staging}: {e}")

    def _merge_study_references(
        self,
        investigation_file: Path,
        new_studies: List[Dict[str, Any]],
        studies_dir: Path,
    ) -> List[Dict[str, Any]]:
        """Merge study references for the lightweight investigation index.

        Incremental batch runs must not replace the index: references from a
        previous run that are not part of the current batch are preserved,
        otherwise the index would only list the latest run's studies.  Study
        directories on disk that carry a ``study.json`` but are referenced by
        neither the existing index nor the current batch (orphaned by an
        earlier non-merging run) are re-registered from the ``study.json``
        content.

        Dedupe by ``identifier`` (falling back to ``@id``).  On a collision
        the fresh reference wins; existing entries keep their position and
        new references are appended.  A missing or unreadable index yields
        the new references unchanged (first-run behaviour).
        """
        try:
            with open(investigation_file, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except (OSError, json.JSONDecodeError):
            existing_studies: List[Dict[str, Any]] = []
        else:
            if isinstance(existing, dict) and isinstance(existing.get("studies"), list):
                existing_studies = [s for s in existing["studies"] if isinstance(s, dict)]
            else:
                existing_studies = []

        def _key(study: Dict[str, Any]) -> str:
            return study.get("identifier") or study.get("@id") or ""

        new_keys = {_key(s) for s in new_studies if isinstance(s, dict)}
        known_keys = {_key(s) for s in existing_studies} | new_keys

        merged: List[Dict[str, Any]] = []
        for study in existing_studies:
            if _key(study) in new_keys:
                # Replaced by the fresh reference for this study.
                continue
            merged.append(study)
        merged.extend(new_studies)

        # Re-register orphaned study directories (study.json on disk but no
        # index reference anywhere).
        for reference in self._references_from_study_directories(studies_dir):
            if _key(reference) in known_keys:
                continue
            known_keys.add(_key(reference))
            merged.append(reference)
        return merged

    def _references_from_study_directories(self, studies_dir: Path) -> List[Dict[str, Any]]:
        """Build study references from ``studies/<id>/study.json`` on disk.

        Sorted by path for deterministic output.  Directories without a
        readable ``study.json`` are skipped.
        """
        references: List[Dict[str, Any]] = []
        if not studies_dir.is_dir():
            return references
        for study_file in sorted(studies_dir.glob("*/study.json")):
            try:
                with open(study_file, "r", encoding="utf-8") as f:
                    study = json.load(f)
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(study, dict):
                continue
            study_id = study.get("identifier") or study_file.parent.name
            references.append(
                {
                    "@id": f"#study/{study_id}",
                    "filename": f"studies/{study_id}",
                    "identifier": study_id,
                    "title": study.get("title", ""),
                    "description": study.get("description", ""),
                    "submissionDate": study.get("submissionDate", ""),
                    "publicReleaseDate": study.get("publicReleaseDate", ""),
                }
            )
        return references

    def _organize_study(
        self,
        conversion_results: List[ConversionResult],
        investigation_path: Path,
        study: Dict[str, Any],
        data_root: Optional[str] = None,
    ) -> str:
        """
        Organize files for a study into its own subfolder.

        Creates the following structure:
            studies/{study_id}/
              study.json          (if not already saved by generator)
              files/
                original/         (original format data files)
                converted/        (open format data files)

        Args:
            conversion_results: List of conversion results
            investigation_path: Path to investigation directory
            study: Study data from ISA-JSON
            data_root: Root directory of source data files for copying

        Returns:
            Path to study directory
        """
        study_id = study.get("identifier", "unknown_study")
        study_path = investigation_path / "studies" / study_id

        # Create study directory
        study_path.mkdir(parents=True, exist_ok=True)

        # Save study JSON only if it contains full data (has assays with dataFiles)
        # The generator may have already saved it, so check first
        study_file = study_path / "study.json"
        if not study_file.exists() and study.get("assays"):
            with open(study_file, "w", encoding="utf-8") as f:
                json.dump(study, f, indent=2, default=str)
            self.logger.info(f"Saved study JSON to {study_file}")

        # Create files subdirectories
        files_path = study_path / "files"
        original_path = files_path / "original"
        converted_path = files_path / "converted"
        original_path.mkdir(parents=True, exist_ok=True)
        converted_path.mkdir(parents=True, exist_ok=True)

        # Provenance: copy the ELN record XML to studies/<id>/eln/ (never into
        # files/original — it is not a data file, plan risk R10).  The record
        # path comes from the sibling ``<folder>.eln.json`` sidecar written by
        # ``utils.batch.eln_archive``.
        self._copy_eln_record(study, study_path, data_root)

        # Collect all data files from all assays in this study
        all_data_files = []
        for assay in study.get("assays", []):
            all_data_files.extend(assay.get("dataFiles", []))

        # The experiment folder name (study comment) locates loose metadata
        # documents (lab-book XML exports, ``*_form.xml``) that are not
        # sidecars of any data file but must stay represented in the tree.
        exp_folder = next(
            (
                c.get("value", "")
                for c in study.get("comments", [])
                if c.get("name") == "Original folder name"
            ),
            "",
        )

        # Copy original and converted files
        self._organize_study_files(
            conversion_results,
            all_data_files,
            original_path,
            converted_path,
            data_root,
            experiment_folder=exp_folder,
        )

        return str(study_path)

    def _copy_eln_record(
        self,
        study: Dict[str, Any],
        study_path: Path,
        data_root: Optional[str],
    ) -> None:
        """Copy a study's ELN record XML into ``studies/<id>/eln/``.

        The sidecar sits beside the payload folder in the staging root;
        ``record_xml`` carries the absolute source path of the record.  This
        runs post-organization so the record is never mistaken for a payload
        or data file.  Non-fatal: a missing/unreadable record only warns.
        """
        if not data_root:
            return
        exp_folder = next(
            (
                c.get("value", "")
                for c in study.get("comments", [])
                if c.get("name") == "Original folder name"
            ),
            "",
        )
        if not exp_folder:
            return
        sidecar = Path(data_root) / f"{exp_folder}.eln.json"
        if not sidecar.is_file():
            return
        try:
            with open(sidecar, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.warning("Unreadable ELN sidecar %s: %s", sidecar, exc)
            return
        if not isinstance(data, dict):
            return
        record = data.get("record_xml") or ""
        if not record:
            return
        source = Path(record)
        if not source.is_file():
            self.logger.warning("ELN record XML missing: %s", source)
            return
        eln_dir = study_path / "eln"
        eln_dir.mkdir(parents=True, exist_ok=True)
        dest = eln_dir / source.name
        if not dest.exists():
            if copy2_with_retry(source, dest, log=self.logger):
                self.logger.info("Copied ELN record: %s", dest)
            else:
                self.logger.warning("Skipped ELN record (unreadable): %s", source)

        # Attachment binaries that are present in the export are copied next
        # to the provenance record plus a JSON ledger.  They remain outside
        # ``dataFiles`` here; the generator is the authority on MIME routing
        # (xlsx -> fluorescence, pptx -> microscopy/FRAP, docx -> documentation)
        # and has already listed them by the time this runs.
        records = [r for r in (data.get("attachment_records") or []) if isinstance(r, dict)]
        copied: List[str] = []
        for record in records:
            file_name = str(record.get("fileName") or "")
            if not file_name or not record.get("present"):
                continue
            # Never copy the record XML / form XML as an attachment again.
            if file_name.endswith(".xml"):
                continue
            att_source = source.parent / file_name
            if not att_source.is_file():
                continue
            att_dir = eln_dir / "attachments"
            att_dir.mkdir(parents=True, exist_ok=True)
            att_dest = att_dir / file_name
            if not att_dest.exists() and copy2_with_retry(att_source, att_dest, log=self.logger):
                copied.append(file_name)
        ledger = {
            "schema": self.attachment_ledger_schema,
            "docId": data.get("docId", ""),
            "studyId": data.get("studyId", ""),
            "title": data.get("title", ""),
            "record_xml": source.name,
            "attachments": records,
            "missing_binaries": list(data.get("missing_binaries") or []),
            "copied": copied,
        }
        ledger_path = eln_dir / "attachment_ledger.json"
        try:
            with open(ledger_path, "w", encoding="utf-8") as handle:
                json.dump(ledger, handle, indent=2, ensure_ascii=False)
        except OSError as exc:
            self.logger.warning("Could not write ELN ledger %s: %s", ledger_path, exc)
        if copied:
            self.logger.info("Copied %d ELN attachment(s)", len(copied))
        # The data files listed by the generator live under
        # ``files/original/attachments/`` too, so the data_file validation
        # layer resolves them (they are real payload, unlike the record XML).
        original_att = study_path / "files" / "original" / "attachments"
        for record in records:
            file_name = str(record.get("fileName") or "")
            if not file_name or not record.get("present") or file_name.endswith(".xml"):
                continue
            att_source = source.parent / file_name
            if not att_source.is_file():
                continue
            original_att.mkdir(parents=True, exist_ok=True)
            if not (original_att / file_name).exists():
                copy2_with_retry(att_source, original_att / file_name, log=self.logger)

    def _organize_study_files(
        self,
        conversion_results: List[ConversionResult],
        data_files: List[Dict[str, Any]],
        original_path: Path,
        converted_path: Path,
        data_root: Optional[str] = None,
        experiment_folder: Optional[str] = None,
    ) -> None:
        """
        Copy original and converted data files into study subfolders.

        Args:
            conversion_results: List of conversion results
            data_files: List of data file entries from ISA-JSON
            original_path: Path to files/original/ directory
            converted_path: Path to files/converted/ directory
            data_root: Root directory of source data files for copying
        """
        # Scope the (global) conversion result list to this study's experiment
        # folder.  Different experiments can share identical relative
        # subpaths (e.g. F2 and F3 both contain
        # ``1h/22 100.tif_files/22 100.tif``), so an unscoped path-suffix
        # match silently copied another experiment's bytes into this study's
        # tree.  The generator records the source folder name on the study
        # ("Original folder name"), which is what ``experiment_folder`` is.
        if experiment_folder:
            marker = f"/{experiment_folder}/"
            conversion_results = [
                r for r in conversion_results if marker in Path(r.source_file).as_posix()
            ]

        for data_file in data_files:
            filename = data_file.get("name", "")
            if not filename:
                continue

            # Try to find the source file in conversion results.
            # Data-file names carry the subfolder-relative path (the generator
            # preserves it so same-named files in different subfolders do not
            # collide), so a bare basename comparison silently missed every
            # path-named file and its converted/metadata artifacts were lost
            # with the staging tree.  Match by path-suffix first, basename as
            # the flat-name fallback, and also pick up the "<file>_metadata.xml"
            # sidecar of each matched file.
            fn_norm = filename.replace("\\", "/")
            fn_base = Path(filename).name
            has_dir = "/" in fn_norm
            source_found = False
            for result in conversion_results:
                source_name = Path(result.source_file).name
                src_norm = Path(result.source_file).as_posix()
                # When the data-file name carries a subfolder path, match on
                # that full path only.  A bare-basename fallback would let a
                # same-named file from ANOTHER folder win (real datasets reuse
                # names like ``grüner Kanal.tif`` / ``Medium.tif_metadata.xml``
                # across timepoints with different bytes), putting the wrong
                # bytes under this file's path.
                is_primary = src_norm.endswith("/" + fn_norm) or (
                    not has_dir and source_name == filename
                )
                is_sidecar = src_norm.endswith("/" + fn_norm + "_metadata.xml") or (
                    not has_dir and source_name == fn_base + "_metadata.xml"
                )
                if not (is_primary or is_sidecar):
                    continue

                if is_primary:
                    # Copy original file (retry on PermissionError — one
                    # unreadable file must not abort all studies)
                    source = Path(result.source_file)
                    if source.exists():
                        dest = original_path / filename
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if not dest.exists():
                            if copy2_with_retry(source, dest, log=self.logger):
                                self.logger.info(f"Copied original: {filename}")
                            else:
                                self.logger.warning(f"Skipped original (unreadable): {filename}")
                    source_found = True

                if is_sidecar:
                    # Keep the sidecar's original XML next to its image so
                    # every input file remains represented in the study tree.
                    source = Path(result.source_file)
                    if source.exists():
                        rel_sidecar = fn_norm + "_metadata.xml"
                        dest = original_path / rel_sidecar
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if not dest.exists():
                            if copy2_with_retry(source, dest, log=self.logger):
                                self.logger.info(f"Copied metadata XML: {rel_sidecar}")
                            else:
                                self.logger.warning(
                                    f"Skipped metadata XML (unreadable): {rel_sidecar}"
                                )

                # Copy converted file into the MIRRORED source subfolder
                # (``files/converted/<relative subpath>/<name>``).  A flat
                # ``files/converted/`` let same-named derived artifacts from
                # different source subfolders overwrite each other — e.g. every
                # timepoint folder's ``Image.xml`` becomes ``Image.json``, so
                # only the last one survived.  Originals are unaffected: they
                # were already copied with their subfolder-relative name above.
                converted_rel = Path(fn_norm).parent
                if result.target_file and Path(result.target_file).exists():
                    converted_name = Path(result.target_file).name
                    dest = converted_path / converted_rel / converted_name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        if copy2_with_retry(result.target_file, dest, log=self.logger):
                            self.logger.info(f"Copied converted: {converted_rel / converted_name}")
                        else:
                            self.logger.warning(f"Skipped converted (unreadable): {converted_name}")

                # Copy the metadata sidecar (if any) next to the
                # converted file so the study folder is self-contained
                # (layout restructure: no flat global metadata dump).
                # Same mirrored subfolder as the converted artifact it
                # describes, so two ``Image_metadata.json`` records from
                # different timepoints cannot collide either.
                if result.metadata_file and Path(result.metadata_file).exists():
                    meta_name = Path(result.metadata_file).name
                    meta_dest = converted_path / converted_rel / meta_name
                    meta_dest.parent.mkdir(parents=True, exist_ok=True)
                    if not meta_dest.exists():
                        if copy2_with_retry(result.metadata_file, meta_dest, log=self.logger):
                            self.logger.info(f"Copied metadata: {meta_name}")
                        else:
                            self.logger.warning(f"Skipped metadata (unreadable): {meta_name}")

            # If not found in conversion results, try data_root
            if not source_found and data_root:
                self._copy_from_data_root(filename, original_path, data_root)

        # Loose metadata documents (lab-book XML exports, ``*_form.xml``)
        # live at the experiment root and are not sidecars of any data file.
        # Copy their originals + converted JSON so no input file is silently
        # dropped from the organized tree.
        if experiment_folder:
            marker = f"/{experiment_folder}/"
            for result in conversion_results:
                src_norm = Path(result.source_file).as_posix()
                if marker not in src_norm:
                    continue
                src_rel = src_norm.split(marker, 1)[1]
                if not src_rel.lower().endswith(".xml"):
                    continue
                source = Path(result.source_file)
                dest = original_path / src_rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                if source.exists() and not dest.exists():
                    if copy2_with_retry(source, dest, log=self.logger):
                        self.logger.info(f"Copied metadata document: {src_rel}")
                    else:
                        self.logger.warning(f"Skipped metadata document (unreadable): {src_rel}")
                # Mirror the document's own subfolder inside ``files/converted``
                # (same collision-proofing as the data-file loop above).
                doc_rel = Path(src_rel).parent
                if result.target_file and Path(result.target_file).exists():
                    tdest = converted_path / doc_rel / Path(result.target_file).name
                    tdest.parent.mkdir(parents=True, exist_ok=True)
                    if not tdest.exists():
                        copy2_with_retry(result.target_file, tdest, log=self.logger)
                if result.metadata_file and Path(result.metadata_file).exists():
                    mdest = converted_path / doc_rel / Path(result.metadata_file).name
                    mdest.parent.mkdir(parents=True, exist_ok=True)
                    if not mdest.exists():
                        copy2_with_retry(result.metadata_file, mdest, log=self.logger)

    def _copy_from_data_root(self, filename: str, original_path: Path, data_root: str) -> None:
        """
        Search for a file in the data root and copy it to original/.

        Args:
            filename: Name of the file to find
            original_path: Destination directory for original files
            data_root: Root directory to search in
        """
        data_root_path = Path(data_root)
        if not data_root_path.exists():
            return

        # Search recursively for the file
        for candidate in data_root_path.rglob(filename):
            dest = original_path / filename
            if not dest.exists():
                if copy2_with_retry(candidate, dest, log=self.logger):
                    self.logger.info(f"Copied original from data_root: {filename}")
                else:
                    self.logger.warning(f"Skipped original from data_root (unreadable): {filename}")
                return

    def _organize_assay(
        self, conversion_results: List[ConversionResult], study_path: Path, assay: Dict[str, Any]
    ) -> str:
        """
        Organize files for an assay.

        Args:
            conversion_results: List of conversion results
            study_path: Path to study directory
            assay: Assay data from ISA-JSON

        Returns:
            Path to assay directory
        """
        assay_id = assay.get("assay_id", "unknown_assay")
        assay_path = study_path / "assays" / assay_id

        # Create assay directory
        assay_path.mkdir(parents=True, exist_ok=True)

        # Save assay JSON
        assay_file = assay_path / "assay.json"
        with open(assay_file, "w", encoding="utf-8") as f:
            json.dump(assay, f, indent=2, default=str)

        self.logger.info(f"Saved assay JSON to {assay_file}")

        # Organize data files
        data_files = assay.get("dataFiles", [])
        for data_file in data_files:
            self._organize_data_file(conversion_results, assay_path, data_file)

        return str(assay_path)

    def _organize_data_file(
        self,
        conversion_results: List[ConversionResult],
        assay_path: Path,
        data_file: Dict[str, Any],
    ) -> str:
        """
        Organize a single data file.

        Args:
            conversion_results: List of conversion results
            assay_path: Path to assay directory
            data_file: Data file information

        Returns:
            Path to organized file
        """
        filename = data_file.get("filename", "unknown_file")
        original_path = data_file.get("path", "")

        # Find the converted file in conversion results
        target_file = None
        for result in conversion_results:
            if original_path in result.source_file:
                target_file = result.target_file
                break

        if target_file and Path(target_file).exists():
            # Copy converted file to assay directory
            dest_path = assay_path / filename
            copy2_with_retry(target_file, dest_path, log=self.logger)

            # Copy metadata file if exists
            if result.metadata_file and Path(result.metadata_file).exists():
                metadata_dest = assay_path / f"{Path(filename).stem}_metadata.json"
                copy2_with_retry(result.metadata_file, metadata_dest, log=self.logger)

            self.logger.info(f"Organized file: {filename}")
            return str(dest_path)
        else:
            self.logger.warning(f"Could not find converted file for: {filename}")
            return ""

    @staticmethod
    def _resolve_reference_investigation(reference_investigation: str) -> Optional[Path]:
        """Resolve a reference-investigation spec to its investigation JSON.

        Accepts either a direct ``.../inv_<id>/inv_<id>.json`` path or the
        ``<dir>/<investigation_id>/<investigation_id>.json`` layout (passing
        the ``<dir>/<investigation_id>`` directory or the file itself).
        """
        path = Path(reference_investigation)
        if path.is_file():
            return path
        candidate = path / f"{path.name}.json"
        if candidate.is_file():
            return candidate
        return None

    def create_material_references(
        self,
        investigation_json: Dict[str, Any],
        reference_investigation: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Add material references from a reference investigation.

        Args:
            investigation_json: ISA-JSON investigation data
            reference_investigation: Direct investigation JSON path or
                ``<dir>/<investigation_id>/<investigation_id>.json``

        Returns:
            Updated investigation JSON with material references
        """
        if not reference_investigation:
            self.logger.info("No reference investigation provided, skipping material references")
            return investigation_json

        reference_file = self._resolve_reference_investigation(reference_investigation)
        if reference_file is None:
            self.logger.warning(
                "Reference investigation file not found for: %s",
                reference_investigation,
            )
            return investigation_json

        try:
            with open(reference_file, "r", encoding="utf-8") as f:
                reference_data = json.load(f)
        except Exception as e:
            self.logger.error(f"Error loading reference investigation: {e}")
            return investigation_json

        reference_id = reference_file.stem
        material_refs = self._extract_material_references(reference_data, reference_id)

        studies = investigation_json.get("studies", [])
        for study in studies:
            study["materialReferences"] = material_refs

        self.logger.info(f"Added {len(material_refs)} material references to the investigation")
        return investigation_json

    def _extract_material_references(
        self, reference_data: Dict[str, Any], investigation_id: str = ""
    ) -> List[Dict[str, Any]]:
        """
        Extract material references from a reference investigation.

        Args:
            reference_data: Reference investigation data
            investigation_id: Identifier recorded on each material reference

        Returns:
            List of material reference dictionaries
        """
        material_refs = []

        studies = reference_data.get("studies", [])
        for study in studies:
            # Extract sources
            sources = study.get("materials", {}).get("sources", [])
            for source in sources:
                material_refs.append(
                    {
                        "materialType": "source",
                        "materialId": source.get("name", ""),
                        "investigationId": investigation_id,
                        "studyId": study.get("identifier", ""),
                    }
                )

            # Extract samples
            samples = study.get("materials", {}).get("samples", [])
            for sample in samples:
                material_refs.append(
                    {
                        "materialType": "sample",
                        "materialId": sample.get("name", ""),
                        "investigationId": investigation_id,
                        "studyId": study.get("identifier", ""),
                    }
                )

        return material_refs

    def organize_metadata_files(
        self, conversion_results: List[ConversionResult], output_dir: str
    ) -> str:
        """
        Organize metadata files into a dedicated metadata directory.

        Args:
            conversion_results: List of conversion results
            output_dir: Output directory

        Returns:
            Path to metadata directory
        """
        output_path = Path(output_dir)
        metadata_path = output_path / "metadata"

        # Create metadata directory
        metadata_path.mkdir(parents=True, exist_ok=True)

        # Copy all metadata files
        for result in conversion_results:
            if result.metadata_file and Path(result.metadata_file).exists():
                dest_name = Path(result.metadata_file).name
                dest_path = metadata_path / dest_name
                copy2_with_retry(result.metadata_file, dest_path, log=self.logger)

        # Create metadata index
        metadata_index = {
            "generation_date": datetime.now().isoformat(),
            "total_metadata_files": len([r for r in conversion_results if r.metadata_file]),
            "metadata_files": [
                {
                    "source": r.source_file,
                    "metadata_file": Path(r.metadata_file).name if r.metadata_file else None,
                }
                for r in conversion_results
                if r.metadata_file
            ],
        }

        index_file = metadata_path / "metadata_index.json"
        with open(index_file, "w", encoding="utf-8") as f:
            json.dump(metadata_index, f, indent=2)

        self.logger.info(f"Organized metadata files to {metadata_path}")
        return str(metadata_path)

    def create_directory_manifest(self, investigation_path: str) -> Dict[str, Any]:
        """
        Create a manifest of the organized directory structure.

        Args:
            investigation_path: Path to investigation directory

        Returns:
            Directory manifest dictionary
        """
        inv_path = Path(investigation_path)

        # Relocatable manifest: ``investigation_path`` is recorded relative to
        # the directory the manifest itself lives in (``"."``), so moving or
        # copying the investigation keeps the manifest valid.  It used to embed
        # the absolute/tmp output path, which made placed investigations
        # non-relocatable.
        manifest = {
            "investigation_id": self.investigation_id,
            "path_scheme": "relative-to-investigation-root",
            "investigation_path": ".",
            "investigation_dirname": inv_path.name,
            "creation_date": datetime.now().isoformat(),
            "directory_structure": self._build_directory_structure(inv_path),
            "file_count": self._count_files(inv_path),
            "total_size_bytes": self._calculate_total_size(inv_path),
        }

        # Save manifest
        manifest_file = inv_path / "directory_manifest.json"
        with open(manifest_file, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        self.logger.info(f"Created directory manifest at {manifest_file}")
        return manifest

    def _build_directory_structure(self, path: Path, max_depth: int = 3) -> Dict[str, Any]:
        """
        Build a recursive directory structure.

        Args:
            path: Path to analyze
            max_depth: Maximum depth to traverse

        Returns:
            Directory structure dictionary
        """
        if max_depth <= 0 or not path.is_dir():
            return {}

        structure: Dict[str, Any] = {"name": path.name, "type": "directory", "children": []}

        try:
            for item in sorted(path.iterdir()):
                if item.is_dir():
                    structure["children"].append(
                        self._build_directory_structure(item, max_depth - 1)
                    )
                else:
                    structure["children"].append(
                        {"name": item.name, "type": "file", "size": item.stat().st_size}
                    )
        except PermissionError:
            structure["error"] = "Permission denied"

        return structure

    def _count_files(self, path: Path) -> int:
        """
        Count total files in directory tree.

        Args:
            path: Path to analyze

        Returns:
            Total file count
        """
        count = 0
        try:
            for item in path.rglob("*"):
                if item.is_file():
                    count += 1
        except PermissionError:
            pass
        return count

    def _calculate_total_size(self, path: Path) -> int:
        """
        Calculate total size of all files.

        Args:
            path: Path to analyze

        Returns:
            Total size in bytes
        """
        total_size = 0
        try:
            for item in path.rglob("*"):
                if item.is_file():
                    total_size += item.stat().st_size
        except PermissionError:
            pass
        return total_size


def main():
    """Main function for testing the file organizer."""
    import sys

    from utils.batch.folder_scanner import FolderScanner
    from utils.batch.format_converter import FormatConverter
    from utils.batch.isa_json_generator import ISAJsonGenerator

    # Test parameters
    test_folder = "data"
    output_dir = "organized_output"
    reference_investigation = "investigations/inv_1"

    if len(sys.argv) > 1:
        test_folder = sys.argv[1]
    if len(sys.argv) > 2:
        output_dir = sys.argv[2]
    if len(sys.argv) > 3:
        reference_investigation = sys.argv[3]

    # Step 1: Scan experiments
    print("Step 1: Scanning experiments...")
    scanner = FolderScanner(test_folder)
    experiments = scanner.scan_experiments()
    print(f"  Found {len(experiments)} experiments")

    # Step 2: Convert files
    print("\nStep 2: Converting files...")
    converter = FormatConverter()
    conversion_dir = f"{output_dir}/converted"
    conversion_results = converter.batch_convert_folder(test_folder, conversion_dir)
    converted_count = len([r for r in conversion_results if r.success])
    print(f"  Converted {converted_count}/{len(conversion_results)} files")

    # Step 3: Generate ISA-JSON
    from utils.config_loader import get_profile

    defaults = get_profile().get_investigation_defaults()
    inv_id = defaults.get("investigation_id", "inv_default")
    inv_title = defaults.get("default_investigation_title", "Investigation 001")
    inv_desc = defaults.get("default_investigation_description", "Batch-processed investigation.")
    print("\nStep 3: Generating ISA-JSON...")
    generator = ISAJsonGenerator()
    investigation = generator.generate_investigation(
        experiments=experiments,
        investigation_id=inv_id,
        investigation_title=inv_title,
        investigation_description=inv_desc,
    )

    # Convert investigation to lightweight dictionary (study references only)
    investigation_dict = generator._investigation_to_dict_lightweight(investigation)

    # Also get full study dicts for file organization
    _full_studies = [generator._study_to_dict(s) for s in investigation.studies]  # noqa: F841

    # Step 4: Organize files
    print("\nStep 4: Organizing files...")
    organizer = FileOrganizer(investigation_id=inv_id)

    # Add material references
    investigation_dict = organizer.create_material_references(
        investigation_dict, reference_investigation
    )

    # Organize investigation with full study data for file copying
    inv_path = organizer.organize_investigation(
        conversion_results, output_dir, investigation_dict, data_root=test_folder
    )

    # Organize metadata files
    organizer.organize_metadata_files(conversion_results, output_dir)

    # Create directory manifest
    manifest = organizer.create_directory_manifest(inv_path)

    print("\nFile organization complete:")
    print(f"  Investigation path: {inv_path}")
    print(f"  Total files: {manifest['file_count']}")
    print(f"  Total size: {manifest['total_size_bytes'] / (1024*1024):.2f} MB")


if __name__ == "__main__":
    main()
