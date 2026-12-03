"""Resolve a user-selected folder into a readable investigations/studies source.

The GUI lets users point the application at a folder that lives *outside* the
project tree.  A folder can be shaped in three useful ways:

``investigations_root``
    Like ``investigations/``: one sub-directory per investigation, each
    containing ``inv_<id>.json`` and a ``studies/`` directory.

``single_investigation``
    One investigation folder itself (contains ``inv_<id>.json`` and either a
    ``studies/`` directory or ``study_*/study.json`` directly).

``studies_folder``
    A folder holding ``study_*/study.json`` entries directly, with no
    investigation container.  The GUI exposes these under a synthetic
    in-memory investigation id — nothing is written to disk.

The module is deliberately GUI-free: it probes the filesystem and returns a
:class:`StudiesSourceInfo`, which
:func:`apply_studies_source` then feeds into a
:class:`utils.directory_manager.DirectoryManager`.  Invalid or empty folders
produce a non-valid result with a human message; callers keep their previous
valid source.

The QSettings key string is exported here so the GUI persists a single,
documented preference (``data/studies_root``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .validation import is_safe_id

#: QSettings key holding the user's selected studies/investigations folder.
#: An absent/empty value means "use the profile's default investigations root".
STUDIES_ROOT_SETTING = "data/studies_root"

KIND_DEFAULT = "default"
KIND_INVESTIGATIONS_ROOT = "investigations_root"
KIND_SINGLE_INVESTIGATION = "single_investigation"
KIND_STUDIES_FOLDER = "studies_folder"
KIND_INVALID = "invalid"

#: Fallback id for the synthetic investigation that groups a direct studies
#: folder.  Used when the folder name is not a safe identifier.
SYNTHETIC_INVESTIGATION_ID = "studies_local"

_VALID_KINDS = (
    KIND_DEFAULT,
    KIND_INVESTIGATIONS_ROOT,
    KIND_SINGLE_INVESTIGATION,
    KIND_STUDIES_FOLDER,
)


@dataclass(frozen=True)
class StudiesSourceInfo:
    """Probed description of a studies/investigations location.

    ``valid`` is the only decision callers need: an invalid probe carries a
    human ``message`` and must leave the previously active source untouched.
    """

    kind: str
    path: Path
    investigation_ids: Tuple[str, ...] = ()
    study_counts: Dict[str, int] = field(default_factory=dict)
    #: Explicit studies root for the single-investigation/studies-folder
    #: shapes (``<folder>/studies`` or the folder itself); ``None`` for an
    #: investigations root where each investigation owns a ``studies/`` dir.
    studies_root: Optional[Path] = None
    message: str = ""

    @property
    def valid(self) -> bool:
        """Whether the probe resolved to a usable source."""
        return self.kind in _VALID_KINDS

    @property
    def is_default(self) -> bool:
        """Whether this is the profile's default investigations root."""
        return self.kind == KIND_DEFAULT

    @property
    def total_studies(self) -> int:
        """Total number of studies across the resolved investigations."""
        return sum(self.study_counts.values())

    @property
    def synthetic_investigation_id(self) -> Optional[str]:
        """The synthetic investigation id for single/studies-folder shapes."""
        if self.kind in (KIND_SINGLE_INVESTIGATION, KIND_STUDIES_FOLDER):
            return self.investigation_ids[0] if self.investigation_ids else None
        return None


def _plural(count: int, singular: str, plural: Optional[str] = None) -> str:
    """Return ``"1 study"`` / ``"3 studies"`` (irregular plurals allowed)."""
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def _summary_message(investigation_ids, study_counts) -> str:
    """Concise ``"3 investigations · 12 studies found"`` summary."""
    return (
        f"{_plural(len(investigation_ids), 'investigation')} · "
        f"{_plural(sum(study_counts.values()), 'study', 'studies')} found"
    )


def _child_dirs(folder: Path) -> List[Path]:
    """Return the folder's child directories, name-sorted (never raises)."""
    try:
        return sorted((d for d in folder.iterdir() if d.is_dir()), key=lambda p: p.name.lower())
    except OSError:
        return []


def _study_dirs(studies_root: Path) -> List[Path]:
    """Return study directories under *studies_root* (all child dirs)."""
    return _child_dirs(studies_root)


def _investigation_json(folder: Path) -> Optional[Path]:
    """Return the investigation JSON inside *folder* (``<name>.json`` first)."""
    named = folder / f"{folder.name}.json"
    if named.is_file():
        return named
    matches = sorted(folder.glob("inv_*.json"))
    return matches[0] if matches else None


def looks_like_investigation(folder: Path) -> bool:
    """Whether *folder* structurally looks like an investigation directory."""
    if not folder.is_dir():
        return False
    return _investigation_json(folder) is not None


def _synthetic_id(folder: Path) -> str:
    """Return a safe investigation id for a studies-only folder."""
    name = folder.name
    if name and is_safe_id(name):
        return name
    return SYNTHETIC_INVESTIGATION_ID


