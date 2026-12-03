"""
Folder Scanner for discovering experiment folders.

This module scans a data root directory to discover experiment folders
(matching the configured ``experiment_folder`` pattern) and extract basic
metadata.

The subdirectory-structure analysis (timepoints, processing states, assay
sub-plates) resolves its pattern sets from the active profile's
``experiment_patterns`` configuration, falling back to built-in defaults
when a profile omits them — keeping the scanner usable with minimal
profiles while remaining fully profile-driven.
"""

import difflib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.config_loader import get_profile

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _matches_profile_type_keywords(type_name: str, name_lower: str) -> bool:
    """Whether *name_lower* contains any profile keyword for *type_name*.

    The keyword list comes from the active profile's ``experiment_patterns``
    (``type_keywords``), so domain-specific spellings are profile-driven
    rather than hard-coded here.  Falls back to the type name itself when the
    profile provides no keywords.
    """
    try:
        keywords = get_profile().get_experiment_keywords(type_name)
    except Exception:  # pragma: no cover - defensive
        keywords = [type_name]
    return any(keyword and keyword.lower() in name_lower for keyword in keywords)


@dataclass
class FileInventory:
    """Inventory of files in an experiment folder."""

    czi_files: List[str] = field(default_factory=list)
    tiff_files: List[str] = field(default_factory=list)
    tiff_metadata_files: List[str] = field(default_factory=list)
    fcs_files: List[str] = field(default_factory=list)
    wsp_files: List[str] = field(default_factory=list)
    xlsx_files: List[str] = field(default_factory=list)
    xml_files: List[str] = field(default_factory=list)
    png_files: List[str] = field(default_factory=list)
    jpg_files: List[str] = field(default_factory=list)
    # GAP-6: dedicated categories for slide-scanner / Leica / GraphPad files
    # (previously lumped into ``other_files``).
    lif_files: List[str] = field(default_factory=list)
    lifext_files: List[str] = field(default_factory=list)
    pzfx_files: List[str] = field(default_factory=list)
    ndpi_files: List[str] = field(default_factory=list)
    other_files: List[str] = field(default_factory=list)

    def get_all_files(self) -> List[str]:
        """Get all files in the inventory."""
        return (
            self.czi_files
            + self.tiff_files
            + self.tiff_metadata_files
            + self.fcs_files
            + self.wsp_files
            + self.xlsx_files
            + self.xml_files
            + self.png_files
            + self.jpg_files
            + self.lif_files
            + self.lifext_files
            + self.pzfx_files
            + self.ndpi_files
            + self.other_files
        )

    def get_file_count(self) -> int:
        """Get total number of files."""
        return len(self.get_all_files())


@dataclass
class SubdirectoryHints:
    """Automatically detected subdirectory structure hints.

    Captures patterns found in experiment folder subdirectories that encode
    experimental metadata (timepoints, processing states, assay types).
    """

    # Timepoint directories: D0, D1, Day1, Day2, T0, T1, etc.
    timepoint_dirs: Dict[str, str] = field(default_factory=dict)
    # e.g., {"D0": "Day 0", "D1": "Day 1"}

    # Processing state directories: filtriert, unfiltriert, filtered, raw, etc.
    processing_dirs: Dict[str, str] = field(default_factory=dict)
    # e.g., {"filtriert": "filtered", "unfiltriert": "unfiltered"}

    # Assay-type directories: FACS/, Microscopy/, ELISA/, Calcein/, DAPI/
    assay_dirs: Dict[str, str] = field(default_factory=dict)
    # e.g., {"FACS": "facs", "Calcein": "calcein"}

    # All immediate subdirectory names (for config-driven matching)
    immediate_subdirs: List[str] = field(default_factory=list)

    # Files grouped by their immediate parent subdirectory
    files_by_subdir: Dict[str, List[str]] = field(default_factory=dict)
    # e.g., {"D0": ["file1.fcs", "file2.fcs"], "D1": ["file3.fcs"]}

    # Whether any meaningful subdirectory structure was detected
    has_structure: bool = False


