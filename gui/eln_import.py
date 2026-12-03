"""Qt-free ELN archive preparation used by the batch dialog's one-step flow.

A ResearchSpace ELN export is not a data root: it must be materialized into a
staging tree of payload folders plus ``.eln.json`` sidecars before the 7-stage
batch pipeline can consume it.  This module owns the *convenience* layer the
GUI needs — user-writable staging defaults, nested-archive-root resolution,
collision-safe staging paths and a single reusable entry point:

``prepare_eln_archive(...)`` returns::

    {
        "already_staged": bool,      # True when the selection was `eln_staging`
        "selected_root": str,        # the path the user selected
        "archive_root": str,         # the actual ResearchSpace export root
        "staging_root": str,         # materialized tree (or the staging input)
        "folders": [str, ...],       # exact folder names to convert
        "counts": {...},             # archive inventory
        "written": [...],            # per-document materialization summary
        "skipped": [...],            # empty records skipped (unless included)
        "index_path": str | None,    # frozen index JSON, when written
        "warnings": [str, ...],      # parse/nesting/attachment warnings
        "staging_notes": [str, ...], # collision/redirect notes
    }

The function deliberately imports no PyQt6: it is usable from a worker thread,
from tests and from headless tooling.  All domain vocabulary (condition mining,
folder/study naming, schema ids) still comes from the active profile through
:func:`utils.batch.eln_archive.load_archive`; with no profile the neutral
defaults apply.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from utils.batch.eln_archive import load_archive, materialize, write_index
from utils.input_detection import (
    STAGING_SIDECAR_SUFFIX,
    detect_input,
    find_researchspace_archive_root,
)

__all__ = [
    "ElnImportError",
    "default_staging_parent",
    "default_staging_path",
    "prepare_eln_archive",
    "resolve_eln_plugins",
    "staged_folder_names",
]

#: Application directory used under the platform's user-writable data root.
APP_DIR_NAME = "ISA-JSON Data Steward"

#: Characters kept in a staging folder stem (everything else collapses to ``_``).
_STEM_BAD_RE = re.compile(r"[^0-9A-Za-z._-]+")


class ElnImportError(RuntimeError):
    """Raised when an ELN archive cannot be prepared for conversion.

    The message is user-facing: it names the offending path and the concrete
    remedy so the dialog can display it verbatim without a traceback.
    """


# ---------------------------------------------------------------------------
# Staging defaults
# ---------------------------------------------------------------------------


def default_staging_parent(app_name: str = APP_DIR_NAME) -> Path:
    """Return a user-writable directory for generated staging trees.

    ``%LOCALAPPDATA%`` on Windows, ``$XDG_DATA_HOME`` (or
    ``~/.local/share``) elsewhere; never the repository or the selected
    archive, so an import never writes inside the user's export.
    """
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / app_name
        return Path.home() / "AppData" / "Local" / app_name

    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data_home) if xdg_data_home else Path.home() / ".local" / "share"
    return base / app_name


def _sanitize_stem(name: str) -> str:
    """Return a filesystem-safe stem for a staging directory name."""
    stem = _STEM_BAD_RE.sub("_", (name or "").strip())
    stem = re.sub(r"_+", "_", stem).strip("._-")
    return stem[:80].rstrip("._-") or "eln-archive"


def default_staging_path(
    archive_path: "str | Path",
    parent: "str | Path | None" = None,
    timestamp: Optional[str] = None,
) -> Path:
    """Return ``<parent>/staging/<archive-stem>-<YYYYmmdd-HHMMSS>``.

    The timestamp keeps repeated runs from colliding; the caller
    (:func:`prepare_eln_archive`) additionally suffixes an existing path
    rather than overwriting it.
    """
    root = Path(archive_path)
    stamp = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    base = Path(parent) if parent is not None else default_staging_parent()
    return base / "staging" / f"{_sanitize_stem(root.stem)}-{stamp}"


def _unique_staging_dir(target: Path, notes: List[str]) -> Path:
    """Return *target* or the first free ``<target>-N`` sibling.

    An existing **empty** directory is reused.  An existing non-empty
    directory is never overwritten: the next free suffixed sibling is used and
    a note explains the redirect so the user is told rather than surprised.
    """
    if not target.exists():
        return target
    try:
        if target.is_dir() and not any(target.iterdir()):
            return target
    except OSError:
        pass

    suffix = 2
    while True:
        candidate = target.with_name(f"{target.name}-{suffix}")
        if not candidate.exists():
            notes.append(
                f"Staging folder already exists and was not overwritten: {target}. "
                f"Using {candidate.name} instead."
            )
            return candidate
        suffix += 1


def _ensure_outside(target: Path, archive_root: Path) -> None:
    """Raise when *target* would write inside the selected archive."""
    try:
        target_resolved = target.resolve()
        archive_resolved = archive_root.resolve()
    except OSError:
        return
    if target_resolved == archive_resolved:
        raise ElnImportError(
            "The staging folder must be different from the selected archive: "
            f"{target}"
        )
    try:
        target_resolved.relative_to(archive_resolved)
    except ValueError:
        return
    raise ElnImportError(
        "The staging folder must be outside the selected archive so the export "
        f"is never modified. Choose another location (selected archive: {archive_root})."
    )


# ---------------------------------------------------------------------------
# Staging inspection
# ---------------------------------------------------------------------------


def staged_folder_names(staging_root: "str | Path") -> List[str]:
    """Return the payload folder names of an existing materialized staging tree.

    A folder qualifies when it is a top-level directory with a sibling
    ``<folder>.eln.json`` sidecar (the contract written by
    :func:`utils.batch.eln_archive.materialize`).
    """
    root = Path(staging_root)
    names: List[str] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return names
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        if (root / f"{entry.name}{STAGING_SIDECAR_SUFFIX}").is_file():
            names.append(entry.name)
    return names


# ---------------------------------------------------------------------------
# Warning capture
# ---------------------------------------------------------------------------


class _WarningCollector(logging.Handler):
    """Collect WARNING+ messages from the ELN modules for the caller."""

    def __init__(self, sink: List[str]):
        super().__init__(level=logging.WARNING)
        self._sink = sink
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:  # noqa: D102
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return
        if message:
            self._sink.append(message)


# ---------------------------------------------------------------------------
# Plugin resolution
# ---------------------------------------------------------------------------


def resolve_eln_plugins(profile: Any = None) -> tuple[Any, Any, List[str]]:
    """Resolve the active profile's ELN parser/conditions with their warnings.

    Returns ``(parser, conditions, warnings)``.  When a profile declares an
    ELN plugin that is missing or fails to load, :class:`ProfileLoader` logs a
    warning and falls back to the neutral implementation; this helper captures
    that warning so the GUI can show *why* neutral behaviour is active instead
    of silently degrading.
    """
    warnings: List[str] = []
    collector = _WarningCollector(warnings)
    config_logger = logging.getLogger("utils.config_loader")
    config_logger.addHandler(collector)
    try:
        if profile is None:
            from utils.config_loader import get_profile

            profile = get_profile()
        return profile.get_eln_parser(), profile.get_eln_conditions(), warnings
    except Exception as exc:  # noqa: BLE001 - neutral fallback is always valid
        from utils.batch.eln_defaults import NeutralElnConditions, NeutralElnParser

        warnings.append(f"ELN profile plugins unavailable, using neutral defaults: {exc}")
        return NeutralElnParser(), NeutralElnConditions(), warnings
    finally:
        config_logger.removeHandler(collector)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def prepare_eln_archive(
    archive_path: "str | Path",
    staging_parent: "str | Path | None" = None,
    *,
    profile: Any = None,
    parser: Any = None,
    conditions: Any = None,
    include_empty: bool = False,
    only: Optional[Sequence[str]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    staging_path: "str | Path | None" = None,
    timestamp: Optional[str] = None,
    write_index_file: bool = True,
) -> Dict[str, Any]:
    """Materialize *archive_path* into a staging tree ready for batch conversion.

    Args:
        archive_path: The path the user selected.  It may be the archive root
            itself or a folder whose single child is the archive root (a
            freshly unzipped export).
        staging_parent: Parent directory for the auto-generated staging path
            (default: :func:`default_staging_parent`).
        profile: Active profile loader (optional).  *parser*/*conditions*
            override its ELN plugins; both are resolved on the caller's main
            thread when the GUI wants to keep the worker thread profile-free.
        include_empty: Also materialize records with no narrative,
            attachments or images.
        only: Optional RSpace doc-id selection.
        progress: Optional ``progress(done, total)`` callback for the
            materialization phase.
        staging_path: Explicit staging folder (the dialog's editable field).
            When omitted, a timestamped path under *staging_parent* is used.
        timestamp: Optional fixed timestamp for deterministic tests.
        write_index_file: Write ``<staging>/eln_index.json`` (default True).

    Returns:
        The dictionary described in the module docstring.

    Raises:
        ElnImportError: For an unreadable/unknown selection, an empty archive,
            a staging path inside the archive, a materialization failure, or
            zero staged folders — always with a user-facing message.
    """
    selected = Path(archive_path).expanduser()
    try:
        if not selected.exists():
            raise ElnImportError(f"ELN archive not found: {selected}")
        if not selected.is_dir():
            raise ElnImportError(f"ELN archive is not a folder: {selected}")
    except OSError as exc:
        raise ElnImportError(f"Could not read the selected folder {selected}: {exc}") from exc

    detection = detect_input(selected, profile=profile)

    # Resolve the ELN plugins once (profile-aware conditions/naming).  The GUI
    # passes them in already resolved on the main thread; direct API callers
    # get the same behaviour here, with plugin-load warnings surfaced.
    warnings: List[str] = []
    if parser is None and conditions is None:
        parser, conditions, plugin_warnings = resolve_eln_plugins(profile)
        warnings.extend(plugin_warnings)

    # Already-materialized staging: no re-materialization, just its folders.
    if detection.kind == "eln_staging":
        folders = staged_folder_names(selected)
        if not folders:
            raise ElnImportError(
                "Materialized ELN staging was detected but contains no payload "
                f"folders with sidecars: {selected}"
            )
        return {
            "ok": True,
            "already_staged": True,
            "selected_root": str(selected),
            "archive_root": str(selected),
            "staging_root": str(selected),
            "folders": folders,
            "counts": dict(detection.counts),
            "written": [],
            "skipped": [],
            "index_path": None,
            "warnings": list(dict.fromkeys(list(detection.warnings) + warnings)),
            "staging_notes": [],
        }

    archive_root = find_researchspace_archive_root(selected)
    if archive_root is None:
        # Prefer the detector's observation (it may be a valid ELN folder with
        # malformed records) before declaring the selection unrecognised.
        if detection.kind != "researchspace_eln":
            raise ElnImportError(
                "The selected folder is not a ResearchSpace ELN archive "
                f"(detected: {detection.kind}). Select the unzipped export "
                "folder (containing manifest.txt and doc_* folders)."
            )
        archive_root = Path(detection.counts.get("archive_root") or selected)

    if archive_root != selected:
        warnings.append(
            "The ResearchSpace export is nested one level down; using the "
            f"archive root {archive_root} (selected folder: {selected})."
        )

    staging_notes: List[str] = []
    if staging_path is not None and str(staging_path).strip():
        target = Path(staging_path).expanduser()
    else:
        target = default_staging_path(archive_root, parent=staging_parent, timestamp=timestamp)
    target = _unique_staging_dir(target, staging_notes)
    _ensure_outside(target, archive_root)

    collectors = [_WarningCollector(warnings)]
    eln_logger = logging.getLogger("utils.batch.eln_archive")
    parser_logger = logging.getLogger("utils.batch.eln_parser")
    for logger in (eln_logger, parser_logger):
        logger.addHandler(collectors[0])
    try:
        try:
            archive = load_archive(
                archive_root,
                profile=profile,
                parser=parser,
                conditions=conditions,
            )
        except (FileNotFoundError, ImportError) as exc:
            raise ElnImportError(
                f"Could not load the ELN archive {archive_root}: {exc}"
            ) from exc

        if not archive.documents:
            raise ElnImportError(
                "No ELN records were found in "
                f"{archive_root}. Check that the selection is the unzipped "
                "ResearchSpace export (manifest.txt plus doc_* record folders) "
                f"and that its XML files are readable. Staging path: {target}"
            )

        try:
            summary = materialize(
                archive,
                target,
                only=only,
                include_empty=include_empty,
                progress=progress,
            )
        except OSError as exc:
            raise ElnImportError(
                f"Could not materialize the ELN archive into {target}: {exc}. "
                "Check that the staging location is writable and that the "
                "archive's attachments are readable."
            ) from exc

        folders = list(summary.get("folders") or [])
        if not folders:
            reason = (
                "all records were empty (enable 'Include empty records' to keep them)"
                if summary.get("skipped")
                else "no records matched the selection"
            )
            raise ElnImportError(
                f"No ELN records were materialized into {target}: {reason}. "
                "Staging path: "
                f"{target}"
            )

        index_path: Optional[Path] = None
        if write_index_file:
            index_path = write_index(archive, target / "eln_index.json")
    finally:
        for logger in (eln_logger, parser_logger):
            logger.removeHandler(collectors[0])

    return {
        "ok": True,
        "already_staged": False,
        "selected_root": str(selected),
        "archive_root": str(archive_root),
        "staging_root": str(target),
        "folders": folders,
        "counts": dict(summary.get("counts") or {}),
        "written": list(summary.get("written") or []),
        "skipped": list(summary.get("skipped") or []),
        "index_path": str(index_path) if index_path is not None else None,
        "warnings": list(dict.fromkeys(warnings)),
        "staging_notes": staging_notes,
    }