def _default_root(default_root: Optional[Path]) -> Path:
    """Resolve the default investigations root (profile/DirectoryManager)."""
    if default_root is not None:
        return Path(default_root)
    try:
        # Lazy import keeps this module free of a hard DirectoryManager
        # dependency (and avoids an import cycle: DirectoryManager imports
        # the kind constants from here).
        from .directory_manager import DirectoryManager

        return DirectoryManager().get_default_investigations_root()
    except Exception:  # pragma: no cover - defensive fallback
        return Path(__file__).resolve().parent.parent / "investigations"


def _default_info(default_root: Optional[Path]) -> StudiesSourceInfo:
    """Build the ``default`` source description for the profile root."""
    root = _default_root(default_root)
    investigation_ids = tuple(d.name for d in _child_dirs(root))
    study_counts = {
        inv_id: len(_study_dirs(root / inv_id / "studies")) for inv_id in investigation_ids
    }
    summary = _summary_message(investigation_ids, study_counts)
    return StudiesSourceInfo(
        kind=KIND_DEFAULT,
        path=root,
        investigation_ids=investigation_ids,
        study_counts=study_counts,
        message=f"Using the default investigations root · {summary}",
    )


def probe_studies_source(
    value: Optional[object], *, default_root: Optional[Path] = None
) -> StudiesSourceInfo:
    """Probe *value* (a folder path, or ``None`` for the default root).

    Never raises: a missing/non-directory/empty/unrecognised folder returns a
    non-valid :class:`StudiesSourceInfo` whose ``message`` explains why.
    Paths are expanded (``~``) and resolved, so an absolute folder anywhere on
    the machine works — no project-relative assumptions are made.
    """
    text = str(value).strip() if value is not None else ""
    if not text:
        return _default_info(default_root)

    try:
        folder = Path(text).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return StudiesSourceInfo(
            kind=KIND_INVALID,
            path=Path(text),
            message=f"Invalid folder path: {text}",
        )

    if not folder.exists():
        return StudiesSourceInfo(
            kind=KIND_INVALID,
            path=folder,
            message=f"Folder not found: {folder}",
        )
    if not folder.is_dir():
        return StudiesSourceInfo(
            kind=KIND_INVALID,
            path=folder,
            message=f"Not a folder: {folder}",
        )

    children = _child_dirs(folder)

    # 1) investigations root: at least one child that looks like an investigation.
    investigations = [d for d in children if looks_like_investigation(d)]
    if investigations:
        ids = tuple(d.name for d in investigations)
        counts = {d.name: len(_study_dirs(d / "studies")) for d in investigations}
        return StudiesSourceInfo(
            kind=KIND_INVESTIGATIONS_ROOT,
            path=folder,
            investigation_ids=ids,
            study_counts=counts,
            message=_summary_message(ids, counts),
        )

    # 2) a single investigation folder (its own inv_*.json at the top level).
    if looks_like_investigation(folder):
        inv_json = _investigation_json(folder)
        inv_id = inv_json.stem if inv_json is not None else _synthetic_id(folder)
        if not is_safe_id(inv_id):
            inv_id = _synthetic_id(folder)
        studies_root = folder / "studies"
        if not studies_root.is_dir():
            studies_root = folder
        study_dirs = _study_dirs(studies_root)
        ids = (inv_id,)
        counts = {inv_id: len(study_dirs)}
        return StudiesSourceInfo(
            kind=KIND_SINGLE_INVESTIGATION,
            path=folder,
            investigation_ids=ids,
            study_counts=counts,
            studies_root=studies_root,
            message=_summary_message(ids, counts),
        )

    # 3) a direct studies folder: study_*/study.json (or any */*.study.json).
    study_dirs = [d for d in children if (d / "study.json").is_file()]
    if study_dirs:
        inv_id = _synthetic_id(folder)
        ids = (inv_id,)
        counts = {inv_id: len(study_dirs)}
        return StudiesSourceInfo(
            kind=KIND_STUDIES_FOLDER,
            path=folder,
            investigation_ids=ids,
            study_counts=counts,
            studies_root=folder,
            message=_summary_message(ids, counts),
        )

    # 4) invalid: nothing recognisable.
    return StudiesSourceInfo(
        kind=KIND_INVALID,
        path=folder,
        message="No investigations or studies found in this folder",
    )


def apply_studies_source(dm, info: StudiesSourceInfo) -> bool:
    """Apply a valid probe to *dm*; return whether anything changed.

    An invalid probe is a no-op so the caller keeps its previous source.
    """
    if not info.valid:
        return False
    if info.kind == KIND_DEFAULT:
        dm.clear_studies_source()
        return True
    dm.set_studies_source(
        kind=info.kind,
        root=info.path,
        investigation_ids=list(info.investigation_ids),
        synthetic_investigation_id=info.synthetic_investigation_id,
        studies_root=info.studies_root,
    )
    return True
