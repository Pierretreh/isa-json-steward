"""Generic, domain-agnostic input-folder detection.

The batch toolkit accepts several *format families* as a data root:

* a ResearchSpace ELN export (``doc_*`` folders of ``archivalDocument`` XML);
* a collection of experiment folders (``E1``, ``E2``, … by default);
* an existing ISA-JSON investigation (a JSON document with ``studies``);
* a domain profile (``profile.json`` + ``config/``).

:func:`detect_input` inspects a path **read-only** and returns an
:class:`InputDetection` describing which family (or mix of families) it
looks like.  The GUI uses it to tell the user what they selected; the batch
CLI uses it for its startup banner and the ``--detect-only`` mode; the ELN
archive CLI uses it for a pre-materialization summary.

The detector deliberately recognises format families, never projects: no
domain vocabulary is embedded here, and the profile is optional.  Scans are
bounded (depth, directory count and file count) so a huge tree can never
stall a caller, and permission errors degrade to ``unknown``/``not_found``
with a warning instead of raising.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

#: Every ``kind`` :func:`detect_input` can return.
INPUT_KINDS: Tuple[str, ...] = (
    "researchspace_eln",
    "experiment_folders",
    "eln_staging",
    "investigation",
    "profile",
    "mixed",
    "empty",
    "not_found",
    "unknown",
)

# --- bounded-scan limits (documented as a limitation of the detection) ------
MAX_TOP_ENTRIES = 500
MAX_DIRS = 500
MAX_FILES = 20000
MAX_JSON_FILES = 20
MAX_JSON_BYTES = 2_000_000
MAX_DETAIL_LINES = 40

#: Default neutral experiment-folder pattern (profile may override it).
DEFAULT_EXPERIMENT_PATTERN = r"^E(\d+)"
DEFAULT_EXPERIMENT_GROUP = 1

#: Extensions the ELN parse treats as inline images (mirrors ``eln_parser``).
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif"}

#: Sibling sidecar suffix written by :mod:`utils.batch.eln_archive`
#: (``<staging>/<folder>.eln.json``).  A top-level directory carrying one is
#: materialized ELN staging, not an ordinary experiment-folder tree.
STAGING_SIDECAR_SUFFIX = ".eln.json"

#: Keys that identify a materialized-ELN sidecar payload.  The sidecar schema
#: id is matched as well (it contains ``eln``); unrelated JSON documents never
#: carry these keys, so an ordinary folder is not misclassified as staging.
STAGING_SIDECAR_KEYS: Tuple[str, ...] = (
    "docId",
    "conditions",
    "attachment_records",
    "plain_text",
    "missing_binaries",
)


@dataclass
class InputDetection:
    """Result of a read-only inspection of a candidate input folder."""

    path: Path
    kind: str
    label: str
    summary: str
    details: List[str] = field(default_factory=list)
    counts: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    recommended_action: Optional[str] = None

    @property
    def message(self) -> str:
        """Return the one-line human message shown by the GUI / CLI."""
        if self.summary:
            return f"Detected: {self.label} — {self.summary}"
        return f"Detected: {self.label}"

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable representation of the detection."""
        return {
            "path": str(self.path),
            "kind": self.kind,
            "label": self.label,
            "summary": self.summary,
            "details": list(self.details),
            "counts": dict(self.counts),
            "warnings": list(self.warnings),
            "recommended_action": self.recommended_action,
        }


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def _plural(count: int, singular: str, plural: Optional[str] = None) -> str:
    """Return ``"<count> <singular|plural>"`` with naive pluralisation."""
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def format_detection(detection: InputDetection, verbose: bool = False) -> str:
    """Render *detection* as human-readable text.

    Args:
        detection: The detection to render.
        verbose: Include the per-check ``details`` and the ``counts`` block.

    Returns:
        A multi-line string; the first line is :attr:`InputDetection.message`.
    """
    lines = [detection.message, f"Path: {detection.path}"]
    for warning in detection.warnings:
        lines.append(f"Warning: {warning}")
    if detection.recommended_action:
        lines.append(f"Recommended action: {detection.recommended_action}")
    if verbose:
        lines.append("Details:")
        if detection.details:
            lines.extend(f"  - {detail}" for detail in detection.details)
        else:
            lines.append("  (none)")
        if detection.counts:
            lines.append("Counts:")
            for key, value in detection.counts.items():
                lines.append(f"  {key}: {value}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Bounded, failure-tolerant filesystem helpers
# ---------------------------------------------------------------------------


def _safe_iterdir(path: Path, limit: int = MAX_TOP_ENTRIES) -> List[os.DirEntry]:
    """Return at most *limit* entries of *path*; empty on permission errors."""
    entries: List[os.DirEntry] = []
    try:
        with os.scandir(path) as iterator:
            for entry in iterator:
                entries.append(entry)
                if len(entries) >= limit:
                    break
    except OSError:
        return []
    return entries


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _entry_is_dir(entry: os.DirEntry) -> bool:
    """Return ``entry.is_dir()``, swallowing permission/lookup errors."""
    try:
        return entry.is_dir()
    except OSError:
        return False


def _entry_is_file(entry: os.DirEntry) -> bool:
    """Return ``entry.is_file()``, swallowing permission/lookup errors."""
    try:
        return entry.is_file()
    except OSError:
        return False


def _read_text(path: Path) -> str:
    """Read *path* as text, returning '' on any error."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _count_files(folders: List[Path], budget: Optional[int] = None) -> Tuple[int, Counter, bool]:
    """Count files below *folders* within *budget*.

    Returns ``(file_count, extensions, truncated)``.  Permission errors are
    ignored; ``truncated`` is ``True`` when the budget was exhausted.
    ``budget`` defaults to the module-level :data:`MAX_FILES` (resolved at
    call time so tests can lower the bound).
    """
    if budget is None:
        budget = MAX_FILES
    count = 0
    extensions: Counter = Counter()
    truncated = False
    for folder in folders:
        for _dirpath, _dirnames, filenames in os.walk(folder, onerror=lambda _exc: None):
            for name in filenames:
                if count >= budget:
                    truncated = True
                    break
                count += 1
                suffix = Path(name).suffix.lower()
                extensions[suffix or "<none>"] += 1
            if truncated:
                break
        if truncated:
            break
    return count, extensions, truncated


def _json_study_count(path: Path) -> Optional[int]:
    """Return the ``studies`` list length when *path* is an investigation JSON."""
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if isinstance(payload, dict) and "studies" in payload:
        studies = payload.get("studies")
        return len(studies) if isinstance(studies, list) else 0
    return None


def _compile_experiment_pattern(
    override: Optional[str],
) -> Tuple[Optional[re.Pattern], Optional[str]]:
    """Compile a caller-supplied experiment pattern.

    Returns ``(pattern, warning)``.  A blank override yields ``(None, None)``
    and an invalid regex yields ``(None, warning)``, so the caller can fall
    back to the profile/default pattern without failing detection.
    """
    text = (override or "").strip()
    if not text:
        return None, None
    try:
        return re.compile(text, re.IGNORECASE), None
    except re.error as exc:
        return None, (
            f"Experiment pattern {text!r} is not a valid regular expression "
            f"({exc}); the profile/default pattern was used instead."
        )


def _experiment_pattern(profile: Any) -> Tuple[re.Pattern, int]:
    """Resolve the experiment-folder pattern from *profile* (neutral default)."""
    default = re.compile(DEFAULT_EXPERIMENT_PATTERN, re.IGNORECASE)
    if profile is None:
        return default, DEFAULT_EXPERIMENT_GROUP
    getter = getattr(profile, "get_experiment_folder_pattern", None)
    if not callable(getter):
        return default, DEFAULT_EXPERIMENT_GROUP
    try:
        compiled, group = getter()
    except Exception:  # noqa: BLE001 - a broken profile must never block detection
        return default, DEFAULT_EXPERIMENT_GROUP
    if not isinstance(compiled, re.Pattern):
        return default, DEFAULT_EXPERIMENT_GROUP
    try:
        group_num = int(group)
    except (TypeError, ValueError):
        group_num = DEFAULT_EXPERIMENT_GROUP
    if group_num < 0 or group_num > (compiled.groups or 0):
        group_num = DEFAULT_EXPERIMENT_GROUP if compiled.groups else 0
    return compiled, group_num


# ---------------------------------------------------------------------------
# Per-family detectors
# ---------------------------------------------------------------------------


def _eln_doc_summary(doc_folder: Path) -> Optional[Dict[str, Any]]:
    """Parse one ``doc_*`` folder; return its record summary or ``None``."""
    xml_files = sorted(
        (
            entry
            for entry in _safe_iterdir(doc_folder)
            if entry.name.lower().endswith(".xml") and not entry.name.lower().endswith("_form.xml")
        ),
        # ``os.DirEntry`` is not orderable; sort by name for a stable and
        # comparable order (the doc XML is always the non-``_form`` one).
        key=lambda entry: entry.name,
    )
    for entry in xml_files:
        xml_path = Path(entry.path)
        try:
            root_el = ET.parse(xml_path).getroot()
        except (ET.ParseError, OSError, ValueError):
            continue
        if str(root_el.tag).split("}")[-1] != "archivalDocument":
            continue

        doc_id = root_el.get("docId") or doc_folder.name
        attachments: List[Tuple[str, bool]] = []
        for info in root_el.findall(".//attachList/attach-info"):
            name_el = info.find("fileName")
            file_name = (name_el.text or "").strip() if name_el is not None else ""
            present = bool(file_name and _safe_is_file(doc_folder / file_name))
            attachments.append((file_name, present))

        images: List[Tuple[str, bool]] = []
        for info in root_el.findall(".//imageList/image-Info"):
            name_el = info.find("fileName")
            file_name = (name_el.text or "").strip() if name_el is not None else ""
            present = bool(file_name and _safe_is_file(doc_folder / file_name))
            images.append((file_name, present))

        field_data = root_el.findall(".//fieldData")
        is_empty = not any((el.text or "").strip() for el in field_data)

        return {
            "doc_id": str(doc_id),
            "folder": doc_folder.name,
            "attachments": attachments,
            "images": images,
            "empty": is_empty,
        }
    return None


def _as_list(value: Any) -> List[Any]:
    """Return *value* as a list (``[]`` for anything that is not a list)."""
    return list(value) if isinstance(value, list) else []


def _read_staging_sidecar(path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Read one ``<folder>.eln.json`` sidecar (bounded, failure-tolerant)."""
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return None, f"Sidecar too large to inspect: {path.name}"
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        return None, f"Sidecar could not be read: {path.name} ({exc})"
    if not isinstance(payload, dict):
        return None, f"Sidecar is not a JSON object: {path.name}"
    return payload, None


def _looks_like_staging_sidecar(payload: Dict[str, Any]) -> bool:
    """Whether *payload* carries the materialized-ELN sidecar signature."""
    schema = str(payload.get("schema") or "").lower()
    if "eln" in schema:
        return True
    return any(key in payload for key in STAGING_SIDECAR_KEYS)


def _detect_eln_staging(
    root: Path,
    entries: List[os.DirEntry],
    pattern: Optional[re.Pattern] = None,
    pattern_source: str = "",
) -> Optional[InputDetection]:
    """Return an ``eln_staging`` detection for a materialized ELN staging root.

    A staging tree written by :mod:`utils.batch.eln_archive` holds one payload
    folder per ELN record plus a *sibling* sidecar ``<folder>.eln.json``.  Only
    top-level directories carrying such a sidecar are counted, and the sidecar
    payload must look like a staging record, so an ordinary folder tree is
    never classified as staging.

    Args:
        root: Candidate staging root.
        entries: Bounded top-level entries of *root*.
        pattern: Optional experiment-folder pattern (profile/CLI override).
        pattern_source: Human label for the pattern ("profile"/"override").
    """
    candidates: List[Tuple[Path, Path]] = []
    for entry in entries:
        if not _entry_is_dir(entry):
            continue
        sidecar = root / f"{entry.name}{STAGING_SIDECAR_SUFFIX}"
        if _safe_is_file(sidecar):
            candidates.append((Path(entry.path), sidecar))
    if not candidates:
        return None

    documents: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for folder, sidecar in candidates:
        if len(documents) >= MAX_DIRS:
            break
        payload, warning = _read_staging_sidecar(sidecar)
        if payload is None:
            # An unreadable sidecar is still a strong staging signature (the
            # importer always writes one next to the payload folder).
            if warning:
                warnings.append(warning)
            documents.append(
                {
                    "folder": folder.name,
                    "doc_id": folder.name,
                    "conditions": 0,
                    "attachments": 0,
                    "attachments_present": 0,
                    "attachments_missing": 0,
                    "inline_images": 0,
                    "inline_images_present": 0,
                }
            )
            continue
        if not _looks_like_staging_sidecar(payload):
            continue
        attachments = _as_list(payload.get("attachment_records"))
        images = _as_list(payload.get("images"))
        missing = _as_list(payload.get("missing_binaries"))
        documents.append(
            {
                "folder": folder.name,
                "doc_id": str(payload.get("docId") or folder.name),
                "conditions": len(_as_list(payload.get("conditions"))),
                "attachments": len(attachments),
                "attachments_present": sum(
                    1
                    for record in attachments
                    if isinstance(record, dict) and record.get("present")
                ),
                "attachments_missing": len(missing),
                "inline_images": len(images),
                "inline_images_present": sum(
                    1 for record in images if isinstance(record, dict) and record.get("present")
                ),
            }
        )

    if not documents:
        return None

    condition_lines = sum(doc["conditions"] for doc in documents)
    attachments_total = sum(doc["attachments"] for doc in documents)
    attachments_missing = sum(doc["attachments_missing"] for doc in documents)
    inline_images = sum(doc["inline_images"] for doc in documents)

    details: List[str] = []
    for doc in documents[:MAX_DETAIL_LINES]:
        details.append(
            f"{doc['folder']}: {_plural(doc['conditions'], 'condition line')}, "
            f"{_plural(doc['attachments'], 'attachment')} "
            f"({doc['attachments_missing']} missing), "
            f"{_plural(doc['inline_images'], 'inline image')}"
        )
    if pattern is not None and pattern.pattern != DEFAULT_EXPERIMENT_PATTERN:
        source = pattern_source or "active"
        details.append(f"Experiment pattern ({source}): {pattern.pattern}")

    summary = (
        f"{_plural(len(documents), 'document')}, "
        f"{_plural(condition_lines, 'condition line')}, "
        f"{_plural(attachments_total, 'attachment')} ({attachments_missing} missing)"
    )

    if attachments_missing:
        warnings.append(
            f"{_plural(attachments_missing, 'attachment binary', 'attachment binaries')} "
            "referenced by the sidecars are not present in staging."
        )

    return InputDetection(
        path=root,
        kind="eln_staging",
        label="Materialized ELN staging",
        summary=summary,
        details=details,
        counts={
            "documents": len(documents),
            "folders": sorted(doc["folder"] for doc in documents),
            "condition_lines": condition_lines,
            "attachments": attachments_total,
            "attachments_present": sum(doc["attachments_present"] for doc in documents),
            "attachments_missing": attachments_missing,
            "inline_images": inline_images,
            "inline_images_present": sum(doc["inline_images_present"] for doc in documents),
            "doc_ids": sorted((doc["doc_id"] for doc in documents), key=_natural_key),
        },
        warnings=warnings,
        recommended_action=(
            "Run the batch conversion with the experiment folder pattern that "
            "matches these folders (or leave the profile default)."
        ),
    )


def find_researchspace_archive_root(path: "str | Path") -> Optional[Path]:
    """Return the ResearchSpace archive root at or just below *path*.

    A freshly unzipped export often nests the actual archive one level down
    (``<selected>/<export>/manifest.txt`` + ``doc_*`` folders).  This helper
    returns *path* when it already carries a ResearchSpace signature, otherwise
    the **single** immediate child directory that does.

    More than one candidate (or none) returns ``None`` so a caller never
    silently converts the wrong root; a nested result is reported as a warning
    by :func:`detect_input` and by the GUI instead of being guessed silently.
    """
    root = Path(path).expanduser()
    try:
        if not root.is_dir():
            return None
    except OSError:
        return None

    entries = _safe_iterdir(root)
    if _detect_researchspace_eln(root, entries) is not None:
        return root

    candidates: List[Path] = []
    for entry in entries:
        if not _entry_is_dir(entry):
            continue
        child = Path(entry.path)
        if _detect_researchspace_eln(child, _safe_iterdir(child)) is not None:
            candidates.append(child)
            if len(candidates) > 1:
                return None
    return candidates[0] if len(candidates) == 1 else None


def _detect_researchspace_eln(root: Path, entries: List[os.DirEntry]) -> Optional[InputDetection]:
    """Return an ELN detection when *root* carries a ResearchSpace signature."""
    manifest_text = ""
    manifest_path = root / "manifest.txt"
    if _safe_is_file(manifest_path):
        manifest_text = _read_text(manifest_path)
    manifest_marker = "archivesource:researchspace" in manifest_text.replace(" ", "").lower()
    has_schema = _safe_is_file(root / "documentSchema.xsd")
    has_tree = _safe_is_file(root / "folderTree.xml")

    doc_folders = [
        Path(entry.path)
        for entry in entries
        if _entry_is_dir(entry) and entry.name.lower().startswith("doc_")
    ]
    records: List[Dict[str, Any]] = []
    for folder in doc_folders:
        if len(records) >= MAX_DIRS:
            break
        record = _eln_doc_summary(folder)
        if record is not None:
            records.append(record)

    if not (manifest_marker or has_schema or has_tree or records):
        return None

    attachments = [att for record in records for att in record["attachments"]]
    images = [img for record in records for img in record["images"]]
    missing = [name for name, present in attachments if name and not present]
    empty_records = sum(1 for record in records if record["empty"])

    details = []
    for record in records[:MAX_DETAIL_LINES]:
        doc_attachments = record["attachments"]
        doc_missing = sum(1 for _name, present in doc_attachments if not present)
        suffix = " [empty record]" if record["empty"] else ""
        details.append(
            f"doc {record['doc_id']}: {_plural(len(doc_attachments), 'attachment')} "
            f"({doc_missing} missing), {_plural(len(record['images']), 'inline image')}{suffix}"
        )
    if has_schema:
        details.append("documentSchema.xsd present")
    if has_tree:
        details.append("folderTree.xml present")
    if manifest_marker:
        details.append("manifest.txt declares archiveSource:ResearchSpace")

    summary = (
        f"{_plural(len(records), 'document')}, "
        f"{_plural(len(attachments), 'attachment')} ({len(missing)} missing), "
        f"{_plural(len(images), 'inline image')}, "
        f"{_plural(empty_records, 'empty record')}"
    )

    warnings: List[str] = []
    if missing:
        warnings.append(
            f"{_plural(len(missing), 'attachment binary', 'attachment binaries')} "
            "referenced but not present on disk."
        )
    if empty_records:
        warnings.append(f"{_plural(empty_records, 'record')} contain no field data.")
    if not records:
        warnings.append("No doc_* record folders with an archivalDocument XML were found.")

    return InputDetection(
        path=root,
        kind="researchspace_eln",
        label="ResearchSpace ELN archive",
        summary=summary,
        details=details,
        counts={
            "documents": len(records),
            "attachments": len(attachments),
            "attachments_present": sum(1 for _name, present in attachments if present),
            "attachments_missing": len(missing),
            "inline_images": len(images),
            "inline_images_present": sum(1 for _name, present in images if present),
            "empty_records": empty_records,
            "doc_ids": sorted((record["doc_id"] for record in records), key=_natural_key),
        },
        warnings=warnings,
        recommended_action=(
            "Materialize and convert it automatically with the Start button in "
            "the batch dialog (advanced/headless: "
            f'python -m utils.batch.eln_archive --archive "{root}" --staging <dir>).'
        ),
    )


def _detect_investigation(root: Path, entries: List[os.DirEntry]) -> Optional[InputDetection]:
    """Return an investigation detection when *root* holds an ISA-JSON document."""
    candidates: List[Path] = [root / "investigation.json", root / f"{root.name}.json"]
    json_entries = [
        Path(entry.path)
        for entry in entries
        if _entry_is_file(entry) and entry.name.lower().endswith(".json")
    ]
    candidates.extend(json_entries[:MAX_JSON_FILES])

    seen = set()
    studies: Optional[int] = None
    source: Optional[Path] = None
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if not _safe_is_file(candidate):
            continue
        count = _json_study_count(candidate)
        if count is not None:
            studies = count
            source = candidate
            break

    # Also accept the ``<name>/<name>.json`` layout one level deep.
    if studies is None:
        for entry in entries[:MAX_JSON_FILES]:
            if not _entry_is_dir(entry):
                continue
            nested = Path(entry.path) / f"{entry.name}.json"
            if _safe_is_file(nested):
                count = _json_study_count(nested)
                if count is not None:
                    studies = count
                    source = nested
                    break

    if studies is None or source is None:
        return None

    identifier = source.stem
    details = [f"Investigation JSON: {source.name}", f"Studies: {studies}"]
    return InputDetection(
        path=root,
        kind="investigation",
        label="ISA-JSON investigation",
        summary=f"{_plural(studies, 'study', 'studies')} (investigation '{identifier}')",
        details=details,
        counts={"studies": studies, "identifier": identifier},
        warnings=[],
        recommended_action=(
            "Open or export the investigation; batch conversion expects a root of "
            "experiment folders instead."
        ),
    )


def _detect_profile(root: Path) -> Optional[InputDetection]:
    """Return a profile detection when *root* looks like a domain profile."""
    profile_file = root / "profile.json"
    config_dir = root / "config"
    try:
        config_ok = config_dir.is_dir()
    except OSError:
        config_ok = False
    if not (_safe_is_file(profile_file) and config_ok):
        return None

    config_files = len(_safe_iterdir(config_dir))
    has_plugins = False
    try:
        has_plugins = any(
            entry.name in {"plugins", "scripts"} and _entry_is_dir(entry)
            for entry in _safe_iterdir(root)
        )
    except OSError:
        has_plugins = False

    details = [
        "profile.json present",
        f"{_plural(config_files, 'config file')} in config/",
    ]
    if has_plugins:
        details.append("plugin/scripts directory present")
    return InputDetection(
        path=root,
        kind="profile",
        label="Domain profile",
        summary=f"profile.json with {_plural(config_files, 'configuration file')}",
        details=details,
        counts={"config_files": config_files, "has_plugins": has_plugins},
        warnings=[],
        recommended_action=(
            "Point the batch pipeline at a data root of experiment folders, not the "
            "profile directory (use --profile to load this profile)."
        ),
    )


def _detect_experiment_folders(
    root: Path,
    entries: List[os.DirEntry],
    profile: Any,
    override_pattern: Optional[re.Pattern] = None,
) -> Dict[str, Any]:
    """Compute experiment-folder counts for *root* (never raises).

    Args:
        root: Candidate data root.
        entries: Bounded top-level entries of *root*.
        profile: Optional active profile (supplies the default pattern).
        override_pattern: Optional caller-supplied pattern that wins over the
            profile/default one.
    """
    pattern, group = _experiment_pattern(profile)
    if override_pattern is not None:
        pattern = override_pattern
        group = DEFAULT_EXPERIMENT_GROUP if pattern.groups else 0
    folder_paths: List[Path] = []
    captured: List[str] = []
    for entry in entries:
        if not _entry_is_dir(entry):
            continue
        match = pattern.match(entry.name)
        if match is None:
            continue
        folder_paths.append(Path(entry.path))
        if group and match.groups():
            captured.append(match.group(group))

    files, extensions, truncated = _count_files(folder_paths)
    return {
        "folders": folder_paths,
        "captured": captured,
        "files": files,
        "extensions": dict(extensions),
        "truncated": truncated,
        "pattern": pattern.pattern,
    }


def _natural_key(value: str) -> Tuple[int, Any]:
    try:
        return (0, int(value))
    except (TypeError, ValueError):
        return (1, value)


def _detect_experiments(root: Path, info: Dict[str, Any]) -> InputDetection:
    """Build the experiment-folder detection from computed counts."""
    folders: List[Path] = info["folders"]
    captured: List[str] = info["captured"]
    files: int = info["files"]
    extensions: Dict[str, int] = info["extensions"]
    truncated: bool = info["truncated"]

    details = [f"Pattern: {info['pattern']}"]
    if extensions:
        top = sorted(extensions.items(), key=lambda item: (-item[1], item[0]))[:8]
        details.append("Extensions: " + ", ".join(f"{ext} ({count})" for ext, count in top))
    if truncated:
        details.append(f"File scan stopped after {MAX_FILES} files (counts are a lower bound)")

    range_suffix = ""
    if captured:
        ordered = sorted(captured, key=_natural_key)
        if len({name for name in captured}) == 1:
            range_suffix = f" ({ordered[0]})"
        else:
            range_suffix = f" ({ordered[0]}–{ordered[-1]})"

    summary = (
        f"{_plural(len(folders), 'folder')}{range_suffix} containing " f"{_plural(files, 'file')}"
    )

    warnings: List[str] = []
    if truncated:
        warnings.append(f"File scan stopped after {MAX_FILES} files; counts are a lower bound.")

    return InputDetection(
        path=root,
        kind="experiment_folders",
        label="Experiment folders",
        summary=summary,
        details=details,
        counts={
            "experiment_folders": len(folders),
            "files": files,
            "extensions": extensions,
            "scan_truncated": truncated,
        },
        warnings=warnings,
        recommended_action="Ready for direct batch conversion.",
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def detect_input(
    path: "str | Path",
    profile: Any = None,
    experiment_pattern: Optional[str] = None,
) -> InputDetection:
    """Inspect *path* read-only and describe what kind of input it is.

    Args:
        path: Candidate data root.
        profile: Optional active profile loader; supplies the experiment-folder
            pattern when available.  Detection works without it.
        experiment_pattern: Optional experiment-folder-name regex override
            (the GUI field / CLI ``--experiment-pattern``).  A blank value
            keeps the profile/default pattern; an invalid regex is ignored
            with a warning.

    Returns:
        An :class:`InputDetection`.  Never raises: unreadable or missing
        paths degrade to ``not_found``/``unknown`` with a warning.
    """
    raw = str(path).strip() if path is not None else ""
    if not raw:
        return InputDetection(
            path=Path(str(path) if path is not None else ""),
            kind="not_found",
            label="Path not found",
            summary="no path was given",
            warnings=["No input path was given."],
        )

    root = Path(raw).expanduser()
    try:
        exists = root.exists()
    except OSError:
        exists = False
    if not exists:
        return InputDetection(
            path=root,
            kind="not_found",
            label="Path not found",
            summary="the path does not exist",
            warnings=[f"Path does not exist: {root}"],
        )
    try:
        is_dir = root.is_dir()
    except OSError:
        is_dir = False
    if not is_dir:
        return InputDetection(
            path=root,
            kind="not_found",
            label="Path not found",
            summary="the path is not a directory",
            warnings=[f"Not a directory: {root}"],
        )

    entries = _safe_iterdir(root)
    if not entries:
        # ``_safe_iterdir`` returns [] both for an empty folder and for an
        # unreadable one; probe once to tell them apart.
        try:
            with os.scandir(root) as iterator:
                has_any = next(iterator, None) is not None
        except OSError as exc:
            return InputDetection(
                path=root,
                kind="unknown",
                label="Unrecognised input",
                summary="the folder could not be read",
                warnings=[f"Could not read folder: {exc}"],
            )
        if not has_any:
            return _empty_detection(root)

    if len(entries) >= MAX_TOP_ENTRIES:
        top_warning = f"Only the first {MAX_TOP_ENTRIES} top-level entries were inspected."
    else:
        top_warning = ""

    override_pattern, pattern_warning = _compile_experiment_pattern(experiment_pattern)
    experiment_info = _detect_experiment_folders(
        root, entries, profile, override_pattern=override_pattern
    )
    resolved_pattern, _group = _experiment_pattern(profile)
    if override_pattern is not None:
        resolved_pattern = override_pattern
    pattern_source = (
        "override" if override_pattern is not None else ("profile" if profile is not None else "")
    )

    eln = _detect_researchspace_eln(root, entries)
    staging = _detect_eln_staging(
        root,
        entries,
        pattern=resolved_pattern,
        pattern_source=pattern_source,
    )
    investigation = _detect_investigation(root, entries)
    profile_detection = _detect_profile(root)

    signals = [
        detection
        for detection in (eln, staging, investigation, profile_detection)
        if detection is not None
    ]
    if experiment_info["folders"]:
        experiment_detection: Optional[InputDetection] = _detect_experiments(root, experiment_info)
        # Materialized-ELN payload folders often match a broad experiment
        # pattern too; when the matched folders are exactly the staging
        # documents, report ``eln_staging`` instead of an ambiguous ``mixed``.
        if staging is not None:
            staging_folders = set(staging.counts.get("folders", []))
            matched = {path.name for path in experiment_info["folders"]}
            if matched and matched <= staging_folders:
                experiment_detection = None
        if experiment_detection is not None:
            signals.append(experiment_detection)

    if not signals:
        # Freshly unzipped exports often nest the real archive one level down
        # (``<selected>/<export>/manifest.txt`` + ``doc_*``).  Descend only when
        # exactly one child carries the ResearchSpace signature; anything
        # ambiguous stays ``unknown`` and is never converted silently.
        nested_root = find_researchspace_archive_root(root)
        if nested_root is not None and nested_root != root:
            nested_detection = _detect_researchspace_eln(nested_root, _safe_iterdir(nested_root))
            if nested_detection is not None:
                nested_detection.path = root
                nested_detection.counts["archive_root"] = str(nested_root)
                nested_detection.details.insert(
                    0, f"Archive root (one level down): {nested_root.name}"
                )
                nested_detection.warnings.append(
                    "The ResearchSpace export is nested one level down; the "
                    f"selected folder is not the archive root itself ({nested_root})."
                )
                return nested_detection

        unknown = InputDetection(
            path=root,
            kind="unknown",
            label="Unrecognised input",
            summary="not a recognised input folder; no known input format was found",
            details=[f"Top-level entries inspected: {len(entries)}"],
            counts={"top_level_entries": len(entries)},
            warnings=[
                "No ResearchSpace ELN, experiment-folder, investigation or profile "
                "signature was found."
            ],
        )
        if top_warning:
            unknown.warnings.append(top_warning)
        if pattern_warning:
            unknown.warnings.append(pattern_warning)
        return unknown

    if len(signals) > 1:
        labels = " + ".join(detection.label for detection in signals)
        details = [f"{detection.label}: {detection.summary}" for detection in signals]
        counts: Dict[str, Any] = {}
        for detection in signals:
            counts.update(detection.counts)
        warnings = ["Multiple input families were detected; the root is ambiguous."]
        if top_warning:
            warnings.append(top_warning)
        if pattern_warning:
            warnings.append(pattern_warning)
        return InputDetection(
            path=root,
            kind="mixed",
            label="Mixed input folder",
            summary=f"detected {labels}",
            details=details,
            counts=counts,
            warnings=warnings,
            recommended_action=(
                "Select either the experiment-folder root or the "
                "investigation/ELN/profile root explicitly."
            ),
        )

    detection = signals[0]
    if top_warning:
        detection.warnings.append(top_warning)
    if pattern_warning:
        detection.warnings.append(pattern_warning)
    return detection


def _empty_detection(root: Path) -> InputDetection:
    """Return the detection for a directory with no entries."""
    return InputDetection(
        path=root,
        kind="empty",
        label="Empty folder",
        summary="no files or subdirectories",
        details=["The folder contains no entries."],
        counts={"top_level_entries": 0},
        warnings=[],
        recommended_action="Select a folder that contains input data.",
    )