@dataclass
class FolderMetadata:
    """Metadata extracted from experiment folder."""

    experiment_id: str
    experiment_name: str
    folder_path: str
    created_date: Optional[str] = None
    modified_date: Optional[str] = None
    file_count: int = 0
    file_inventory: Optional[FileInventory] = None
    subdirectory_hints: Optional[SubdirectoryHints] = None
    raw_metadata: Dict[str, Any] = field(default_factory=dict)


class FolderSelectionError(ValueError):
    """Raised when a folder-selection spec does not match any experiment folder.

    Attributes:
        unknown: The specs that could not be resolved.
        suggestions: Closest candidate folder names per unknown spec.
    """

    def __init__(self, unknown: List[str], suggestions: Dict[str, List[str]]):
        self.unknown = list(unknown)
        self.suggestions = {name: list(cands) for name, cands in suggestions.items()}
        super().__init__(
            "Unknown experiment folder(s): "
            + ", ".join(self.unknown)
            + (
                " (closest matches: "
                + ", ".join(c for cands in self.suggestions.values() for c in cands)
                + ")"
                if any(self.suggestions.values())
                else ""
            )
        )


def resolve_folder_selection(
    data_root,
    experiment_pattern,
    folder_names: Optional[List[str]] = None,
    exclude_folder_names: Optional[List[str]] = None,
) -> tuple[list[Path], list[str], dict[str, list[str]]]:
    """Resolve folder-selection specs to concrete candidate directories.

    Matching semantics (GAP-3):

    * Case-INSENSITIVE throughout.
    * A spec is either an *exact folder name* (spaces/umlauts preserved,
      e.g. ``E9_ Explant_Calcein_Sora 5 und 50``) or an *E-number*
      (``^E\\d+$``, e.g. ``E105``) matched against the pattern's capture
      group.
    * ``folder_names`` selects; ``exclude_folder_names`` removes from the
      selection.  Unknown *inclusion* specs are reported (with closest-match
      suggestions via :func:`difflib.get_close_matches`, cutoff 0.6, n=3);
      unknown exclusion specs are logged and ignored.
    * Both arguments ``None`` → all candidates (current behavior).

    Args:
        data_root: Directory containing the experiment folders.
        experiment_pattern: Compiled ``re.Pattern`` or pattern string
            (compiled case-insensitively) identifying experiment folders.
        folder_names: Inclusion specs (see above).
        exclude_folder_names: Exclusion specs (see above).

    Returns:
        Tuple of (selected directories in candidate order, unknown specs,
        suggestions per unknown spec).
    """
    root = Path(data_root)
    pattern = (
        experiment_pattern
        if isinstance(experiment_pattern, re.Pattern)
        else re.compile(experiment_pattern, re.IGNORECASE)
    )

    candidates: list[Path] = []
    if root.exists() and root.is_dir():
        candidates = [p for p in sorted(root.iterdir()) if p.is_dir() and pattern.match(p.name)]

    by_name: dict[str, Path] = {p.name.lower(): p for p in candidates}
    by_num: dict[str, Path] = {}
    if pattern.groups:
        for p in candidates:
            m = pattern.match(p.name)
            if m is not None and m.group(1) is not None:
                by_num.setdefault(m.group(1), p)
    by_num_lower: dict[str, Path] = {num.lower(): p for num, p in by_num.items()}

    def _match(spec: str) -> Optional[Path]:
        spec = spec.strip()
        key = spec.lower()
        if key in by_name:
            return by_name[key]
        # Generic capture-group id: ``E105`` for the default ``^E(\\d+)``
        # pattern, but also profile overrides such as ``PRJ81930`` for
        # ``^(PRJ\\d+)`` (a materialized ELN record folder).  The group value
        # is matched case-insensitively so a lower-case id spec still works.
        if key in by_num_lower:
            return by_num_lower[key]
        num = re.match(r"^[Ee](\d+)$", spec)
        if num and num.group(1) in by_num:
            return by_num[num.group(1)]
        return None

    specs = [s for s in (folder_names or []) if s and s.strip()]
    excluded = [s for s in (exclude_folder_names or []) if s and s.strip()]

    if not specs and not excluded:
        return candidates, [], {}

    excluded_dirs = set()
    for spec in excluded:
        hit = _match(spec)
        if hit is not None:
            excluded_dirs.add(hit)
        else:
            logger.warning("Exclusion spec matched no experiment folder: %s", spec)

    selected_names = set()
    unknown: list[str] = []
    suggestions: dict[str, list[str]] = {}
    for spec in specs:
        hit = _match(spec)
        if hit is not None:
            selected_names.add(hit.name)
        else:
            unknown.append(spec)
            suggestions[spec] = difflib.get_close_matches(spec, list(by_name), n=3, cutoff=0.6)

    if not specs:
        # Exclusions only: keep everything else.
        return [p for p in candidates if p not in excluded_dirs], [], {}

    return (
        [p for p in candidates if p.name in selected_names and p not in excluded_dirs],
        unknown,
        suggestions,
    )


