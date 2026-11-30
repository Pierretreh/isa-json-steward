"""
Experiment Classifier for classifying experiments by type.

This module classifies experiments based on folder names, file contents,
and folder-structure analysis, and suggests appropriate assay templates.
Domain-specific knowledge (keywords, templates, file indicators) is
loaded from the active profile via :func:`utils.config_loader.get_profile`,
making the classifier reusable for any project.

The name-keyword and file-type heuristics are the primary votes.  The
Stage-1 folder-structure analysis (subdirectory hints) acts as a
*disambiguation signal*: it corroborates an already-agreed type with a
modest confidence boost and breaks near-ties when the two primary
heuristics disagree.  It never overrides a clear winner.
"""

import logging
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Union, cast

from utils.batch.folder_scanner import (
    FileInventory,
    FolderMetadata,
    FolderScanner,
    SubdirectoryHints,
)
from utils.config_loader import get_profile

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ExperimentType(Enum):
    """Experiment type classification enum."""

    UNKNOWN = "unknown"
    CALCEIN_ASSAY = "calcein"
    FACS_ASSAY = "facs"
    MICROSCOPY = "microscopy"
    ELISA = "elisa"
    WESTERN_BLOT = "western_blot"
    TUNEL_STAINING = "tunel"
    DAPI_STAINING = "dapi"
    HE_STAINING = "he_staining"
    GFAP_STAINING = "gfap"
    FLUORESCENCE = "fluorescence"
    TOXICITY_IN_VITRO = "toxicity_in_vitro"
    TOXICITY_EX_VIVO = "toxicity_ex_vivo"
    EXPLANT = "explant"


@dataclass
class ExperimentClassification:
    """Detailed classification result with confidence scoring."""

    type_name: str
    assay_template: str
    confidence: float
    detected_keywords: List[str]
    detected_files: List[str]


@dataclass
class ClassificationResult:
    """Result of classifying an experiment directory."""

    experiment_type: Union[ExperimentType, str]
    confidence: float
    template_match: Optional[str] = None


