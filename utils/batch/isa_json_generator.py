"""
ISA-JSON Generator for creating ISA-JSON files from experiment metadata.

This module generates ISA-JSON format files from extracted experiment metadata,
following the ISA-JSON specification for FAIR data representation.

Domain-specific knowledge (protein names, drug names, cell-type mappings,
people, investigation defaults) is loaded from the active profile via
:func:`utils.config_loader.get_profile`, making the generator reusable
for any project.
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, cast

from utils.batch.experiment_classifier import ExperimentClassification, ExperimentClassifier
from utils.batch.factor_rules import WORKFLOW_SAMPLE_ID
from utils.batch.folder_scanner import FileInventory, FolderMetadata
from utils.config_loader import get_profile

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def _sha256_file(path: Path) -> Optional[str]:
    """Return the SHA-256 hex digest of *path*, or ``None`` if unreadable.

    Used by the identical-copy dedup: real datasets can contain same-named,
    same-sized files with *different* bytes (e.g. per-folder ``grüner
    Kanal.tif`` channel exports), so basename+size alone is not a safe
    identity key.
    """
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


# ── Ontology term constants ──────────────────────────────────────────────────

ONTOLOGY = {
    "organism_human": {
        "annotationValue": "Homo sapiens",
        "termSource": "NCBITaxon",
        "termAccession": "http://purl.obolibrary.org/obo/NCBITaxon_9606",
    },
    "organism_rat": {
        "annotationValue": "Rattus norvegicus",
        "termSource": "NCBITaxon",
        "termAccession": "http://purl.obolibrary.org/obo/NCBITaxon_10116",
    },
    "organism_mouse": {
        "annotationValue": "Mus musculus",
        "termSource": "NCBITaxon",
        "termAccession": "http://purl.obolibrary.org/obo/NCBITaxon_10090",
    },
    "organism_porcine": {
        "annotationValue": "Sus scrofa",
        "termSource": "NCBITaxon",
        "termAccession": "http://purl.obolibrary.org/obo/NCBITaxon_8121",
    },
    "organism_ecoli": {
        "annotationValue": "Escherichia coli",
        "termSource": "NCBITaxon",
        "termAccession": "http://purl.obolibrary.org/obo/NCBITaxon_562",
    },
    "construct": {
        "annotationValue": "genetic construct",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000299",
    },
    "cell_type": {
        "annotationValue": "cell type",
        "termSource": "CL",
        "termAccession": "http://purl.obolibrary.org/obo/CL_0000000",
    },
    "organism_part": {
        "annotationValue": "organism part",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0100026",
    },
    "retina": {
        "annotationValue": "retina",
        "termSource": "UBERON",
        "termAccession": "http://purl.obolibrary.org/obo/UBERON_0000966",
    },
    "eye": {
        "annotationValue": "eye",
        "termSource": "UBERON",
        "termAccession": "http://purl.obolibrary.org/obo/UBERON_0000022",
    },
    "protein_variant": {
        "annotationValue": "protein variant",
        "termSource": "CHEBI",
        "termAccession": "http://purl.obolibrary.org/obo/CHEBI_36080",
    },
    "concentration": {
        "annotationValue": "concentration",
        "termSource": "PATO",
        "termAccession": "http://purl.obolibrary.org/obo/PATO_0000033",
    },
    "treatment_compound": {
        "annotationValue": "chemical substance",
        "termSource": "CHEBI",
        "termAccession": "http://purl.obolibrary.org/obo/CHEBI_59999",
    },
    "micromolar": {
        "annotationValue": "micromolar",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000026",
    },
    "millimolar": {
        "annotationValue": "millimolar",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000027",
    },
    "microgram_per_milliliter": {
        "annotationValue": "microgram per milliliter",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000274",
    },
    "milligram_per_milliliter": {
        "annotationValue": "milligram per milliliter",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000275",
    },
    "percent": {
        "annotationValue": "percent",
        "termSource": "PATO",
        "termAccession": "http://purl.obolibrary.org/obo/PATO_0000033",
    },
    "intervention_design": {
        "annotationValue": "intervention design",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000115",
        "termSource": "OBI",
    },
    "assay": {
        "annotationValue": "assay",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000070",
    },
    "sample_collection": {
        "annotationValue": "sample collection",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000659",
    },
    "specimen_collection": {
        "annotationValue": "specimen collection",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000659",
    },
    "data_acquisition": {
        "annotationValue": "data acquisition",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000900",
    },
    "flow_cytometry_assay": {
        "annotationValue": "flow cytometry assay",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000715",
    },
    "flow_cytometry": {
        "annotationValue": "flow cytometry",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000452",
    },
    "fluorescence_microscopy": {
        "annotationValue": "fluorescence microscopy",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000456",
    },
    "cell_viability": {
        "annotationValue": "cell viability measurement",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
    },
    "histology": {
        "annotationValue": "histology assay",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0001630",
    },
    "whole_slide_imaging": {
        "annotationValue": "whole slide imaging",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0003082",
    },
    "calcein_assay": {
        "annotationValue": "calcein viability assay",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
    },
    "fluorescence_measurement": {
        "annotationValue": "fluorescence measurement",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
    },
    "image_analysis": {
        "annotationValue": "image analysis",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000752",
    },
    "position": {
        "annotationValue": "spatial position",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0001620",
    },
    "protocol_step": {
        "annotationValue": "protocol step",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000272",
    },
    "modifier": {
        "annotationValue": "modifier",
        "termSource": "OBI",
        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000423",
    },
    "ratio": {
        "annotationValue": "ratio",
        "termSource": "PATO",
        "termAccession": "http://purl.obolibrary.org/obo/PATO_0001470",
    },
    "excipient": {
        "annotationValue": "excipient",
        "termSource": "CHEBI",
        "termAccession": "http://purl.obolibrary.org/obo/CHEBI_52206",
    },
    "temperature": {
        "annotationValue": "temperature",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000005",
    },
    "time": {
        "annotationValue": "time",
        "termSource": "UO",
        "termAccession": "http://purl.obolibrary.org/obo/UO_0000003",
    },
}


def _factor_type_for(name: str, eln_mode: bool = False) -> Dict[str, str]:
    """Return the ontology term for a factor *name* (S8 fix).

    For ELN (INM) records, ``well`` / ``process_step`` / ``modifier`` /
    ``dilution_ratio`` / ``excipient`` carry a type appropriate to what they
    describe instead of a CHEBI chemical substance.  Non-ELN records keep the
    historic mapping so the inv_ukf conversion stays byte-stable.
    """
    if name == "concentration" or name.endswith("_concentration"):
        return ONTOLOGY["concentration"]
    if name == "treatment":
        return ONTOLOGY["treatment_compound"]
    if name == "eye":
        return ONTOLOGY["eye"]
    if not eln_mode:
        return ONTOLOGY["treatment_compound"]
    if name in ("well", "condition"):
        return ONTOLOGY["position"]
    if name == "process_step":
        return ONTOLOGY["protocol_step"]
    if name == "modifier":
        return ONTOLOGY["modifier"]
    if name == "dilution_ratio":
        return ONTOLOGY["ratio"]
    if name == "excipient":
        return ONTOLOGY["excipient"]
    if name == "incubation_temperature":
        return ONTOLOGY["temperature"]
    if name == "incubation_time":
        return ONTOLOGY["time"]
    return ONTOLOGY["treatment_compound"]


def _factor_display_name(name: str, eln_mode: bool = False) -> str:
    """Return the human factor name.

    ELN records use spaced names ("process step", "dilution ratio"); non-ELN
    records keep the historic behaviour so inv_ukf stays byte-stable.
    """
    if name == "treatment":
        return "treatment compound"
    if eln_mode or name == "concentration" or name.endswith("_concentration"):
        return name.replace("_", " ")
    return name


# Human-readable assay display names (German/short spellings normalised to
# English, e.g. "h und e" -> "H&E staining").
_ASSAY_DISPLAY_NAMES = {
    "calcein": "Calcein AM viability assay",
    "facs": "Flow cytometry (FACS) analysis",
    "dapi": "DAPI staining and flow cytometry",
    "tunel": "TUNEL apoptosis assay",
    "he_staining": "H&E staining",
    "h und e": "H&E staining",
    "h&e": "H&E staining",
    "microscopy": "Fluorescence microscopy",
    "frap": "FRAP",
    "slidescanner": "Whole-slide scanning microscopy",
    "elisa": "ELISA immunoassay",
    "endotoxin": "Endotoxin (LAL) measurement",
    "wb": "Western blot analysis",
    "western_blot": "Western blot analysis",
    "gfap": "GFAP immunohistochemistry",
    "fluorescence": "Fluorescence measurement",
    "protein_purification": "Protein purification",
    "depot_microscopy": "Depot microscopy",
    "documentation": "Documentation",
    "lysis": "Lysis",
    "cleavage": "Cleavage",
    "sds_page": "SDS-PAGE",
}

#: Assay keys that may be inferred from ELN prose (word-bounded keyword
#: match, only when the profile maps the key to a template).  Deliberately
#: narrow: broad clinical assays are never inferred from free text.
_ELN_TEXT_ASSAY_KEYS = {
    "microscopy",
    "frap",
    "protein_purification",
    "depot_microscopy",
    "fluorescence",
    "sds_page",
    "endotoxin",
    "documentation",
    "lysis",
    "cleavage",
}

#: Canonical registry key for non-canonical assay spellings.
_ASSAY_KEY_ALIASES = {
    "h und e": "he_staining",
    "h&e": "he_staining",
    "h & e": "he_staining",
    "western": "western_blot",
}

# ---------------------------------------------------------------------------
# Domain-specific lookups – delegated to the active profile
# ---------------------------------------------------------------------------


def _get_cell_type_map() -> Dict[str, str]:
    """Cell/tissue type mapping from folder name keywords.

    Loaded from the active profile's ``experiment_patterns`` configuration.
    """
    return get_profile().get_cell_type_map()


def _public_release_date() -> str:
    """Profile-configured public release date (``""`` when unset).

    Reads ``investigation_defaults.public_release_date`` so a profile can
    provide a real release date (silencing the "invalid date ''" semantic
    warnings) without a code change.  Unset keeps the historic empty value.
    """
    try:
        return str(
            get_profile().get_investigation_defaults().get("public_release_date") or ""
        )
    except Exception:  # noqa: BLE001 - defensive
        return ""


def _get_assay_type_map() -> Dict[str, List[str]]:
    """Assay type info: maps folder keywords to
    [measurement_type_key, technology_type_key, protocol_name].

    Loaded from the active profile's ``experiment_patterns`` configuration.
    """
    return get_profile().get_assay_type_map()


def _get_protein_names() -> Dict[str, str]:
    """Known protein name mappings.

    Loaded from the active profile's ``protein_names`` configuration.
    """
    return get_profile().get_protein_name_map()


def _get_drug_names() -> Dict[str, str]:
    """Known drug name mappings.

    Loaded from the active profile's ``protein_names`` configuration.
    """
    return get_profile().get_drug_name_map()


#: Trailing export/annotation marker on a directory name, e.g. the German
#: "(genommen)" ("taken") on ``Medium.tif_files (genommen)``.
_SIDECAR_DIR_MARKER_RE = re.compile(r"\s*\([^)]*\)\s*$")


#: A construct label glued to the following token ("pVV019Eylea"):
#: the ``pVV\\d+`` treatment regex would backtrack to ``pVV01`` (its
#: ``(?![A-Za-z])`` look-ahead rejects the trailing letter but does not stop
#: the digit itself from being dropped — Group-6 defect S10).
_GLUED_PVV_RE = re.compile(
    r"(?i)(pVV[ \t]*0*\d{1,3})(?=[A-Za-z])", re.IGNORECASE
)


def _split_glued_pvv(name: str) -> str:
    """Insert a space between a construct label and a following word."""
    return _GLUED_PVV_RE.sub(r"\1 ", name or "")


def _is_sidecar_dir_name(part: str) -> bool:
    """Whether *part* names a ``*_files`` sidecar directory.

    Sidecar dirs may carry a trailing export marker (``Medium.tif_files
    (genommen)``); strip it before the ``*_files`` test so channel-split
    tiles inside such dirs are kept (GLUE full-run defect: without the
    strip, ``Medium_c0x0-1388y0-1040.tif`` inside
    ``Medium.tif_files (genommen)`` was wrongly dropped as a pyramidal
    tile while its ``_metadata.xml`` sidecar survived).
    """
    return _SIDECAR_DIR_MARKER_RE.sub("", part).endswith("_files")


@dataclass
class ISAMaterial:
    """Represents a material in ISA-JSON (source, sample, or other material)."""

    material_id: str
    material_type: str  # 'source', 'sample', 'other_material'
    name: str
    characteristics: List[Dict[str, Any]] = field(default_factory=list)
    factor_values: List[Dict[str, Any]] = field(default_factory=list)
    derives_from: Optional[str] = None


@dataclass
class ISAProcess:
    """Represents a process in ISA-JSON."""

    process_id: str
    executes_protocol: str
    inputs: List[Dict[str, Any]] = field(default_factory=list)
    outputs: List[Dict[str, Any]] = field(default_factory=list)
    parameter_values: List[Dict[str, Any]] = field(default_factory=list)
    comments: List[Dict[str, str]] = field(default_factory=list)
    # FCS acquisition metadata (feature 1, merge plan Phase 1/2).  Additive and
    # default-empty so existing construction and serialization stay compatible;
    # Phase 2 populates these per sample process from the FCS summary.
    date: str = ""
    performer: str = ""


@dataclass
class ISAAssay:
    """Represents an assay in ISA-JSON."""

    assay_id: str
    assay_name: str
    measurement_type: Dict[str, str]
    technology_type: Dict[str, str]
    # Registry key that drove this assay (e.g. 'facs', 'calcein').  Used to
    # resolve the profile's assay-registry entry for FCS enrichment (feature 1,
    # merge plan Phase 1) and for registry-driven selection (Phase 3).
    assay_type_key: str = ""
    technology_platform: str = ""
    data_files: List[Dict[str, Any]] = field(default_factory=list)
    materials: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    process_sequence: List[ISAProcess] = field(default_factory=list)
    characteristic_categories: List[Dict[str, Any]] = field(default_factory=list)
    unit_categories: List[Dict[str, Any]] = field(default_factory=list)
    comments: List[Dict[str, str]] = field(default_factory=list)
    # Assay-level parameters (feature 1, merge plan Phase 1): FCS-derived
    # instrument exposure, e.g. ``{"name": "instrument", "value": "LSRFortessa"}``.
    parameters: List[Dict[str, str]] = field(default_factory=list)


@dataclass
class ISAStudy:
    """Represents a study in ISA-JSON."""

    study_id: str
    study_name: str
    study_title: str
    study_description: str
    submission_date: str
    public_release_date: str
    assays: List[ISAAssay] = field(default_factory=list)
    materials: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    protocols: List[Dict[str, Any]] = field(default_factory=list)
    process_sequence: List[ISAProcess] = field(default_factory=list)
    characteristic_categories: List[Dict[str, Any]] = field(default_factory=list)
    study_design_descriptors: List[Dict[str, str]] = field(default_factory=list)
    factors: List[Dict[str, Any]] = field(default_factory=list)
    unit_categories: List[Dict[str, Any]] = field(default_factory=list)
    people: List[Dict[str, Any]] = field(default_factory=list)
    publications: List[Dict[str, Any]] = field(default_factory=list)
    comments: List[Dict[str, str]] = field(default_factory=list)


@dataclass
class ISAInvestigation:
    """Represents an investigation in ISA-JSON."""

    investigation_id: str
    investigation_title: str
    investigation_description: str
    investigation_abstract: str
    submission_date: str
    public_release_date: str
    studies: List[ISAStudy] = field(default_factory=list)
    ontology_source_references: List[Dict[str, str]] = field(default_factory=list)
    people: List[Dict[str, Any]] = field(default_factory=list)
    publications: List[Dict[str, Any]] = field(default_factory=list)
    comments: List[Dict[str, str]] = field(default_factory=list)


class ISAJsonGenerator:
    """Generator for ISA-JSON files from experiment metadata."""

    def __init__(self, templates_root: str = "templates/assay_templates"):
        """
        Initialize the ISA-JSON generator.

        Args:
            templates_root: Root directory for assay templates
        """
        self.templates_root = templates_root
        self.classifier = ExperimentClassifier(templates_root)
        self.logger = logging.getLogger(__name__)

        # FCS acquisition summaries cached per experiment folder (feature 1,
        # Phase 1 of the merge plan).  Populated by :meth:`_extract_fcs_summary`
        # and consumed by the FCS enrichment helpers so repeated assays in the
        # same study do not re-read the FCS headers.
        self._fcs_summaries: Dict[str, Dict[str, Any]] = {}

        # Standard ontology sources
        self.ontology_sources = {
            "OBI": "http://purl.obolibrary.org/obo/obi.owl",
            "CHEBI": "http://purl.obolibrary.org/obo/chebi.owl",
            "UO": "http://purl.obolibrary.org/obo/uo.owl",
            "NCBITaxon": "http://purl.obolibrary.org/obo/ncbitaxon.owl",
            "EFO": "http://www.ebi.ac.uk/efo/efo.owl",
            "CL": "http://purl.obolibrary.org/obo/cl.owl",
            "UBERON": "http://purl.obolibrary.org/obo/uberon.owl",
            "PATO": "http://purl.obolibrary.org/obo/pato.owl",
        }

    # ── Parameter extraction ─────────────────────────────────────────────

    @staticmethod
    def _list_folder_contents(folder_path: Optional[str]):
        """Return (file_names, subfolder_names) for *folder_path* (rglob).

        File names are returned without directory prefixes; subdirectory
        names are the relative parts (no extension).  Missing/unreadable
        folders yield empty lists.
        """
        if not folder_path:
            return [], []
        try:
            root = Path(folder_path)
            if not root.is_dir():
                return [], []
            # File names are returned as RELATIVE POSIX paths (e.g.
            # ``D0/poriceRetina_...fcs``) so that subfolder context (such as
            # the ``D0``/``D1`` timepoint directories) is visible to the
            # factor rules; a bare file name would lose that context.
            file_names = sorted(
                {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
            )
            subfolder_names = sorted({p.name for p in root.rglob("*") if p.is_dir()})
            return file_names, subfolder_names
        except OSError:
            return [], []

    @staticmethod
    def _detect_assay_set_from_files(
        file_names: List[str],
        subfolder_names: Optional[List[str]] = None,
        folder_name: Optional[str] = None,
    ) -> List[str]:
        """Derive the assay set from ACTUAL file types, not name keywords.

        Name keywords alone spawn phantom assays (a folder named
        "Explant_DAPI_FACS_Sorafenib" does not contain DAPI-stained data if
        there are no DAPI files).  File types are the ground truth:

        * ``.fcs`` files -> ``facs`` (flow cytometry),
        * rich image files (``.czi``/``.tiff``/``.tif``/``.ndpi``/``.lif``)
          -> a name-refined microscopy assay (``tunel``/``dapi``/
          ``he_staining``/``gfap``/``calcein``), or plain ``microscopy``
          when the names carry no assay keyword,
        * ``.png``/``.jpg`` only -> ``microscopy`` (exported thumbnails),
        * ``.xlsx``/``.csv`` only -> ``data`` (spreadsheet measurements).

        Returns an ordered list of assay keys (deduplicated).
        """
        names = list(file_names or []) + list(subfolder_names or [])
        lower = [n.lower() for n in names]
        joined = "\n".join(lower)
        # The folder name carries the staining modality for histology
        # experiments whose FILE names carry no assay keyword (e.g.
        # "Explant_H und E Staining von Kryoschnitten" /
        # "Explant_Slidescanner von Paraffinschnitten ...").  It is consulted
        # for the brightfield/H&E refinement ONLY, so tunel/dapi/calcein/gfap
        # assays remain driven purely by file types (no phantom assays).
        folder_lower = (folder_name or "").lower()
        he_joined = joined + "\n" + folder_lower
        keys: List[str] = []

        def _add(key: str) -> None:
            if key and key not in keys:
                keys.append(key)

        has_fcs = any(n.endswith(".fcs") for n in lower)
        rich_exts = (".czi", ".tiff", ".tif", ".ndpi", ".lif", ".lifext")
        has_rich = any(n.endswith(e) for n in lower for e in rich_exts)
        has_png_jpg = any(n.endswith(e) for n in lower for e in (".png", ".jpg", ".jpeg"))
        has_spreadsheet = any(n.endswith(e) for n in lower for e in (".xlsx", ".csv", ".xls"))
        has_pzfx = any(n.endswith(".pzfx") for n in lower)

        # ELISA: plate-reader immunoassay.  Detected when the folder/file
        # names carry the "elisa" keyword together with a measurement table
        # (.xlsx) or a plate-reader export (.pzfx).  Takes precedence over the
        # image/spreadsheet heuristics so an ELISA experiment is not
        # misclassified as fluorescence microscopy (E74: "ELISA 450nm_540nm
        # … .xlsx" / "Auswertung ELISA.pzfx" / "ELISA IL6.pdf").
        if "elisa" in he_joined and (has_spreadsheet or has_pzfx):
            _add("elisa")
            return keys

        # Endotoxin / LAL: chromogenic endotoxin measurement by plate reader
        # (rFC Kit, NAT MAT KIT).  Detected when the folder/file names carry
        # an endotoxin keyword together with a measurement table
        # (.xlsx/.csv).  Takes precedence over the image/spreadsheet
        # heuristics so an endotoxin experiment is not misclassified as
        # fluorescence microscopy (Fix 1 / E117, E123, E127).
        endotoxin_kw = (
            "endotoxin" in he_joined
            or "chromogenic" in he_joined
            or "nat mat" in he_joined
            or re.search(r"(?<![a-z])rfc(?![a-z])", he_joined)
            or re.search(r"(?<![a-z])lal(?![a-z])", he_joined)
        )
        if endotoxin_kw and (has_spreadsheet or has_pzfx):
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
            _aliases = get_profile().get_type_name_aliases()
            for _type_name, _keywords in (get_profile().get_type_keywords() or {}).items():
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
            # files are band scans (``Proteine_..._GAPDH/NFkB_...``).  Checked
            # FIRST so a WB plate is not misclassified as plain fluorescence
            # microscopy (Fix 4 / E69).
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
            # H&E / brightfield histology: the "h und e" spelling may live in
            # the folder name (E48/E50), and whole-slide scans of paraffin
            # sections (``slidescanner`` / ``paraffin``) are H&E/brightfield
            # rather than fluorescence (E54).
            if (
                "h&e" in he_joined
                or "h & e" in he_joined
                or "h und e" in he_joined
                or "hematoxylin" in he_joined
                or "eosin" in he_joined
                or "slidescanner" in he_joined
                or "paraffin" in he_joined
            ):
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

        # Plot/thumbnail images (``.png``/``.jpg``) only trigger a
        # ``microscopy`` assay when there is NO flow data and NO rich image
        # data (Fix 7): a FACS folder full of exported plots would otherwise
        # spawn a spurious second "microscopy" assay listing the SAME
        # FCS/WSP files as the facs assay (E26, E29, E31, ...).
        if not has_fcs and not has_rich and has_png_jpg and not profile_keys:
            _add("microscopy")

        if not has_fcs and not has_rich and not has_png_jpg and has_spreadsheet:
            _add("data")

        # Register the profile-defined types that matched (see above).  Only
        # when recognizable measurement files exist — a name-only call must
        # keep its historic result.
        if has_recognizable:
            for key in profile_keys:
                _add(key)

        return keys

    @staticmethod
    def _detect_organism(
        file_names: List[str],
        subfolder_names: Optional[List[str]] = None,
        folder_name: Optional[str] = None,
    ) -> str:
        """Detect the organism from file/subfolder names AND the folder name.

        Freiburg flow files are named after their tissue: ``poriceRetina`` /
        ``PorcineRetina`` -> porcine (``Sus scrofa``); ``MZ`` / ``HRMVEC``
        -> human (``Homo sapiens``).  Slidescanner/TUNEL experiments on
        porcine retina inserts carry no ``porice`` token in the file names
        but the FOLDER name says so (``Explant_Retina auf Insert`` /
        ``Probeschnitte auf Insert`` / ``Augenbecher``), so the folder name
        is consulted as well.  Defaults to ``human``.
        """
        names = list(file_names or []) + list(subfolder_names or [])
        joined = " ".join(names).lower()
        if folder_name:
            joined = joined + " " + folder_name.lower()
        porcine_tokens = ("porice", "porcine", "explant", "insert", "augenbecher")
        if any(tok in joined for tok in porcine_tokens):
            return "porcine"
        if "mz" in joined or "hrmvec" in joined:
            return "human"
        return "human"

    def _get_factor_rules_extractor(self):
        """Return a :class:`FactorRulesExtractor` for the active profile.

        Returns ``None`` when the profile has no usable rules so callers
        can fall back to the hardcoded heuristics.
        """
        try:
            from utils.batch.factor_rules import FactorRulesExtractor

            rules_data = get_profile().get_factor_extraction_rules()
            if not rules_data or not rules_data.get("rules"):
                return None
            return FactorRulesExtractor(rules_data)
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.debug("Factor rules unavailable: %s", exc)
            return None

    # ── FCS enrichment (feature 1, merge plan Phase 1) ────────────────────

    def _assay_registry(self) -> Dict[str, Any]:
        """Return the assay registry (``assay_key -> config``) from the profile."""
        try:
            return get_profile().get_assay_types().get("assays") or {}
        except Exception:  # pragma: no cover - defensive
            return {}

    def _default_assay_key(self) -> str:
        """Return the registry's catch-all assay key (``calcein`` by core default)."""
        try:
            return get_profile().get_assay_types().get("default_assay") or "calcein"
        except Exception:  # pragma: no cover - defensive
            return "calcein"

    def _file_extension_map(self) -> Dict[str, List[str]]:
        """Map assay key -> file extensions from the registry's ``file_extensions``."""
        ext_map: Dict[str, List[str]] = {}
        for key, entry in self._assay_registry().items():
            if isinstance(entry, dict):
                ext_map[key] = list(entry.get("file_extensions") or [])
        return ext_map

    def _map_file_to_sample(
        self,
        filename: str,
        samples: List[Dict[str, Any]],
        aliases: Optional[Dict[str, Dict[str, List[str]]]] = None,
    ) -> Optional[str]:
        """Map a file to the best-matching sample ``@id`` via the shared engine.

        Thin wrapper over
        :meth:`utils.batch.factor_rules.FactorRulesExtractor.map_file_to_sample`
        (merge plan feature 2 / D1) so Path A uses the exact same
        delimited-token mapper as Path B.  Returns ``None`` when the profile
        has no rule engine or no sample scores above zero.
        """
        extractor = self._get_factor_rules_extractor()
        if extractor is None:
            return None
        return cast(Optional[str], extractor.map_file_to_sample(filename, samples, aliases))

    @staticmethod
    def _ensure_sample_comment(data_file: Dict[str, Any], sample_id: str) -> None:
        """Attach/replace the ``derivedFromSample`` comment on a data file."""
        comments = data_file.setdefault("comments", [])
        comments[:] = [c for c in comments if c.get("name") != "derivedFromSample"]
        comments.append({"name": "derivedFromSample", "value": sample_id})

    def _assign_files_to_assays(
        self,
        files: List[str],
        assay_keys: List[str],
        folder_root: Optional[Path] = None,
    ) -> Dict[str, List[str]]:
        """Assign files to assay keys: subdirectory context first, then extension.

        Port of ``ExperimentProcessor._assign_files_to_assays`` (merge plan
        feature 2 / D1): a directory named after an assay key wins (context
        aware), otherwise the registry's ``file_extensions`` decide, and a
        final fallback uses the registry's ``default_assay`` (or the first
        requested key) so no file is ever dropped.

        Args:
            files: File paths (absolute or relative to *folder_root*).
            assay_keys: Assay keys to distribute the files among.
            folder_root: Root used to resolve subdirectory context; required
                for relative paths (e.g. a ``FileInventory``'s relative
                entries).

        Returns:
            Mapping ``assay_key -> [file, ...]`` (keys with no files are
            included with an empty list).
        """
        ext_map = self._file_extension_map()
        result: Dict[str, List[str]] = {key: [] for key in assay_keys}
        if not assay_keys:
            return result

        def _key_for(path: Path, rel: Optional[Path]) -> str:
            parent_dir = ""
            if rel is not None and len(rel.parts) > 1:
                parent_dir = rel.parts[0].lower()
            # 1) Context-aware: a directory named after an assay wins.
            for key in assay_keys:
                k = key.lower()
                if parent_dir and (
                    parent_dir == k or (parent_dir.startswith(k) and k in parent_dir)
                ):
                    return key
            # 2) Extension-based assignment (registry-driven extensions).
            suffix = path.suffix.lower()
            for key in assay_keys:
                if suffix in ext_map.get(key, []):
                    return key
            # 3) Catch-all fallback.
            default_key = self._default_assay_key()
            return default_key if default_key in assay_keys else assay_keys[0]

        for entry in files:
            path = Path(entry)
            rel: Optional[Path] = None
            if folder_root is not None and not path.is_absolute():
                rel = path
            else:
                try:
                    if folder_root is not None:
                        rel = path.resolve().relative_to(folder_root.resolve())
                except (ValueError, OSError):
                    rel = None
            result[_key_for(path, rel)].append(entry)
        return result

    def _extract_fcs_summary(self, folder_path: Optional[str]) -> Dict[str, Any]:
        """Build the FCS acquisition summary for *folder_path* (best effort).

        Thin wrapper over
        :meth:`utils.batch.metadata_extractor.MetadataExtractor.extract_fcs_acquisition_summary`.
        Returns ``{}`` when the folder is missing or contains no ``.fcs`` files.
        Results are cached per folder so repeated assays in the same study do
        not re-read the FCS headers.
        """
        if not folder_path:
            return {}
        key = str(Path(folder_path).resolve())
        if key in self._fcs_summaries:
            return self._fcs_summaries[key]
        root = Path(folder_path)
        if not root.is_dir():
            return {}
        fcs_files = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".fcs"]
        if not fcs_files:
            return {}
        summary: Dict[str, Any] = {}
        try:
            from utils.batch.metadata_extractor import MetadataExtractor

            summary = MetadataExtractor().extract_fcs_acquisition_summary(str(root)) or {}
        except Exception:  # pragma: no cover - defensive
            self.logger.debug("FCS summary extraction failed", exc_info=True)
            summary = {}
        self._fcs_summaries[key] = summary
        return summary

    @staticmethod
    def _fcs_reagents(summary: Dict[str, Any]) -> List[str]:
        """Detected reagent names from the FCS acquisition summary markers.

        Falls back to the profile's ``fcs_markers`` channel-to-dye mapping
        when the summary carries no markers (mirrors
        ``ExperimentProcessor._reagents_from_fcs``).
        """
        reagents: List[str] = []
        for marker in summary.get("markers", []):
            dye = (marker.get("dye") or "").strip()
            if dye and dye not in reagents:
                reagents.append(dye)
        if not reagents:
            try:
                for _channel, marker in sorted(get_profile().get_fcs_markers().items()):
                    dye = (marker.get("dye") or "").strip()
                    if dye and dye not in reagents:
                        reagents.append(dye)
            except Exception:  # pragma: no cover - defensive
                pass
        return reagents

    def _fcs_enrich_assay(
        self,
        assay: ISAAssay,
        protocol: Optional[Dict[str, Any]],
        summary: Dict[str, Any],
        registry_entry: Optional[Dict[str, Any]],
    ) -> None:
        """Apply FCS-derived enrichment to *assay* and its *protocol* in place.

        Port of ``ExperimentProcessor._create_assays`` enrichment (merge plan
        feature 1): live/dead ``measurementType`` override, the instrument as
        an assay parameter, and the instrument + detected reagents as protocol
        parameters.  All behaviour is config-gated via the registry entry's
        ``fcs_enrichment`` / ``live_dead_measurement_type`` flags; a missing
        summary or registry entry is a no-op, so non-FCS assays are untouched.
        """
        summary = summary or {}
        entry = registry_entry or {}
        if not entry.get("fcs_enrichment"):
            return

        # Live/dead measurement-type override (config-driven).
        live_dead = entry.get("live_dead_measurement_type")
        if live_dead and summary.get("is_live_dead"):
            assay.measurement_type = dict(live_dead)

        instrument = summary.get("instrument") or ""
        if instrument and not any(p.get("name") == "instrument" for p in assay.parameters):
            assay.parameters.append({"name": "instrument", "value": instrument})

        if protocol is None:
            return
        protocol_id = protocol.get("@id", "")
        param_names = {
            (p.get("parameterName") or {}).get("annotationValue", "")
            for p in protocol.get("parameters", [])
        }
        if instrument and "instrument" not in param_names:
            protocol["parameters"].append(
                {
                    "@id": f"{protocol_id}#parameter/instrument",
                    "parameterName": {"annotationValue": "instrument"},
                }
            )
        for reagent in self._fcs_reagents(summary):
            if reagent not in param_names:
                protocol["parameters"].append(
                    {
                        "@id": f"{protocol_id}#parameter/{reagent}",
                        "parameterName": {"annotationValue": reagent},
                    }
                )

    @staticmethod
    def _fcs_enrich_description(
        description: str, summary: Dict[str, Any], factor_names: List[str]
    ) -> str:
        """Append FCS-derived details to a study description.

        Port of ``ExperimentProcessor._update_study_description`` (merge plan
        feature 1): Live/Dead note, instrument, acquisition date, and the
        detected factor names.  A ``{}`` summary leaves the description
        unchanged.
        """
        summary = summary or {}
        parts: List[str] = []
        if summary.get("is_live_dead"):
            parts.append("This experiment includes Live/Dead analysis.")
        instrument = summary.get("instrument") or ""
        if instrument:
            parts.append(f"FACS acquisition performed on {instrument}.")
        date = summary.get("acquisition_date_iso") or summary.get("acquisition_date") or ""
        if date:
            parts.append(f"Acquisition date: {date}.")
        if factor_names:
            parts.append(f"Factors: {', '.join(factor_names)}.")
        if not parts:
            return description
        return (description + " " + " ".join(parts)).strip()

    def _extract_experiment_metadata(
        self,
        folder_name: str,
        file_names: Optional[List[str]] = None,
        subfolder_names: Optional[List[str]] = None,
        text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Extract comprehensive metadata from an experiment folder name.

        Parses the naming convention: E{id}_{CellType}_{AssayType}_{Compounds}_{Conditions}

        When ``file_names`` (and optionally ``subfolder_names``) are
        provided, the declarative rules from
        ``factor_extraction_rules.json`` are evaluated first via
        :class:`utils.batch.factor_rules.FactorRulesExtractor`; any factor
        the rules produce (e.g. ``donor``, ``treatment``, ``concentration``)
        takes precedence over the hardcoded regex heuristics below.  The
        heuristics are kept as core fallbacks (experiment ID ``^E\\d+``,
        sample count ``n=``, time points, ...) so behaviour is unchanged
        when no rule fires.

        Args:
            folder_name: Experiment folder name
            file_names: Optional file names (with or without extensions)
                to scan for factor extraction
            subfolder_names: Optional subdirectory names to scan (rules
                with ``scan_subfolders: true``)
            text: Optional free text (ELN prose/condition lines) scanned by
                rules with ``scan_text: true``.  Name-derived values keep
                precedence.

        Returns:
            Dictionary with extracted metadata (including optional keys
            ``factor_values`` and ``factor_combinations`` when a rule fires)
        """
        meta: Dict[str, Any] = {
            "experiment_id": "",
            "cell_types": [],
            "assay_types": [],
            "protein_variants": [],
            "drugs": [],
            "concentrations": [],
            "concentrations_raw": [],
            "concentration_units": {},
            "time_points_hours": [],
            "sample_counts": [],
            "controls": [],
            "organism": "human",
        }

        name_lower = folder_name.lower()

        # Extract experiment ID using the configured experiment-folder pattern.
        exp_pattern, _exp_group = get_profile().get_experiment_folder_pattern()
        exp_id_match = exp_pattern.match(folder_name)
        if exp_id_match:
            if _exp_group:
                try:
                    meta["experiment_id"] = exp_id_match.group(_exp_group)
                except (IndexError, re.error):
                    meta["experiment_id"] = exp_id_match.group(0)
            else:
                meta["experiment_id"] = exp_id_match.group(0)

        # Extract cell/tissue types (profile-driven keywords)
        for keyword, cell_key in _get_cell_type_map().items():
            if keyword in folder_name:
                meta["cell_types"].append(cell_key)

        # Extract assay types from ACTUAL file types (ground truth), with
        # folder-name keywords as a fallback only when no files are known.
        # Name keywords alone spawn phantom assays (a folder named
        # "Explant_DAPI_FACS_Sorafenib" implies DAPI data that may not exist).
        detected_assays = self._detect_assay_set_from_files(
            file_names or [], subfolder_names or [], folder_name
        )
        if detected_assays:
            for key in detected_assays:
                if key not in meta["assay_types"]:
                    meta["assay_types"].append(key)
        elif file_names is None:
            # No file listing available (standalone name-only call): fall back
            # to the profile's folder-name keywords.
            assay_keywords: List[str] = []
            for _type, keywords in get_profile().get_type_keywords().items():
                assay_keywords.extend(keywords)
            for keyword in assay_keywords:
                if keyword and keyword.lower() in name_lower:
                    key = (
                        "calcein"
                        if keyword == "calceinassay"
                        else ("wb" if keyword == "western" else keyword)
                    )
                    if key not in meta["assay_types"]:
                        meta["assay_types"].append(key)

        # ── Declarative factor rules (factor_extraction_rules.json) ──
        # The rule engine is consulted unconditionally on every conversion;
        # rule-derived values take precedence per factor and the generic
        # heuristics below stay as fallbacks for factors a rule did not
        # produce.  With no active rules the pipeline proceeds with an
        # empty-factor path.
        extractor = self._get_factor_rules_extractor()
        if extractor is not None:
            try:
                # Defect S10: scan the de-glued folder/file names so a
                # construct written ``pVV019Eylea`` is not truncated.
                result = extractor.extract(
                    _split_glued_pvv(folder_name),
                    [_split_glued_pvv(str(name)) for name in (file_names or [])],
                    subfolder_names,
                    text=text,
                )
                if result is not None:
                    factor_values, combinations = result
                    meta["factor_values"] = {k: sorted(v) for k, v in factor_values.items()}
                    meta["factor_combinations"] = combinations

                    treatments = factor_values.get("treatment")
                    if treatments:
                        for t in sorted(treatments):
                            label = _get_protein_names().get(t, t)
                            if label not in meta["drugs"]:
                                meta["drugs"].append(label)

                    concentrations = factor_values.get("concentration")
                    if concentrations:
                        for c in sorted(concentrations):
                            # Split the glued unit suffix (e.g. "0.015um",
                            # "15mm") from the number so the REAL unit
                            # (mM vs µM) is preserved alongside the float.
                            um = re.search(
                                r"(uM|mM|µM|ug/ml|µg/ml)\s*$", c, re.IGNORECASE
                            )
                            unit = (um.group(1).lower().replace("µ", "u") if um else "um")
                            num = re.sub(r"[^0-9,.]", "", c).replace(",", ".")
                            try:
                                fval = float(num)
                            except ValueError:
                                continue
                            if fval not in meta["concentrations"]:
                                meta["concentrations"].append(fval)
                                meta["concentrations_raw"].append(c)
                                meta["concentration_units"][fval] = (
                                    "mM"
                                    if unit == "mm"
                                    else ("ug/ml" if unit == "ug/ml" else "uM")
                                )

                    variants = factor_values.get("protein_variant") or factor_values.get(
                        "protein_variants"
                    )
                    if variants:
                        for pv in sorted(variants):
                            label = _get_protein_names().get(pv, pv)
                            if label not in meta["protein_variants"]:
                                meta["protein_variants"].append(label)
            except Exception as exc:  # pragma: no cover - defensive
                self.logger.debug("Factor rule extraction failed: %s", exc)

        # Extract known drug/treatment names (profile name maps).  Drugs are
        # matched against the FOLDER name AND the file names: Freiburg
        # slidescanner/TUNEL experiments name the compound in the FILES
        # (e.g. "Amfenac 0,015uM.ndpi") while the folder only says "Explant".
        scan_names = [_split_glued_pvv(folder_name)] + [
            _split_glued_pvv(str(name)) for name in (file_names or [])
        ]
        for drug_key in _get_drug_names():
            needle = drug_key.lower()
            if any(needle in n.lower() for n in scan_names):
                if drug_key not in meta["drugs"]:
                    meta["drugs"].append(drug_key)

        # Protein variants: profile protein-name keys matched against the
        # folder name and file names (same generic mechanism as the drug
        # matching above).
        for protein_key in _get_protein_names():
            needle = protein_key.lower()
            if any(needle in n.lower() for n in scan_names):
                if protein_key not in meta["protein_variants"]:
                    meta["protein_variants"].append(protein_key)

        # Extract concentrations (e.g., "50uM", "0.5uM", "50,100,150uM").
        # MERGE with rule-engine values instead of overwriting: the rule
        # engine may already have captured mM concentrations that this
        # uM-only regex would wipe out.
        conc_patterns = re.findall(r"(\d+(?:[,.]\d+)?)\s*uM", folder_name, re.IGNORECASE)
        for c in conc_patterns:
            fval = float(c.replace(",", "."))
            if fval not in meta["concentrations"]:
                meta["concentrations"].append(fval)
                meta["concentrations_raw"].append(c)
                meta["concentration_units"][fval] = "uM"

        # Extract sample counts (n=1, n=2, etc.)
        sample_counts = re.findall(r"n\s*=\s*(\d+)", folder_name, re.IGNORECASE)
        if sample_counts:
            meta["sample_counts"] = [int(n) for n in sample_counts]

        # Extract time points (48h, 6h, 24h, etc.)
        time_points = re.findall(r"(\d+)h", folder_name, re.IGNORECASE)
        if time_points:
            meta["time_points_hours"] = [int(t) for t in time_points]

        # Extract control references
        if "Control" in folder_name or "Ctrl" in folder_name:
            meta["controls"].append("control")
        if "negativ" in folder_name:
            meta["controls"].append("negative")
        if "positiv" in folder_name:
            meta["controls"].append("positive")

        # Default assay type if none detected
        if not meta["assay_types"]:
            meta["assay_types"].append("microscopy")

        # Default cell type if none detected
        if not meta["cell_types"]:
            meta["cell_types"].append("unknown")

        # Time points may live in SUBFOLDER names (e.g. "48h/", "24h/") or
        # in FILE names (e.g. "Amfenac 0,0015mM 6h.ndpi"), not just the
        # folder name: scan both.
        for nm in list(subfolder_names or []) + list(file_names or []):
            for t in re.findall(r"(\d+)h", nm, re.IGNORECASE):
                val = int(t)
                if val not in meta["time_points_hours"]:
                    meta["time_points_hours"].append(val)

        # Organism: detect from file/subfolder names AND the folder name
        # (poriceRetina / PorcineRetina / "Explant" / "Insert" -> porcine,
        # MZ / HRMVEC -> human) instead of defaulting every study to
        # "human".
        meta["organism"] = self._detect_organism(
            file_names or [], subfolder_names or [], folder_name
        )

        return meta

    @staticmethod
    def _format_concentration(value: float, meta: Dict[str, Any]) -> str:
        """Format a concentration float WITH its real unit (Fix 2).

        The parsed unit is preserved alongside the float in
        ``meta["concentration_units"]`` (float -> "uM"/"mM").  Previously the
        unit was stripped and every concentration was labelled ``µM`` in
        titles/descriptions even when the source said ``mM``.
        """
        unit = meta.get("concentration_units", {}).get(value)
        if unit == "mM":
            return f"{value:g} mM"
        return f"{value:g} µM"

    @staticmethod
    def _format_combo_concentration(value: str) -> str:
        """Format a rule-engine concentration value for titles/descriptions.

        Rule-engine concentration values carry a glued unit suffix
        (``"15mm"``, ``"0.015um"``, ``"0.5%"``).  Strip the suffix, render the
        number with its real unit (mM vs µM vs %), and deduplicate by the
        resulting display string.  Used for the actual-sample treatment/concentration
        list in the study title (Issue 6), where the concentrations come from
        the rule-derived sample combinations rather than the experiment name.
        """
        s = str(value)
        low = s.lower()
        if low.endswith("ug/ml") or low.endswith("µg/ml"):
            num, unit = s[:-5], "µg/ml"
        elif low.endswith("mm"):
            num, unit = s[:-2], "mM"
        elif low.endswith("um") or low.endswith("μm"):
            num, unit = s[:-2], "µM"
        elif low.endswith("%"):
            num, unit = s[:-1], "%"
        else:
            return s
        try:
            return f"{float(num.replace(',', '.')):g} {unit}"
        except ValueError:
            return f"{num} {unit}"

    @staticmethod
    def _unit_term_for_value(value: str) -> Dict[str, str]:
        """Pick the ontology unit term for a rule-engine concentration value
        (Fix 2 / Fix 3).  Values carry a glued unit suffix: anything ending in
        ``mm`` is millimolar, anything ending in ``%`` is a percent dilution
        (PATO_0000033), and everything else defaults to micromolar.
        """
        low = str(value).lower()
        if re.search(r"(u|µ)g/ml\s*$", low):
            # Mass concentration (e.g. "500ug/ml") — NOT a molar unit; the
            # previous blanket micromolar default mislabelled every
            # mass-concentration value in profiles that use µg/ml.
            return ONTOLOGY["microgram_per_milliliter"]
        if re.search(r"mg/ml\s*$", low):
            # Mass concentration "36mg/ml" (ELN excipient dose).
            return ONTOLOGY["milligram_per_milliliter"]
        if re.search(r"mm\s*$", low):
            return ONTOLOGY["millimolar"]
        if low.rstrip().endswith("%"):
            return ONTOLOGY["percent"]
        return ONTOLOGY["micromolar"]

    def _build_study_description(
        self,
        exp_id: str,
        meta: Dict[str, Any],
        folder_name: str,
        fcs_summary: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, str]:
        """
        Build a descriptive title and description from extracted metadata.

        Args:
            exp_id: Experiment identifier
            meta: Extracted experiment metadata
            folder_name: Original experiment folder name
            fcs_summary: Optional FCS acquisition summary (feature 1, merge
                plan Phase 1).  When provided, the description is enriched
                with Live/Dead, instrument, acquisition-date and factor notes
                (see :meth:`_fcs_enrich_description`).

        Returns:
            Tuple of (title, description)
        """
        parts = []

        # Cell type (display labels from the cell-type registry config)
        cell_registry = get_profile().get_cell_types().get("cell_types", {})
        cell_names = {
            k: (v.get("display", k) if isinstance(v, dict) else v) for k, v in cell_registry.items()
        }
        cell_str = " and ".join(cell_names.get(ct, ct) for ct in meta["cell_types"])
        parts.append(cell_str)

        # Assay types
        assay_names = {
            "calcein": "Calcein AM viability assay",
            "facs": "fluorescence-activated cell sorting (FACS) analysis",
            "slidescanner": "whole-slide scanning microscopy",
            "dapi": "DAPI staining and flow cytometry",
            "tunel": "TUNEL staining for apoptosis detection",
            "gfap": "GFAP immunohistochemistry staining",
            "elisa": "ELISA immunoassay",
            "wb": "Western blot analysis",
            "microscopy": "microscopy",
            "frap": "FRAP",
        }
        assay_strs = [assay_names.get(a, a) for a in meta["assay_types"]]

        # Treatment info (Issue 6: title pollution).  When the rule engine
        # produced sample combinations (the actual samples), derive the
        # treatment and concentration list from THOSE so the title only lists
        # treatments/concentrations that actually exist in the study (and no
        # phantom concentrations parsed from the experiment name, e.g. the
        # 0.022/0.046 µM misparsed from pVV022/pVV046 protein names).  Fall
        # back to the experiment-name metadata when no combinations exist.
        treatments = []
        combo_concs: List[str] = []
        concs_display: List[str] = []
        protein_names = _get_protein_names()
        drug_names = _get_drug_names()
        combinations = meta.get("factor_combinations")
        if combinations:
            for combo in combinations:
                t = str(combo.get("treatment", ""))
                if not t:
                    continue
                label = protein_names.get(t, t)
                if label not in treatments:
                    treatments.append(label)
                c = combo.get("concentration")
                if c:
                    combo_concs.append(str(c))
            for c in combo_concs:
                disp = self._format_combo_concentration(c)
                if disp not in concs_display:
                    concs_display.append(disp)
        else:
            for pv in meta["protein_variants"]:
                label = protein_names.get(pv, pv)
                treatments.append(label)
            for drug in meta["drugs"]:
                label = drug_names.get(drug, drug)
                if label not in treatments:
                    treatments.append(label)

        treatment_str = ""
        if treatments:
            treatment_str = f" with treatments: {', '.join(treatments)}"
            if concs_display:
                treatment_str += f" at concentrations {', '.join(concs_display)}"
            elif meta["concentrations"]:
                treatment_str += " at concentrations " + ", ".join(
                    self._format_concentration(c, meta) for c in meta["concentrations"]
                )

        assay_part = assay_strs[0] if len(assay_strs) == 1 else "Multi-assay analysis"
        title = f"{exp_id}: {assay_part} on {cell_str}{treatment_str}"

        defaults = get_profile().get_investigation_defaults()
        project_name = defaults.get("project_name", "")
        desc_template = defaults.get(
            "study_description_template",
            "This study covers experiment {exp_id}.",
        )
        desc_parts = [
            desc_template.format(exp_id=exp_id, project_name=project_name),
            f"Biological material: {cell_str}.",
            f"Assays performed: {'; '.join(assay_strs)}.",
        ]
        if treatments:
            desc_parts.append(f"Treatments tested: {', '.join(treatments)}.")
        if concs_display:
            desc_parts.append("Concentrations: " + ", ".join(concs_display) + ".")
        elif meta["concentrations"]:
            desc_parts.append(
                "Concentrations: "
                + ", ".join(self._format_concentration(c, meta) for c in meta["concentrations"])
                + "."
            )
        if meta["time_points_hours"]:
            desc_parts.append(
                f"Time points: {', '.join(f'{t}h' for t in meta['time_points_hours'])}."
            )
        if meta["sample_counts"]:
            desc_parts.append(
                f"Biological replicates: {', '.join(f'n={n}' for n in meta['sample_counts'])}."
            )
        if meta["controls"]:
            desc_parts.append(f"Controls included: {', '.join(meta['controls'])}.")

        description = " ".join(desc_parts)

        # FCS-derived enrichment (feature 1, merge plan Phase 1): Live/Dead
        # note, instrument, acquisition date and detected factors.  No-op
        # when no FCS summary is available (non-FCS experiments).
        if fcs_summary:
            factor_names = sorted(meta.get("factor_values", {}).keys())
            description = self._fcs_enrich_description(description, fcs_summary, factor_names)

        return title, description

    # ── Study generation ─────────────────────────────────────────────────

    @staticmethod
    def _dedupe_labels(values: List[str]) -> List[str]:
        """Drop duplicate display labels ("PPEP-1" vs "PPEP1", "pVV022" vs
        "pVV022 protein variant") while preserving first-seen order."""
        def norm(s: str) -> str:
            return re.sub(r"[^a-z0-9]", "", s.lower())

        kept: List[str] = []
        kept_norms: List[str] = []
        for value in values:
            n = norm(value)
            if not n:
                continue
            dup = False
            for prev in kept_norms:
                # Skip only when the candidate is redundant: equal to a kept
                # label, or a >=3-char fragment contained in a MORE specific
                # kept label ("pVV022" in "pVV022 protein variant").  The
                # reverse direction must not fire or a short kept label
                # ("PP") would swallow a longer candidate ("PPEP-1").
                if n == prev or (len(n) >= 3 and n in prev):
                    dup = True
                    break
            if not dup:
                kept.append(value)
                kept_norms.append(n)
        return kept

    def _build_study_comments(
        self, exp_meta: Dict[str, Any], folder_name: str
    ) -> List[Dict[str, str]]:
        """Build the study-level comment list shared by both study builders.

        Includes the provenance comments plus the rule-engine aggregates that
        per-sample combinations cannot carry (one value per factor per
        sample): every treatment/protein token the engine extracted is listed
        so nothing extracted from the folder names is invisible in the output.
        """
        comments = [
            {"name": "Experiment ID", "value": exp_meta.get("experiment_id", "")},
            {"name": "Original folder name", "value": folder_name},
            {"name": "Cell types detected", "value": ", ".join(exp_meta.get("cell_types", []))},
            {"name": "Assay types detected", "value": ", ".join(exp_meta.get("assay_types", []))},
        ]
        drugs = self._dedupe_labels(list(exp_meta.get("drugs") or []))
        variants = self._dedupe_labels(list(exp_meta.get("protein_variants") or []))
        if exp_meta.get("eln"):
            # Group-7 defect S5: for an ELN record the arm-level treatment
            # values are the canonical panel (pVV018 + pVV022), while the
            # rule-engine ``drugs`` list keeps only the first match and uses
            # the display name ("pVV022 protein variant").  Prefer the arm
            # panel when the study carries one.
            declared_treatments = self._dedupe_labels(
                [
                    str(item)
                    for item in (exp_meta.get("factor_values") or {}).get(
                        "treatment"
                    )
                    or []
                    if str(item).lower().startswith("pvv")
                ]
            )
            if declared_treatments:
                drugs = declared_treatments
        # Group-7 defect S5: the rule engine keeps ONE treatment per scanned
        # name, so a two-protein series (120155/120317/120376/122150) listed
        # only its first protein.  Every protein variant the study carries is
        # a treatment of the series, so the comment lists the full panel.
        for variant in variants:
            if variant not in drugs:
                drugs.append(variant)
        if drugs:
            # Deterministic order (34554 flipped "pVV048, pVV024" vs
            # "pVV024, pVV048" between runs because the panel came from a
            # set): the comment is provenance, never run-order dependent.
            comments.append(
                {"name": "Treatments detected", "value": ", ".join(sorted(drugs))}
            )
        if variants:
            comments.append(
                {
                    "name": "Protein variants detected",
                    "value": ", ".join(variants),
                }
            )
        comments.extend(self._eln_observation_comments(exp_meta))
        return comments

    @staticmethod
    def _eln_observation_comments(
        exp_meta: Dict[str, Any],
    ) -> List[Dict[str, str]]:
        """Return the qualitative ELN observations worth a study comment.

        Group-7 defect S7 (120317): the record states that pre-cleaving the
        protein for an hour *before* adding PEG made the sample aggregate even
        more, and that the additive interacts with the phase separation.  That
        observation is the result of the record, so it must travel with the
        study instead of living only in the ELN XML.  A rerun at a lower
        protein dose (122150: "the 40 and 20 uM was a lot … so try 4 uM") is
        likewise documented as a comment, never as an extra arm.
        """
        eln = exp_meta.get("eln") or {}
        text = " ".join(
            [str(eln.get("title") or ""), str(eln.get("plain_text") or "")]
        )
        comments: List[Dict[str, str]] = []
        if re.search(r"precleav", text, re.IGNORECASE):
            observation = re.search(
                r"[^.\n]*\b(?:aggregat\w*)[^.\n]*[.\n]", text, re.IGNORECASE
            )
            if observation:
                comments.append(
                    {
                        "name": "Pre-cleavage observation",
                        "value": observation.group(0).strip(),
                    }
                )
        rerun = re.search(
            r"[^.\n]*\bwas[ \t]+a[ \t]+lot\b[^.\n]*[.\n]"
            r"|[^.\n]*\bso[ \t]+try[ \t]+\d+(?:[.,]\d+)?[ \t]*(?:uM|µM)[^.\n]*",
            text,
            re.IGNORECASE,
        )
        if rerun and re.search(r"(?:uM|µM)", rerun.group(0), re.IGNORECASE):
            comments.append(
                {"name": "Follow-up dose documented", "value": rerun.group(0).strip()}
            )
        return comments

    # ── ELN (ResearchSpace) sidecar integration ──────────────────────────

    #: Sibling sidecar suffix written by ``utils.batch.eln_archive``.
    _ELN_SIDECAR_SUFFIX = ".eln.json"

    def _load_eln_sidecar(self, folder_path: Optional[str]) -> Optional[Dict[str, Any]]:
        """Load the ``<folder>.eln.json`` sidecar beside *folder_path*.

        The sidecar is written **beside** the payload folder (never inside it)
        so :meth:`_list_folder_contents` cannot pick it up as a data file.
        Returns ``None`` when the folder has no sidecar or it is unreadable.
        """
        if not folder_path:
            return None
        folder = Path(folder_path)
        sidecar = folder.parent / f"{folder.name}{self._ELN_SIDECAR_SUFFIX}"
        if not sidecar.is_file():
            return None
        try:
            with open(sidecar, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.warning("Unreadable ELN sidecar %s: %s", sidecar, exc)
            return None
        return data if isinstance(data, dict) else None

    def _extract_eln_conditions(
        self, eln: Dict[str, Any], exp_name: str
    ) -> Tuple[List[Dict[str, str]], Dict[str, Set[str]]]:
        """Turn the sidecar ``conditions[]`` into one factor combination each.

        Every condition/well line becomes one sample seed: the condition text
        is run through the rule engine's ``scan_text`` rules and the well
        position is added as a ``well`` factor (so duplicate condition lines
        at different wells stay distinct).  A condition without any extracted
        factor still yields ``{"well": <label>}`` — the sample seed contract
        is one sample per condition line.

        Before seeding, the INM post-pass (:meth:`_apply_condition_semantics`)
        derives the agent doses an arm names without a number (``+ Eylea +
        PPEP1 (dil. to VH)``), the per-arm VH dilution, and the control
        typing (YFP specificity, PBS/DPBS buffer).  A VH-diluted counterpart
        row then inherits its source arm's modifiers/controls
        (:meth:`_inherit_vh_semantics`).

        Returns:
            ``(combinations, factor_values)`` in document order.
        """
        conditions = eln.get("conditions") or []
        extractor = self._get_factor_rules_extractor()
        combos: List[Dict[str, str]] = []
        combo_texts: List[str] = []
        factor_values: Dict[str, Set[str]] = {}
        doc_text = " ".join(
            [str(eln.get("title") or ""), str(eln.get("plain_text") or "")]
        )
        control_formulations = self._eln_control_formulations(doc_text)
        for condition in conditions:
            if not isinstance(condition, dict):
                continue
            text = str(condition.get("text") or "").strip()
            # Group-6 structured arms carry explicit ``factors`` that are the
            # ground truth (defects S1-S6).  Re-deriving them from the text
            # would re-collapse multi-agent doses (last-value-wins) and stamp
            # a document stock dose on every arm, so the structured combo is
            # used verbatim and the text extractor is skipped.
            authoritative = (
                bool(condition.get("authoritative"))
                and isinstance(condition.get("factors"), dict)
            )
            condition_combos: List[Dict[str, str]] = []
            arm_excipients: List[str] = []
            if authoritative:
                condition_combos = [dict(condition["factors"])]
            elif extractor is not None and text:
                try:
                    result = extractor.extract(exp_name, [], None, text=text)
                except Exception as exc:  # pragma: no cover - defensive
                    self.logger.debug("ELN condition factor extraction failed: %s", exc)
                    result = None
                if result is not None:
                    values, extracted = result
                    condition_combos = extracted or []
                    self._prune_construct_treatments(values, condition_combos)
                    arm_excipients = sorted(values.get("excipient") or [])
                    for name, items in values.items():
                        factor_values.setdefault(name, set()).update(items)
            well = str(condition.get("well") or "").strip()
            # An unparsable-map placeholder carries no real plate position;
            # label it with a ``condition`` factor (never a fake well) so the
            # sample is documented without inventing a coordinate.
            unparsable = bool(condition.get("unparsable"))
            # A single condition line can itself enumerate a dimension (e.g.
            # "1%, 0.75% and 0.5%"; the engine then returns several combos).
            # Emit one sample seed per combo, keeping the well label unique.
            seed_combos = condition_combos or [{}]
            for sub_index, seed in enumerate(seed_combos):
                combo = dict(seed)
                # INM post-pass: per-arm derived doses / VH dilution / controls
                # (Group-3 defects S5, S9).  Runs before the well label so the
                # derived factor values flow into the declared value set.
                if not authoritative:
                    self._apply_condition_semantics(
                        combo, text, doc_text, control_formulations
                    )
                    self._attach_arm_excipients(
                        combo, arm_excipients, text, doc_text
                    )
                for name, value in self._expand_combo_items(combo):
                    if name in ("well", "condition"):
                        continue
                    factor_values.setdefault(name, set()).add(str(value))
                combo_texts.append(text)
                if well:
                    combo["well"] = (
                        well if len(seed_combos) == 1 else f"{well}.{sub_index + 1}"
                    )
                elif unparsable:
                    label = str(condition.get("label") or "condition")
                    combo["condition"] = (
                        label if len(seed_combos) == 1 else f"{label}.{sub_index + 1}"
                    )
                elif not combo.get("well"):
                    # Prose-derived conditions have no well position; their
                    # condition label still marks them as intentional samples
                    # (protected from the orphan-sample drop).
                    label = str(condition.get("label") or "condition")
                    combo["well"] = (
                        label if len(seed_combos) == 1 else f"{label}.{sub_index + 1}"
                    )
                if combo.get("well"):
                    factor_values.setdefault("well", set()).add(combo["well"])
                if combo.get("condition"):
                    factor_values.setdefault("condition", set()).add(
                        combo["condition"]
                    )
                combos.append(combo)
        # A "diluted to VH" counterpart row inherits the modifier/control of
        # the arm it dilutes (34554 H4 after G4, 36393 J8 after I8).
        self._inherit_vh_semantics(combos, combo_texts)
        return combos, factor_values

    @staticmethod
    def _prune_construct_treatments(
        values: Dict[str, Set[str]], combos: List[Dict[str, str]]
    ) -> None:
        """Drop construct proteins that are only mentioned as a modifier.

        "without MBP" / "wo PPEP1" extract both a ``modifier`` and a
        ``treatment`` value; the construct is a *removed* component, not the
        protein under study.  When the text names no other treatment, the
        sample keeps the modifier (and its concentrations/excipients) but no
        phantom MBP/PPEP1/YFP/ZZ treatment.
        """
        modifiers = {str(m) for m in (values.get("modifier") or set())}
        banned = {
            mod.split(" ", 1)[1].upper()
            for mod in modifiers
            if mod.startswith("ohne ") and " " in mod
        }
        if not banned:
            return
        remaining = {
            t for t in (values.get("treatment") or set()) if str(t).upper() not in banned
        }
        if remaining:
            values["treatment"] = remaining
        else:
            values.pop("treatment", None)
        for combo in combos:
            treatment = str(combo.get("treatment", ""))
            if treatment and treatment.upper() in banned:
                combo.pop("treatment", None)

    @staticmethod
    def _bare_protocol_name(proto_name: str) -> str:
        """Strip every leading ``#protocol/`` segment from *proto_name*.

        Defect S8: the documentation assay's process already carries
        ``executes_protocol="#protocol/documentation"``; the study-level
        declaration prefixes ``#protocol/`` again, producing the dangling
        ``#protocol/#protocol/documentation``.  Normalising first means the id
        is prefixed exactly once.
        """
        name = str(proto_name or "")
        while name.startswith("#protocol/"):
            name = name[len("#protocol/"):]
        return name

    @staticmethod
    def _normalize_pvv_label(value: str) -> str:
        """Return the canonical zero-padded construct label (``pVV19``→``pVV019``).

        Defect S10: the folder name glues a construct to the following token
        (``pVV019Eylea``), and the ``pVV\\d+`` treatment regex backtracks to
        ``pVV01`` (the negative look-ahead only rejects a trailing letter, so
        the last digit is dropped).  Any ``pVV`` value is re-rendered from its
        digits (the truncated ``pVV01`` keeps its digits but a well-formed
        ``pVV19`` is zero-padded).
        """
        known = {"6", "11", "18", "19", "21", "22", "23", "24", "46", "48"}
        match = re.match(r"^pVV[ \t]*0*(\d{1,3})(?:[A-Za-z].*)?$", str(value), re.IGNORECASE)
        if not match or match.group(1) not in known:
            return str(value)
        return f"pVV{int(match.group(1)):03d}"

    @classmethod
    def _normalize_pvv_treatments(cls, values: Dict[str, Set[str]]) -> None:
        """Normalise every ``treatment`` value to the canonical pVV spelling."""
        treatments = values.get("treatment")
        if not treatments:
            return
        normalised: Set[str] = set()
        for value in treatments:
            text = str(value)
            if text.lower().startswith("pvv"):
                normalised.add(cls._normalize_pvv_label(text))
            else:
                normalised.add(text)
        values["treatment"] = normalised

    @staticmethod
    def _strip_series_modifiers(
        values: Dict[str, Set[str]], combos: List[Dict[str, Any]]
    ) -> None:
        """Drop Series metadata (``repeat v2`` / ``reproducibility``) from modifiers.

        Defect S7: these are record-level ``Series`` comments, not per-sample
        conditions.  Keeping them as modifiers made every sample of 117661 /
        115076 carry a series tag.
        """
        pattern = re.compile(r"^repeat[ \t]+v\d+$|^reproducibility$", re.IGNORECASE)
        modifiers = values.get("modifier")
        if modifiers:
            cleaned = {value for value in modifiers if not pattern.match(str(value))}
            if cleaned:
                values["modifier"] = cleaned
            else:
                values.pop("modifier", None)
        for combo in combos:
            modifier = combo.get("modifier")
            if isinstance(modifier, str):
                if pattern.match(modifier):
                    combo.pop("modifier", None)
            elif isinstance(modifier, (list, tuple, set)):
                remaining = [str(item) for item in modifier if not pattern.match(str(item))]
                if remaining:
                    combo["modifier"] = remaining[0] if len(remaining) == 1 else remaining
                else:
                    combo.pop("modifier", None)

    @staticmethod
    def _eln_record_absence_modifiers(eln: Dict[str, Any]) -> List[str]:
        """Return record-wide ``ohne <component>`` absence modifiers.

        Defect S5: ``… S5.3 without BSA`` (117905) and ``… as well as without
        BSA`` (115076) state an absence for the *whole* record, but the arms
        also carry a ±PPEP1 sign modifier, which suppresses the document-level
        modifier merge.  Only components that are never part of a ± axis are
        returned (BSA here), so a ``with and without PPEP1`` axis stays an
        axis.
        """
        text = " ".join(
            [str(eln.get("title") or ""), str(eln.get("plain_text") or "")]
        )
        modifiers: List[str] = []
        if re.search(
            r"without\s+(?:addition\s+of\s+)?BSA(?![A-Za-z])", text, re.IGNORECASE
        ) and not re.search(
            r"with\s+(?:and|or)\s+without\s+BSA", text, re.IGNORECASE
        ):
            modifiers.append("ohne BSA")
        return modifiers

    #: Agent-to-protein working-dose ratios stated by the INM ELN prose
    #: ("1 uM per 20 uM protein", "1 ul Eylea (16 uM in final solution)" at
    #: 20 uM protein).  Used only for arms that *name* the agent without a
    #: number; never applied to ``ohne PPEP1`` or agent-omitting arms.
    _INM_AGENT_RATIOS = {"eylea_concentration": 0.8, "ppep1_concentration": 0.05}

    @staticmethod
    def _format_dose(value: float) -> str:
        """Format a derived molar dose the way the rule engine emits it."""
        text = f"{value:.4f}".rstrip("0").rstrip(".")
        return f"{text}um"

    @staticmethod
    def _numeric_protein_concentration(combo: Dict[str, str]) -> Optional[float]:
        """Return the numerical protein concentration of *combo*, if any."""
        raw = str(combo.get("protein_concentration") or "").strip()
        match = re.search(r"(\d+(?:[.,]\d+)?)", raw)
        if not match:
            return None
        try:
            return float(match.group(1).replace(",", "."))
        except ValueError:  # pragma: no cover - defensive
            return None

    @staticmethod
    def _add_combo_modifier(combo: Dict[str, Any], value: str) -> None:
        """Add *value* to a combo's modifiers (string or list, deduplicated)."""
        existing = combo.get("modifier")
        if isinstance(existing, str) and existing:
            values = [existing]
        elif isinstance(existing, (list, tuple, set)):
            values = [str(item) for item in existing]
        else:
            values = []
        if value not in values:
            values.append(value)
        if values:
            combo["modifier"] = values[0] if len(values) == 1 else values

    @staticmethod
    def _drop_combo_treatment(combo: Dict[str, Any], label: str) -> None:
        """Drop *label* from a combo's treatment values (agent, not protein)."""
        treatment = combo.get("treatment")
        if not treatment:
            return
        if isinstance(treatment, (list, tuple, set)):
            remaining = [str(item) for item in treatment if str(item).lower() != label.lower()]
            if not remaining:
                combo.pop("treatment", None)
            elif len(remaining) == 1:
                combo["treatment"] = remaining[0]
            else:
                combo["treatment"] = remaining
        elif str(treatment).lower() == label.lower():
            combo.pop("treatment", None)

    def _apply_condition_semantics(
        self,
        combo: Dict[str, str],
        text: str,
        doc_text: str,
        control_formulations: Optional[List[Dict[str, str]]] = None,
    ) -> None:
        """Apply the INM per-arm derivations to *combo* (in place).

        * An arm that names ``Eylea`` / ``PPEP1`` without a number inherits the
          document's stated working ratio (0.8 x protein for Eylea, 0.05 x
          protein for PPEP1).  Never applied to ``ohne PPEP1`` arms or to arms
          that do not name the agent (Group-3 defect S5: the VH arms of
          30109/33152 lost Eylea/PPEP1).
        * A ``dil. to VH`` / ``diluted to VH`` arm is the 1:1 VH-buffer
          dilution unless the arm states its own ratio (``dil 1:N``); the
          document-level ``1:1`` stamp is gone (S5).
        * Control typing: a YFP arm without PPEP1 is a negative/specificity
          control, a protein-free PBS/DPBS arm is the buffer control, and a
          prose-declared ``<excipient> + <protein> without PPEP1 - as a
          control`` formulation types the matching arm (S9).
        """
        low = (text or "").lower()
        modifier_low = str(combo.get("modifier") or "").lower()
        no_ppep1_arm = bool(
            re.search(r"\bno[ \t]+ppep1|without[ \t]+(?:addition[ \t]+of[ \t]+)?ppep1", low)
        ) or "ohne ppep1" in modifier_low

        # Group-5 presence markers: the arm text generated by the archive
        # branches states ``PPEP1 present`` / ``Eylea absent`` instead of a
        # dose when the narrative supplies none (87241/37251/38317/44622/
        # 89436).  Presence is a modifier, never a synthesised concentration.
        eylea_present_arm = bool(re.search(r"eylea[ \t]+present", low))
        # A ``+ PPEP1`` arm (never the ``+- PPEP1`` / ``- PPEP1`` forms) states
        # PPEP1 presence.  Defect S4: the positive arm of a ±PPEP1 axis used to
        # carry no marker at all, so it was indistinguishable from a record
        # that never mentions PPEP1.
        ppep1_present_arm = bool(re.search(r"ppep1[ \t]+present", low))
        ppep1_plus_arm = bool(re.search(r"(?<![-–+])\+[ \t]*ppep1(?![a-z])", low))
        eylea_absent_arm = bool(
            re.search(r"eylea[ \t]+absent", low)
            or re.search(r"eylea[^.;\n]{0,30}not[ \t]+add", low)
            or re.search(r"\bno[ \t]+eylea\b", low)
            or "ohne eylea" in modifier_low
        )
        ppep1_absent_arm = no_ppep1_arm or bool(
            re.search(r"ppep1[ \t]+absent", low)
            or re.search(r"not[ \t]+(?:to[ \t]+)?add[^.;\n]{0,15}ppep1", low)
        )
        for marker, value in (
            (eylea_present_arm, "Eylea present"),
            (ppep1_present_arm, "PPEP1 present"),
            (eylea_absent_arm, "ohne Eylea"),
            (ppep1_absent_arm, "ohne PPEP1"),
        ):
            if marker:
                self._add_combo_modifier(combo, value)
        if eylea_present_arm or eylea_absent_arm:
            self._drop_combo_treatment(combo, "Eylea")
            # The marker token itself can satisfy the "N uM Eylea" dose rule
            # (the protein dose sits right before the word "Eylea").  Only an
            # explicit agent dose in the same arm survives the marker.
            if not re.search(
                r"(?:\d+(?:[.,]\d+)?[ \t]*(?:uM|mM)[ \t]*(?:eylea|aflibercept))"
                r"|(?:(?:eylea|aflibercept)[ \t]*\d+(?:[.,]\d+)?[ \t]*(?:uM|mM))",
                low,
            ):
                combo.pop("eylea_concentration", None)
        if ppep1_present_arm or ppep1_absent_arm:
            self._drop_combo_treatment(combo, "PPEP1")
            if not re.search(
                r"(?:\d+(?:[.,]\d+)?[ \t]*(?:uM|mM)[ \t]*ppep1)"
                r"|(?:ppep1[ \t]*\d+(?:[.,]\d+)?[ \t]*(?:uM|mM))",
                low,
            ):
                combo.pop("ppep1_concentration", None)

        # Agent-ratio synthesis is restricted to arms that merely *name* the
        # agent and whose narrative supports a working ratio (Group-3 S5).
        # An explicit presence/absence marker means the record never stated a
        # per-arm dose, so no concentration is invented (Group-5 B8).
        protein = self._numeric_protein_concentration(combo)
        if protein is not None:
            if (
                "eylea" in low
                and "eylea_concentration" not in combo
                and not eylea_present_arm
                and not eylea_absent_arm
            ):
                combo["eylea_concentration"] = self._format_dose(
                    protein * self._INM_AGENT_RATIOS["eylea_concentration"]
                )
            if (
                "ppep1" in low
                and "ppep1_concentration" not in combo
                and not ppep1_absent_arm
                and not ppep1_present_arm
            ):
                combo["ppep1_concentration"] = self._format_dose(
                    protein * self._INM_AGENT_RATIOS["ppep1_concentration"]
                )
        # Defect S4: a ``+ PPEP1`` arm that states no dose and has no working
        # ratio to derive one carries the positive presence marker (the
        # negative ``- PPEP1`` arm already carries ``ohne PPEP1``).
        if (
            ppep1_plus_arm
            and "ppep1_concentration" not in combo
            and not ppep1_absent_arm
        ):
            self._add_combo_modifier(combo, "PPEP1 present")

        if "dilution_ratio" not in combo:
            ratio = self._condition_dilution(text, doc_text)
            if ratio:
                combo["dilution_ratio"] = ratio

        if "control_type" not in combo:
            # A YFP arm of a *stated* PPEP1-free record is the LLPS
            # specificity/negative control.  The literal phrase (not the
            # modifier alone) keeps this from typing proteins that merely
            # happen to sit in a "wo PPEP1" record (82064).
            if "yfp" in low and re.search(
                r"without[ \t]+(?:addition[ \t]+of[ \t]+)?ppep1", low
            ):
                combo["control_type"] = "negative control"
            elif not combo.get("treatment") and re.search(
                r"(?<![a-z])(?:pbs|dpbs)(?![a-z])", low
            ):
                combo["control_type"] = "buffer control"

        for formulation in control_formulations or []:
            protein_label = formulation.get("protein", "")
            if protein_label and str(combo.get("treatment", "")) != protein_label:
                continue
            excipient = formulation.get("excipient", "")
            if excipient and excipient.lower() not in str(
                combo.get("excipient", "")
            ).lower():
                continue
            combo.setdefault("modifier", "ohne PPEP1")
            combo["control_type"] = "negative control"

    @staticmethod
    def _condition_dilution(text: str, doc_text: str) -> str:
        """Return the per-arm VH dilution ratio (``""`` when not a VH arm).

        Only an explicit ``N:M`` token or a ``dil. to VH`` / ``diluted to
        VH`` phrase counts (Group-3 defect S5: the document-level 1:1 must
        never be stamped on arms that are not VH dilutions).
        """
        explicit = re.search(r"(?<!\d)(\d+)[ \t]*:[ \t]*(\d+)(?!\d)", text or "")
        if explicit:
            return f"{explicit.group(1)}:{explicit.group(2)}"
        if re.search(
            r"dil(?:\.|uted|ution)?[^.;\n]{0,20}?to[ \t]+VH\b",
            text or "",
            re.IGNORECASE,
        ):
            # The record dilutes its VH arms 1:1 unless the arm says otherwise.
            return "1:1"
        return ""

    @staticmethod
    def _expand_combo_items(combo: Dict[str, Any]):
        """Yield ``(factor, value)`` pairs, expanding arm excipient extras.

        A VH-dilution arm names both its formulation excipient and the VH
        buffer; the single ``excipient`` combo key holds the primary value and
        ``_excipient_extra`` the rest (Group-3 defects S3/S10).  A combo value
        may be a list (Group-5: one arm can carry several presence/absence
        modifiers, ``["Eylea present", "ohne PPEP1"]``), which expands to one
        ``(factor, value)`` pair per member.
        """
        for name, value in combo.items():
            if name == "_excipient_extra":
                continue
            if isinstance(value, (list, tuple, set)):
                for item in value:
                    if item is not None and str(item) != "":
                        yield name, str(item)
                continue
            yield name, value
        for value in combo.get("_excipient_extra") or []:
            if value and value != combo.get("excipient"):
                yield "excipient", value

    def _attach_arm_excipients(
        self,
        combo: Dict[str, str],
        arm_excipients: List[str],
        text: str,
        doc_text: str,
    ) -> None:
        """Attach every excipient named by *arm* (primary + extras).

        The rule engine collects all excipient tokens of a condition in
        ``values["excipient"]``; the combo itself keeps only the last match.
        The remaining values move to ``_excipient_extra`` so a genuine
        two-excipient arm survives as separate factor values instead of
        silently collapsing to one.

        Group-3/4 defects S9/S11:

        * the dilution buffer (``VH buffer`` / ``DPBS`` / ``Tris`` / ``ALCON
          BSS``) is a **diluent**, not an excipient, so it is never attached
          here — the dilution stays a ``dilution_ratio`` and the buffer is a
          ``Diluent:`` study comment (39978, 80637, 87111, 89039, 79633);
        * an additive-free control arm (``Samples without addition of
          additives``, 79633 / ``Variant without methylcellulose …``, 81048)
          carries no excipient at all and is typed as a negative control.
        """
        if self._eln_additive_free(text or ""):
            combo.pop("excipient", None)
            combo.pop("_excipient_extra", None)
            combo.pop("excipient_concentration", None)
            combo.setdefault("control_type", "negative control")
            return
        ordered: List[str] = []
        primary = str(combo.get("excipient") or "")
        if primary:
            ordered.append(primary)
        for value in arm_excipients:
            if value and value not in ordered:
                ordered.append(value)
        if not ordered:
            return
        combo["excipient"] = ordered[0]
        if len(ordered) > 1:
            combo["_excipient_extra"] = ordered[1:]

    @staticmethod
    def _inherit_vh_semantics(
        combos: List[Dict[str, str]], texts: List[str]
    ) -> None:
        """Copy a source arm's modifiers/controls onto its VH-diluted row."""
        for index in range(1, len(combos)):
            text = texts[index] if index < len(texts) else ""
            if not re.search(
                r"dil(?:\.|uted|ution)?[^.;\n]{0,20}?to[ \t]+VH\b",
                text or "",
                re.IGNORECASE,
            ):
                continue
            previous = combos[index - 1]
            current = combos[index]
            if str(previous.get("treatment", "")) != str(
                current.get("treatment", "")
            ):
                continue
            for key in ("modifier", "control_type"):
                if previous.get(key) and not current.get(key):
                    current[key] = previous[key]

    @staticmethod
    def _eln_control_formulations(text: str) -> List[Dict[str, str]]:
        """Return prose-declared control formulations.

        Recognises ``Addition of 10% glycerol to pVV024 without addition of
        PPEP1 - as a control`` (34554 G4/H4): the named protein + excipient
        combination is a PPEP1-free negative control.  Only sentences that
        pair a protein, an excipient, a "without PPEP1" clause and a
        "control" statement qualify.
        """
        formulations: List[Dict[str, str]] = []
        for sentence in re.split(r"(?<=[.;])\s+|\n+", text or ""):
            if not re.search(
                r"without[ \t]+(?:addition[ \t]+of[ \t]+)?PPEP1",
                sentence,
                re.IGNORECASE,
            ):
                continue
            if "control" not in sentence.lower():
                continue
            protein_match = re.search(
                r"(?<![A-Za-z])pVV[ \t]*0*(\d{1,3})(?![0-9])", sentence
            )
            if not protein_match:
                continue
            excipient_match = re.search(
                r"(?<![A-Za-z])(glycerol|[Gg]ly|PEG|HPMC|MHPC|[Hh]ypromellose)"
                r"(?![A-Za-z])",
                sentence,
            )
            formulation = {
                "protein": f"pVV{int(protein_match.group(1)):03d}",
                "excipient": (
                    excipient_match.group(1).lower() if excipient_match else ""
                ),
                "control_type": "negative control",
            }
            if formulation not in formulations:
                formulations.append(formulation)
        return formulations

    def _extract_eln_text_factors(
        self, eln: Dict[str, Any], exp_name: str
    ) -> Tuple[Dict[str, Set[str]], List[Dict[str, str]]]:
        """Extract document-level factors from an ELN title + prose.

        Used for records without a plate map (no ``conditions[]``): the title
        and plain text are scanned by the ``scan_text`` rules so a document
        fallback sample still carries the protein variant, excipients and
        modifier instead of collapsing to a generic folder-name treatment.
        """
        extractor = self._get_factor_rules_extractor()
        if extractor is None:
            return {}, []
        text = "\n".join(
            [
                str(eln.get("title") or ""),
                self._eln_narrative_text(eln)[:20000],
            ]
        ).strip()
        if not text:
            return {}, []
        try:
            result = extractor.extract(exp_name, [], None, text=text)
        except Exception as exc:  # pragma: no cover - defensive
            self.logger.debug("ELN text factor extraction failed: %s", exc)
            return {}, []
        if result is None:
            return {}, []
        values, combos = result
        combos = combos or []
        self._prune_construct_treatments(values, combos)
        return values, combos

    def _eln_assay_keys(self, eln: Dict[str, Any]) -> List[str]:
        """Derive assay keys from the ELN title/prose via profile keywords.

        Only profile assay types that own an assay template participate
        (``type_to_template``), and keywords shorter than three characters are
        ignored, so the free-text scan cannot invent assays from substrings
        (e.g. ``pi`` inside ``pipetting``).  Matching is word-bounded.
        """
        try:
            templates = get_profile().get_type_to_template()
            keywords_map = get_profile().get_eln_text_assay_keywords()
        except Exception:  # pragma: no cover - defensive
            return []
        text = " ".join(
            [str(eln.get("title") or ""), self._eln_narrative_text(eln)[:40000]]
        ).lower()
        keys: List[str] = []
        for key, keywords in keywords_map.items():
            if key not in templates:
                continue
            for keyword in keywords or []:
                keyword = str(keyword).strip().lower()
                if len(keyword) < 3:
                    continue
                if re.search(
                    r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])", text
                ):
                    if key not in keys:
                        keys.append(key)
                    break
        return keys

    def _eln_narrative_text(self, eln: Dict[str, Any]) -> str:
        """Return the ELN prose without attachment display-name lines.

        ``plain_text`` contains the attachment names as standalone lines;
        scanning them as prose invents process steps from file names
        (``purified_pVV019_...``) and assays from words like "Microscopy of …"
        that are only the attachment title (defect S5/S13).
        """
        text = str(eln.get("plain_text") or "")
        names: Set[str] = set()
        for record in eln.get("attachment_records") or []:
            for key in ("name", "fileName"):
                value = str(record.get(key) or "").strip()
                if value:
                    names.add(value)
                    names.add(Path(value).stem.strip())
        lines: List[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped in names or Path(stripped).stem in names:
                continue
            lines.append(stripped)
        return "\n".join(lines)

    #: Agent-adjacent dose patterns.  Group-4 defect S5: the old test
    #: attributed *any* µM number on a line naming the agent, so the
    #: condition sentence "20 uM was measured in presence of PPEP1, Eylea and
    #: Hypromellose …" made the ``Eylea 40 mg/ml = 348 uM`` reagent-table
    #: stock look like a real per-sample dose (89039/88702 stamped 348 µM).
    #: Only a dose written NEXT TO the agent counts, and a stock declaration
    #: is one written as ``<agent> <N> mg/ml = <M> uM``.
    _AGENT_DOSE_PATTERNS = {
        "eylea": re.compile(
            r"(?:eylea|aflibercept)[ \t]*"
            r"(?:(\d+(?:[.,]\d+)?)[ \t]*mg/ml[ \t]*=?[ \t]*)?"
            r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM|mM)",
            re.IGNORECASE,
        ),
        "ppep1": re.compile(
            r"ppep1(?:[ \t]+concentration)?[ \t]*(?:was|is|of|=|:)?[ \t]*"
            r"(?:(\d+(?:[.,]\d+)?)[ \t]*mg/ml[ \t]*=?[ \t]*)?"
            r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM|mM)",
            re.IGNORECASE,
        ),
    }

    @classmethod
    def _eln_stock_only_agents(cls, text: str) -> Set[str]:
        """Return the agents whose every adjacent dose is a stock declaration.

        The INM records repeat a boilerplate reagent table (``Eylea 40 mg/ml =
        348 uM`` / ``PPEP1 1.5 mg/ml = 62 uM``) in nearly every document.  A
        document-level merge of such a value stamps the stock on every sample
        (Group-3 defect S2, 36937/81930/82064).  An agent is "stock only"
        when every dose **written next to it** is a ``N mg/ml`` stock line; a
        final-concentration statement (``final PPEP1 concentration was 13
        uM``) keeps the agent mergeable.
        """
        agents: Set[str] = set()
        for agent, pattern in cls._AGENT_DOSE_PATTERNS.items():
            matches = list(pattern.finditer(text or ""))
            if not matches:
                continue
            if all(match.group(1) for match in matches):
                agents.add(agent)
        return agents

    @staticmethod
    def _eln_eylea_present(text: str) -> bool:
        """Whether the record states Eylea/aflibercept is present in the mix.

        Used with :meth:`_eln_stock_only_agents`: when the record says
        "measured in presence of PPEP1, Eylea and Hypromellose" but never
        states a per-sample Eylea dose, the documented 0.8 × protein working
        ratio applies (Group-4 defect S5: 20 µM protein → 16 µM Eylea, never
        the 348 µM stock).
        """
        return bool(
            re.search(
                r"(?:presence[ \t]+of|mixed[ \t]+with|separated[ \t]+with|"
                r"together[ \t]+with|\bwith\b)[^.;\n]{0,40}?"
                r"(?:eylea|aflibercept)(?![A-Za-z])",
                text or "",
                re.IGNORECASE,
            )
        )

    @staticmethod
    def _eln_global_incubation(eln: Dict[str, Any]) -> Dict[str, str]:
        """Return a record-level incubation (``Everything 1 hour 37 °C``).

        Only an explicit "everything/all … <time> … <temp> °C" phrase is
        treated as a global incubation (25404), plus the two INM protocol
        summaries that state the same facts unambiguously:

        * ``Summarize 20 ul - 37 °C/ 1 hour`` (29734),
        * ``After an hour at 37 °C …`` (39978).

        Growth-before-expression conditions ("grew for 5 hours … 18 °C",
        "Expression continued for 20 hours") are NOT incubations and must not
        be attached to samples.
        """
        text = " ".join(
            [str(eln.get("title") or ""), str(eln.get("plain_text") or "")]
        )
        match = re.search(
            r"(?:everything|all(?:\s+of\s+them)?|alle)\s+"
            r"(?:incubat\w*\s+)?(\d+(?:[.,]\d+)?)\s*"
            r"(hours?|h|std|min(?:utes?)?)\s+"
            r"(?:at\s+)?(\d+(?:[.,]\d+)?)\s*(?:°|º|˚|�|o)?\s*C(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
        if match:
            minutes = match.group(2).lower().startswith(("min",))
            time_value = match.group(1).replace(",", ".")
            return {
                "incubation_time": f"{time_value}min" if minutes else f"{time_value}h",
                "incubation_temperature": f"{match.group(3).replace(',', '.')}°C",
            }
        # "37 °C / 1 hour" protocol-summary form.
        slash = re.search(
            r"(\d+(?:[.,]\d+)?)\s*(?:°|º|˚|�)?\s*C\s*/\s*"
            r"(\d+(?:[.,]\d+)?)\s*(hours?|h|min(?:utes?)?)\b",
            text,
            re.IGNORECASE,
        )
        if slash:
            minutes = slash.group(3).lower().startswith("min")
            time_value = slash.group(2).replace(",", ".")
            return {
                "incubation_time": (
                    f"{time_value}min" if minutes else f"{time_value}h"
                ),
                "incubation_temperature": f"{slash.group(1).replace(',', '.')}°C",
            }
        # "After an hour at 37 °C" form.  The prefix must be "after" or an
        # incubat* verb: "grew for 5 hours at 18 °C" is a growth step and must
        # not become a sample incubation (Group-1/2 regression guard).
        phrase = re.search(
            r"(?:after|incubat\w*)[ \t]+"
            r"(?:an?|one|\d+(?:[.,]\d+)?)[ \t]*"
            r"(hours?|h|min(?:utes?)?)[ \t]+at[ \t]+"
            r"(\d+(?:[.,]\d+)?)\s*(?:°|º|˚|�)?\s*C(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
        if phrase:
            unit = phrase.group(1).lower()
            minutes = unit.startswith("min")
            hours_match = re.search(
                r"(?:an?|one|\d+(?:[.,]\d+)?)", phrase.group(0), re.IGNORECASE
            )
            raw = hours_match.group(0).lower() if hours_match else "1"
            count = {"a": "1", "an": "1", "one": "1"}.get(raw, raw.replace(",", "."))
            return {
                "incubation_time": f"{count}min" if minutes else f"{count}h",
                "incubation_temperature": f"{phrase.group(2).replace(',', '.')}°C",
            }
        # "37°C, 1 hour incubation." (120155/120317/120376): the temperature
        # comes first, separated from the duration by a comma.  Group-7
        # defect S6.  Only a body-temperature/above incubation (>=30 °C) is
        # read here, so a storage step ("4 °C, 30 min") or a growth step
        # ("18 °C, 5 hours") never becomes the sample incubation.
        comma = re.search(
            r"(\d+(?:[.,]\d+)?)\s*(?:°|º|˚|�)?\s*C\s*[,;/]\s*"
            r"(\d+(?:[.,]\d+)?)\s*(hours?|h|std|min(?:utes?)?)(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
        if comma and 30 <= float(comma.group(1).replace(",", ".")) <= 42:
            minutes = comma.group(3).lower().startswith("min")
            time_value = comma.group(2).replace(",", ".")
            return {
                "incubation_time": (
                    f"{time_value}min" if minutes else f"{time_value}h"
                ),
                "incubation_temperature": f"{comma.group(1).replace(',', '.')}°C",
            }
        # Time-first form ("60 minutes at 37°C", 122150): the duration before
        # the temperature.  A "for"-led duration (``grew for 5 hours at
        # 18 °C``) is a growth step and stays excluded; only an explicit
        # body-temperature incubation (>=30 °C) is read.
        time_first = re.search(
            r"(?<!for[ \t])(\d+(?:[.,]\d+)?)[ \t]*(minutes?|min|hours?|h|std)"
            r"[ \t]+at[ \t]+(\d+(?:[.,]\d+)?)\s*(?:°|º|˚|�)?\s*C(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
        if time_first and 30 <= float(time_first.group(3).replace(",", ".")) <= 42:
            minutes = time_first.group(2).lower().startswith("min")
            value = time_first.group(1).replace(",", ".")
            return {
                "incubation_time": f"{value}min" if minutes else f"{value}h",
                "incubation_temperature": f"{time_first.group(3).replace(',', '.')}°C",
            }
        # "Leave it at RT for 15 minutes" / "kept at room temperature for 1h"
        # (112905's RT/15 min incubation, 113338's RT/1h).  A room-temperature
        # incubation has no ``<N> °C`` token, so the numeric patterns above
        # never see it.
        room = re.search(
            r"(?:at|kept[ \t]+at)[ \t]+(?:RT|room[ \t]+temperature)"
            r"[^.;\n]{0,30}?(?:for[ \t]+)?(\d+(?:[.,]\d+)?)[ \t]*"
            r"(min(?:utes?)?|h|hours?)(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
        if room:
            minutes = room.group(2).lower().startswith("min")
            value = room.group(1).replace(",", ".")
            return {
                "incubation_time": f"{value}min" if minutes else f"{value}h",
                "incubation_temperature": "RT",
            }
        return {}

    @staticmethod
    def _eln_document_controls(eln: Dict[str, Any]) -> List[Tuple[str, str]]:
        """Return document-level ``(control_type, protein)`` pairs.

        Some records label the control only in the prose ("Positive controll
        pVV024 lysis buffer …", 25404); the matching protein's samples are
        then typed as positive/negative controls.  Per-well ``C +``/``C −``
        lines are handled by the rule engine instead.
        """
        text = str(eln.get("plain_text") or "")
        controls: List[Tuple[str, str]] = []
        for match in re.finditer(
            r"(positive|negative)\s+control\w*\s+(pVV\s*0*(\d{1,3}))",
            text,
            re.IGNORECASE,
        ):
            control_type = f"{match.group(1).lower()} control"
            protein = f"pVV{int(match.group(3)):03d}"
            pair = (control_type, protein)
            if pair not in controls:
                controls.append(pair)
        return controls

    @staticmethod
    def _eln_is_lysate(exp_meta: Dict[str, Any]) -> bool:
        """Whether an ELN record describes an E. coli lysate/expression run.

        Gates the ``Source_E_coli_BL21(DE3)_lysate`` naming (Group-2 defect
        11).  Non-ELN records (inv_ukf/glue) never reach this path, so their
        source output is unchanged.
        """
        eln = exp_meta.get("eln") or {}
        if not eln:
            return False
        text = " ".join(
            [str(eln.get("title") or ""), str(eln.get("plain_text") or "")]
        ).lower()
        return bool(
            re.search(
                r"bl21|e\.\s*coli|escherichia|lysate|lysis|lysozyme|"
                r"transformed|transformation|expression",
                text,
            )
        )

    @staticmethod
    def _eln_source_kind(exp_meta: Dict[str, Any]) -> str:
        """Return the deterministic INM source kind for an ELN record.

        Group-4 defect S12: the recombinant pVV proteins are expressed in
        *E. coli* BL21(DE3), yet 7 of the 8 Group-4 records declared
        ``Homo sapiens`` (the generic default) while 112734 alone declared
        *E. coli* — neither reproducible from the text.  The policy is:

        * a record that documents lysis / expression / transformation work is
          an ``"lysate"`` record;
        * any other record whose treatment is a pVV construct is a
          ``"recombinant"`` protein record (same expression host, no lysis
          claim).

        Returns ``""`` for a non-ELN record (inv_ukf/glue output unchanged).
        """
        eln = exp_meta.get("eln") or {}
        if not eln:
            return ""
        if ISAJsonGenerator._eln_is_lysate(exp_meta):
            return "lysate"
        treatments = (exp_meta.get("factor_values") or {}).get("treatment") or []
        if any(str(item).lower().startswith("pvv") for item in treatments):
            return "recombinant"
        text = " ".join(
            [str(eln.get("title") or ""), str(eln.get("plain_text") or "")[:4000]]
        )
        if re.search(r"(?<![A-Za-z])pVV[ \t]*0*\d{1,3}(?![0-9])", text):
            return "recombinant"
        return ""

    @staticmethod
    def _eln_construct_fallback(exp_meta: Dict[str, Any]) -> str:
        """Return the construct named by the record prose (``"pVV019"``).

        Group-5 B12: when no ``treatment`` factor survived (e.g. a prose arm
        whose protein was pruned as a removed component) but the record
        clearly names a construct, the source construct must be that
        construct, never ``"unassigned construct"``.
        """
        eln = exp_meta.get("eln") or {}
        text = " ".join(
            [
                str(eln.get("title") or ""),
                str(eln.get("plain_text") or "")[:4000],
            ]
        )
        match = re.search(
            r"(?<![A-Za-z])pVV[ \t]*0*(\d{1,3})(?![0-9])", text
        )
        if match:
            return f"pVV{int(match.group(1)):03d}"
        # Results-only records (27515) name the construct panel as a
        # zero-padded range ("018-060") plus the co-formulated antibody
        # ("aflibercept" / "Eylea").  A results note is still *about* those
        # constructs, so the source must never say "unassigned construct".
        # The leading zero disambiguates a construct range ("018-060") from
        # dates ("2025-10-07") and ordinary prose ranges ("40-53").
        range_match = re.search(
            r"(?<![A-Za-z0-9])0(\d{2})[ \t]*[-\u2013][ \t]*0(\d{2})(?![0-9])",
            text,
        )
        if range_match:
            construct = "pVV%03d\u2013pVV%03d" % (
                int(range_match.group(1)),
                int(range_match.group(2)),
            )
            if re.search(r"aflibercept|eylea", text, re.IGNORECASE):
                construct += " + Aflibercept"
            return construct
        return ""

    @staticmethod
    def _eln_document_protein_dose(eln: Dict[str, Any]) -> str:
        """Return the record-level working protein dose as ``"20um"``.

        Group-4 defect S4: the protein concentration is the primary axis of
        88771/81048/79633/87111 but never reached ``factorValues``.  These
        records state one working dose (title ``Purified 20uM 019``, prose
        ``20 uM pVV019`` / ``20 uM was measured`` / ``Protein (20 uM)``); a
        per-arm series overrides it because the merge skips a key the arm
        already carries.
        """
        title = str(eln.get("title") or "")
        text = str(eln.get("plain_text") or "")
        patterns = (
            (title, r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)"),
            (text, r"(?<![A-Za-z])pVV[ \t]*0*\d{1,3}[ \t]*"
                   r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)"),
            (text, r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]*"
                   r"(?<![A-Za-z])pVV[ \t]*0*\d{1,3}"),
            (text, r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]+(?:was|is)[ \t]+"
                   r"(?:measured|detected)"),
            (text, r"Protein[ \t]*\([ \t]*(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)"),
        )
        for source, pattern in patterns:
            match = re.search(pattern, source or "", re.IGNORECASE)
            if match:
                value = match.group(1).replace(",", ".")
                return f"{value}um"
        return ""

    @staticmethod
    def _eln_additive_free(text: str) -> bool:
        """Whether *text* declares an additive-free / excipient-less control.

        Group-4 defect S11: 79633's ``Samples without addition of additives
        were also analyzed`` and 81048's ``Variant without methylcellulose and
        without PPEP1 was also determined`` are controls that were being
        dropped (the only arm of the record that carried no excipient).
        """
        return bool(
            re.search(
                r"without[ \t]+addition[ \t]+of[ \t]+additives|"
                r"without[ \t]+additives?|no[ \t]+additives?|"
                r"without[ \t]+(?:addition[ \t]+of[ \t]+)?(?:methylcellulose|"
                r"hypromellose|HPMC|MHPC|PEG|HA|hyaluronic[ \t]+acid)(?![A-Za-z])",
                text or "",
                re.IGNORECASE,
            )
        )

    @staticmethod
    def _eln_excipient_grades(text: str) -> Dict[str, str]:
        """Return ``{canonical excipient: grade}`` named by the record.

        Group-4 defect S10: ``hypromellose (Merck)`` (87111/88702),
        ``hypromellose (pharmacy)`` (88771/89039/112734/112858) and
        ``MHPC (Culminal 20000)`` are different materials.  A grade token is
        attributed to the nearest excipient name on the same line, and the
        canonical key matches the rule-engine excipient value.
        """
        excipient_re = re.compile(
            r"(?<![A-Za-z])(hypromellose|HPMC|MHPC|HMPC|methylcellulose|"
            r"PEG(?:[ \t]*8000)?|hyaluronic[ \t]+acid|HA)(?![A-Za-z])",
            re.IGNORECASE,
        )
        grade_re = re.compile(
            r"(?<![A-Za-z])(pharmacy|pharma|Merck|Culminal(?:[ \t]*20000)?)"
            r"(?![A-Za-z])",
            re.IGNORECASE,
        )
        grades: Dict[str, str] = {}
        for line in (text or "").splitlines():
            excipients = [
                (
                    match.start(),
                    re.sub(r"\s+", " ", match.group(1).strip()).lower(),
                )
                for match in excipient_re.finditer(line)
            ]
            if not excipients:
                continue
            for grade in grade_re.finditer(line):
                _, nearest = min(
                    excipients, key=lambda item: abs(item[0] - grade.start())
                )
                raw = grade.group(1).strip()
                low = raw.lower()
                if low.startswith("culminal"):
                    label = "Culminal 20000"
                elif low.startswith("pharma"):
                    label = "pharmacy"
                elif low == "merck":
                    label = "Merck"
                else:
                    label = raw
                grades.setdefault(nearest, label)
        # Group-5/S9: the PEG grade is a trailing number ("PEG8000" /
        # "PEG 8000" / "PEG 4000"), not a word, so it never reaches the
        # word-grade scan above.
        peg = re.search(r"PEG[ \t]*(\d{3,4})", text or "", re.IGNORECASE)
        if peg:
            grades.setdefault("peg", peg.group(1))
        return grades

    @staticmethod
    def _graded_excipient(value: str, grades: Dict[str, str]) -> str:
        """Append the formulation grade to *value* when one is recorded."""
        raw = str(value or "").strip()
        if not raw or "(" in raw or not grades:
            return raw
        aliases = {
            "hpmc": "hypromellose",
            "mhpc": "hypromellose",
            "hmpc": "hypromellose",
            "ha": "hyaluronic acid",
            "peg 8000": "peg",
        }
        low = re.sub(r"\s+", " ", raw.lower())
        grade = grades.get(low) or grades.get(aliases.get(low, ""))
        if not grade and low.startswith("peg"):
            grade = grades.get("peg")
        if grade and low.startswith("peg") and str(grade).isdigit():
            # The PEG grade is a numeric polymer length, not a parenthetical
            # material grade like "hypromellose (pharmacy)" (S9).  ``PEG8000``
            # keeps its established spelling; the 113500 ``PEG 4000`` arm uses
            # the spaced form the record writes.
            return "PEG8000" if str(grade) == "8000" else f"PEG {grade}"
        return f"{raw} ({grade})" if grade else raw

    def _apply_excipient_grades(
        self, exp_meta: Dict[str, Any], grades: Dict[str, str]
    ) -> None:
        """Rewrite excipient factor values with the recorded grade (S10).

        Runs after the factor values/combinations are final so the *sample*
        factor values carry ``hypromellose (Merck)`` / ``methylcellulose
        (Culminal 20000)`` — the material, not just the polymer class.
        """
        if not grades:
            return
        factor_values = exp_meta.get("factor_values") or {}
        excipients = factor_values.get("excipient")
        if excipients:
            factor_values["excipient"] = sorted(
                {self._graded_excipient(value, grades) for value in excipients}
            )
        for combo in exp_meta.get("factor_combinations") or []:
            if combo.get("excipient"):
                combo["excipient"] = self._graded_excipient(
                    combo["excipient"], grades
                )
            extra = combo.get("_excipient_extra") or []
            if extra:
                combo["_excipient_extra"] = [
                    self._graded_excipient(value, grades) for value in extra
                ]

    def _eln_is_note_only(self, eln: Dict[str, Any]) -> bool:
        """Whether an ELN record is note/results-only (no lab content).

        Attachment display names are part of ``plain_text``; once they are
        removed, a record like 27515 (``Heatmaps.pptx`` / ``Protein
        concentration.docx``) has no narrative left.  Such a record must not
        fabricate treatments from its title ranges or process steps from
        attachment file names (defect S5/S13).
        """
        if eln.get("conditions"):
            return False
        return len(self._eln_narrative_text(eln)) < 80

    def _attachment_assay_keys(
        self, eln: Dict[str, Any], frap_series: bool = False
    ) -> List[str]:
        """Route attachment MIME/extension to assay keys (defect S6/S7).

        ``xlsx`` -> fluorescence measurement, ``pptx`` -> microscopy (FRAP
        gallery when the record says FRAP), ``docx`` -> documentation unless
        the attachment is a microscopy write-up (``Microscopy of purified
        pVV019 different additives.docx``).

        Group-4 defect S7: every ``pptx`` in this archive is a microscopy
        gallery, so it must not fall back to ``documentation`` when the prose
        happens not to say "microscopy"; and a ``docx`` whose *name* says
        Microscopy is microscopy evidence, not documentation.

        Group-7 defect S4: a record whose arms are the FRAP/condensate series
        (``frap_series`` — the ``pptx`` deck is the FRAP gallery and the
        ``xlsx`` the analysis of the same imaging run, 120155/120317/120376/
        122150) routes *both* to the single ``frap`` assay.  A separate
        ``fluorescence`` assay from the workbook is not emitted for the
        series.
        """
        keys: List[str] = []
        narrative = self._eln_narrative_text(eln)
        text = " ".join([str(eln.get("title") or ""), narrative]).lower()
        # Defect S12: an ``xlsx`` is not automatically a fluorescence
        # measurement.  Composition / condition-layout workbooks (114797
        # "fine tuning additives", 114959 "tuning of S5", 121735 "pharma grade
        # additives") are documentation.  A record with a real fluorescence
        # signal (YFP, fluorimetry, TECAN) keeps its workbooks as fluorescence.
        fluorescence_record = bool(
            re.search(r"yfp|fluoresc|fluorimetr|tecan|intensity", text)
        )
        title_low = str(eln.get("title") or "").lower()
        composition_record = bool(
            re.search(r"additiv|composition|layout|excell", title_low)
        ) or (
            bool(re.search(r"tuning|tunning|optimi[sz]", title_low))
            and bool(re.search(r"additiv", text))
        )
        for record in eln.get("attachment_records") or []:
            if not record.get("present"):
                continue
            ext = str(record.get("extension") or "").lower().lstrip(".")
            if not ext:
                ext = Path(str(record.get("fileName") or "")).suffix.lower().lstrip(".")
            name = " ".join(
                str(record.get(key) or "") for key in ("name", "fileName")
            ).lower()
            key = ""
            if ext in ("xlsx", "xls", "csv", "ods"):
                if frap_series:
                    key = "frap"
                else:
                    workbook_name = " ".join(
                        str(record.get(k) or "") for k in ("name", "fileName")
                    ).lower()
                    composition = composition_record or bool(
                        re.search(r"additiv|composition|layout|excell", workbook_name)
                    )
                    key = (
                        "documentation"
                        if composition and not fluorescence_record
                        else "fluorescence"
                    )
            elif ext in ("pptx", "ppt"):
                key = "frap" if (frap_series or "frap" in text) else "microscopy"
            elif ext in ("docx", "doc", "pdf"):
                key = "microscopy" if "microscop" in name else "documentation"
            if key and key not in keys:
                keys.append(key)
        return keys

    def _integrate_eln_sidecar(
        self,
        exp_meta: Dict[str, Any],
        folder_path: Optional[str],
        exp_name: str,
    ) -> Optional[Dict[str, Any]]:
        """Apply an ELN sidecar to *exp_meta* in place (shared by both paths).

        Used by :meth:`_group_experiments_into_studies` (batch pipeline) and
        by :meth:`generate_study` (GUI path, defect S10).  Handles:

        * note-only records (documentation assay, no fabricated factors),
        * one factor combination per condition line, with document-level
          prose factors merged into every condition sample (S3/D10),
        * assay inference from prose keywords AND attachment MIME (S5/S6).
        """
        eln = self._load_eln_sidecar(folder_path)
        if not eln:
            return None
        eln_summary = {
            "docId": eln.get("docId", ""),
            "title": eln.get("title", ""),
            "author": eln.get("author", ""),
            "creationDate": eln.get("creationDate", ""),
            "lastModifiedDate": eln.get("lastModifiedDate", ""),
            "folderId": eln.get("folderId", ""),
            "folderName": eln.get("folderName", ""),
            "conditions": eln.get("conditions") or [],
            "attachment_records": eln.get("attachment_records") or [],
            "missing_binaries": eln.get("missing_binaries") or [],
            "record_name": eln.get("record_name", ""),
            # Keep the stripped prose on the summary: source/organism and the
            # global-incubation detection read it (Group-2 defects 5 and 11).
            "plain_text": eln.get("plain_text") or "",
        }
        exp_meta["eln"] = eln_summary
        # Group-4 defect S3: "without MBP" in the folder name became the
        # treatment (MBP) and the real construct was lost (112734's
        # "unassigned construct").  A component named only as *removed* is a
        # modifier, never a protein variant.
        removed_components = {
            match.group(1).upper()
            for match in re.finditer(
                r"(?:wo|ohne|without)[ \t]+(?:addition[ \t]+of[ \t]+)?"
                r"(MBP|PPEP1|YFP|ZZ)(?![A-Za-z])",
                " ".join(
                    [
                        str(eln.get("title") or ""),
                        str(eln.get("plain_text") or ""),
                    ]
                ),
                re.IGNORECASE,
            )
        }
        if removed_components:
            exp_meta["protein_variants"] = [
                variant
                for variant in (exp_meta.get("protein_variants") or [])
                if str(variant).upper() not in removed_components
            ]

        if self._eln_is_note_only(eln):
            exp_meta["factor_combinations"] = []
            exp_meta["factor_values"] = {}
            exp_meta["assay_types"] = ["documentation"]
            exp_meta["eln_note_only"] = True
            return eln

        condition_combos, condition_values = self._extract_eln_conditions(eln, exp_name)
        text_values, text_combos = self._extract_eln_text_factors(eln, exp_name)
        # ``from stock`` is an ARM-level preparation marker (87111's re-run
        # round, carried by the minted arm text).  The prose also uses "stock
        # solution" for the protein itself ("The stock solution contains 23 uM
        # pVV019", 112858), which must not become a document-wide modifier.
        text_values.get("modifier", set()).discard("from stock")
        # Attachment names carry semantic modifiers that the prose abbreviates
        # ("…_wo_MBP___Eylea_after_SEC___hypromellose_or_PEG").  Scan them for
        # the modifier vocabulary only — never for process steps.
        attachment_names = " ".join(
            str(record.get("fileName") or "")
            for record in (eln.get("attachment_records") or [])
            if record.get("present")
        )
        extra_modifiers = set()
        for canonical, pattern in (
            ("after SEC", r"after[ _-]*SEC"),
            ("ohne BSA", r"without[ _-]*BSA"),
            ("ohne MBP", r"(?<![A-Za-z])wo[ _-]*MBP"),
        ):
            if re.search(pattern, attachment_names, re.IGNORECASE):
                extra_modifiers.add(canonical)
        if extra_modifiers:
            text_values.setdefault("modifier", set()).update(extra_modifiers)

        # Defects S10/S7 (shared fixes): normalise the construct spelling and
        # drop record-level Series metadata from the per-sample vocabulary.
        self._normalize_pvv_treatments(condition_values)
        self._normalize_pvv_treatments(text_values)
        for combo in list(condition_combos) + list(text_combos):
            treatment = combo.get("treatment")
            if isinstance(treatment, str):
                combo["treatment"] = self._normalize_pvv_label(treatment)
            elif isinstance(treatment, (list, tuple, set)):
                combo["treatment"] = [
                    self._normalize_pvv_label(str(item)) for item in treatment
                ]
        self._strip_series_modifiers(condition_values, condition_combos)
        self._strip_series_modifiers(text_values, text_combos)

        # Defect S5 (shared fix): a record-wide absence ("… S5.3 without BSA")
        # applies to every sample even when the arms carry their own ±PPEP1
        # sign modifier, which would otherwise suppress the document-level
        # modifier merge in ``_build_samples``.
        for absence in self._eln_record_absence_modifiers(eln):
            condition_values.setdefault("modifier", set()).add(absence)
            text_values.setdefault("modifier", set()).add(absence)
            for combo in condition_combos:
                self._add_combo_modifier(combo, absence)

        merged: Dict[str, Set[str]] = {
            key: set(values)
            for key, values in (exp_meta.get("factor_values") or {}).items()
        }
        for source in (condition_values, text_values):
            for key, values in source.items():
                merged.setdefault(key, set()).update(values)

        if condition_combos:
            # Document-level prose factors that the condition lines do not
            # carry (PPEP1 13 uM in 21713/24105, a 1:1 VH dilution, stock
            # doses) attach to EVERY condition sample.  Multi-valued
            # document axes are not injected (they would contradict the
            # per-condition values).
            # Only document-level quantities that genuinely apply to every
            # condition are merged: cleavage/receptor doses and the VH dilution
            # ratio.  Protein concentration / temperature / time / excipient
            # dose are condition-specific and must not overwrite (or invent) a
            # per-well value.
            # ``dilution_ratio`` is deliberately NOT a document dimension: the
            # record-level "diluted 1:1 to VH" applies only to the VH arms and
            # is derived per arm (Group-3 defect S5).
            # ``protein_concentration`` IS a document-level dimension for the
            # INM records (Group-4 defect S4): 89039/88702/80637/87111 state
            # one working protein dose that every arm shares, and the arms
            # themselves do not repeat it.
            doc_merge_keys = {
                "ppep1_concentration",
                "eylea_concentration",
                "protein_concentration",
            }
            # A dose that appears ONLY as a stock declaration ("Eylea
            # 40 mg/ml = 348 uM") is a reagent-table line, not a condition:
            # it must never be stamped on every sample (31961/81930/82064
            # stock fan-out, Group-3 defect S2).
            stock_only_agents = self._eln_stock_only_agents(
                str(eln.get("plain_text") or "")
            )
            doc_protein_dose = self._eln_document_protein_dose(eln)

            def _doc_value(key: str, values: Set[str]) -> Optional[str]:
                """Pick the document-level value to apply to every condition.

                For cleavage/receptor doses the prose also repeats the
                *per-protein* working dose ("1 uM PPEP1 per 20 uM protein"),
                which must not win over the record-level dose (113338:
                227 uM, not 1 uM).  Pick the largest numeric dose.
                """
                if key == "protein_concentration" and doc_protein_dose:
                    # The rule engine reads the pVV *stock* line ("pVV019 106
                    # uM", 89039 / "pVV019 543 uM", 88702); the record-level
                    # working protein dose is the title / "N uM was measured"
                    # statement (Group-4 defect S4).
                    return doc_protein_dose
                if len(values) == 1:
                    return next(iter(values))
                if key in ("ppep1_concentration", "eylea_concentration"):
                    def _num(text: str) -> float:
                        match = re.search(r"\d+(?:[.,]\d+)?", str(text))
                        return float(match.group(0).replace(",", ".")) if match else -1.0

                    return max(values, key=_num)
                return None

            # If ANY condition line already carries a dimension, the record
            # has per-condition doses and the document-level stock value must
            # not be injected (34260: "Eylea 40 mg/ml = 348 uM" is a stock
            # line, while the wells carry 32/16/... uM).
            combo_present: Set[str] = set()
            for combo in condition_combos:
                combo_present.update(combo.keys())
            seed_combos: List[Dict[str, str]] = []
            for combo in condition_combos:
                enriched = dict(combo)
                modifiers = str(enriched.get("modifier", ""))
                for key, values in text_values.items():
                    if key not in doc_merge_keys or key in enriched:
                        continue
                    if key in combo_present:
                        continue
                    agent = key.split("_concentration", 1)[0]
                    if agent in stock_only_agents:
                        continue
                    if key == "ppep1_concentration" and "ohne PPEP1" in modifiers:
                        continue
                    # Group-5 B9: a presence/absence marker means the record
                    # never stated a per-arm agent dose; the reagent-table
                    # stock (PPEP1 52 uM / Eylea 348 uM) must not be injected.
                    if key in ("ppep1_concentration", "eylea_concentration"):
                        agent = key.split("_concentration", 1)[0]
                        marker_text = str(enriched.get("modifier") or "").lower()
                        if (
                            f"{agent} present" in marker_text
                            or f"{agent} absent" in marker_text
                            or f"ohne {agent}" in marker_text
                        ):
                            continue
                    # A control arm is not part of the dose series: the
                    # reagent-table dose must not be invented for it.
                    if enriched.get("control_type"):
                        continue
                    chosen = _doc_value(key, values)
                    if chosen is None:
                        continue
                    enriched[key] = chosen
                # Group-4 defect S4: the record-level working protein dose
                # applies to every arm that does not state its own.  The
                # per-combo guard (not the document-wide ``combo_present``)
                # keeps a per-arm series authoritative.
                if (
                    doc_protein_dose
                    and "protein_concentration" not in enriched
                    and not enriched.get("control_type")
                ):
                    enriched["protein_concentration"] = doc_protein_dose
                seed_combos.append(enriched)
            # Negative-axis consistency (±MHPC / ±PPEP1 conditions must not
            # carry the removed component): the excipient token still matches
            # inside "-MHPC", and the document-level PPEP1 dose must not be
            # attached to a "without PPEP1" sample.
            for combo in seed_combos:
                modifiers = str(combo.get("modifier", ""))
                if "ohne PPEP1" in modifiers:
                    combo.pop("ppep1_concentration", None)
                if "ohne MHPC" in modifiers and combo.get("excipient") in (
                    "MHPC",
                    "HPMC",
                    "hypromellose",
                    "Culminal 20000",
                ):
                    combo.pop("excipient", None)
            exp_meta["factor_combinations"] = seed_combos
            # Genuinely global record-level conditions: an explicit
            # "Everything 1 hour 37 °C" incubation applies to every sample
            # (25404); a document-level "Positive control pVV024" types the
            # matching protein's samples.  Stock doses never take this path.
            global_incubation = self._eln_global_incubation(eln)
            doc_controls = self._eln_document_controls(eln)
            # Group-4 defect S5: when the record says Eylea is present but
            # only ever states the reagent-table stock ("Eylea 40 mg/ml =
            # 348 uM"), the documented 0.8 × protein working ratio gives the
            # intended Eylea dose (20 uM protein -> 16 uM), never the stock.
            eylea_ratio_applies = (
                "eylea" in stock_only_agents
                and self._eln_eylea_present(
                    " ".join(
                        [
                            str(eln.get("title") or ""),
                            str(eln.get("plain_text") or ""),
                        ]
                    )
                )
            )
            for combo in seed_combos:
                for key, value in global_incubation.items():
                    combo.setdefault(key, value)
                if doc_controls:
                    treatment = str(combo.get("treatment", ""))
                    for control_type, protein in doc_controls:
                        if treatment and protein and treatment.lower() == protein.lower():
                            combo.setdefault("control_type", control_type)
                modifiers_low = str(combo.get("modifier") or "").lower()
                if (
                    eylea_ratio_applies
                    and "eylea_concentration" not in combo
                    and not combo.get("control_type")
                    # Group-5 B8: a presence/absence marker means the record
                    # never stated a per-arm Eylea dose — do not synthesise.
                    and "eylea present" not in modifiers_low
                    and "ohne eylea" not in modifiers_low
                    and "eylea absent" not in modifiers_low
                ):
                    protein_dose = self._numeric_protein_concentration(combo)
                    if protein_dose is not None:
                        combo["eylea_concentration"] = self._format_dose(
                            protein_dose
                            * self._INM_AGENT_RATIOS["eylea_concentration"]
                        )
            # Declare ONLY values the final samples carry (Group-2 defect 7:
            # the prose also names stock doses/growth temperatures that never
            # reach a sample, and those must not become empty declared
            # factors).  ``modifier`` / ``process_step`` / ``excipient`` are
            # document-level dimensions ``_build_samples`` attaches to every
            # sample, so they stay declared even though they are not combos.
            declared: Dict[str, Set[str]] = {}
            for combo in seed_combos:
                for key, value in self._expand_combo_items(combo):
                    declared.setdefault(key, set()).add(str(value))
            # ``excipient`` is per-arm (S3): the buffer recipe is a study
            # comment, never a document-level excipient stamped on every
            # sample.
            for extra_key in ("modifier", "process_step"):
                values = text_values.get(extra_key)
                if values:
                    declared.setdefault(extra_key, set()).update(values)
            merged = declared
        elif text_combos:
            # No plate map and no prose axis: never build a document-level
            # text cross-product (36961 produced 28 samples from a 7-reagent
            # recipe instead of the 12 true tuples, Group-3 defect S2).  Fall
            # back to one documentation sample; the prose factors are not
            # declared because no sample carries them — except the
            # document-level ``modifier``/``process_step`` dimensions that
            # the fallback sample attaches (Group-4 defect S3b).
            exp_meta["factor_combinations"] = []
            merged = {
                key: set(values)
                for key, values in text_values.items()
                if key in ("modifier", "process_step") and values
            }

        exp_meta["factor_values"] = {key: sorted(values) for key, values in merged.items()}
        self._prune_construct_treatments(
            exp_meta.setdefault("factor_values", {}),
            exp_meta.get("factor_combinations") or [],
        )
        # Group-4 defect S10: carry the formulation grade (pharmacy / Merck /
        # Culminal) in the excipient value when the record names it.
        self._apply_excipient_grades(
            exp_meta,
            self._eln_excipient_grades(
                " ".join(
                    [
                        str(eln.get("title") or ""),
                        str(eln.get("plain_text") or ""),
                    ]
                )
            ),
        )
        # Group-4 defect S3: the construct panel is the ELN treatment factor,
        # never a removed tag.  Keep any real variant already detected.
        eln_treatments = [
            str(item)
            for item in (exp_meta.get("factor_values") or {}).get("treatment") or []
            if str(item).lower().startswith("pvv")
        ]
        if eln_treatments:
            variants = list(exp_meta.get("protein_variants") or [])
            for variant in sorted(set(eln_treatments)):
                if variant not in variants:
                    variants.append(variant)
            exp_meta["protein_variants"] = variants

        # Group-7 defect S4: the structured series miner tags its arms with
        # ``series: "frap"``; that tag is the evidence that the record's
        # imaging deck is a FRAP/condensate gallery, so the deck and the
        # workbook route to the single ``frap`` assay.
        frap_series = any(
            isinstance(condition, dict) and condition.get("series") == "frap"
            for condition in (eln.get("conditions") or [])
        )
        assay_keys = self._eln_assay_keys(eln)
        if frap_series and "frap" not in assay_keys:
            assay_keys.insert(0, "frap")
        for key in self._attachment_assay_keys(eln, frap_series=frap_series):
            if key not in assay_keys:
                assay_keys.append(key)
        # The unconditional folder-name "microscopy" default is not evidence
        # for an ELN record: when nothing in the prose or the attachments
        # supports it, drop it (27515/95587/120220 and 29734's phantom
        # fluorescence assay mined from the word "TECAN", Group-3 defect S11).
        # ``data`` is a file-type bucket, not an assay template; an ELN
        # record's evidence is the prose/attachment routing above.
        current = [key for key in (exp_meta.get("assay_types") or []) if key != "data"]
        if current == ["microscopy"] and "microscopy" not in assay_keys:
            current = []
        for key in assay_keys:
            if key not in current:
                current.append(key)
        exp_meta["assay_types"] = current or ["documentation"]
        return eln

    @staticmethod
    def _eln_series_hints(title: str) -> List[Dict[str, str]]:
        """Return Series/Supersedes hints parsed from an ELN title."""
        hints: List[Dict[str, str]] = []

        def _add(name: str, value: str) -> None:
            if value and not any(h["name"] == name and h["value"] == value for h in hints):
                hints.append({"name": name, "value": value})

        match = re.search(r"(?<![A-Za-z0-9])S\d+(?![A-Za-z0-9])", title or "")
        if match:
            _add("Series", match.group(0))
        match = re.search(r"repeat\s+v\d+", title or "", re.IGNORECASE)
        if match:
            _add("Series", match.group(0))
        if "reproducibility" in (title or "").lower():
            _add("Series", "reproducibility")
        if (title or "").lower().startswith("results from analysis"):
            _add("Supersedes", "preceding analysis records")
        return hints

    @staticmethod
    def _eln_buffer_recipe(text: str) -> Tuple[str, str]:
        """Return ``(volume, recipe)`` for a ``Final composition (per N ml)`` line.

        Defect S11: records write the recipe ``per 1 ml`` *or* ``per 0.5 ml``
        (113820/114768); the volume is kept so the study comment can name it
        exactly.  Returns ``("", "")`` when there is no recipe line.
        """
        match = re.search(
            r"Final composition[ \t]*\(per[ \t]+(\d+(?:[.,]\d+)?)[ \t]*ml\)"
            r"[ \t]*\n[ \t]*(.+)",
            text or "",
            re.IGNORECASE,
        )
        if not match:
            return "", ""
        volume = f"per {match.group(1).replace(',', '.')} ml"
        return volume, match.group(2).strip()

    @staticmethod
    def _eln_stated_doses(text: str) -> List[str]:
        """Return the stated working-dose anchors (Eylea/PPEP1 ratios)."""
        anchors: List[str] = []
        for match in re.finditer(
            r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s+in\s+final[ \t]+solution",
            text or "",
            re.IGNORECASE,
        ):
            anchor = f"Eylea {match.group(1).replace(',', '.')} uM in final solution"
            if anchor not in anchors:
                anchors.append(anchor)
        for match in re.finditer(
            r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s+per\s+"
            r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s+protein",
            text or "",
            re.IGNORECASE,
        ):
            anchor = (
                f"PPEP1 {match.group(1).replace(',', '.')} uM per "
                f"{match.group(2).replace(',', '.')} uM protein"
            )
            if anchor not in anchors:
                anchors.append(anchor)
        return anchors

    def _build_eln_study_comments(self, eln: Dict[str, Any]) -> List[Dict[str, str]]:
        """Build the ELN provenance comments (docId, dates, ledger, series)."""
        doc_id = str(eln.get("docId") or "")
        title = str(eln.get("title") or "")
        comments: List[Dict[str, str]] = [
            {"name": "RSpace docId", "value": doc_id},
            {"name": "ELN title", "value": title},
        ]
        author = str(eln.get("author") or "")
        if author:
            comments.append({"name": "ELN author", "value": author})
        created = str(eln.get("creationDate") or "")
        if created:
            comments.append({"name": "ELN created", "value": created})
        modified = str(eln.get("lastModifiedDate") or "")
        if modified:
            comments.append({"name": "ELN modified", "value": modified})
        folder_name = str(eln.get("folderName") or "")
        folder_id = str(eln.get("folderId") or "")
        if folder_name or folder_id:
            value = folder_name + (f" ({folder_id})" if folder_id else "")
            comments.append({"name": "ELN folder", "value": value})
        comments.extend(self._eln_series_hints(title))
        # 114797's ``S5 was a winner`` is the outcome of the additive screen;
        # it is a study-level result, not a per-sample condition (S1).
        winner = re.search(
            r"\b(S\d+)\s+was\s+a\s+winner", str(eln.get("plain_text") or ""),
            re.IGNORECASE,
        )
        if winner:
            comments.append(
                {"name": "Formulation winner", "value": winner.group(1)}
            )
        # The buffer recipe is a study-level fact, not a per-sample excipient
        # (Group-3 defect S3): "Final composition (per 1 ml) …" becomes one
        # comment instead of being stamped on every sample.
        volume, recipe = self._eln_buffer_recipe(str(eln.get("plain_text") or ""))
        if recipe:
            comments.append({"name": f"Formulation ({volume})", "value": recipe})
        # Group-4 defect S9: the dilution buffer (VH buffer / DPBS) is a
        # diluent, not an excipient.  It stays a ``dilution_ratio`` on the arm
        # and one study-level ``Diluent`` comment instead of a second
        # ``excipient`` value stamped on every sample.
        plain = str(eln.get("plain_text") or "")
        if re.search(r"ALCON", plain, re.IGNORECASE) and re.search(
            r"part[ \t]+II", plain, re.IGNORECASE
        ):
            # S9: the pharma-grade buffer is a named material, not a flattened
            # "ALCON" token.
            comments.append(
                {"name": "Buffer additive", "value": "ALCON BSS plus (part II)"}
            )
        if re.search(r"dilut\w*[^.;\n]{0,40}?(?:into|to|in)\b", plain, re.IGNORECASE):
            if re.search(
                r"vitreous[ \t]+(?:humor|buffer)|(?<![A-Za-z])VH\b",
                plain,
                re.IGNORECASE,
            ):
                comments.append({"name": "Diluent", "value": "VH buffer"})
            elif re.search(r"(?<![A-Za-z])DPBS(?![A-Za-z])", plain):
                comments.append({"name": "Diluent", "value": "DPBS"})
        anchors = self._eln_stated_doses(str(eln.get("plain_text") or ""))
        if anchors:
            comments.append(
                {"name": "Formulation (stated doses)", "value": "; ".join(anchors)}
            )

        records = [r for r in (eln.get("attachment_records") or []) if isinstance(r, dict)]
        missing = [str(name) for name in (eln.get("missing_binaries") or []) if name]

        def _names(items: List[str], limit: int = 6) -> str:
            shown = items[:limit]
            return ", ".join(shown) + (", …" if len(items) > limit else "")

        if missing:
            comments.append(
                {
                    "name": "Attachments (binary not in export)",
                    "value": f"{len(missing)} — {_names(missing)}",
                }
            )
        if records:
            names = [str(r.get("fileName") or r.get("name") or "") for r in records]
            names = [name for name in names if name]
            # Derive the label from the attachment ledger's ``copied`` flag
            # (materialize copies every present binary): the old wording
            # claimed "not imported" even though the binaries are imported
            # (Group-2 defect 10).
            copied = sum(
                1 for r in records if r.get("copied", r.get("present"))
            )
            if copied:
                detail = f"{copied} copied"
                if missing:
                    detail += f", {len(missing)} missing"
                label = f"Attachments ({detail})"
            else:
                label = "Attachment records"
            comments.append({"name": label, "value": f"{len(records)} — {_names(names)}"})
        condition_count = len(eln.get("conditions") or [])
        if condition_count:
            comments.append(
                {"name": "ELN condition lines", "value": str(condition_count)}
            )
        if str(eln.get("record_name") or ""):
            comments.append({"name": "ELN record XML", "value": str(eln["record_name"])})
        return comments

    def _build_eln_study_description(
        self, eln: Dict[str, Any], meta: Dict[str, Any], folder_name: str
    ) -> Tuple[str, str]:
        """Build (title, description) for an ELN-backed study.

        The title is the ELN record name verbatim; the description names the
        protein variant(s), excipients, assays and the ELN date so it never
        falls back to the generic "biological samples" placeholder.
        """
        title = str(eln.get("title") or folder_name)
        doc_id = str(eln.get("docId") or "")
        parts: List[str] = []
        lead = (
            f"This study covers ELN record {doc_id}"
            if doc_id
            else "This study covers an ELN record"
        )
        if eln.get("title"):
            lead += f" '{title}'"
        author = str(eln.get("author") or "")
        if author:
            lead += f" recorded by {author}"
        created = str(eln.get("creationDate") or "")
        if created:
            lead += f" on {created.split('T')[0]}"
        parts.append(lead + ".")

        if meta.get("eln_note_only"):
            parts.append(
                "Results-only record: only attached result files were documented; "
                "no laboratory condition factors were extracted."
            )
            assay_keys = list(meta.get("assay_types") or [])
            if assay_keys:
                labels = [_ASSAY_DISPLAY_NAMES.get(key, key) for key in assay_keys]
                parts.append(f"Assays: {'; '.join(labels)}.")
            return title, " ".join(parts)

        factor_values = meta.get("factor_values") or {}
        protein_names = _get_protein_names()
        treatments = self._dedupe_labels(
            [protein_names.get(v, v) for v in sorted(factor_values.get("treatment") or [])]
        )
        if treatments:
            parts.append(f"Protein variants / treatments: {', '.join(treatments)}.")
        excipients = sorted(factor_values.get("excipient") or [])
        if excipients:
            parts.append(f"Excipients: {', '.join(excipients)}.")
        # Document-level quantities that individual condition lines may not
        # repeat (protein / Eylea / PPEP1 doses, excipient doses, dilution
        # series, modifiers and process steps) — surfaced so nothing mined
        # from the ELN prose is invisible in the study description.
        for key, label in (
            ("protein_concentration", "Protein concentrations"),
            ("eylea_concentration", "Eylea concentrations"),
            ("ppep1_concentration", "PPEP1 concentrations"),
            ("excipient_concentration", "Excipient doses"),
            ("dilution_ratio", "Dilution ratios"),
            ("incubation_temperature", "Incubation temperatures"),
            ("incubation_time", "Incubation times"),
            ("modifier", "Modifiers"),
            ("process_step", "Process steps"),
        ):
            values = sorted(str(v) for v in factor_values.get(key) or [])
            if values:
                parts.append(f"{label}: {', '.join(values)}.")
        assay_keys = list(meta.get("assay_types") or [])
        if assay_keys:
            labels = [_ASSAY_DISPLAY_NAMES.get(key, key) for key in assay_keys]
            parts.append(f"Assays: {'; '.join(labels)}.")
        condition_count = len(eln.get("conditions") or [])
        if condition_count:
            parts.append(
                f"{condition_count} condition line(s) were extracted from the ELN record."
            )
        return title, " ".join(parts)

    def generate_study(self, experiment_path, investigation_id: str, study_id: str) -> ISAStudy:
        """
        Generate an ISA study from an experiment path.

        Args:
            experiment_path: Path to the experiment directory
            investigation_id: Investigation identifier
            study_id: Study identifier

        Returns:
            ISAStudy object
        """
        from utils.batch.folder_scanner import FolderScanner

        path = Path(experiment_path) if not isinstance(experiment_path, Path) else experiment_path

        # Create FolderMetadata from path
        scanner = FolderScanner(str(path.parent))
        metadata = scanner._extract_folder_metadata(path)
        if metadata is None:
            metadata = FolderMetadata(
                experiment_id=study_id, experiment_name=path.name, folder_path=str(path)
            )

        # Extract rich metadata from folder name (rules use file names too)
        file_names, subfolder_names = self._list_folder_contents(str(path))
        eln_present = self._load_eln_sidecar(str(path)) is not None
        scan_files = [
            f
            for f in (file_names or [])
            if not f.replace("\\", "/").startswith("attachments/")
        ]
        exp_meta = self._extract_experiment_metadata(
            metadata.experiment_name or path.name,
            file_names=(scan_files if eln_present else (file_names or None)),
            subfolder_names=subfolder_names or None,
        )

        # ELN sidecar integration — the GUI path must apply the same
        # title/conditions/factors/assay treatment as the batch pipeline
        # (defect S10).  A no-op for folders without a sibling sidecar.
        eln = self._integrate_eln_sidecar(
            exp_meta, str(path), metadata.experiment_name or path.name
        )

        # Build title and description (FCS enrichment applied when the folder
        # contains FCS files - feature 1, Phase 1)
        fcs_summary = self._extract_fcs_summary(str(path))
        if eln:
            title, description = self._build_eln_study_description(
                exp_meta["eln"], exp_meta, metadata.experiment_name or path.name
            )
        else:
            title, description = self._build_study_description(
                exp_meta["experiment_id"],
                exp_meta,
                path.name,
                fcs_summary=fcs_summary,
            )

        # Build characteristic categories, units, factors
        char_categories, unit_categories, factors = self._build_study_ontology(exp_meta)

        # Build source materials with characteristics
        sources = self._build_sources(exp_meta)

        # Build sample materials
        samples = self._build_samples(exp_meta, sources)

        # Build study-level process: source → sample collection → sample
        study_processes, study_protocols = self._build_study_process_sequence(
            exp_meta, sources, samples
        )

        study_comments = self._build_study_comments(exp_meta, path.name)
        if exp_meta.get("eln"):
            study_comments.extend(self._build_eln_study_comments(exp_meta["eln"]))

        # Create study
        study = ISAStudy(
            study_id=study_id,
            study_name=(exp_meta.get("eln") or {}).get("title") or path.name,
            study_title=title,
            study_description=description,
            submission_date=datetime.now().strftime("%Y-%m-%d"),
            public_release_date=_public_release_date(),
            materials={
                "sources": sources,
                "samples": samples,
                "otherMaterials": [],
            },
            protocols=study_protocols,
            process_sequence=study_processes,
            characteristic_categories=char_categories,
            study_design_descriptors=[ONTOLOGY["intervention_design"]],
            factors=factors,
            unit_categories=unit_categories,
            people=self._get_study_people(),
            publications=[],
            comments=study_comments,
        )

        # Create assays from experiment - one per detected assay type.
        # Files are PARTITIONED across the assays (Fix 7) so each data file
        # is listed by exactly one assay.
        file_partition = self._partition_files_for_assays(
            metadata.file_inventory or FileInventory(),
            exp_meta["assay_types"],
            eln_mode=bool(exp_meta.get("eln")),
        )
        for assay_type_key in exp_meta["assay_types"]:
            assay = self._create_assay_from_experiment(
                metadata, exp_meta, assay_type_key, file_partition=file_partition
            )
            study.assays.append(assay)

        # If no assays were created, create a default one
        if not study.assays:
            assay = self._create_assay_from_experiment(metadata, exp_meta, "microscopy")
            study.assays.append(assay)

        self._ensure_factors_declared(study)
        self._ensure_unique_process_ids(study)
        return study

    def generate_assay(
        self,
        assay_id: str,
        assay_name: str,
        measurement_type: Dict[str, str],
        technology_type: Dict[str, str],
    ) -> ISAAssay:
        """
        Generate an ISA assay.

        Args:
            assay_id: Assay identifier
            assay_name: Assay name
            measurement_type: Measurement type annotation
            technology_type: Technology type annotation

        Returns:
            ISAAssay object
        """
        return ISAAssay(
            assay_id=assay_id,
            assay_name=assay_name,
            measurement_type=measurement_type,
            technology_type=technology_type,
        )

    def create_material_node(self, material_id: str, material_type: str, name: str) -> ISAMaterial:
        """
        Create a material node.

        Args:
            material_id: Material identifier
            material_type: Type of material ('source', 'sample', 'other_material')
            name: Material name

        Returns:
            ISAMaterial object
        """
        return ISAMaterial(material_id=material_id, material_type=material_type, name=name)

    def create_process_node(self, process_id: str, executes_protocol: str) -> ISAProcess:
        """
        Create a process node.

        Args:
            process_id: Process identifier
            executes_protocol: Protocol reference

        Returns:
            ISAProcess object
        """
        return ISAProcess(process_id=process_id, executes_protocol=executes_protocol)

    # ── Investigation generation ─────────────────────────────────────────

    def generate_investigation(
        self,
        experiments,
        investigation_id: str,
        investigation_title: str,
        investigation_description: str,
    ) -> ISAInvestigation:
        """
        Generate an ISA investigation from a list of experiments.

        Args:
            experiments: List of experiment metadata (FolderMetadata or Path objects)
            investigation_id: Investigation identifier
            investigation_title: Investigation title
            investigation_description: Investigation description

        Returns:
            ISAInvestigation object
        """
        # Convert Path objects to FolderMetadata if needed
        from utils.batch.folder_scanner import FolderScanner

        processed_experiments = []
        for exp in experiments:
            if isinstance(exp, Path):
                scanner = FolderScanner(str(exp.parent))
                metadata = scanner._extract_folder_metadata(exp)
                if metadata is None:
                    metadata = FolderMetadata(
                        experiment_id=exp.name, experiment_name=exp.name, folder_path=str(exp)
                    )
                processed_experiments.append(metadata)
            elif isinstance(exp, str):
                path = Path(exp)
                scanner = FolderScanner(str(path.parent))
                metadata = scanner._extract_folder_metadata(path)
                if metadata is None:
                    metadata = FolderMetadata(
                        experiment_id=path.name, experiment_name=path.name, folder_path=str(path)
                    )
                processed_experiments.append(metadata)
            else:
                processed_experiments.append(exp)

        # Group experiments by study (based on protein variant/cell type)
        studies = self._group_experiments_into_studies(processed_experiments)

        # Store studies on instance so _get_ontology_source_references can
        # scan them for actually-used termSource values.
        self._all_studies = studies

        # Create investigation
        investigation = ISAInvestigation(
            investigation_id=investigation_id,
            investigation_title=investigation_title,
            investigation_description=investigation_description,
            investigation_abstract=investigation_description,
            submission_date=datetime.now().strftime("%Y-%m-%d"),
            public_release_date=_public_release_date(),
            studies=studies,
            ontology_source_references=self._get_ontology_source_references(),
            people=self._get_investigation_people(),
            publications=[],
            comments=self._build_investigation_comments(),
        )

        self.logger.info(f"Generated investigation {investigation_id} with {len(studies)} studies")
        return investigation

    def _group_experiments_into_studies(self, experiments: List[FolderMetadata]) -> List[ISAStudy]:
        """
        Create one study per experiment.

        Each experiment folder becomes its own ISA study,
        keeping all data and files for that experiment self-contained.

        Args:
            experiments: List of experiment metadata

        Returns:
            List of ISAStudy objects (one per experiment)
        """
        studies = []

        for exp_metadata in experiments:
            # Extract rich metadata from folder name (rules use file names too)
            file_names, subfolder_names = self._list_folder_contents(
                getattr(exp_metadata, "folder_path", None)
            )
            # ELN sidecar integration (ResearchSpace import): title/comments
            # provenance, one sample seed per condition line, text-derived
            # factors and assay keys.  No-op for folders without a sidecar.
            eln = self._load_eln_sidecar(getattr(exp_metadata, "folder_path", None))
            # For ELN records, pass an explicit (possibly empty) file list:
            # ``file_names=None`` would activate the name-keyword assay
            # fallback and invent assays from substrings of the materialized
            # folder name (e.g. "h-e" inside "with-eylea").
            # Attachment binaries are data files, not condition text: their
            # names must not feed the factor engine (a filename like
            # "purified_pVV019_..." invented a process step).
            scan_files = [
                f
                for f in (file_names or [])
                if not f.replace("\\", "/").startswith("attachments/")
            ]
            exp_meta = self._extract_experiment_metadata(
                exp_metadata.experiment_name,
                file_names=(scan_files if eln else (file_names or None)),
                subfolder_names=subfolder_names or None,
            )

            # Create a unique study ID from the experiment ID
            exp_id = exp_metadata.experiment_id
            study_id = f"study_{exp_id}"
            if not exp_meta.get("experiment_id"):
                # Custom experiment patterns (e.g. ^(INM\d+)) are not the
                # profile's default, so mirror the scanner-derived id.
                exp_meta["experiment_id"] = exp_id

            if eln:
                self._integrate_eln_sidecar(
                    exp_meta,
                    getattr(exp_metadata, "folder_path", None),
                    exp_metadata.experiment_name or exp_id,
                )

            # Build title and description (FCS enrichment applied when the
            # experiment folder contains FCS files - feature 1, Phase 1)
            fcs_summary = self._extract_fcs_summary(getattr(exp_metadata, "folder_path", None))
            if exp_meta.get("eln"):
                title, description = self._build_eln_study_description(
                    exp_meta["eln"],
                    exp_meta,
                    exp_metadata.experiment_name or exp_id,
                )
            else:
                title, description = self._build_study_description(
                    exp_id,
                    exp_meta,
                    exp_metadata.experiment_name or exp_id,
                    fcs_summary=fcs_summary,
                )

            # Build characteristic categories, units, factors
            char_categories, unit_categories, factors = self._build_study_ontology(exp_meta)

            # Build source materials with characteristics
            sources = self._build_sources(exp_meta)

            # Build sample materials
            samples = self._build_samples(exp_meta, sources)

            # Build study-level process: source → sample collection → sample
            study_processes, study_protocols = self._build_study_process_sequence(
                exp_meta, sources, samples
            )

            study_comments = self._build_study_comments(
                exp_meta, exp_metadata.experiment_name or exp_id
            )
            if exp_meta.get("eln"):
                study_comments.extend(
                    self._build_eln_study_comments(exp_meta["eln"])
                )
            study = ISAStudy(
                study_id=study_id,
                study_name=(exp_meta.get("eln") or {}).get("title")
                or exp_metadata.experiment_name
                or exp_id,
                study_title=title,
                study_description=description,
                submission_date=datetime.now().strftime("%Y-%m-%d"),
                public_release_date=_public_release_date(),
                # Study-level materials: the real source and sample
                # definitions (with @id matching the per-sample processes),
                # not empty stubs.  The assay-level promotion loop below
                # only appends the assay's own (reference-only) entries.
                materials={
                    "sources": list(sources),
                    "samples": list(samples),
                    "otherMaterials": [],
                },
                protocols=list(study_protocols),
                process_sequence=list(study_processes),
                characteristic_categories=char_categories,
                factors=factors,
                unit_categories=unit_categories,
                study_design_descriptors=[
                    {
                        "annotationValue": "intervention design",
                        "termAccession": "http://purl.obolibrary.org/obo/OBI_0000115",
                        "termSource": "OBI",
                    }
                ],
                comments=study_comments,
            )

            # Create assays - one per detected assay type.  Each data file is
            # assigned to EXACTLY ONE assay (Fix 7) so a FACS experiment's
            # exported plots no longer trigger a spurious second microscopy
            # assay listing the same FCS/WSP files.
            file_partition = self._partition_files_for_assays(
                exp_metadata.file_inventory or FileInventory(),
                exp_meta["assay_types"],
                eln_mode=bool(exp_meta.get("eln")),
            )
            for assay_type_key in exp_meta["assay_types"]:
                assay = self._create_assay_from_experiment(
                    exp_metadata, exp_meta, assay_type_key, file_partition=file_partition
                )
                study.assays.append(assay)

            if not study.assays:
                assay = self._create_assay_from_experiment(exp_metadata, exp_meta, "microscopy")
                study.assays.append(assay)

            # Group-4 defect S7: a phantom assay with no existing data file is
            # not evidence.  ELN records keep only assays that own at least
            # one real file (87111 carried an evidence-less microscopy while
            # 7/8 Group-4 records lost their microscopy entirely).
            if exp_meta.get("eln") and len(study.assays) > 1:
                backed = [assay for assay in study.assays if assay.data_files]
                if backed:
                    study.assays = backed

            # Promote assay materials to study level (ISA-JSON requires this)
            # for every assay, not just the last created one.  Only entries
            # carrying an @id are promoted, deduplicated against the real
            # study-level definitions already present (the stub entries from
            # _create_assay_materials have no @id and must not pollute the
            # study-level samples/sources).
            for assay_obj in study.assays:
                # Sources
                for src in assay_obj.materials.get("sources", []):
                    src_id = src.get("@id", "")
                    if src_id and not any(
                        s.get("@id") == src_id for s in study.materials["sources"]
                    ):
                        study.materials["sources"].append(src)
                # Samples (with full definitions at study level)
                for samp in assay_obj.materials.get("samples", []):
                    samp_id = samp.get("@id", "")
                    if samp_id and not any(
                        s.get("@id") == samp_id for s in study.materials["samples"]
                    ):
                        study.materials["samples"].append(samp)
                # Convert assay-level samples to references only (keep
                # entries that reference a real study-level sample)
                assay_obj.materials["samples"] = [
                    {"@id": s.get("@id", "")}
                    for s in assay_obj.materials.get("samples", [])
                    if s.get("@id", "")
                ]

            # Promote assay processes to study-level processSequence
            # (every assay, not just the last created one).
            for assay_obj in study.assays:
                for proc in assay_obj.process_sequence:
                    study.process_sequence.append(proc)

            # Drop orphan samples (Fix 6): rule-engine combination emission
            # creates one sample per combination, including concentration-
            # only combinations that no data file maps to.  A sample is
            # "mapped" when a per-sample process references it as an input
            # (per-sample processes are only created for samples with at
            # least one mapped file).  Dropping the unmapped combination
            # samples removes the E27/E28/E37 orphans (Sample_10um,
            # Sample_MBP, Sample_0.0015mm, ...).
            sample_input_refs: set = set()
            for proc in study.process_sequence:
                for inp in proc.inputs or []:
                    if isinstance(inp, dict):
                        rid = inp.get("@id", "")
                        if rid:
                            sample_input_refs.add(rid)
            # Dual-concentration keep (Group 10 defect 2): when the rule
            # engine emits more than one concentration combination for the
            # same treatment (E135/E140 "0,04 und 0,004µM"), every
            # concentration sample is a real condition, not an orphan.
            # Well-index tokens ("_004" -> "0.004") can map all files onto a
            # single concentration, leaving the sibling concentration sample
            # with no mapped files so it would be dropped here.  Keep every
            # sample whose concentration appears among the rule combinations
            # so the study retains one sample per concentration.
            dual_conc_refs: set = set()
            conc_nums: set = set()
            for combo in exp_meta.get("factor_combinations") or []:
                if "concentration" in combo:
                    m = re.match(r"([\d.,]+)", str(combo["concentration"]).strip())
                    if m:
                        conc_nums.add(m.group(1).replace(",", "."))
            if len(conc_nums) > 1:
                for samp in study.materials["samples"]:
                    for fv in samp.get("factorValues") or []:
                        cat = (fv.get("category") or {}).get("@id", "")
                        if cat.rsplit("/", 1)[-1] != "concentration":
                            continue
                        val = str((fv.get("value") or {}).get("annotationValue", ""))
                        if val.replace(",", ".") in conc_nums:
                            dual_conc_refs.add(samp.get("@id", ""))
                            break
            # ELN condition keep: every sidecar condition line is an
            # intentional sample (one sample per condition/well), even when no
            # data file maps to it (ELN records routinely have no payload —
            # the plate map is the experiment).  Such samples carry a ``well``
            # factor, so they are protected from the orphan-drop below.
            eln_condition_refs: set = set()
            for samp in study.materials["samples"]:
                for fv in samp.get("factorValues") or []:
                    cat = (fv.get("category") or {}).get("@id", "")
                    if cat.rsplit("/", 1)[-1] in ("well", "condition"):
                        eln_condition_refs.add(samp.get("@id", ""))
                        break

            # Subsumed-duplicate drop (GLUE full-run defect): a rule-engine
            # label scanned without folder context (e.g. the bare sidecar-dir
            # name "PP 1.tif_files") yields a combo that is a strict factor
            # subset of a mapped sample's combo ("PP 1" vs "PP 1 @1h @n=1
            # @HUVEC").  The dual-concentration keep above would resurrect
            # these context-less duplicates (one per label), so drop any
            # UNMAPPED sample whose factor set is strictly contained in a
            # MAPPED sample's factor set.  Real sibling concentrations
            # (E135/E140) differ in a value and are never strict subsets.
            def _fv_pairs(s: Dict[str, Any]) -> set:
                pairs = set()
                for fv in s.get("factorValues") or []:
                    cat = ((fv.get("category") or {}).get("@id") or "").rsplit("/", 1)[-1]
                    val = fv.get("value") or {}
                    if isinstance(val, dict):
                        txt = str(val.get("annotationValue", ""))
                        unit = (
                            (val.get("unit") or {}).get("@id")
                            or (val.get("unit") or {}).get("annotationValue")
                            or ""
                        )
                    else:
                        txt, unit = str(val), ""
                    pairs.add((cat, txt, unit))
                return pairs

            mapped_keys = [
                _fv_pairs(s)
                for s in study.materials["samples"]
                if s.get("@id", "") in sample_input_refs
            ]

            kept_samples: List[Dict[str, Any]] = []
            dropped_sample_ids: set = set()
            for samp in study.materials["samples"]:
                sid = samp.get("@id", "")
                subsumed = False
                if sid not in sample_input_refs and samp.get("factorValues"):
                    keys = _fv_pairs(samp)
                    subsumed = any(keys < mk for mk in mapped_keys)
                if (
                    samp.get("factorValues")
                    and sid not in sample_input_refs
                    and sid not in eln_condition_refs
                    and (sid not in dual_conc_refs or subsumed)
                ):
                    dropped_sample_ids.add(sid)
                    continue
                kept_samples.append(samp)
            # Keep at least one sample so the materials chain stays valid.
            if kept_samples and dropped_sample_ids:
                study.materials["samples"] = kept_samples
                # The sample-collection process lists every sample as an
                # output; drop the removed ones.
                for proc in study.process_sequence:
                    if proc.process_id == "#process/sample_collection_1":
                        proc.outputs = [
                            o
                            for o in proc.outputs or []
                            if not (
                                isinstance(o, dict)
                                and o.get("@id", "") in dropped_sample_ids
                            )
                        ]
                # Filter the assay material references to the dropped
                # samples.
                for assay_obj in study.assays:
                    assay_obj.materials["samples"] = [
                        ref
                        for ref in assay_obj.materials.get("samples", [])
                        if not (
                            isinstance(ref, dict)
                            and ref.get("@id", "") in dropped_sample_ids
                        )
                    ]

            # Ensure the assay protocol is declared at study level
            # with all parameters used in its processes (per assay).
            for assay_obj in study.assays:
                for proc in assay_obj.process_sequence:
                    # Defect S8: the documentation assay's process already
                    # carries ``executes_protocol="#protocol/documentation"``,
                    # so prefixing it again produced the dangling
                    # ``#protocol/#protocol/documentation`` id.  Normalise to a
                    # bare name first and prefix exactly once.
                    proto_name = self._bare_protocol_name(proc.executes_protocol)
                    if proto_name and not any(p.get("name") == proto_name for p in study.protocols):
                        # Collect parameter declarations from process parameterValues
                        protocol_params: List[Dict[str, Any]] = []
                        for pv in proc.parameter_values:
                            cat = pv.get("category", {})
                            param_id = cat.get("@id", "")
                            param_name_obj = cat.get("parameterName", {})
                            if param_id and not any(
                                pp.get("@id") == param_id for pp in protocol_params
                            ):
                                protocol_params.append(
                                    {
                                        "@id": param_id,
                                        "parameterName": param_name_obj,
                                    }
                                )

                        study.protocols.append(
                            {
                                "@id": f"#protocol/{proto_name}",
                                "name": proto_name,
                                "protocolType": {
                                    "annotationValue": "assay",
                                    "termSource": "OBI",
                                    "termAccession": "http://purl.obolibrary.org/obo/OBI_0000070",
                                },
                                "description": f"Protocol: {proto_name}",
                                "uri": "",
                                "version": "",
                                "parameters": protocol_params,
                                "components": [],
                            }
                        )

            # FCS enrichment of the study-level assay protocol (feature 1,
            # Phase 1): once the assay protocol is declared at study level,
            # append the instrument and reagent parameters (config-gated via
            # the assay registry's ``fcs_enrichment`` flag).
            if fcs_summary:
                for assay_obj in study.assays:
                    if not assay_obj.process_sequence:
                        continue
                    proto_name = assay_obj.process_sequence[0].executes_protocol
                    if not proto_name:
                        continue
                    protocol = next(
                        (p for p in study.protocols if p.get("name") == proto_name), None
                    )
                    self._fcs_enrich_assay(
                        assay_obj,
                        protocol,
                        fcs_summary,
                        self._assay_registry().get(assay_obj.assay_type_key),
                    )

            self._renumber_sample_ids(study)

            # Declare every factor the final samples reference (Fix 2): the
            # rule-engine union in _build_study_ontology can miss a factor a
            # sample's factorValues reference (E10 #factor/treatment).
            self._ensure_factors_declared(study)
            self._ensure_unique_process_ids(study)

            studies.append(study)

        return studies

    def _renumber_sample_ids(self, study: "ISAStudy") -> None:
        """Renumber sequential ``#sample/N`` ids to 1..N (Fix 10).

        Orphan-sample dropping leaves gaps in the numbering (e.g. 1, 2, 4, 7).
        The kept ``#sample/N`` samples are renumbered to 1..N in their original
        order and every reference is updated: sample definitions, process
        inputs/outputs and process ids, assay material references and the
        ``derivedFromSample`` comments on data files.  Non-sequential ids
        (``#sample/vehicle_*``, ``#workflow``) are left untouched.
        """
        import re

        seq_re = re.compile(r"^#sample/(\d+)$")
        order: List[str] = []
        for samp in study.materials.get("samples", []):
            sid = samp.get("@id", "")
            if seq_re.match(sid) and sid not in order:
                order.append(sid)
        if not order:
            return
        mapping = {old: f"#sample/{i}" for i, old in enumerate(order, start=1)}
        if all(old == new for old, new in mapping.items()):
            return

        for samp in study.materials.get("samples", []):
            sid = samp.get("@id", "")
            if sid in mapping:
                samp["@id"] = mapping[sid]

        for proc in study.process_sequence:
            for inp in proc.inputs or []:
                if isinstance(inp, dict) and inp.get("@id") in mapping:
                    inp["@id"] = mapping[inp["@id"]]
            for out in proc.outputs or []:
                if isinstance(out, dict) and out.get("@id") in mapping:
                    out["@id"] = mapping[out["@id"]]
            pid = proc.process_id or ""
            if pid:
                pid = re.sub(
                    r"#sample/(\d+)",
                    lambda m: mapping.get(f"#sample/{m.group(1)}", m.group(0)),
                    pid,
                )
                proc.process_id = pid

        for assay_obj in study.assays:
            for ref in assay_obj.materials.get("samples", []):
                if isinstance(ref, dict) and ref.get("@id") in mapping:
                    ref["@id"] = mapping[ref["@id"]]
            for df in assay_obj.data_files:
                for c in df.get("comments", []):
                    if c.get("name") == "derivedFromSample" and c.get("value") in mapping:
                        c["value"] = mapping[c["value"]]

    @staticmethod
    def _ensure_unique_process_ids(study: "ISAStudy") -> None:
        """Make every ``processSequence`` process id unique.

        Each assay's generic process is ``#process/assay_process_1``; a study
        with several assays therefore emitted the SAME id several times
        (Group-2 defect 14).  Duplicates get an incrementing numeric suffix
        (``_2``, ``_3`` …) while the first keeps its id.
        """
        seen: Dict[str, int] = {}
        for process in study.process_sequence:
            pid = process.process_id or ""
            if not pid:
                continue
            if pid not in seen:
                seen[pid] = 0
                continue
            match = re.search(r"(\d+)$", pid)
            stem = pid[: match.start()] if match else pid
            number = int(match.group(1)) if match else 0
            candidate = ""
            while True:
                number += 1
                candidate = f"{stem}{number}" if match else f"{pid}_{number}"
                if candidate not in seen:
                    break
            process.process_id = candidate
            seen[candidate] = 0

    def _ensure_factors_declared(self, study: "ISAStudy") -> None:
        """Declare every factor the study's samples actually reference (Fix 2).

        :meth:`_build_study_ontology` declares factors from the rule-engine
        ``factor_values`` / ``factor_combinations`` keys, but the sample
        ``factorValues`` are the ground truth: a sample can reference a
        factor that the rule engine never emitted (e.g. E10's ``#sample/5``
        "Tot" references ``#factor/treatment`` while the study's
        ``studyFactors`` declared only scaffold_type / fbs_condition /
        anatomical_location / time_point).  Declaring the union of ALL
        referenced factors (factorValues ∪ factorCombinations keys) removes
        the "undeclared factor" schema warning.

        Runs AFTER sample construction and orphan-dropping so it sees the
        final sample set.  Existing declarations are never duplicated.
        """
        declared = {
            f.get("@id", "") for f in study.factors or []
        }
        referenced: List[str] = []
        for samp in study.materials.get("samples", []):
            for fv in samp.get("factorValues") or []:
                cat = fv.get("category")
                if not isinstance(cat, dict):
                    continue
                cid = cat.get("@id", "")
                if not cid.startswith("#factor/"):
                    continue
                name = cid.rsplit("/", 1)[-1]
                if name and name not in referenced:
                    referenced.append(name)
        for name in referenced:
            factor_id = f"#factor/{name}"
            if factor_id in declared:
                continue
            eln_mode = study.study_id.startswith("study_INM")
            factor_type = _factor_type_for(name, eln_mode=eln_mode)
            factor_name = _factor_display_name(name, eln_mode=eln_mode)
            study.factors.append(
                {
                    "@id": factor_id,
                    "factorName": factor_name,
                    "factorType": factor_type,
                }
            )
            declared.add(factor_id)

    def _partition_files_for_assays(
        self,
        file_inventory: FileInventory,
        assay_types: List[str],
        eln_mode: bool = False,
    ) -> Dict[str, List[str]]:
        """Assign each inventory file to EXACTLY ONE assay (Fix 7).

        Previously every assay independently pulled its "primary + secondary"
        extensions from the shared inventory, so a FACS experiment's exported
        plots (``.png``) triggered a spurious second ``microscopy`` assay that
        listed the SAME FCS/WSP files as the facs assay (E26, E29, E31, ...).
        The partition routes each file to a single owner:

        * ``.fcs``/``.wsp`` -> the flow assay (``facs``/``dapi``),
        * rich images (``.czi``/``.tif``/``.tiff``/``.ndpi``/``.lif``) -> the
          refined image assay owning the file's top-level directory (or the
          keyword-matched image assay), else the generic ``microscopy``,
        * ``.png``/``.jpg`` (plots/thumbnails) -> the flow assay when one
          exists (they are flow-export plots), else the first image assay,
        * ``.xlsx``/``.csv`` -> the first image-family assay (never flow),
        * everything else -> the first assay that can carry it.
        """
        if not assay_types:
            return {}
        inventory_files: List[str] = []
        for attr in file_inventory.__dict__.values():
            if isinstance(attr, list):
                inventory_files.extend(attr)

        flow_assay = next((a for a in assay_types if a in ("facs", "dapi")), None)
        image_assays = [a for a in assay_types if a != flow_assay]
        rich_exts = {".czi", ".tiff", ".tif", ".ndpi", ".lif", ".lifext"}
        flow_exts = {".fcs", ".wsp"}
        sheet_exts = {".xlsx", ".csv", ".xls"}

        partition: Dict[str, List[str]] = {a: [] for a in assay_types}

        for fp in inventory_files:
            p = Path(fp)
            suffix = p.suffix.lower()
            top = p.parts[0].lower() if len(p.parts) > 1 else ""

            if suffix in flow_exts:
                owner = flow_assay
            elif suffix in rich_exts:
                owner = None
                for a in image_assays:
                    if top and top in self._ASSAY_DIR_OWNERS.get(a, set()):
                        owner = a
                        break
                if owner is None:
                    for a in image_assays:
                        if a != "microscopy" and a in fp.lower():
                            owner = a
                            break
                if owner is None:
                    owner = next((a for a in image_assays if a != "microscopy"), None)
                if owner is None:
                    # Flow-only assay sets (e.g. ``["facs"]``) have an empty
                    # ``image_assays`` list; fall back to the first assay key
                    # instead of indexing an empty list.
                    owner = (
                        "microscopy"
                        if "microscopy" in assay_types
                        else (image_assays[0] if image_assays else assay_types[0])
                    )
            elif suffix in (".png", ".jpg", ".jpeg"):
                # Flow-export plots belong to the flow assay; only a
                # flow-less experiment treats them as microscopy images.
                owner = flow_assay or (image_assays[0] if image_assays else assay_types[0])
            elif suffix in sheet_exts:
                if eln_mode and "fluorescence" in assay_types:
                    # ELN measurement spreadsheets -> fluorescence measurement.
                    owner = "fluorescence"
                else:
                    owner = next(
                        (a for a in image_assays if a in ("microscopy", "calcein", "slidescanner")),
                        None,
                    )
                    if owner is None:
                        owner = next((a for a in image_assays if a != "microscopy"), None)
                    if owner is None:
                        owner = flow_assay or assay_types[0]
            elif eln_mode and suffix in (".pptx", ".ppt"):
                owner = (
                    "frap"
                    if "frap" in assay_types
                    else ("microscopy" if "microscopy" in assay_types else "documentation")
                )
                if owner not in assay_types:
                    owner = "documentation" if "documentation" in assay_types else assay_types[0]
            elif eln_mode and suffix in (".docx", ".doc"):
                # Group-4 defect S7: a docx named "Microscopy of …" is
                # microscopy evidence, not a protocol document.
                if "microscop" in fp.lower() and "microscopy" in assay_types:
                    owner = "microscopy"
                else:
                    owner = "documentation" if "documentation" in assay_types else None
                if owner is None:
                    owner = next((a for a in image_assays), flow_assay or assay_types[0])
            else:
                owner = next((a for a in image_assays), None)
                if owner is None:
                    owner = flow_assay or assay_types[0]

            if owner is not None and owner in partition:
                partition[owner].append(fp)

        return partition

    def _create_assay_from_experiment(
        self,
        exp_metadata: FolderMetadata,
        exp_meta: Dict[str, Any],
        assay_type_key: str,
        file_partition: Optional[Dict[str, List[str]]] = None,
    ) -> ISAAssay:
        """
        Create an assay from experiment metadata.

        Args:
            exp_metadata: Experiment folder metadata
            exp_meta: Extracted experiment metadata from :meth:`_extract_experiment_metadata`
            assay_type_key: Assay type key (e.g. 'calcein', 'facs', 'microscopy')

        Returns:
            ISAAssay object
        """
        # Build an ExperimentClassification from the assay type key.  The
        # "wb" assay key (western-blot band scans, Fix 4) maps to the western
        # blot template; profiles without an explicit "wb" entry fall back to
        # the canonical "western_blot" mapping.
        template_name = self.classifier.TYPE_TO_TEMPLATE.get(assay_type_key)
        if template_name is None and assay_type_key == "wb":
            template_name = self.classifier.TYPE_TO_TEMPLATE.get(
                "western_blot", "western_blot_assay.json"
            )
        if template_name is None:
            template_name = "microscopy_assay.json"
        exp_type = ExperimentClassification(
            type_name=assay_type_key,
            assay_template=template_name,
            confidence=1.0,
            detected_keywords=[assay_type_key],
            detected_files=[],
        )

        # Get template for this assay type
        template_path = self.classifier.suggest_template(exp_type)
        template = self._load_assay_template(template_path)

        # Create assay.  The @id is UNIQUE PER ASSAY (assay_{exp}_{key}), so a
        # study with several assays (e.g. facs + microscopy) no longer emits
        # duplicate ``#assay/assay_E1`` ids.  The display name uses the
        # normalised human-readable label (e.g. "H&E staining").
        assay_id = f"assay_{exp_metadata.experiment_id}_{assay_type_key}"
        display = _ASSAY_DISPLAY_NAMES.get(assay_type_key, assay_type_key)
        assay_name = f"{display} - {exp_metadata.experiment_id}"

        assay_comments: List[Dict[str, str]] = [
            {"name": "Experiment ID", "value": exp_metadata.experiment_id},
            {"name": "Experiment Type", "value": assay_type_key},
        ]
        assay = ISAAssay(
            assay_id=assay_id,
            assay_name=assay_name,
            measurement_type=template.get("measurementType", {}),
            technology_type=template.get("technologyType", {}),
            assay_type_key=assay_type_key,
            data_files=self._create_data_files(
                exp_metadata.file_inventory or FileInventory(),
                assay_id,
                assay_type_key.lower(),
                folder_root=Path(exp_metadata.folder_path) if exp_metadata.folder_path else None,
                file_paths=(
                    file_partition.get(assay_type_key)
                    if file_partition is not None
                    else None
                ),
                assay_comments=assay_comments,
            ),
            materials=self._create_assay_materials(exp_meta, template),
            process_sequence=self._create_process_sequence(exp_meta, template),
            comments=assay_comments,
        )

        summary = self._extract_fcs_summary(getattr(exp_metadata, "folder_path", None))

        # Per-sample processes (feature 2, merge plan Phase 2 / D1): the single
        # generic assay process is replaced by one process per sample, with the
        # assay's data files mapped to samples via the shared rule engine
        # mapper and the template parameter_values + FCS date/performer
        # attached to every per-sample process, so nothing is lost.
        if assay.data_files:
            sources = self._build_sources(exp_meta)
            samples = self._build_samples(exp_meta, sources)
            # The assay's materials must reference the REAL study-level
            # sample/source definitions (@id matching the per-sample
            # processes), not the stub "Sample_unknown" entries from
            # _create_assay_materials (which carry no @id).
            assay.materials["sources"] = list(sources)
            assay.materials["samples"] = list(samples)
            self._build_per_sample_processes(assay, samples, summary, exp_meta, template)
        elif summary:
            # No data files to map (e.g. a standalone assay with an empty
            # file inventory): keep the generic process but still carry the
            # FCS date/performer (Phase 1 behavior).
            for process in assay.process_sequence:
                process.date = summary.get("acquisition_date_iso") or ""
                process.performer = summary.get("operator") or ""

        # FCS enrichment (feature 1, merge plan Phase 1): instrument, live/dead
        # override and reagent parameters are attached when the experiment has
        # FCS files and the registry entry opts in via ``fcs_enrichment``.
        if summary:
            registry_entry = self._assay_registry().get(assay_type_key)
            # The study-level protocol is declared after the assays in
            # _group_experiments_into_studies; the enrichment appends its
            # parameters there.  When the assay is built standalone (e.g.
            # generate_study) no protocol object exists yet, so the assay-level
            # parameters (instrument) still carry the enrichment.
            self._fcs_enrich_assay(assay, None, summary, registry_entry)

        return assay

    def _load_assay_template(self, template_path: str) -> Dict[str, Any]:
        """
        Load an assay template from file.

        Args:
            template_path: Path to template file (may include templates_root prefix)

        Returns:
            Template dictionary
        """
        try:
            # suggest_template() already returns paths prefixed with templates_root
            # (e.g. "templates/assay_templates/calcein_assay.json"), so strip the
            # prefix to avoid double-prefixing.
            path = Path(template_path)
            if (
                path.parts[: len(Path(self.templates_root).parts)]
                == Path(self.templates_root).parts
            ):
                template_file = path
            else:
                template_file = Path(self.templates_root) / template_path
            if template_file.exists():
                with open(template_file, "r", encoding="utf-8") as f:
                    return cast(Dict[str, Any], json.load(f))
        except Exception as e:
            self.logger.warning(f"Could not load template {template_path}: {e}")

        # Return default template
        return {
            "measurementType": {
                "annotationValue": "cell counting",
                "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
                "termSource": "OBI",
            },
            "technologyType": {
                "annotationValue": "flow cytometry",
                "termAccession": "http://purl.obolibrary.org/obo/OBI_0000916",
                "termSource": "OBI",
            },
            "parameters": [],
            "inputs": [],
            "outputs": [],
        }

    #: Subdirectory names that indicate a file belongs to a specific assay.
    #: A file inside a directory owned by ANOTHER assay (e.g. a ``.fcs`` in
    #: ``TUNEL/``) is excluded from this assay's data files, so each assay
    #: only carries data of its own type.
    _ASSAY_DIR_OWNERS = {
        "facs": {"facs", "flow", "flow cytometry"},
        "tunel": {"tunel"},
        "he_staining": {"h & e", "h&e", "h und e", "he staining"},
        "dapi": {"dapi"},
        "calcein": {"calcein"},
        "slidescanner": {"slidescanner", "slide"},
        "microscopy": {"microscopy", "bilder", "finale bilder"},
        "elisa": {"elisa"},
    }

    def _create_data_files(
        self,
        file_inventory: FileInventory,
        assay_id: str,
        assay_type_key: str = "",
        folder_root: Optional[Path] = None,
        file_paths: Optional[List[str]] = None,
        assay_comments: Optional[List[Dict[str, str]]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Create data file entries from file inventory, filtered by assay type relevance.

        Args:
            file_inventory: File inventory
            assay_id: Assay ID
            assay_type_key: Assay type key for filtering relevant files (optional)
            file_paths: When provided (per-assay partition, Fix 7), only these
                inventory paths are considered; the primary/secondary extension
                filter is skipped because the partition already assigned each
                file to exactly one assay.

        Returns:
            List of data file dictionaries
        """
        data_files = []

        # Collect all files
        all_files = []
        for attr_name in file_inventory.__dict__:
            files = getattr(file_inventory, attr_name, [])
            if isinstance(files, list):
                all_files.extend(files)
        if file_paths is not None:
            all_files = [p for p in all_files if p in set(file_paths)]

        # File type relevance mapping.  Domain-specific assay keys (non-
        # canonical spellings used by some profiles) are normalised to the
        # canonical "fluorescence" key via the profile's type-name aliases,
        # so no domain spelling is hard-coded here.
        try:
            _alias = get_profile().get_type_name_aliases().get(assay_type_key, assay_type_key)
        except Exception:  # pragma: no cover - defensive
            _alias = assay_type_key
        _key = str(_alias).lower()
        primary_extensions = {
            "facs": {".fcs", ".wsp"},
            "calcein": {".czi", ".tiff", ".tif", ".xlsx", ".wsp"},
            "slidescanner": {".ndpi", ".tiff", ".tif", ".lif", ".lifext"},
            "fluorescence": {".xlsx", ".czi"},
            "dapi": {".fcs", ".wsp", ".czi"},
            "microscopy": {".czi", ".tiff", ".tif", ".ndpi", ".wsp", ".lif", ".lifext"},
            "documentation": {".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".csv", ".pdf"},
            "lysis": {".docx", ".xlsx", ".pptx"},
            "cleavage": {".docx", ".xlsx", ".pptx"},
            "sds_page": {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".pdf"},
        }
        # ``.xlsx`` measurement tables are NOT flow-cytometry data: they are
        # fluorescence-measurement spreadsheets, so they belong to the
        # dapi/fluorescence/microscopy assays (and calcein), never to facs.
        # Keeping them out of the facs assay avoids phantom xlsx data files.
        secondary_extensions = {
            "facs": {".czi", ".tiff", ".tif", ".xml"},
            "calcein": {".fcs", ".xml", ".wsp"},
            "slidescanner": {".xlsx", ".xml", ".wsp"},
            "fluorescence": {".czi", ".tiff", ".tif"},
            "dapi": {".czi", ".tiff", ".tif", ".xlsx"},
            "microscopy": {".xlsx", ".fcs", ".xml", ".wsp"},
        }

        relevant_exts = primary_extensions.get(_key, set())
        secondary_exts = secondary_extensions.get(_key, set())

        # If there are files matching primary extensions, only include those +
        # secondary.  When a per-assay partition was provided (Fix 7) the
        # partition already assigned each file to exactly one assay, so the
        # extension filter is skipped (has_primary stays False).
        has_primary = False
        if file_paths is None:
            for file_path in all_files:
                suffix = Path(file_path).suffix.lower()
                if suffix in relevant_exts:
                    has_primary = True
                    break

        # Include metadata XML files as comments/links, not as separate data files
        metadata_xml_files = []

        file_idx = 0
        # Identical-file dedup (Fix 9, hardened): files with the same basename,
        # same size AND the same SHA-256 in multiple date subfolders (e.g.
        # "Compensation 0403" vs "Compensation 2502", or a "- Kopie" folder)
        # are the SAME data collected once; list them once and note the other
        # copies.  The content hash is required: real datasets frequently
        # contain same-named, same-sized files whose bytes differ (per-folder
        # channel exports such as ``grüner Kanal.tif``), and collapsing those
        # silently loses data.
        seen_files: Dict[tuple, str] = {}
        extra_copies: Dict[tuple, List[str]] = {}
        emitted_keys: List[Optional[tuple]] = []
        for file_path in all_files:
            file_path_obj = Path(file_path)
            if folder_root is not None and not file_path_obj.is_absolute():
                try:
                    full = folder_root / file_path_obj
                    if full.is_file():
                        digest = _sha256_file(full)
                        key = (
                            (file_path_obj.name, full.stat().st_size, digest)
                            if digest is not None
                            else None
                        )
                    else:
                        key = None
                except OSError:
                    key = None
            else:
                key = None
            if key is not None:
                if key in seen_files:
                    extra_copies.setdefault(key, []).append(file_path_obj.as_posix())
                    continue
                seen_files[key] = file_path_obj.as_posix()
            suffix = file_path_obj.suffix.lower()
            if key is None:
                key = (file_path_obj.name, None)

            # Skip metadata XML files - they're annotations, not primary data.
            # Keep the experiment-relative path (not just the basename) so a
            # sidecar is linked only to the data file in its own folder: real
            # datasets reuse names like ``Medium.tif_metadata.xml`` across
            # timepoint folders with different content.
            if suffix == ".xml" or "_metadata.xml" in file_path_obj.name:
                metadata_xml_files.append(file_path_obj.as_posix())
                continue

            # Group-4 defect S1: never advertise a file that is not on disk.
            # A stale staging/inventory reference must be surfaced by the
            # parity/ledger audit, not listed as a study dataFile.
            if folder_root is not None and not file_path_obj.is_absolute():
                try:
                    exists = (folder_root / file_path_obj).is_file()
                except OSError:  # pragma: no cover - defensive
                    exists = False
                if not exists:
                    self.logger.warning(
                        "Skipping data file that is not on disk: %s",
                        file_path_obj.as_posix(),
                    )
                    continue

            # GAP-4: skip sub-image tiff files that are pyramidal tiles, but
            # keep legitimate channel-split sidecars inside ``*_files`` dirs
            # (e.g. ``FUSN 1 zu 100_1.tif_files/FUSN 1 zu 100_1_c0x0-...tif``).
            # Sidecar dirs may carry a trailing export marker (e.g.
            # ``Medium.tif_files (genommen)``) — strip it before the
            # ``*_files`` test or the channel-split tiles inside are wrongly
            # dropped as pyramidal tiles (GLUE full-run defect).
            in_sidecar = any(
                _is_sidecar_dir_name(part) for part in file_path_obj.parts
            )
            is_tile = "_c0x0-" in file_path_obj.name or "_c1x0-" in file_path_obj.name
            if is_tile and not in_sidecar:
                continue

            # Subdirectory context: a file inside a directory owned by
            # ANOTHER assay (e.g. a ``.fcs`` in ``TUNEL/``) is excluded, so
            # each assay only carries data of its own type.  Sidecar
            # ``*_files`` directories and top-level files are unaffected.
            if folder_root is not None and assay_type_key:
                rel = file_path_obj
                try:
                    if not rel.is_absolute():
                        rel = (folder_root / rel).relative_to(folder_root)
                except (ValueError, OSError):
                    rel = file_path_obj
                top_dir = rel.parts[0].lower() if len(rel.parts) > 1 else ""
                if top_dir and not _is_sidecar_dir_name(top_dir):
                    owned = {
                        k for k, v in self._ASSAY_DIR_OWNERS.items() if top_dir in v
                    }
                    if owned and assay_type_key.lower() not in owned:
                        continue

            # Filter by relevance if we have a known assay type
            if has_primary and assay_type_key:
                if suffix not in relevant_exts and suffix not in secondary_exts:
                    continue

            # Determine file type according to ISA-JSON data schema
            file_type = "Raw Data File"
            if suffix in [".png", ".jpg", ".jpeg", ".tiff", ".tif"]:
                file_type = "Image File"
            elif suffix in [".csv", ".xlsx", ".xls", ".pptx", ".ppt", ".docx", ".doc"]:
                file_type = "Derived Data File"
            elif suffix == ".ndpi":
                file_type = "Raw Data File"
            elif suffix == ".fcs":
                file_type = "Raw Data File"
            elif suffix == ".wsp":
                file_type = "Derived Data File"
            elif suffix == ".czi":
                file_type = "Raw Data File"

            file_idx += 1
            file_id = f"#data/{assay_id}_file_{file_idx}"

            # Build comments with metadata info
            comments = [
                {"name": "Original file", "value": "true"},
                {"name": "File format", "value": suffix.lstrip(".")},
            ]

            # Preserve the subfolder-relative path as the file name so that
            # (a) same-named files in different subfolders (e.g. D0 vs D1)
            # do not collide, and (b) the file->sample mapper can see the
            # subfolder context (e.g. "D1/Sora 1 10min.fcs").
            display_name = file_path_obj.name
            if folder_root is not None and not file_path_obj.is_absolute():
                display_name = file_path_obj.as_posix()
            data_file = {
                "@id": file_id,
                "name": display_name,
                "filename": display_name,
                "type": file_type,
                "comments": comments,
            }

            data_files.append(data_file)
            emitted_keys.append(key)

        # Note identical copies that were collected in other date subfolders
        # but collapsed into a single entry (Fix 9).  This must run AFTER the
        # whole loop: a duplicate is only recorded in ``extra_copies`` once
        # the surviving entry has already been built, so the earlier in-loop
        # lookup could never see it.
        for data_file, dkey in zip(data_files, emitted_keys):
            copies = extra_copies.get(dkey) if dkey is not None else None
            if copies:
                data_file["comments"].append(
                    {
                        "name": "Also collected (identical copies)",
                        "value": "; ".join(copies),
                    }
                )

        # Metadata XML sidecars are annotations, not data files — but they
        # must still APPEAR in the ISA-JSON (the intent stated when they were
        # collected above).  Link each "<file>_metadata.xml" sidecar to its
        # data file as a comment; any leftover XML (lab-book exports, form
        # files) is listed on the assay in a single comment so nothing is
        # silently dropped.
        if metadata_xml_files:
            linked: Set[str] = set()
            for data_file in data_files:
                name_norm = str(data_file["name"]).replace("\\", "/")
                sidecar_rel = f"{name_norm}_metadata.xml"
                sidecar_name = Path(sidecar_rel).name
                matched = sidecar_rel if sidecar_rel in metadata_xml_files else None
                if matched is None:
                    # Legacy basename-only inventories: link only when the
                    # basename is unambiguous across the experiment.
                    candidates = [
                        m for m in metadata_xml_files if Path(m).name == sidecar_name
                    ]
                    if len(candidates) == 1:
                        matched = candidates[0]
                if matched is not None:
                    data_file["comments"].append(
                        {"name": "Metadata file", "value": sidecar_name}
                    )
                    linked.add(matched)
            leftovers = sorted({m for m in metadata_xml_files if m not in linked})
            if leftovers and assay_comments is not None:
                assay_comments.append(
                    {
                        "name": "Metadata XML files",
                        "value": "; ".join(leftovers),
                    }
                )

        return data_files

    def _build_sources(self, exp_meta: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Build source material entries from experiment metadata.

        Creates one source per detected cell type, annotated with organism
        and cell-type characteristics.

        Args:
            exp_meta: Extracted experiment metadata dict

        Returns:
            List of source material dictionaries
        """
        sources = []
        # ELN lysate/expression records are E. coli BL21(DE3) work, not a
        # human cell source (Group-2 defect 11): a shared, honestly-named
        # source with the organism and the construct panel, and no cell_type.
        # Group-4 defect S12: the policy is deterministic — lysis records keep
        # the lysate source, every other recombinant pVV record uses the
        # expression-host source instead of the "Homo sapiens" default.
        source_kind = self._eln_source_kind(exp_meta)
        if source_kind:
            proteins = sorted(
                {
                    str(t)
                    for t in ((exp_meta.get("factor_values") or {}).get("treatment") or [])
                    if str(t).lower().startswith("pvv")
                }
            )
            # Group-5 B12: the construct panel is the *treatment* panel, not
            # the control lysates (44622 is a pVV019 study with pVV023/pVV006
            # control lysates; 29734's c+/c− lysates are not constructs of the
            # panel either).
            non_control = {
                str(combo.get("treatment"))
                for combo in (exp_meta.get("factor_combinations") or [])
                if not combo.get("control_type")
                and str(combo.get("treatment") or "").lower().startswith("pvv")
            }
            if non_control:
                proteins = sorted(non_control)
            # One source per construct is not representable in the shared
            # single-source chain, so a multi-construct lysate is labelled as
            # such instead of joining the constructs silently (Group-3 defect
            # S12: 33152 listed five constructs as if they were one lysate).
            if len(proteins) > 1:
                construct = "multi-construct E. coli lysate: " + ", ".join(proteins)
            elif proteins:
                construct = proteins[0]
            else:
                # Group-5 B12: a record whose prose names the construct must
                # never declare "unassigned construct".
                construct = self._eln_construct_fallback(exp_meta) or "unassigned construct"
            return [
                {
                    "@id": "#source/1",
                    "name": (
                        "Source_E_coli_BL21(DE3)_lysate"
                        if source_kind == "lysate"
                        else "Source_E_coli_BL21(DE3)_expression"
                    ),
                    "characteristics": [
                        {
                            "category": {"@id": "#characteristic_category/organism"},
                            "value": ONTOLOGY["organism_ecoli"],
                        },
                        {
                            "category": {"@id": "#characteristic_category/construct"},
                            "value": {
                                "annotationValue": construct,
                                "termSource": "OBI",
                                "termAccession": "http://purl.obolibrary.org/obo/OBI_0000299",
                            },
                        },
                    ],
                }
            ]
        organism_key = f"organism_{exp_meta.get('organism', 'human')}"
        organism_term = ONTOLOGY.get(organism_key, ONTOLOGY["organism_human"])

        # Cell-type → ontology term lookup via the cell-type registry config
        # (profile-overridable), falling back to the generic ``cell_type`` entry.
        cell_registry = get_profile().get_cell_types().get("cell_types", {})
        for idx, cell_type in enumerate(exp_meta.get("cell_types", []), start=1):
            cell_entry = cell_registry.get(cell_type)
            cell_term = (cell_entry or {}).get("term") or ONTOLOGY["cell_type"]
            source: Dict[str, Any] = {
                "@id": f"#source/{idx}",
                "name": f"Source_{cell_type}",
                "characteristics": [
                    {
                        "category": {"@id": "#characteristic_category/organism"},
                        "value": organism_term,
                    },
                    {
                        "category": {"@id": "#characteristic_category/cell_type"},
                        "value": cell_term,
                    },
                ],
            }
            sources.append(source)

        # Guarantee at least one source so downstream material chains are valid
        if not sources:
            sources.append(
                {
                    "@id": "#source/1",
                    "name": "Source_unknown",
                    "characteristics": [
                        {
                            "category": {"@id": "#characteristic_category/organism"},
                            "value": organism_term,
                        },
                    ],
                }
            )

        return sources

    def _build_samples(
        self, exp_meta: Dict[str, Any], sources: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Build sample material entries derived from sources.

        Replicates each source according to the detected sample counts and
        annotates samples with treatment / concentration factor values.

        Args:
            exp_meta: Extracted experiment metadata dict
            sources: Source materials built by :meth:`_build_sources`

        Returns:
            List of sample material dictionaries
        """
        samples: List[Dict[str, Any]] = []

        # Rule-derived factor combinations: emit one sample per combination
        # (e.g. one sample per donor x treatment x concentration file group).
        # Each sample carries its own #factor/<name> values.
        combinations = exp_meta.get("factor_combinations")
        if combinations and sources:
            primary = sources[0]
            for idx, combo in enumerate(combinations, start=1):
                # Fix 4: a Control condition carries no dose, so drop the
                # concentration from both the sample's factorValues and its
                # label (otherwise "Control_10um" / "Control_20um" samples are
                # spawned, E52/E55).  Non-control treatments keep their
                # concentration.
                treatment_val = str(combo.get("treatment", ""))
                if "control" in treatment_val.lower():
                    combo_items = [
                        (n, v)
                        for n, v in self._expand_combo_items(combo)
                        if n != "concentration"
                    ]
                else:
                    combo_items = list(self._expand_combo_items(combo))
                factor_values = []
                label_parts: List[str] = []
                for name, value in combo_items:
                    fv = {
                        "category": {"@id": f"#factor/{name}"},
                        "value": {"annotationValue": value},
                    }
                    if name == "concentration" or name.endswith("_concentration"):
                        raw = str(value).strip()
                        multiplier = re.fullmatch(
                            r"(\d+(?:[.,]\d+)?)\s*x", raw.lower()
                        )
                        if multiplier:
                            # A "10 x dil" multiplier is DIMENSIONLESS, not a
                            # 10 µM dose (Group-2 defect 5): keep the "x"
                            # suffix and attach no molar unit.
                            token = multiplier.group(1).replace(",", ".") + "x"
                            fv["value"]["annotationValue"] = token
                            label_parts.append(token)
                        else:
                            # Attach the REAL unit (mM vs µM vs %) to every
                            # concentration-like factor (Fix 2; the ELN domain
                            # splits `concentration` into protein/eylea/PPEP1
                            # concentrations): the rule engine emits glued unit
                            # suffixes ("15mm", "0.015um", "40um") on the value.
                            fv["value"]["unit"] = self._unit_term_for_value(raw)
                            # Strip the glued unit suffix from the annotation
                            # value (Fix 3): the numeric part stays clean
                            # ("15") and the unit lives in the separate UO
                            # term above, instead of "15mm" as one string.
                            num = re.sub(r"[^0-9.,]", "", raw).replace(",", ".")
                            if num:
                                fv["value"]["annotationValue"] = num
                                label_parts.append(num)
                            else:
                                label_parts.append(raw)
                    elif name == "donor":
                        # The donor stays a factor VALUE on the sample (bare
                        # letter, e.g. "A") but is NOT part of the sample
                        # label: a condition like "Amfenac 15mm" is the same
                        # biological sample across donors, so the name is
                        # "Sample_Amfenac_15" (not "Sample_A_Amfenac_15").
                        pass
                    else:
                        label_parts.append(str(value))
                    factor_values.append(fv)
                # Document-level dimensions that describe the record apply to
                # every condition sample: modifiers ("ohne MBP" AND
                # "after SEC"), process steps (transformation/expression/
                # lysis/…) and the buffer excipients named in the final
                # composition.  They are multi-valued factor entries (one per
                # value) rather than sample axes.
                if exp_meta.get("eln"):
                    declared_values = exp_meta.get("factor_values") or {}
                    # A sign axis (82064 "+MHPC/-PPEP1") is already per-sample;
                    # only records without one inherit the document modifier.
                    merge_modifiers = not any(
                        "modifier" in item
                        for item in (exp_meta.get("factor_combinations") or [])
                    )
                    # ``excipient`` is per arm only (Group-3 defect S3): the
                    # buffer recipe lives in a study comment, not on every
                    # sample.  ``process_step`` stays document-level (item 9).
                    for extra_key in ("modifier", "process_step"):
                        if extra_key == "modifier" and not merge_modifiers:
                            continue
                        present = {
                            str(fv["value"].get("annotationValue"))
                            for fv in factor_values
                            if (fv.get("category", {}).get("@id", "").rsplit("/", 1)[-1])
                            == extra_key
                        }
                        for extra in sorted(declared_values.get(extra_key) or []):
                            if str(extra) in present:
                                continue
                            factor_values.append(
                                {
                                    "category": {"@id": f"#factor/{extra_key}"},
                                    "value": {"annotationValue": str(extra)},
                                }
                            )
                            present.add(str(extra))
                label = "_".join(label_parts) or "unknown"
                samples.append(
                    {
                        "@id": f"#sample/{idx}",
                        "name": f"Sample_{label}",
                        "characteristics": [],
                        "derivesFrom": {"@id": primary.get("@id", "")},
                        "factorValues": factor_values,
                    }
                )
            return samples

        sample_counts = exp_meta.get("sample_counts") or [1]
        sample_count = max(sample_counts) if sample_counts else 1

        # Group-4 defect S15: a record that still falls back to a single
        # sample must be named from its ELN treatment/title, never
        # ``Sample_Source_unknown_1``.
        fallback_label = ""
        eln_summary = exp_meta.get("eln") or {}
        if eln_summary:
            treatments = [
                str(item)
                for item in (exp_meta.get("factor_values") or {}).get("treatment") or []
            ]
            label_source = "_".join(treatments) or str(eln_summary.get("title") or "")
            fallback_label = re.sub(r"[^0-9A-Za-z]+", "_", label_source).strip("_")[:48]

        for src_idx, source in enumerate(sources):
            for rep in range(sample_count):
                sample_num = src_idx * sample_count + rep + 1
                sample_name = (
                    f"Sample_{fallback_label}_{rep + 1}"
                    if fallback_label
                    else f"Sample_{source.get('name', 'unknown')}_{rep + 1}"
                )
                sample: Dict[str, Any] = {
                    "@id": f"#sample/{sample_num}",
                    "name": sample_name,
                    "characteristics": [],
                    "derivesFrom": {"@id": source.get("@id", "")},
                }

                # Add protein-variant factor values (Fix 1: the fallback
                # factor declaration is "#factor/treatment", matching the
                # rule-engine convention used by combination samples).
                for pv in exp_meta.get("protein_variants", []):
                    sample["factorValues"] = sample.get("factorValues", [])
                    sample["factorValues"].append(
                        {
                            "category": {"@id": "#factor/treatment"},
                            "value": {"annotationValue": pv},
                        }
                    )

                # Group-4 defect S3b: the document-level ``modifier`` /
                # ``process_step`` dimensions apply to the fallback sample too
                # (a record whose modifier is the only ELN science must not
                # lose it just because no condition axis was decoded).
                if eln_summary:
                    for extra_key in ("modifier", "process_step"):
                        for extra in (exp_meta.get("factor_values") or {}).get(
                            extra_key
                        ) or []:
                            sample.setdefault("factorValues", []).append(
                                {
                                    "category": {"@id": f"#factor/{extra_key}"},
                                    "value": {"annotationValue": str(extra)},
                                }
                            )

                # Add concentration factor values (with the real unit, Fix 2)
                for conc in exp_meta.get("concentrations", []):
                    unit = exp_meta.get("concentration_units", {}).get(conc)
                    sample.setdefault("factorValues", []).append(
                        {
                            "category": {"@id": "#factor/concentration"},
                            "value": {
                                "annotationValue": str(conc),
                                "unit": (
                                    ONTOLOGY["millimolar"]
                                    if unit == "mM"
                                    else (
                                        ONTOLOGY["microgram_per_milliliter"]
                                        if unit == "ug/ml"
                                        else ONTOLOGY["micromolar"]
                                    )
                                ),
                            },
                        }
                    )

                samples.append(sample)

        # Guarantee at least one sample
        if not samples and sources:
            samples.append(
                {
                    "@id": "#sample/1",
                    "name": f"Sample_{sources[0].get('name', 'unknown')}_1",
                    "characteristics": [],
                    "derivesFrom": {"@id": sources[0].get("@id", "")},
                }
            )

        return samples

    def _build_study_process_sequence(
        self,
        exp_meta: Dict[str, Any],
        sources: List[Dict[str, Any]],
        samples: List[Dict[str, Any]],
    ) -> Tuple[List[ISAProcess], List[Dict[str, Any]]]:
        """
        Build a study-level sample-collection process linking sources → samples.

        Args:
            exp_meta: Extracted experiment metadata dict
            sources: Source materials
            samples: Sample materials (derived from sources)

        Returns:
            Tuple of (process_sequence, protocols)
        """
        protocols: List[Dict[str, Any]] = [
            {
                "@id": "#protocol/sample_collection",
                "name": "sample collection",
                "protocolType": {
                    "annotationValue": "sample collection",
                    "termSource": "OBI",
                    "termAccession": "http://purl.obolibrary.org/obo/OBI_0000659",
                },
                "description": "Collection of samples from source materials",
                "uri": "",
                "version": "",
                "parameters": [],
                "components": [],
            }
        ]

        process = ISAProcess(
            process_id="#process/sample_collection_1",
            executes_protocol="sample collection",
            inputs=[{"@id": s.get("@id", "")} for s in sources],
            outputs=[{"@id": s.get("@id", "")} for s in samples],
        )

        return [process], protocols

    def _build_study_ontology(
        self, exp_meta: Dict[str, Any]
    ) -> Tuple[List[Dict], List[Dict], List[Dict]]:
        """
        Build characteristic categories, unit categories, and factors for a study.

        Returns:
            Tuple of (characteristic_categories, unit_categories, factors)
        """
        char_categories = [
            {
                "@id": "#characteristic_category/organism",
                "characteristicType": {
                    "annotationValue": "Organism",
                    "termSource": "OBI",
                    "termAccession": "http://purl.obolibrary.org/obo/OBI_0100026",
                },
            },
            {
                "@id": "#characteristic_category/cell_type",
                "characteristicType": ONTOLOGY["cell_type"],
            },
            {
                "@id": "#characteristic_category/organism_part",
                "characteristicType": {
                    "annotationValue": "organism part",
                    "termSource": "OBI",
                    "termAccession": "http://purl.obolibrary.org/obo/OBI_0100026",
                },
            },
        ]
        if self._eln_source_kind(exp_meta):
            char_categories.append(
                {
                    "@id": "#characteristic_category/construct",
                    "characteristicType": ONTOLOGY["construct"],
                }
            )

        # Every concentration-like factor (the core `concentration` plus the
        # ELN split factors protein/eylea/PPEP1 concentration) contributes
        # unit categories.
        concentration_values: List[Any] = []
        for factor_name, factor_items in (exp_meta.get("factor_values") or {}).items():
            if factor_name == "concentration" or factor_name.endswith("_concentration"):
                concentration_values.extend(list(factor_items or []))
        unit_categories = [
            ONTOLOGY["micromolar"],
        ]
        if any(
            re.search(r"(u|µ)g/ml\s*$", str(v).lower()) for v in concentration_values
        ):
            unit_categories.append(ONTOLOGY["microgram_per_milliliter"])
        # Millimolar unit is needed whenever any concentration was parsed
        # with an mM unit (Fix 2): the rule engine emits glued unit suffixes
        # ("15mm") and the fallback path uses meta["concentration_units"].
        if any(
            re.search(r"mm\s*$", str(v).lower()) for v in concentration_values
        ) or any(
            u == "mM" for u in (exp_meta.get("concentration_units") or {}).values()
        ):
            unit_categories.append(ONTOLOGY["millimolar"])
        # Percent unit is needed whenever a dilution concentration is expressed
        # as a percentage (Fix 3): the rule engine emits a glued "%" suffix
        # (e.g. "68%") for serial dilutions, which must NOT be tagged
        # micromolar.
        if any(
            str(v).lower().rstrip().endswith("%") for v in concentration_values
        ):
            unit_categories.append(ONTOLOGY["percent"])

        # Factors (Fix 1): declare the factor names the RULE ENGINE actually
        # uses.  Samples' factorValues reference "#factor/<rule-engine-name>"
        # (e.g. "#factor/treatment"), so the study-level studyFactors list
        # must declare exactly those names — previously a hardcoded
        # "#factor/treatment_compound" was emitted while samples referenced
        # "#factor/treatment", leaving dangling factor references.
        factors: List[Dict] = []
        declared: set = set()

        def _declare_factor(name: str, factor_name: str, factor_type: Dict[str, str]) -> None:
            if name in declared:
                return
            declared.add(name)
            factors.append(
                {
                    "@id": f"#factor/{name}",
                    "factorName": factor_name,
                    "factorType": factor_type,
                }
            )

        # Declare EVERY factor the samples actually reference, not just the
        # rule-engine factor names: samples' factorValues carry
        # "#factor/<combo-key>" for each combination key, so the union of the
        # combination keys (and the factor_values keys) is the ground truth.
        # Previously only ``factor_values`` keys were declared, leaving
        # secondary factors (donor, control_type, explant_size, ...) dangling
        # and producing "undeclared factor" schema warnings.
        # Group-4 defect S8: a factor with a key but no usable value must not
        # be declared (88771 declared an empty ``#factor/treatment``, 87111 /
        # 89039 an unreferenced ``#factor/concentration``).
        serving: Dict[str, Set[str]] = {}
        for name, values in (exp_meta.get("factor_values") or {}).items():
            for value in values or []:
                if str(value).strip():
                    serving.setdefault(str(name), set()).add(str(value))
        for combo in exp_meta.get("factor_combinations") or []:
            for name, value in self._expand_combo_items(combo):
                if str(value).strip():
                    serving.setdefault(str(name), set()).add(str(value))

        referenced: List[str] = []
        for name in list((exp_meta.get("factor_values") or {}).keys()):
            if name not in referenced and name in serving:
                referenced.append(name)
        for combo in exp_meta.get("factor_combinations") or []:
            for name, value in self._expand_combo_items(combo):
                if name not in referenced and str(value).strip():
                    referenced.append(name)

        for name in referenced:
            eln_mode = bool(exp_meta.get("eln"))
            _declare_factor(
                name,
                _factor_display_name(name, eln_mode=eln_mode),
                _factor_type_for(name, eln_mode=eln_mode),
            )

        if not referenced and not exp_meta.get("eln_note_only") and not exp_meta.get("eln"):
            # Fallback (no rule fired): keep the historic declarations so
            # protein-variant / concentration samples still resolve.  A
            # note-only ELN record declares no fabricated factor, and an ELN
            # record is declared strictly from the values its samples carry
            # (Group-4 defect S8).
            _declare_factor("treatment", "treatment compound", ONTOLOGY["treatment_compound"])

        # Group-4 defect S8: the generic ``concentration`` factor is the
        # rule-engine output, never a declaration invented from the folder
        # name's ``20uM`` (ELN records split the axis into
        # protein/eylea/PPEP1/excipient concentrations).
        if "concentration" in referenced or (
            exp_meta.get("concentrations") and not exp_meta.get("eln")
        ):
            _declare_factor("concentration", "concentration", ONTOLOGY["concentration"])

        return char_categories, unit_categories, factors

    def _create_assay_materials(
        self, params: Dict[str, Any], template: Dict[str, Any]
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Create an assay from experiment metadata for a specific assay type.

        Args:
            params: Extracted parameters
            template: Assay template

        Returns:
            Dictionary of materials
        """
        materials: Dict[str, List[Dict[str, Any]]] = {
            "sources": [],
            "samples": [],
            "otherMaterials": [],
        }

        # Create sample from parameters
        sample = {
            "name": params.get("sample_name", f"Sample_{params.get('protein_variant', 'unknown')}"),
            "characteristics": [],
        }

        # Add protein variant characteristic
        if "protein_variant" in params:
            sample["characteristics"].append(
                {
                    "category": {"annotationValue": "protein variant", "termSource": "CHEBI"},
                    "value": {"annotationValue": params["protein_variant"], "termSource": "CHEBI"},
                }
            )

        # Add cell type characteristic
        if "cell_type" in params:
            sample["characteristics"].append(
                {
                    "category": {"annotationValue": "cell type", "termSource": "CL"},
                    "value": {"annotationValue": params["cell_type"], "termSource": "CL"},
                }
            )

        # Add concentration characteristic
        if "concentration" in params:
            sample["characteristics"].append(
                {
                    "category": {"annotationValue": "concentration", "termSource": "UO"},
                    "value": {
                        "annotationValue": str(params["concentration"]),
                        "unit": {
                            "annotationValue": "micromolar",
                            "termAccession": "http://purl.obolibrary.org/obo/UO_0000026",
                            "termSource": "UO",
                        },
                    },
                }
            )

        materials["samples"].append(sample)

        # Add other materials from template inputs
        for input_item in template.get("inputs", []):
            materials["otherMaterials"].append(
                {"name": input_item.get("name", "unknown"), "characteristics": []}
            )

        return materials

    def _extract_parameter_values(
        self, exp_meta: Dict[str, Any], template: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """
        Extract parameter values from experiment metadata, matching template parameters.

        For each parameter defined in the assay template, this method:
        1. Tries to find a matching value in the extracted experiment metadata
        2. Falls back to the template's defaultValue if available
        3. Skips the parameter if no value can be determined

        Args:
            exp_meta: Extracted experiment metadata from :meth:`_extract_experiment_metadata`
            template: Loaded assay template dictionary

        Returns:
            List of ISA-JSON parameterValue dicts
        """
        param_values: List[Dict[str, Any]] = []

        # Mapping from template parameter names to exp_meta keys (Fix 4).
        # REAGENT concentration parameters (TdT enzyme, stain, calcein,
        # coating, antibody, DAPI, primer) are deliberately NOT mapped to the
        # treatment concentrations: they describe the reagent protocol, not
        # the experimental condition, so they fall back to the template
        # defaultValue (e.g. TdT = 0.3 unit/mL) instead of every process
        # receiving the identical hardcoded treatment concentration.
        PARAM_META_MAP = {
            "cell type": "cell_types",
            "cell line": "cell_types",
            "tissue type": "cell_types",
            "tissue source": "cell_types",
            "target protein": "protein_variants",
            "incubation time": "time_points_hours",
            "sample incubation time": "time_points_hours",
            "induction time": "time_points_hours",
        }

        for template_param in template.get("parameters", []):
            param_name = template_param.get("name", "")
            default_value = template_param.get("defaultValue", "")
            _unit_info = template_param.get("unit")  # noqa: F841

            value = None

            # 1. Try to match from experiment metadata
            meta_key = PARAM_META_MAP.get(param_name)
            if meta_key and exp_meta.get(meta_key):
                meta_val = exp_meta[meta_key]
                if isinstance(meta_val, list) and meta_val:
                    # Join list values; for concentrations/time use first value
                    if meta_key in ("concentrations", "time_points_hours"):
                        value = str(meta_val[0])
                        # Append unit suffix for time points
                        if meta_key == "time_points_hours":
                            value = f"{meta_val[0]} h"
                    else:
                        value = ", ".join(str(v) for v in meta_val)
                elif isinstance(meta_val, str) and meta_val:
                    value = meta_val

            # 2. Fall back to template default value (skip empty strings)
            if value is None and default_value not in ("", None):
                value = default_value

            # 3. Skip parameters with no value
            if value is None:
                continue

            param_entry: Dict[str, Any] = {
                "category": {
                    "@id": f"#parameter/{param_name.replace(' ', '_')}",
                    "parameterName": {
                        "annotationValue": param_name,
                    },
                },
                "value": {
                    "annotationValue": str(value),
                },
            }

            param_values.append(param_entry)

        return param_values

    def _create_process_sequence(
        self, params: Dict[str, Any], template: Dict[str, Any]
    ) -> List[ISAProcess]:
        """
        Create process sequence for an assay.

        Args:
            params: Extracted parameters (exp_meta)
            template: Assay template

        Returns:
            List of ISAProcess objects
        """
        processes = []

        # Build parameter values from template parameters and extracted metadata
        param_values = self._extract_parameter_values(params, template)

        # Create a process for the assay
        assay_measurement = template.get("measurementType", {}).get("annotationValue", "unknown")
        process = ISAProcess(
            process_id="#process/assay_process_1",
            executes_protocol=f"#protocol/{assay_measurement.replace(' ', '_').lower()}",
            parameter_values=param_values,
            comments=[{"name": "Assay type", "value": assay_measurement}],
        )

        processes.append(process)

        return processes

    def _build_per_sample_processes(
        self,
        assay: ISAAssay,
        samples: List[Dict[str, Any]],
        fcs_summary: Optional[Dict[str, Any]],
        exp_meta: Optional[Dict[str, Any]] = None,
        template: Optional[Dict[str, Any]] = None,
    ) -> List[ISAProcess]:
        """Create per-sample processes for *assay* (merge plan feature 2 / D1).

        Port of ``ExperimentProcessor._build_per_sample_processes``: each
        sample with at least one mapped data file gets one process
        (``inputs=[sample]``, ``outputs=[its files]``); data files that map
        to no sample are collected into a single ``unassigned`` process so no
        data is lost.  Every process carries the template-derived
        ``parameter_values`` (MUST KEEP) and, when available, the FCS
        acquisition ``date`` / ``performer`` from *fcs_summary*.

        The assay's ``process_sequence`` is replaced by the per-sample set
        (the study-level sample-collection process lives on the study, not
        here, and is therefore unaffected).

        Args:
            assay: The assay whose ``data_files`` are mapped to samples.
            samples: Study-level sample dicts (``@id`` + ``factorValues``).
            fcs_summary: FCS acquisition summary (``{}`` when unavailable).
            exp_meta: Extracted experiment metadata used to resolve the
                template-driven parameter values.
            template: Assay template; re-loaded from the classifier when not
                provided (standalone calls).
        """
        summary = fcs_summary or {}
        fcs_date = summary.get("acquisition_date_iso") or ""
        performer = summary.get("operator") or ""

        # Template-driven parameters: the same values are attached to every
        # per-sample process, so the single-generic-process information is
        # preserved (D1).
        if template is None:
            template_name = self.classifier.TYPE_TO_TEMPLATE.get(
                assay.assay_type_key, "microscopy_assay.json"
            )
            template = self._load_assay_template(
                self.classifier.suggest_template(
                    ExperimentClassification(
                        type_name=assay.assay_type_key,
                        assay_template=template_name,
                        confidence=1.0,
                        detected_keywords=[assay.assay_type_key],
                        detected_files=[],
                    )
                )
            )
        param_values = self._extract_parameter_values(exp_meta or {}, template)

        assay_measurement = assay.measurement_type.get("annotationValue", "") or template.get(
            "measurementType", {}
        ).get("annotationValue", "assay")
        protocol_name = f"assay {assay_measurement}"
        assay_key = assay.assay_type_key or "assay"

        aliases: Optional[Dict[str, Dict[str, List[str]]]] = None
        extractor = self._get_factor_rules_extractor()
        if extractor is not None:
            aliases = extractor.aliases

        processes: List[ISAProcess] = []
        assigned_names: set = set()
        file_owner: Dict[str, str] = {}

        eln_mode = bool(exp_meta and exp_meta.get("eln"))
        image_exts = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
        image_counter = 0
        if samples:
            # Map each file against the *full* sample list and attribute it to
            # its best match; files matching no sample end up unassigned.
            for f in assay.data_files:
                name = f.get("name", "")
                norm = name.replace("\\", "/")
                owner = self._map_file_to_sample(name, samples, aliases)
                if eln_mode:
                    suffix = Path(name).suffix.lower()
                    if suffix in image_exts:
                        # ELN inline images carry no condition tokens; bind
                        # them to samples by inline-image order (S7).  The
                        # order binding is authoritative even when the name
                        # mapper returned the "#workflow" sentinel.
                        owner = samples[image_counter % len(samples)].get("@id", "")
                        image_counter += 1
                    elif norm.startswith("attachments/") or "/attachments/" in norm:
                        # Result attachments are document-level provenance.
                        owner = "document"
                if owner:
                    file_owner[name] = owner

            for sample in samples:
                sample_id = sample.get("@id", "")
                sample_files = [
                    f for f in assay.data_files if file_owner.get(f.get("name", "")) == sample_id
                ]
                if not sample_files:
                    continue

                for f in sample_files:
                    self._ensure_sample_comment(f, sample_id)
                assigned_names.update(f.get("name", "") for f in sample_files)

                processes.append(
                    ISAProcess(
                        process_id=f"#process/{assay_key}_{sample_id}",
                        executes_protocol=protocol_name,
                        inputs=[{"@id": sample_id}],
                        outputs=[{"@id": f.get("@id", "")} for f in sample_files],
                        parameter_values=list(param_values),
                        date=fcs_date,
                        performer=performer,
                    )
                )

        # Files that mapped to no sample: workflow / analysis files (``.wsp``
        # workspaces, ``Auswertung`` exports) get their OWN process (they carry
        # no condition information and must not be lumped in as "unassigned"),
        # and the rest fall back to a single unassigned process.
        unassigned = [f for f in assay.data_files if f.get("name", "") not in assigned_names]
        workflow_files = [
            f
            for f in unassigned
            if file_owner.get(f.get("name", "")) == WORKFLOW_SAMPLE_ID
            or Path(f.get("name", "")).suffix.lower() == ".wsp"
            or "auswertung" in Path(f.get("name", "")).stem.lower()
        ]
        for f in workflow_files:
            # Group 11 defect 4: workflow-owned files carry no sample
            # attribution; emit "unassigned", not the "#workflow" sentinel.
            self._ensure_sample_comment(f, "unassigned")
        if workflow_files:
            processes.append(
                ISAProcess(
                    process_id=f"#process/{assay_key}_workflow",
                    executes_protocol=protocol_name,
                    inputs=[],
                    outputs=[{"@id": f.get("@id", "")} for f in workflow_files],
                    parameter_values=list(param_values),
                    date=fcs_date,
                    performer=performer,
                )
            )
        # Vehicle / solvent samples (Fix 5): files whose name carries a
        # vehicle token (PBS, DMSO, Isopropanol, Medium) but no condition
        # token are VEHICLE controls, not unassigned leftovers.  Group them
        # by vehicle and give each vehicle its own Sample_<vehicle> with a
        # #factor/treatment value, so e.g. E26's "PBS ..." file no longer
        # ends up in an unassigned process and E31 gains a DMSO sample.
        remaining = [f for f in unassigned if f not in workflow_files]
        # Vehicle / solvent / total tokens.  "medium" catches vehicle-medium
        # files (E136/E142 Medium*.tif) and "tot" catches total / unstained
        # files (tot*.tif) — both are real conditions, not unassigned
        # leftovers (Group 10 defect 4).
        vehicle_tokens = ("isopropanol", "dmso", "medium", "pbs", "tot")
        vehicle_files: Dict[str, List[Dict[str, Any]]] = {}
        # ELN attachments are provenance, not experiments: a .pptx/.docx/.xlsx
        # whose file name happens to contain "PBS" or "VH buffer" is the
        # vehicle *pre-dilution* recipe, never a Sample_Pbs (Group-3 defect
        # S6: 33152 "… + Eylea +PBS or VH buffer.pptx").  Only skip them when
        # the record already has condition samples.
        eln_attachment_vehicle_skip = bool(
            exp_meta
            and exp_meta.get("eln")
            and exp_meta.get("factor_combinations")
        )
        for f in remaining:
            name = str(f.get("name", "") or "")
            norm = name.replace("\\", "/")
            if eln_attachment_vehicle_skip:
                suffix = Path(norm).suffix.lower()
                if (
                    norm.startswith("attachments/")
                    or "/attachments/" in norm
                ) and suffix in (".pptx", ".docx", ".xlsx", ".xls", ".pdf"):
                    continue
            stem = Path(name).stem.lower()
            for vt in vehicle_tokens:
                if vt in stem:
                    vehicle_files.setdefault(vt, []).append(f)
                    break
        # Sequential numeric @id (Group 10 defect 5): a vehicle sample must
        # keep the 1..N sample-id pattern, so assign it the next numeric id
        # instead of the named "#sample/vehicle_<token>" (which broke the
        # pattern for E136/E142's second sample).
        import re as _re

        def _next_sample_id(existing: List[Dict[str, Any]]) -> int:
            highest = 0
            for s in existing:
                m = _re.match(r"^#sample/(\d+)$", s.get("@id", ""))
                if m:
                    highest = max(highest, int(m.group(1)))
            return highest + 1

        for vt, vfiles in vehicle_files.items():
            vehicle_sample_id = f"#sample/{_next_sample_id(samples)}"
            vehicle_sample = {
                "@id": vehicle_sample_id,
                "name": f"Sample_{vt.title()}",
                "characteristics": [],
                "factorValues": [
                    {
                        "category": {"@id": "#factor/treatment"},
                        "value": {"annotationValue": vt.title()},
                    }
                ],
            }
            samples.append(vehicle_sample)
            # The promotion loop promotes FULL dicts from
            # assay.materials["samples"] to study level and only THEN
            # converts them to references, so append the full definition.
            assay.materials["samples"].append(vehicle_sample)
            for f in vfiles:
                self._ensure_sample_comment(f, vehicle_sample_id)
            processes.append(
                ISAProcess(
                    process_id=f"#process/{assay_key}_{vehicle_sample_id}",
                    executes_protocol=protocol_name,
                    inputs=[{"@id": vehicle_sample_id}],
                    outputs=[{"@id": f.get("@id", "")} for f in vfiles],
                    parameter_values=list(param_values),
                    date=fcs_date,
                    performer=performer,
                )
            )
        # Exclude the vehicle files from *remaining* (Group 10 defect 4): the
        # previous ``f not in vehicle_files.values()`` compared each file dict
        # against a dict_values of LISTS, so the membership test was always
        # False and every vehicle file fell through to the "unassigned"
        # re-comment below, overwriting the Sample_<vehicle> attribution.
        vehicle_names = {
            vf.get("name", "")
            for vfiles in vehicle_files.values()
            for vf in vfiles
        }
        remaining = [
            f for f in remaining if f.get("name", "") not in vehicle_names
        ]
        # ELN document-level attachments are honestly labelled "document"
        # (never "unassigned") and grouped into their own process.
        document_files = [
            f for f in remaining if file_owner.get(f.get("name", "")) == "document"
        ]
        for f in document_files:
            self._ensure_sample_comment(f, "document")
        if document_files:
            processes.append(
                ISAProcess(
                    process_id=f"#process/{assay_key}_document",
                    executes_protocol=protocol_name,
                    inputs=[],
                    outputs=[{"@id": f.get("@id", "")} for f in document_files],
                    parameter_values=list(param_values),
                    date=fcs_date,
                    performer=performer,
                )
            )
        document_names = {f.get("name", "") for f in document_files}
        remaining = [f for f in remaining if f.get("name", "") not in document_names]
        for f in remaining:
            self._ensure_sample_comment(f, "unassigned")
        if remaining:
            processes.append(
                ISAProcess(
                    process_id=f"#process/{assay_key}_unassigned",
                    executes_protocol=protocol_name,
                    inputs=[],
                    outputs=[{"@id": f.get("@id", "")} for f in remaining],
                    parameter_values=list(param_values),
                    date=fcs_date,
                    performer=performer,
                )
            )

        assay.process_sequence = processes
        return processes

    # ── People ───────────────────────────────────────────────────────────

    @staticmethod
    def _format_people(people_raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Convert profile people entries to ISA-JSON person format.

        The profile stores names in ``first_name`` / ``last_name`` (snake_case);
        ISA-JSON requires ``firstName`` / ``lastName`` (camelCase) and an
        ``@id`` field.

        Args:
            people_raw: List of people dicts from the profile.

        Returns:
            List of ISA-JSON-formatted person dicts.
        """
        result: List[Dict[str, Any]] = []
        for person in people_raw:
            first = person.get("first_name", "")
            last = person.get("last_name", "")
            person_id = f"#person/{first.lower()}_{last.lower()}".replace(" ", "_")
            result.append(
                {
                    "@id": person_id,
                    "firstName": first,
                    "lastName": last,
                    "email": person.get("email", ""),
                    "phone": person.get("phone", ""),
                    "address": person.get("address", ""),
                    "affiliation": person.get("affiliation", ""),
                    "roles": person.get("roles", []),
                }
            )
        return result

    def _get_investigation_people(self) -> List[Dict[str, Any]]:
        """Get investigation-level people from the active profile."""
        return self._format_people(get_profile().get_people())

    def _get_study_people(self) -> List[Dict[str, Any]]:
        """Get study-level people from the active profile."""
        return self._format_people(get_profile().get_people())

    # ── Investigation comments ──────────────────────────────────────────

    def _build_investigation_comments(self) -> List[Dict[str, str]]:
        """Build investigation-level comments from the active profile.

        Reads ``investigation_comments`` from the profile's
        ``investigation_defaults`` configuration.

        Group-4 defect S14: the profile already carries a "Generated by"
        entry, so the hardcoded one produced a duplicate; and an absolute
        generation timestamp in an always-on field makes the output
        non-deterministic (and embeds a machine clock into the archive).  The
        comments are deduplicated by name and the timestamp is dropped.
        """
        defaults = get_profile().get_investigation_defaults()
        generator_name = defaults.get("generator_name", "ISA-JSON Generator")
        partner = getattr(self, "investigation_partner", None)
        comments: List[Dict[str, str]] = []
        seen: set = set()

        def _append(name: str, value: str) -> None:
            if not name or name in seen:
                return
            seen.add(name)
            comments.append({"name": name, "value": value})

        _append("Generated by", generator_name)
        partner_written = False
        for key, value in defaults.get("investigation_comments", {}).items():
            if key.lower().replace(" ", "") in ("generationdate", "generatedon"):
                continue
            if key.lower() == "partner" and partner:
                value = partner
                partner_written = True
            _append(key, value)
        if partner and not partner_written:
            _append("Partner", partner)
        return comments

    # ── Serialization ────────────────────────────────────────────────────

    def _get_ontology_source_references(self) -> List[Dict[str, str]]:
        """
        Get ontology source references.

        Scans all studies for actually-used termSource values and only
        declares ontology sources that are referenced.  This prevents
        isatools validation warning code 3007 ("ontology source declared
        but not used").

        Returns:
            List of ontology source reference dictionaries
        """
        # Collect all termSource values from all studies
        used_sources: set = set()
        for study in self._all_studies if hasattr(self, "_all_studies") else []:
            self._collect_term_sources_from_study(study, used_sources)

        # Always include OBI and UO as fundamental
        used_sources.add("OBI")
        used_sources.add("UO")

        all_sources = {
            "OBI": {
                "name": "OBI",
                "file": self.ontology_sources.get("OBI", ""),
                "version": "2024-03-01",
                "description": "Ontology for Biomedical Investigations",
            },
            "CHEBI": {
                "name": "CHEBI",
                "file": self.ontology_sources.get("CHEBI", ""),
                "version": "2024-03-01",
                "description": "Chemical Entities of Biological Interest",
            },
            "UO": {
                "name": "UO",
                "file": self.ontology_sources.get("UO", ""),
                "version": "2024-03-01",
                "description": "Units of Measurement Ontology",
            },
            "NCBITaxon": {
                "name": "NCBITaxon",
                "file": self.ontology_sources.get("NCBITaxon", ""),
                "version": "2024-03-01",
                "description": "NCBI Organismal Classification",
            },
            "CL": {
                "name": "CL",
                "file": self.ontology_sources.get("CL", ""),
                "version": "2024-03-01",
                "description": "Cell Ontology",
            },
            "UBERON": {
                "name": "UBERON",
                "file": self.ontology_sources.get("UBERON", ""),
                "version": "2024-03-01",
                "description": "Uberon Multi-Species Anatomy Ontology",
            },
            "PATO": {
                "name": "PATO",
                "file": self.ontology_sources.get("PATO", ""),
                "version": "2024-03-01",
                "description": "Phenotype And Trait Ontology",
            },
            "EFO": {
                "name": "EFO",
                "file": self.ontology_sources.get("EFO", ""),
                "version": "2024-03-01",
                "description": "Experimental Factor Ontology",
            },
        }

        return [all_sources[name] for name in sorted(used_sources) if name in all_sources]

    def _collect_term_sources_from_study(self, study, used: set) -> None:
        """Recursively collect termSource values from a study dict."""
        if isinstance(study, dict):
            # Handle ISAStudy objects
            if hasattr(study, "__dict__"):
                self._collect_term_sources_from_study(study.__dict__, used)
            else:
                ts = study.get("termSource")
                if ts and isinstance(ts, str):
                    used.add(ts)
                for v in study.values():
                    self._collect_term_sources_from_study(v, used)
        elif isinstance(study, list):
            for item in study:
                self._collect_term_sources_from_study(item, used)

    def save_investigation(self, investigation: ISAInvestigation, output_path: str):
        """
        Save investigation to ISA-JSON file with lightweight study references,
        and save each study as a separate JSON file in its own subfolder.

        Directory structure created:
            output_path/
              {investigation_id}.json    (lightweight investigation)
              studies/
                study_E1/study.json
                study_E2/study.json

        Args:
            investigation: ISAInvestigation object
            output_path: File path or directory to save the file
        """
        output = Path(output_path)

        # If output_path points to a .json file, use its parent as base
        if output.suffix == ".json":
            output.parent.mkdir(parents=True, exist_ok=True)
            output_file = output
            base_dir = output.parent
        else:
            # Use output_path directly as base directory
            base_dir = output
            base_dir.mkdir(parents=True, exist_ok=True)
            output_file = base_dir / f"{investigation.investigation_id}.json"

        # Save lightweight investigation JSON (study references only)
        investigation_dict = self._investigation_to_dict_lightweight(investigation)
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(investigation_dict, f, indent=2, default=str, ensure_ascii=False)
        self.logger.info(f"Saved lightweight investigation to {output_file}")

        # Save each study as a separate JSON file
        self.save_studies_separately(investigation, base_dir)

    def save_studies_separately(self, investigation: ISAInvestigation, base_dir: Path):
        """
        Save each study as a separate JSON file in its own subfolder.

        Args:
            investigation: ISAInvestigation object
            base_dir: Base directory (investigation folder)
        """
        studies_dir = base_dir / "studies"
        studies_dir.mkdir(parents=True, exist_ok=True)

        for study in investigation.studies:
            study_dir = studies_dir / study.study_id
            study_dir.mkdir(parents=True, exist_ok=True)

            study_dict = self._study_to_dict(study)
            study_file = study_dir / "study.json"

            with open(study_file, "w", encoding="utf-8") as f:
                json.dump(study_dict, f, indent=2, default=str, ensure_ascii=False)

            self.logger.info(f"Saved study {study.study_id} to {study_file}")

    # ── Dict conversion ──────────────────────────────────────────────────

    def _investigation_to_dict(self, investigation: ISAInvestigation) -> Dict[str, Any]:
        """
        Convert investigation object to dictionary with full inline study data.
        """
        return {
            "@id": f"#investigation/{investigation.investigation_id}",
            "identifier": investigation.investigation_id,
            "title": investigation.investigation_title,
            "description": investigation.investigation_description,
            "submissionDate": investigation.submission_date,
            "publicReleaseDate": investigation.public_release_date,
            "studies": [self._study_to_dict(study) for study in investigation.studies],
            "ontologySourceReferences": investigation.ontology_source_references,
            "people": [self._person_to_dict(p) for p in investigation.people],
            "publications": [],
            "comments": investigation.comments,
        }

    def _investigation_to_dict_lightweight(self, investigation: ISAInvestigation) -> Dict[str, Any]:
        """
        Convert investigation to a lightweight dictionary with study references only.
        """
        return {
            "@id": f"#investigation/{investigation.investigation_id}",
            "identifier": investigation.investigation_id,
            "title": investigation.investigation_title,
            "description": investigation.investigation_description,
            "submissionDate": investigation.submission_date,
            "publicReleaseDate": investigation.public_release_date,
            "studies": [
                {
                    "@id": f"#study/{study.study_id}",
                    "filename": f"studies/{study.study_id}",
                    "identifier": study.study_id,
                    "title": study.study_title,
                    "description": study.study_description,
                    "submissionDate": study.submission_date,
                    "publicReleaseDate": study.public_release_date,
                }
                for study in investigation.studies
            ],
            "ontologySourceReferences": investigation.ontology_source_references,
            "people": [self._person_to_dict(p) for p in investigation.people],
            "publications": [],
            "comments": investigation.comments,
        }

    def _study_to_dict(self, study: ISAStudy) -> Dict[str, Any]:
        """
        Convert study object to dictionary.

        Args:
            study: ISAStudy object

        Returns:
            Dictionary representation
        """
        return {
            "@id": f"#study/{study.study_id}",
            "filename": f"studies/{study.study_id}",
            "identifier": study.study_id,
            "title": study.study_title,
            "description": study.study_description,
            "submissionDate": study.submission_date,
            "publicReleaseDate": study.public_release_date,
            "publications": [],
            "people": [],
            "assays": [self._assay_to_dict(assay) for assay in study.assays],
            "materials": study.materials,
            # Serialize the ACTUALLY-DECLARED study protocols (built from the
            # assay process parameterValues, plus the sample-collection
            # protocol) — not a hardcoded single stub.
            "protocols": study.protocols,
            "processSequence": [
                self._process_to_dict(process) for process in study.process_sequence
            ],
            "characteristicCategories": study.characteristic_categories,
            "unitCategories": study.unit_categories,
            # Factor declarations (treatment compound, concentration, ...)
            # built by _build_study_ontology — previously dropped from the
            # serialized output.
            "studyFactors": study.factors,
            "comments": study.comments,
        }

    def _assay_to_dict(self, assay: ISAAssay) -> Dict[str, Any]:
        """
        Convert assay object to dictionary.
        """
        return {
            "@id": f"#assay/{assay.assay_id}",
            "filename": f"assays/{assay.assay_id}",
            "name": assay.assay_name,
            "measurementType": assay.measurement_type,
            "technologyType": assay.technology_type,
            "technologyPlatform": assay.technology_platform,
            "dataFiles": assay.data_files,
            "materials": assay.materials,
            "parameters": assay.parameters,
            "characteristicCategories": (
                assay.characteristicCategories if hasattr(assay, "characteristicCategories") else []
            ),
            "unitCategories": assay.unitCategories if hasattr(assay, "unitCategories") else [],
            "processSequence": [
                self._process_to_dict(process) for process in assay.process_sequence
            ],
            "comments": assay.comments,
        }

    def _process_to_dict(self, process: ISAProcess) -> Dict[str, Any]:
        """
        Convert process object to dictionary.

        ``performer`` and ``date`` carry the FCS acquisition metadata when
        available (feature 1, Phase 1); they default to the empty string for
        processes without FCS context, preserving prior output shape.
        """
        return {
            "@id": process.process_id,
            "name": process.process_id.replace("#process/", ""),
            "executesProtocol": {"@id": process.executes_protocol},
            "parameterValues": process.parameter_values,
            "performer": process.performer,
            "date": process.date,
            "inputs": process.inputs,
            "outputs": process.outputs,
            "comments": process.comments,
        }

    def _person_to_dict(self, person: Dict[str, Any]) -> Dict[str, Any]:
        """Convert person dict to ISA-JSON person format."""
        return person


def main():
    """Main function for testing the ISA-JSON generator."""
    import sys

    from utils.batch.folder_scanner import FolderScanner

    # Test with a data folder of experiment subfolders
    test_folder = "data"
    output_dir = "isa_json_output"

    if len(sys.argv) > 1:
        test_folder = sys.argv[1]
    if len(sys.argv) > 2:
        output_dir = sys.argv[2]

    # Scan experiments
    scanner = FolderScanner(test_folder)
    experiments = scanner.scan_experiments()

    # Generate investigation
    generator = ISAJsonGenerator()
    defaults = get_profile().get_investigation_defaults()
    investigation = generator.generate_investigation(
        experiments=experiments,
        investigation_id=defaults.get("investigation_id", "inv_001"),
        investigation_title=defaults.get("investigation_title", "Investigation 001"),
        investigation_description=defaults.get(
            "investigation_description", "Batch-processed investigation."
        ),
    )

    # Save investigation
    generator.save_investigation(investigation, output_dir)

    print("\nISA-JSON generation complete:")
    print(f"  Total experiments: {len(experiments)}")
    print(f"  Total studies: {len(investigation.studies)}")
    for study in investigation.studies:
        print(
            f"    {study.study_id}: {len(study.assays)} assays, "
            f"{len(study.materials.get('sources', []))} sources, "
            f"{len(study.materials.get('samples', []))} samples"
        )


if __name__ == "__main__":
    main()