def resolve_explicit_folders(data_root, folder_names: List[str]) -> List[Path]:
    """Resolve *folder_names* to exact directories, bypassing the pattern.

    This is the explicit-folder path used by callers that already know the
    concrete folder names (the ELN importer materializes deterministic
    ``<docId>_<slug>`` folders, so guessing an ``--experiment-pattern`` is
    unnecessary).  Matching is case-insensitive and independent of the
    configured experiment pattern.

    Args:
        data_root: Directory containing the folders.
        folder_names: Exact folder names to select.

    Returns:
        The selected directories in the caller's spec order (deduplicated).

    Raises:
        FolderSelectionError: When any spec matches no directory (with
            closest-match suggestions).
    """
    root = Path(data_root)
    specs = [str(name).strip() for name in (folder_names or []) if str(name).strip()]
    if not specs:
        return []
    if not root.exists() or not root.is_dir():
        raise FolderSelectionError(specs, {})

    by_name = {p.name.lower(): p for p in sorted(root.iterdir()) if p.is_dir()}
    selected: List[Path] = []
    unknown: List[str] = []
    suggestions: dict[str, list[str]] = {}
    for spec in specs:
        hit = by_name.get(spec.lower())
        if hit is None:
            unknown.append(spec)
            suggestions[spec] = difflib.get_close_matches(
                spec.lower(), list(by_name), n=3, cutoff=0.6
            )
        elif hit not in selected:
            selected.append(hit)
    if unknown:
        raise FolderSelectionError(unknown, suggestions)
    return selected