class ExperimentClassifier:
    """Classifier for experiment types.

    Domain-specific mappings (type → template, type → keywords, etc.)
    are loaded from the active profile via :func:`utils.config_loader.get_profile`.
    """

    # ------------------------------------------------------------------
    # Domain-mapping properties – delegated to ProfileLoader
    # ------------------------------------------------------------------

    @property
    def TYPE_TO_TEMPLATE(self) -> Dict[str, str]:
        """Mapping of experiment type keys to assay template filenames.

        Data is loaded from the active profile's ``experiment_patterns``
        configuration.  Falls back to an empty dict if the profile is
        unavailable.
        """
        return get_profile().get_type_to_template()

    @property
    def TYPE_NAME_TO_ENUM(self) -> Dict[str, "ExperimentType"]:
        """Mapping from string type names to :class:`ExperimentType` values.

        The canonical-name → enum mapping is derived from the profile's
        ``type_name_aliases`` section.  Enum values are the code-side
        constants and are not profile-dependent.
        """
        aliases = get_profile().get_type_name_aliases()
        enum_by_value = {e.value: e for e in ExperimentType}
        result: Dict[str, ExperimentType] = {}
        for alias, canonical in aliases.items():
            if canonical in enum_by_value:
                result[alias] = enum_by_value[canonical]
        return result

    @property
    def TYPE_KEYWORDS(self) -> Dict[str, List[str]]:
        """Keywords for each experiment type.

        Data is loaded from the active profile's ``experiment_patterns``
        configuration.
        """
        return get_profile().get_type_keywords()

    @property
    def TYPE_FILE_INDICATORS(self) -> Dict[str, List[str]]:
        """File-type indicators for each experiment type.

        Data is loaded from the active profile's ``experiment_patterns``
        configuration.
        """
        return get_profile().get_type_file_indicators()

    # ------------------------------------------------------------------
    # Confidence-combination constants
    # ------------------------------------------------------------------

    #: Boost applied when the name and file heuristics agree.
    CORROBORATION_BOOST = 0.2
    #: Modest additional boost when the Stage-1 folder-structure analysis
    #: corroborates an already-agreed type.
    STRUCTURE_CORROBORATION_BOOST = 0.1
    #: Name/file scores within this margin are considered a tie that the
    #: folder-structure analysis may break.
    TIE_BREAK_MARGIN = 0.1

    def __init__(self, templates_root: str = "templates/assay_templates"):
        """
        Initialize the experiment classifier.

        Args:
            templates_root: Root directory for assay templates
        """
        self.templates_root = templates_root
        self.logger = logging.getLogger(__name__)

    def classify(self, experiment_path) -> ClassificationResult:
        """
        Classify an experiment directory.

        Unified entry point that combines name-based and file-based
        classification.

        Args:
            experiment_path: Path to the experiment directory (Path or str)

        Returns:
            ClassificationResult with experiment_type, confidence, and template_match
        """
        from pathlib import Path

        path = Path(experiment_path) if not isinstance(experiment_path, Path) else experiment_path

        # Classify from folder name
        name_classification = self.classify_from_name(path.name)

        # Check if name classification found any real keyword matches
        name_has_match = len(name_classification.detected_keywords) > 0

        # Classify from files
        file_classification = None
        file_has_match = False
        if path.exists() and path.is_dir():
            from utils.batch.folder_scanner import FolderScanner

            scanner = FolderScanner(str(path.parent))
            file_inventory = scanner.get_file_inventory(str(path))
            if file_inventory and file_inventory.get_file_count() > 0:
                file_classification = self.classify_from_files(file_inventory)
                file_has_match = len(file_classification.detected_files) > 0

        # Determine best classification
        type_name = None
        confidence = 0.0
        structure_hints = self._get_subdirectory_hints(path)

        if name_has_match and file_has_match:
            assert file_classification is not None  # guaranteed by file_has_match above
            if name_classification.type_name == file_classification.type_name:
                # Both agree - boost confidence
                confidence = min(name_classification.confidence + self.CORROBORATION_BOOST, 1.0)
                type_name = name_classification.type_name
                # Folder-structure analysis corroborates the agreed type
                if self._structure_corroborates(type_name, structure_hints):
                    confidence = min(confidence + self.STRUCTURE_CORROBORATION_BOOST, 1.0)
            else:
                # Disagreement - use higher confidence; the folder-structure
                # analysis breaks near-ties (within TIE_BREAK_MARGIN)
                if name_classification.confidence >= file_classification.confidence:
                    type_name = name_classification.type_name
                    confidence = name_classification.confidence
                else:
                    type_name = file_classification.type_name
                    confidence = file_classification.confidence

                spread = abs(name_classification.confidence - file_classification.confidence)
                if spread <= self.TIE_BREAK_MARGIN:
                    structure_type = self._structure_tie_break(type_name, structure_hints)
                    if structure_type is not None:
                        self.logger.info("Folder structure broke near-tie: %s", structure_type)
                        type_name = structure_type
                        confidence = max(
                            name_classification.confidence, file_classification.confidence
                        )
        elif name_has_match:
            type_name = name_classification.type_name
            confidence = name_classification.confidence
        elif file_has_match:
            assert file_classification is not None  # guaranteed by file_has_match
            type_name = file_classification.type_name
            confidence = file_classification.confidence
        else:
            # No matches found - return UNKNOWN
            return ClassificationResult(
                experiment_type=ExperimentType.UNKNOWN, confidence=0.0, template_match=None
            )

        # Map to enum; profile-defined types not present in the core enum
        # pass through as their string type name.
        resolved_type: Union[ExperimentType, str]
        resolved = self.TYPE_NAME_TO_ENUM.get(type_name)
        if resolved is None:
            resolved_type = type_name if type_name else ExperimentType.UNKNOWN
        else:
            resolved_type = resolved

        # Get template match
        template_match = self.TYPE_TO_TEMPLATE.get(type_name)

        return ClassificationResult(
            experiment_type=resolved_type, confidence=confidence, template_match=template_match
        )

    def classify_from_name(self, folder_name: str) -> ExperimentClassification:
        """
        Classify experiment based on folder name.

        Args:
            folder_name: Name of the experiment folder

        Returns:
            ExperimentClassification classification
        """
        folder_name_lower = folder_name.lower()

        # Check each type for keyword matches
        best_match = None
        best_confidence = 0.0
        detected_keywords = []

        for exp_type, keywords in self.TYPE_KEYWORDS.items():
            matches = 0
            type_keywords = []

            for keyword in keywords:
                if keyword.lower() in folder_name_lower:
                    matches += 1
                    type_keywords.append(keyword)

            if matches > 0:
                confidence = min(matches / len(keywords), 1.0)

                # Boost confidence for exact matches
                if folder_name_lower.startswith(keyword.lower()):
                    confidence += 0.2

                confidence = min(confidence, 1.0)

                if confidence > best_confidence:
                    best_confidence = confidence
                    best_match = exp_type
                    detected_keywords = type_keywords

        if best_match:
            assay_template = self.TYPE_TO_TEMPLATE.get(best_match, "microscopy_assay.json")
            return ExperimentClassification(
                type_name=best_match,
                assay_template=assay_template,
                confidence=best_confidence,
                detected_keywords=detected_keywords,
                detected_files=[],
            )
        else:
            # Default to microscopy if no match
            return ExperimentClassification(
                type_name="microscopy",
                assay_template="microscopy_assay.json",
                confidence=0.5,
                detected_keywords=[],
                detected_files=[],
            )

    def classify_from_files(self, file_inventory: FileInventory) -> ExperimentClassification:
        """
        Classify experiment based on file contents.

        Args:
            file_inventory: File inventory for the experiment

        Returns:
            ExperimentClassification classification
        """
        best_match = None
        best_confidence = 0.0
        detected_files = []

        for exp_type, file_indicators in self.TYPE_FILE_INDICATORS.items():
            matches = 0
            type_files = []

            for indicator in file_indicators:
                if indicator == ".fcs" and file_inventory.fcs_files:
                    matches += len(file_inventory.fcs_files)
                    type_files.extend(file_inventory.fcs_files)
                elif indicator == ".wsp" and file_inventory.wsp_files:
                    matches += len(file_inventory.wsp_files)
                    type_files.extend(file_inventory.wsp_files)
                elif indicator == ".czi" and file_inventory.czi_files:
                    matches += len(file_inventory.czi_files)
                    type_files.extend(file_inventory.czi_files)
                elif indicator in [".tiff", ".tif"] and file_inventory.tiff_files:
                    matches += len(file_inventory.tiff_files)
                    type_files.extend(file_inventory.tiff_files)
                elif indicator in [".xlsx", ".xls"] and file_inventory.xlsx_files:
                    matches += len(file_inventory.xlsx_files)
                    type_files.extend(file_inventory.xlsx_files)
                else:
                    # Generic extension match for indicators without a
                    # dedicated inventory category (.png, .jpg, .csv, ...).
                    # Previously these configured indicators were silently
                    # ignored, so e.g. a profile whose ``frap`` type lists
                    # ".csv" never got credit for its CSV files and a
                    # ".png"-based FACS type could not corroborate its plots.
                    hits = [
                        n
                        for n in file_inventory.get_all_files()
                        if n.lower().endswith(indicator.lower())
                    ]
                    if hits:
                        matches += len(hits)
                        type_files.extend(hits)

            if matches > 0:
                # Normalize confidence based on total files
                total_files = file_inventory.get_file_count()
                confidence = min(matches / max(total_files, 1), 1.0)

                # Boost confidence for strong indicators
                if exp_type == "facs" and file_inventory.fcs_files:
                    confidence += 0.3

                confidence = min(confidence, 1.0)

                if confidence > best_confidence:
                    best_confidence = confidence
                    best_match = exp_type
                    detected_files = type_files

        if best_match:
            assay_template = self.TYPE_TO_TEMPLATE.get(best_match, "microscopy_assay.json")
            return ExperimentClassification(
                type_name=best_match,
                assay_template=assay_template,
                confidence=best_confidence,
                detected_keywords=[],
                detected_files=detected_files,
            )
        else:
            # Default to microscopy if no match
            return ExperimentClassification(
                type_name="microscopy",
                assay_template="microscopy_assay.json",
                confidence=0.3,
                detected_keywords=[],
                detected_files=[],
            )

    def classify_experiment(self, metadata: FolderMetadata) -> ExperimentClassification:
        """
        Classify experiment using name, file, and folder-structure analysis.

        The name-keyword and file-type heuristics are the primary votes.
        The Stage-1 folder-structure analysis (``metadata.subdirectory_hints``)
        acts as a disambiguation signal: it corroborates an already-agreed
        type with a modest confidence boost and breaks near-ties (within
        ``TIE_BREAK_MARGIN``) when the two primary heuristics disagree.
        It never overrides a clear winner.

        Args:
            metadata: Folder metadata for the experiment

        Returns:
            ExperimentClassification classification
        """
        # Classify from name
        name_classification = self.classify_from_name(metadata.experiment_name)

        # Classify from files if available
        if metadata.file_inventory:
            file_classification = self.classify_from_files(metadata.file_inventory)

            # Combine classifications
            if name_classification.type_name == file_classification.type_name:
                # Both agree - boost confidence
                combined_confidence = min(
                    name_classification.confidence + self.CORROBORATION_BOOST, 1.0
                )
                # Folder-structure analysis corroborates the agreed type
                if self._structure_corroborates(
                    name_classification.type_name, metadata.subdirectory_hints
                ):
                    combined_confidence = min(
                        combined_confidence + self.STRUCTURE_CORROBORATION_BOOST, 1.0
                    )
                return ExperimentClassification(
                    type_name=name_classification.type_name,
                    assay_template=name_classification.assay_template,
                    confidence=combined_confidence,
                    detected_keywords=name_classification.detected_keywords,
                    detected_files=file_classification.detected_files,
                )
            else:
                # Disagreement - use higher confidence
                if name_classification.confidence >= file_classification.confidence:
                    winner = name_classification
                else:
                    winner = file_classification

                # The folder-structure analysis breaks near-ties
                spread = abs(name_classification.confidence - file_classification.confidence)
                if spread <= self.TIE_BREAK_MARGIN:
                    tie_break_type = self._structure_tie_break(
                        winner.type_name, metadata.subdirectory_hints
                    )
                    if tie_break_type is not None:
                        self.logger.info("Folder structure broke near-tie: %s", tie_break_type)
                        assay_template = self.TYPE_TO_TEMPLATE.get(
                            tie_break_type, "microscopy_assay.json"
                        )
                        return ExperimentClassification(
                            type_name=tie_break_type,
                            assay_template=assay_template,
                            confidence=max(
                                name_classification.confidence, file_classification.confidence
                            ),
                            detected_keywords=winner.detected_keywords,
                            detected_files=winner.detected_files,
                        )

                return winner
        else:
            return name_classification

    # ------------------------------------------------------------------
    # Folder-structure disambiguation (Stage-1 hints)
    # ------------------------------------------------------------------

    def _get_subdirectory_hints(self, folder_path: Path) -> Optional[SubdirectoryHints]:
        """Analyze the subdirectory structure of *folder_path* (or ``None``)."""
        try:
            return FolderScanner(str(folder_path))._analyze_subdirectory_structure(folder_path)
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.debug("Subdirectory analysis failed for %s: %s", folder_path, exc)
            return None

    @staticmethod
    def _structure_assay_types(hints: Optional[SubdirectoryHints]) -> List[str]:
        """Return the distinct assay types indicated by the structure hints."""
        if not hints or not hints.assay_dirs:
            return []
        return sorted(set(hints.assay_dirs.values()))

    def _structure_corroborates(self, type_name: str, hints: Optional[SubdirectoryHints]) -> bool:
        """Whether the structure hints indicate the already-agreed type."""
        return type_name in self._structure_assay_types(hints)

    def _structure_tie_break(
        self, default_type: str, hints: Optional[SubdirectoryHints]
    ) -> Optional[str]:
        """Break a near-tie using the structure hints.

        Returns the single indicated assay type, or ``None`` when the hints
        are absent, uninformative, or ambiguous (multiple assay types).
        """
        structure_types = self._structure_assay_types(hints)
        if len(structure_types) == 1 and structure_types[0] != default_type:
            return structure_types[0]
        return None

    def classify_assay_set_from_files(
        self,
        file_names: List[str],
        subfolder_names: Optional[List[str]] = None,
        folder_name: Optional[str] = None,
    ) -> List[str]:
        """Classify the assay set from ACTUAL file types (not name keywords).

        Name keywords alone spawn phantom assays (a folder named
        "Explant_DAPI_FACS_Sorafenib" implies DAPI data that may not exist).
        File types are the ground truth:

        * ``.fcs`` files -> ``facs`` (flow cytometry),
        * rich image files (``.czi``/``.tiff``/``.tif``/``.ndpi``/``.lif``)
          -> a name-refined microscopy assay (``tunel``/``dapi``/
          ``he_staining``/``gfap``/``calcein``), or plain ``microscopy``
          when the names carry no assay keyword,
        * ``.png``/``.jpg`` only -> ``microscopy`` (exported thumbnails),
        * ``.xlsx``/``.csv`` only -> ``data`` (spreadsheet measurements).

        Args:
            file_names: File names (with or without extensions / paths).
            subfolder_names: Subdirectory names to include in the scan.

        Returns:
            Ordered, de-duplicated list of assay keys.
        """
        names = list(file_names or []) + list(subfolder_names or [])
        lower = [n.lower() for n in names]
        joined = "\n".join(lower)
        keys: List[str] = []

        def _add(key: str) -> None:
            if key and key not in keys:
                keys.append(key)

        has_fcs = any(n.endswith(".fcs") for n in lower)
        rich_exts = (".czi", ".tiff", ".tif", ".ndpi", ".lif", ".lifext")
        has_rich = any(n.endswith(e) for n in lower for e in rich_exts)
        has_png_jpg = any(n.endswith(e) for n in lower for e in (".png", ".jpg", ".jpeg"))
        has_spreadsheet = any(n.endswith(e) for n in lower for e in (".xlsx", ".csv", ".xls"))

        # Endotoxin / LAL: chromogenic endotoxin measurement by plate reader
        # (rFC Kit, NAT MAT KIT).  Detected when the folder/file names carry
        # an endotoxin keyword together with a measurement table
        # (.xlsx/.csv).  Takes precedence over the image/spreadsheet
        # heuristics so an endotoxin experiment is not misclassified as
        # fluorescence microscopy (Fix 1 / E117, E123, E127).
        folder_lower = (folder_name or "").lower()
        endotoxin_joined = joined + "\n" + folder_lower
        endotoxin_kw = (
            "endotoxin" in endotoxin_joined
            or "chromogenic" in endotoxin_joined
            or "nat mat" in endotoxin_joined
            or re.search(r"(?<![a-z])rfc(?![a-z])", endotoxin_joined)
            or re.search(r"(?<![a-z])lal(?![a-z])", endotoxin_joined)
        )
        if endotoxin_kw and has_spreadsheet:
            _add("endotoxin")
            return keys

        # Profile-defined assay types (e.g. the GLUE profile's ``frap``):
        # the hardcoded keyword set below covers only the core assay
        # vocabulary, so a profile-defined type could never win over the
        # generic ``microscopy`` fallback.  Match the profile's type keywords
        # against the file/subfolder names and map them to canonical assay
        # keys via ``type_name_aliases``.  Folder names are intentionally NOT
        # scanned here (same anti-phantom rule as the core heuristics).
        profile_keys: List[str] = []
        try:
            from utils.config_loader import get_profile

            _profile = get_profile()
            _aliases = _profile.get_type_name_aliases()
            for _type_name, _keywords in (_profile.get_type_keywords() or {}).items():
                _key = _aliases.get(_type_name, _type_name)
                if _key in profile_keys:
                    continue
                if any(kw and kw.lower() in joined for kw in _keywords or []):
                    profile_keys.append(_key)
        except Exception:  # noqa: BLE001 - profile access is best effort
            profile_keys = []
        has_recognizable = has_fcs or has_rich or has_png_jpg or has_spreadsheet

        if has_fcs:
            _add("facs")
        if has_rich:
            # Independent checks: a folder can hold several distinct refined
            # assays (e.g. E19 has BOTH a ``TUNEL/`` and an ``H & E -
            # Staining/`` subfolder with rich files).  Fall back to plain
            # ``microscopy`` only when no assay keyword is present.
            matched = False
            # Western blot: the folder name carries the ``wb`` token and the
            # files are band scans (``Proteine_..._GAPDH/NFkB_...``) (Fix 4 /
            # E69).  Checked FIRST so a WB plate is not misclassified as
            # plain fluorescence microscopy.
            folder_lower = (folder_name or "").lower()
            if (
                re.search(r"(?<![0-9a-z])wb(?![0-9a-z])", folder_lower)
                and any(k in joined for k in ("proteine", "gapdh", "nfkb"))
            ):
                _add("wb")
                matched = True
            if "tunel" in joined:
                _add("tunel")
                matched = True
            if "dapi" in joined:
                _add("dapi")
                matched = True
            if "h&e" in joined or "h & e" in joined or "h und e" in joined:
                _add("he_staining")
                matched = True
            if "gfap" in joined:
                _add("gfap")
                matched = True
            if "calcein" in joined:
                _add("calcein")
                matched = True
            if not matched and not profile_keys:
                _add("microscopy")
        # Plot/thumbnail images only trigger ``microscopy`` when there is NO
        # flow data and NO rich image data (Fix 7): a FACS folder full of
        # exported plots would otherwise spawn a spurious second "microscopy"
        # assay duplicating the facs assay's files.
        if not has_fcs and not has_rich and has_png_jpg and not profile_keys:
            _add("microscopy")
        if not has_fcs and not has_rich and not has_png_jpg and has_spreadsheet:
            _add("data")

        # Register the profile-defined types that matched (see above).  Only
        # when recognizable measurement files exist — a name-only call must
        # keep its historic result so tests relying on the fallback stay put.
        if has_recognizable:
            for key in profile_keys:
                _add(key)

        return keys

    def suggest_template(self, experiment_type) -> str:
        """
        Suggest assay template for an experiment type.

        Args:
            experiment_type: ExperimentClassification or ExperimentType enum

        Returns:
            Path to assay template
        """
        if isinstance(experiment_type, ExperimentType):
            type_name = experiment_type.value
            template = self.TYPE_TO_TEMPLATE.get(type_name, "microscopy_assay.json")
        else:
            template = experiment_type.assay_template
        return f"{self.templates_root}/{template}"

    def get_available_templates(self) -> List[Dict[str, Any]]:
        """
        Get list of available assay templates.

        Returns:
            List of template info dictionaries
        """
        templates = []
        templates_dir = self.templates_root

        if os.path.isdir(templates_dir):
            for filename in sorted(os.listdir(templates_dir)):
                if filename.endswith(".json"):
                    templates.append(
                        {
                            "filename": filename,
                            "path": os.path.join(templates_dir, filename),
                            "type": filename.replace("_assay.json", "").replace(".json", ""),
                        }
                    )

        return templates

    def get_template_by_type(self, exp_type: ExperimentType) -> Optional[Dict[str, Any]]:
        """
        Get template by experiment type.

        Args:
            exp_type: ExperimentType enum value

        Returns:
            Template dictionary or None
        """
        import json

        type_name = exp_type.value
        template_filename = self.TYPE_TO_TEMPLATE.get(type_name)

        if template_filename:
            template_path = os.path.join(self.templates_root, template_filename)
            if os.path.exists(template_path):
                try:
                    with open(template_path, "r", encoding="utf-8") as f:
                        return cast(Dict[str, Any], json.load(f))
                except Exception as e:
                    self.logger.warning(f"Could not load template {template_path}: {e}")

        return None

    def _get_factor_rules_extractor(self):
        """Return a :class:`FactorRulesExtractor` for the active profile.

        Returns ``None`` when the profile has no usable rules so the caller
        can fall back to the hardcoded heuristics.
        """
        try:
            from utils.batch.factor_rules import FactorRulesExtractor

            rules_data = get_profile().get_factor_extraction_rules()
            if not rules_data or not rules_data.get("rules"):
                return None
            return FactorRulesExtractor(rules_data)
        except Exception as exc:
            self.logger.debug("Factor rules unavailable: %s", exc)
            return None

    def extract_parameters_from_name(
        self,
        folder_name: str,
        file_names: Optional[List[str]] = None,
        subfolder_names: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Extract experimental parameters from folder name.

        The shared declarative rules from ``factor_extraction_rules.json``
        (via :class:`utils.batch.factor_rules.FactorRulesExtractor`) are
        consulted first so the classifier and the ISA-JSON generator never
        disagree on factor values; the hardcoded heuristics below remain as
        fallbacks for parameters the rules do not produce (protein
        variants, sample counts, cell types, time points, controls).

        Args:
            folder_name: Name of the experiment folder
            file_names: Optional real file names of the experiment folder,
                passed to the rule engine so file-based factor rules can fire
                (the folder name itself is always scanned as well).
            subfolder_names: Optional subdirectory names, honoured by rules
                with ``scan_subfolders`` enabled.

        Returns:
            Dictionary of extracted parameters
        """
        parameters = {}

        # ── Shared factor rules (factor_extraction_rules.json) ──
        # Rule-derived factor values take precedence per factor.
        extractor = self._get_factor_rules_extractor()
        if extractor is not None:
            try:
                names = [folder_name]
                for name in file_names or []:
                    if name and name not in names:
                        names.append(name)
                result = extractor.extract(folder_name, names, subfolder_names)
                if result is not None:
                    factor_values, _combinations = result
                    if "treatment" in factor_values:
                        parameters["treatments"] = sorted(factor_values["treatment"])
                    if "concentration" in factor_values:
                        conc_values: List[float] = []
                        for c in sorted(factor_values["concentration"]):
                            num = re.sub(r"[^0-9,.]", "", c).replace(",", ".")
                            try:
                                conc_values.append(float(num))
                            except ValueError:
                                pass
                        if conc_values:
                            parameters["concentrations_uM"] = conc_values
                    for _factor in ("protein_variant", "protein_variants"):
                        if _factor in factor_values:
                            protein_names_map = get_profile().get_protein_name_map()
                            for pv in sorted(factor_values[_factor]):
                                label = protein_names_map.get(pv, pv)
                                parameters.setdefault("protein_variants", [])
                                if label not in parameters["protein_variants"]:
                                    parameters["protein_variants"].append(label)
            except Exception as exc:
                self.logger.debug("Factor rule extraction failed: %s", exc)

        # Protein variants: profile ``protein_names`` keys matched against the
        # folder name (config-driven; the rule-engine ``protein_variant``
        # factor is handled above and takes precedence).
        for protein_key in get_profile().get_protein_name_map():
            if protein_key and protein_key.lower() in folder_name.lower():
                parameters.setdefault("protein_variants", [])
                if protein_key not in parameters["protein_variants"]:
                    parameters["protein_variants"].append(protein_key)

        # Extract concentrations (e.g., "50uM", "0.5uM")
        concentrations = re.findall(r"(\d+(?:[,.]\d+)?)\s*uM", folder_name, re.IGNORECASE)
        if concentrations:
            parameters["concentrations_uM"] = [c.replace(",", ".") for c in concentrations]

        # Extract sample counts (n=1, n=2, etc.)
        sample_counts = re.findall(r"n\s*=\s*(\d+)", folder_name, re.IGNORECASE)
        if sample_counts:
            parameters["sample_count"] = [int(n) for n in sample_counts]

        # Extract cell types (profile-driven keyword -> canonical cell type)
        cell_types = []
        folder_name_lower = folder_name.lower()
        for keyword, cell_key in get_profile().get_cell_type_map().items():
            if keyword and keyword.lower() in folder_name_lower and cell_key not in cell_types:
                cell_types.append(cell_key)
        if cell_types:
            parameters["cell_types"] = cell_types

        # Extract time points (48h, 6h, 24h, etc.)
        time_points = re.findall(r"(\d+)h", folder_name, re.IGNORECASE)
        if time_points:
            parameters["time_points_hours"] = [int(t) for t in time_points]

        # Extract control references
        controls = []
        if "Control" in folder_name or "Ctrl" in folder_name:
            controls.append("control")
        if "negativ" in folder_name:
            controls.append("negative")
        if "positiv" in folder_name:
            controls.append("positive")
        if controls:
            parameters["controls"] = controls

        return parameters

    def classify_batch(self, experiments: List[FolderMetadata]) -> Dict[str, List[Dict[str, Any]]]:
        """
        Classify a batch of experiments.

        Args:
            experiments: List of experiment metadata

        Returns:
            Dictionary mapping experiment types to lists of classified experiments
        """
        results: Dict[str, List[Dict[str, Any]]] = {}

        for exp in experiments:
            classification = self.classify_experiment(exp)
            file_names: List[str] = []
            subfolder_names: List[str] = []
            if exp.file_inventory is not None:
                file_names = [Path(p).name for p in exp.file_inventory.get_all_files()]
            if exp.subdirectory_hints is not None:
                subfolder_names = list(exp.subdirectory_hints.immediate_subdirs)
            parameters = self.extract_parameters_from_name(
                exp.experiment_name, file_names, subfolder_names
            )

            result = {
                "experiment_id": exp.experiment_id,
                "experiment_name": exp.experiment_name,
                "folder_path": exp.folder_path,
                "type": classification.type_name,
                "assay_template": classification.assay_template,
                "confidence": classification.confidence,
                "detected_keywords": classification.detected_keywords,
                "detected_files": classification.detected_files,
                "parameters": parameters,
            }

            if classification.type_name not in results:
                results[classification.type_name] = []

            results[classification.type_name].append(result)
            self.logger.info(
                f"Classified {exp.experiment_id} as {classification.type_name} (confidence: {classification.confidence:.2f})"  # noqa: E501
            )

        # Log summary
        self.logger.info("\nClassification summary:")
        for exp_type, exp_list in results.items():
            self.logger.info(f"  {exp_type}: {len(exp_list)} experiments")

        return results


# Backward compatibility alias
# Code that imported ExperimentType as a dataclass will get ExperimentClassification instead
ExperimentTypeData = ExperimentClassification


def main():
    """Main function for testing the experiment classifier."""
    import json

    # Test with sample folder names (neutral, project-agnostic)
    test_folders = [
        "E1_cell_viability_calcein_facs",
        "E10_explant_facs_treatment_donor",
        "E19_tunel_staining",
        "E74_western_blot",
        "E11_explant_facs_static_dapi",
    ]

    classifier = ExperimentClassifier()

    print("Testing experiment classifier:")
    print("-" * 80)

    for folder_name in test_folders:
        classification = classifier.classify_from_name(folder_name)
        parameters = classifier.extract_parameters_from_name(folder_name)

        print(f"\nFolder: {folder_name}")
        print(f"  Type: {classification.type_name}")
        print(f"  Template: {classification.assay_template}")
        print(f"  Confidence: {classification.confidence:.2f}")
        print(f"  Keywords: {classification.detected_keywords}")
        print(f"  Parameters: {json.dumps(parameters, indent=4)}")


if __name__ == "__main__":
    main()