class FolderScanner:
    """Scanner for discovering experiment folders."""

    def __init__(self, data_root: str, experiment_pattern: Optional[str] = None):
        """
        Initialize the folder scanner.

        Args:
            data_root: Root directory containing experiment folders
            experiment_pattern: Optional experiment-folder name pattern that
                overrides the profile's ``experiment_folder.pattern`` (used by
                tests to prove configurability).  When omitted, the pattern is
                read from the active profile (neutral default ``^E(\\d+)``).
        """
        self.data_root = Path(data_root)
        self.logger = logging.getLogger(__name__)
        if experiment_pattern:
            try:
                self._pattern = re.compile(experiment_pattern, re.IGNORECASE)
                self._group = self._pattern.groups and 1 or 0
            except re.error:
                self._pattern = re.compile(r"^E(\d+)", re.IGNORECASE)
                self._group = 1
        else:
            self._pattern, self._group = get_profile().get_experiment_folder_pattern()

    def scan_experiments(
        self,
        folder_names: Optional[List[str]] = None,
        exclude_folder_names: Optional[List[str]] = None,
        explicit_folders: Optional[List[str]] = None,
    ) -> List[FolderMetadata]:
        """
        Scan for experiment folders in the data root.

        Args:
            folder_names: Optional selection of folders to include (GAP-3).
                Each spec is an exact folder name (case-insensitive) or an
                E-number (``E105``) matched against the experiment id.
                ``None`` = include all candidates (current behavior).
            exclude_folder_names: Optional folders to exclude (same matching
                rules); removed from the selection.
            explicit_folders: Optional exact folder names that bypass the
                experiment pattern entirely (used for materialized ELN
                staging, whose ``<docId>_<slug>`` names often do not match the
                profile/default pattern).  Takes precedence over
                *folder_names*.

        Returns:
            List of folder metadata for each experiment

        Raises:
            FolderSelectionError: When any selection spec matches no
                folder (with closest-match suggestions).
        """
        experiments: List[FolderMetadata] = []

        if not self.data_root.exists():
            self.logger.error(f"Data root does not exist: {self.data_root}")
            return experiments

        explicit_dirs: Optional[set[Path]] = None
        if explicit_folders:
            explicit_dirs = set(resolve_explicit_folders(self.data_root, explicit_folders))
            selected_dirs_set: Optional[set[Path]] = None
        elif folder_names or exclude_folder_names:
            selected_dirs, unknown, suggestions = resolve_folder_selection(
                self.data_root,
                self._pattern,
                folder_names=folder_names,
                exclude_folder_names=exclude_folder_names,
            )
            for name in unknown:
                self.logger.error(
                    "Unknown experiment folder: %s (closest matches: %s)",
                    name,
                    ", ".join(suggestions.get(name, [])) or "none",
                )
            if unknown:
                raise FolderSelectionError(unknown, suggestions)
            selected_dirs_set = {p for p in selected_dirs}
        else:
            selected_dirs_set = None  # None = scan everything (legacy behavior)

        # Scan for experiment folders matching the configured pattern, unless
        # the caller supplied explicit folder names (which bypass it).
        for item in self.data_root.iterdir():
            if item.is_dir():
                if explicit_dirs is not None:
                    if item not in explicit_dirs:
                        continue
                else:
                    # Check if folder name matches the configured experiment pattern.
                    if not self._pattern.match(item.name):
                        continue
                    if selected_dirs_set is not None and item not in selected_dirs_set:
                        continue
                metadata = self._extract_folder_metadata(item)
                if metadata:
                    experiments.append(metadata)
                    self.logger.info(
                        f"Found experiment: {metadata.experiment_id} - {metadata.experiment_name}"  # noqa: E501
                    )

        self.logger.info(f"Total experiments found: {len(experiments)}")
        return experiments

    def _extract_folder_metadata(self, folder_path: Path) -> Optional[FolderMetadata]:
        """
        Extract metadata from an experiment folder.

        Args:
            folder_path: Path to the experiment folder

        Returns:
            FolderMetadata object
        """
        try:
            # Extract experiment ID and name from folder name
            experiment_id, experiment_name = self._parse_folder_name(folder_path.name)

            # Get file timestamps
            stat_info = folder_path.stat()
            created_date = datetime.fromtimestamp(stat_info.st_ctime).isoformat()
            modified_date = datetime.fromtimestamp(stat_info.st_mtime).isoformat()

            # Build file inventory
            file_inventory = self._build_file_inventory(folder_path)

            # Analyze subdirectory structure for experimental metadata hints
            subdirectory_hints = self._analyze_subdirectory_structure(folder_path)

            metadata = FolderMetadata(
                experiment_id=experiment_id,
                experiment_name=experiment_name,
                folder_path=str(folder_path),
                created_date=created_date,
                modified_date=modified_date,
                file_count=file_inventory.get_file_count(),
                file_inventory=file_inventory,
                subdirectory_hints=subdirectory_hints,
            )

            return metadata

        except Exception as e:
            self.logger.error(f"Error extracting metadata from {folder_path}: {e}")
            return None

    def _parse_folder_name(self, folder_name: str) -> tuple[str, str]:
        """
        Parse experiment ID and name from folder name.

        Args:
            folder_name: Name of the folder

        Returns:
            Tuple of (experiment_id, experiment_name)
        """
        # Extract experiment ID using the configured experiment-folder pattern.
        # The *full* matched leading token (e.g. "E1", "EXP01") is kept as the
        # human-readable experiment id; the capture group (e.g. "1") remains
        # available to callers that want the bare number.
        match = self._pattern.match(folder_name)
        if match:
            experiment_id = match.group(0)
            experiment_name = folder_name
        else:
            experiment_id = folder_name
            experiment_name = folder_name

        return experiment_id, experiment_name

    def _build_file_inventory(self, folder_path: Path) -> FileInventory:
        """
        Build inventory of files in a folder.

        Args:
            folder_path: Path to the folder

        Returns:
            FileInventory object
        """
        inventory = FileInventory()

        for item in folder_path.rglob("*"):
            if item.is_file():
                # Excel temporary/lock files (``~$...``) are not data (Fix 7):
                # they exist while a workbook is open and must not be
                # enumerated as data files (e.g. ``~$Auswertung Endotoxin.xlsx``).
                if item.name.startswith("~$"):
                    continue
                suffix = item.suffix.lower()
                relative_path = str(item.relative_to(folder_path))

                if suffix == ".czi":
                    inventory.czi_files.append(relative_path)
                elif suffix == ".tiff" or suffix == ".tif":
                    inventory.tiff_files.append(relative_path)
                elif suffix == ".xml":
                    # Check if it's a TIFF metadata file
                    if "tiff_metadata" in item.name:
                        inventory.tiff_metadata_files.append(relative_path)
                    else:
                        inventory.xml_files.append(relative_path)
                elif suffix == ".fcs":
                    inventory.fcs_files.append(relative_path)
                elif suffix == ".wsp":
                    inventory.wsp_files.append(relative_path)
                elif suffix == ".xlsx" or suffix == ".xls":
                    inventory.xlsx_files.append(relative_path)
                elif suffix == ".png":
                    inventory.png_files.append(relative_path)
                elif suffix == ".jpg" or suffix == ".jpeg":
                    inventory.jpg_files.append(relative_path)
                elif suffix == ".lif":
                    inventory.lif_files.append(relative_path)
                elif suffix in (".lifext", ".xlef", ".lof", ".xlif", ".xsl"):
                    inventory.lifext_files.append(relative_path)
                elif suffix == ".pzfx":
                    inventory.pzfx_files.append(relative_path)
                elif suffix == ".ndpi":
                    inventory.ndpi_files.append(relative_path)
                else:
                    inventory.other_files.append(relative_path)

        return inventory

    def _analyze_subdirectory_structure(self, folder_path: Path) -> SubdirectoryHints:
        """Analyze subdirectory structure for experimental metadata hints.

        Automatically detects:
        1. Timepoint dirs: D0, D1, Day1, Day2, T0, T1, Week1, etc.
        2. Processing state dirs: filtriert, unfiltriert, filtered, unfiltered, raw, processed
        3. Assay dirs: FACS/, Microscopy/, ELISA/, Calcein/, DAPI/
        4. German lab conventions: Filtriert vorher, unfiltriert, genommen

        Args:
            folder_path: Path to the experiment folder

        Returns:
            SubdirectoryHints with detected patterns
        """
        hints = SubdirectoryHints()

        if not folder_path.exists() or not folder_path.is_dir():
            return hints

        # Resolve pattern sets from the active profile (built-in defaults
        # apply when a profile omits a section).
        profile = get_profile()
        prefix_map = profile.get_subdirectory_timepoint_prefixes() or {
            "D": "Day",
            "T": "Time",
            "W": "Week",
        }
        processing_map = [
            (entry["pattern"], entry["state"])
            for entry in profile.get_subdirectory_processing_states()
        ] or [
            ("unfiltriert", "unfiltered"),
            ("unfiltered", "unfiltered"),
            ("filtriert", "filtered"),
            ("filtered", "filtered"),
            ("processed", "processed"),
            ("bearbeitet", "processed"),
            ("raw", "raw"),
            ("roh", "raw"),
        ]
        # Longer patterns first so e.g. "unfiltriert" wins over "filtriert"
        processing_map = sorted(processing_map, key=lambda ps: len(ps[0]), reverse=True)
        compensation_patterns = profile.get_subdirectory_compensation_patterns() or [
            "kompensation",
            "compensation",
            "compensierung",
        ]
        assay_map = profile.get_subdirectory_assay_patterns() or {
            "facs": "facs",
            "flow cytometry": "facs",
            "microscopy": "microscopy",
            "calcein": "calcein",
            "dapi": "dapi",
            "elisa": "elisa",
            "western blot": "western_blot",
            "wb": "western_blot",
            "tunel": "tunel",
            "slidescanner": "slidescanner",
        }

        # Scan immediate subdirectories
        for item in sorted(folder_path.iterdir()):
            if not item.is_dir():
                continue
            name = item.name
            hints.immediate_subdirs.append(name)

            # Collect files per subdirectory
            subdir_files = []
            for f in item.rglob("*"):
                if f.is_file():
                    subdir_files.append(str(f.relative_to(folder_path)))
            if subdir_files:
                hints.files_by_subdir[name] = subdir_files

            # --- Timepoint detection ---
            # Pattern: D0, D1, D2, ..., Day0, Day1, T0, T1, Week1
            timepoint_match = re.match(r"^(D|Day|T|Time|Week|W)(\d+)$", name, re.IGNORECASE)
            if timepoint_match:
                raw_prefix = timepoint_match.group(1)
                num = timepoint_match.group(2)
                # Expand single-letter abbreviations to full words (profile-driven)
                prefix = prefix_map.get(raw_prefix.upper(), raw_prefix.capitalize())
                hints.timepoint_dirs[name] = f"{prefix} {num}"
                continue

            # --- Processing state detection ---
            name_lower = name.lower()
            processing_matched = False
            for pattern, state in processing_map:
                if pattern in name_lower:
                    # Handle "Filtriert vorher" → "pre-filtered"
                    if "vorher" in name_lower or "before" in name_lower:
                        state = "pre-filtered"
                    hints.processing_dirs[name] = state
                    processing_matched = True
                    break

            if processing_matched:
                continue

            # C5: Compensation run detection
            # e.g., "alte Kompensation", "neue Kompensation", "Compensation vom 04.03"
            for pattern in compensation_patterns:
                if pattern in name_lower:
                    hints.processing_dirs[name] = "compensation_run"
                    processing_matched = True
                    break

            if processing_matched:
                continue

            # --- Assay type detection (profile-driven) ---
            for pattern, assay_type in assay_map.items():
                if pattern in name_lower:
                    hints.assay_dirs[name] = assay_type
                    break

        # Mark as having structure if any patterns were detected
        hints.has_structure = bool(
            hints.timepoint_dirs or hints.processing_dirs or hints.assay_dirs
        )

        return hints

    def get_file_inventory(self, folder_path: str) -> FileInventory:
        """
        Get file inventory for a specific folder.

        Args:
            folder_path: Path to the folder

        Returns:
            FileInventory object
        """
        folder = Path(folder_path)
        if not folder.exists():
            self.logger.error(f"Folder does not exist: {folder_path}")
            return FileInventory()

        return self._build_file_inventory(folder)

    def group_by_type(self, experiments: List[FolderMetadata]) -> Dict[str, List[FolderMetadata]]:
        """
        Group experiments by type based on folder name.

        Args:
            experiments: List of experiment metadata

        Returns:
            Dictionary mapping experiment types to lists of experiments
        """
        groups: Dict[str, List[FolderMetadata]] = {
            "facs": [],
            "calcein": [],
            "microscopy": [],
            "elisa": [],
            "western_blot": [],
            "tunel": [],
            "dapi": [],
            "he_staining": [],
            "gfap": [],
            "fluorescence": [],
            "other": [],
        }

        for exp in experiments:
            name_lower = exp.experiment_name.lower()

            if "facs" in name_lower or "annexin" in name_lower or "pi" in name_lower:
                groups["facs"].append(exp)
            elif "calcein" in name_lower:
                groups["calcein"].append(exp)
            elif "slidescanner" in name_lower or "microscopy" in name_lower:
                groups["microscopy"].append(exp)
            elif "elisa" in name_lower:
                groups["elisa"].append(exp)
            elif "wb" in name_lower or "western" in name_lower:
                groups["western_blot"].append(exp)
            elif "tunel" in name_lower:
                groups["tunel"].append(exp)
            elif "dapi" in name_lower:
                groups["dapi"].append(exp)
            elif "h und e" in name_lower or "h&e" in name_lower or "h-e" in name_lower:
                groups["he_staining"].append(exp)
            elif "gfap" in name_lower:
                groups["gfap"].append(exp)
            elif _matches_profile_type_keywords("fluorescence", name_lower):
                groups["fluorescence"].append(exp)
            else:
                groups["other"].append(exp)

        # Log grouping results
        for exp_type, exp_list in groups.items():
            if exp_list:
                self.logger.info(f"Group '{exp_type}': {len(exp_list)} experiments")

        return groups

    def save_scan_results(self, experiments: List[FolderMetadata], output_path: str):
        """
        Save scan results to a JSON file.

        Args:
            experiments: List of experiment metadata
            output_path: Path to output JSON file
        """
        results = []
        for exp in experiments:
            result = {
                "experiment_id": exp.experiment_id,
                "experiment_name": exp.experiment_name,
                "folder_path": exp.folder_path,
                "created_date": exp.created_date,
                "modified_date": exp.modified_date,
                "file_count": exp.file_count,
                "file_inventory": (
                    {
                        "czi_files": exp.file_inventory.czi_files,
                        "tiff_files": exp.file_inventory.tiff_files,
                        "tiff_metadata_files": exp.file_inventory.tiff_metadata_files,
                        "fcs_files": exp.file_inventory.fcs_files,
                        "wsp_files": exp.file_inventory.wsp_files,
                        "xlsx_files": exp.file_inventory.xlsx_files,
                        "xml_files": exp.file_inventory.xml_files,
                        "png_files": exp.file_inventory.png_files,
                        "jpg_files": exp.file_inventory.jpg_files,
                        "lif_files": exp.file_inventory.lif_files,
                        "lifext_files": exp.file_inventory.lifext_files,
                        "pzfx_files": exp.file_inventory.pzfx_files,
                        "ndpi_files": exp.file_inventory.ndpi_files,
                        "other_files": exp.file_inventory.other_files,
                    }
                    if exp.file_inventory
                    else None
                ),
                "subdirectory_hints": (
                    {
                        "timepoint_dirs": exp.subdirectory_hints.timepoint_dirs,
                        "processing_dirs": exp.subdirectory_hints.processing_dirs,
                        "assay_dirs": exp.subdirectory_hints.assay_dirs,
                        "immediate_subdirs": exp.subdirectory_hints.immediate_subdirs,
                        "files_by_subdir": exp.subdirectory_hints.files_by_subdir,
                        "has_structure": exp.subdirectory_hints.has_structure,
                    }
                    if exp.subdirectory_hints
                    else None
                ),
            }
            results.append(result)

        output_file = Path(output_path)
        output_file.parent.mkdir(parents=True, exist_ok=True)

        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)

        self.logger.info(f"Saved scan results to {output_path}")


def main():
    """Main function for testing the folder scanner."""
    import sys

    # Default to a neutral data directory
    data_root = "data"
    output_path = "scripts/scan_results.json"

    if len(sys.argv) > 1:
        data_root = sys.argv[1]
    if len(sys.argv) > 2:
        output_path = sys.argv[2]

    scanner = FolderScanner(data_root)
    experiments = scanner.scan_experiments()

    if experiments:
        # Group by type
        _groups = scanner.group_by_type(experiments)  # noqa: F841

        # Save results
        scanner.save_scan_results(experiments, output_path)

        print("\nScan complete!")
        print(f"Total experiments: {len(experiments)}")
        print(f"Results saved to: {output_path}")
    else:
        print("No experiments found.")


if __name__ == "__main__":
    main()
