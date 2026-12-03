"""Neutral (profile-free) implementations of the ELN plugin hooks.

The core must run with **no profile at all** (plan principle 2).  Every
profile hook therefore has a neutral implementation here that is generic,
domain-neutral and side-effect-free.  A profile overrides them by declaring
modules in its ``profile.json`` ``plugins`` block; see
:mod:`utils.batch.plugin_api` for the contract and the resolution order.

Generic vs profile-supplied
---------------------------

:class:`NeutralElnParser`
    Fully generic: parses the ResearchSpace archival XML
    (``<archivalDocument>`` / ``<field>`` / ``imageList`` / ``attachList``)
    and strips HTML.  A profile only overrides this if its export uses a
    different XML dialect.

:class:`NeutralElnConditions`
    Generic **plate-map parsing only**: ``well (index) text`` lines (and the
    reverse ``index (well) text`` form).  There is **no prose mining**, no
    grouped-defect heuristics, no excipient/protein/dose vocabulary, and no
    dropped-line tracking (only a domain profile knows which non-matching
    lines were meant to be a plate map).  Naming is the neutral contract:
    ``folder_name = f"{doc_id}_{slug}"`` and ``study_id = f"study_{doc_id}"``;
    schema ids are the neutral ``isa-steward/...`` ids.

:class:`NeutralElnSemantics`
    The six contract hooks plus the optional extensions.  Domain logic is a
    no-op, but the *generic* behaviour is preserved: ``post_process`` passes
    the condition combinations through unchanged, ``note_only`` applies the
    generic no-lab-content rule, ``provenance_comments`` emits the generic
    RSpace/attachment-ledger provenance, and ``study_description`` returns its
    default.  The generator can therefore call every hook unconditionally.

A domain profile supplies the vocabulary: condition miners, naming rules,
schema ids, and semantics hooks.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.batch.eln_parser import ElnXMLParser, strip_html
from utils.batch.plugin_api import ElnRecord

__all__ = [
    "NEUTRAL_SIDECAR_SCHEMA",
    "NEUTRAL_INDEX_SCHEMA",
    "NeutralElnParser",
    "NeutralElnConditions",
    "NeutralElnSemantics",
    "neutral_well_conditions",
    "generic_eln_provenance_comments",
]

#: Neutral sidecar schema id (plan section 5.1).
NEUTRAL_SIDECAR_SCHEMA = "isa-steward/eln-document/1"
#: Neutral archive index schema id (plan section 5.1).
NEUTRAL_INDEX_SCHEMA = "isa-steward/eln-document-index/1"


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class NeutralElnParser:
    """Generic ResearchSpace XML parser (no domain vocabulary)."""

    def __init__(self, archive_root: Optional[Path] = None) -> None:
        self._parser = ElnXMLParser(archive_root)

    def list_records(self, archive_root: Path) -> List[Path]:
        """Return the ``doc_*.xml`` record paths under *archive_root*."""
        return self._parser.list_records(archive_root)

    def parse(self, record_path: Path) -> ElnRecord:
        """Parse one record XML file into an :class:`ElnRecord`."""
        return self._parser.parse(record_path)

    @staticmethod
    def strip_html(raw_html: str) -> str:
        """Convert archival HTML to plain text, one line per block."""
        return strip_html(raw_html)


# ---------------------------------------------------------------------------
# Conditions
# ---------------------------------------------------------------------------

#: A plate-map row letter + column number, optionally space-separated.
_WELL_PATTERN = r"[A-Z][ \t]?\d{1,2}"

#: ``E4 (1) condition text`` / ``E4(1) condition text``.
_WELL_CONDITION_RE = re.compile(
    rf"^\s*(?P<well>{_WELL_PATTERN})\s*\(\s*(?P<index>\d+)\s*\)\s*(?P<text>.+?)\s*$"
)

#: Reverse form ``1 (E4) condition text``.
_WELL_CONDITION_REV_RE = re.compile(
    rf"^\s*(?P<index>\d+)\s*\(\s*(?P<well>{_WELL_PATTERN})\s*\)\s*(?P<text>.+?)\s*$"
)


def neutral_well_conditions(text: str) -> List[Dict[str, str]]:
    """Extract generic ``well (index) text`` plate-map conditions.

    Conditions are de-duplicated by well label, keeping the first occurrence.
    Only the two well-formed layouts are understood; anything else is left
    for a profile's condition miner.

    Returns:
        A list of ``{"label", "text", "well", "index"}`` dicts.
    """
    conditions: List[Dict[str, str]] = []
    seen_wells: set = set()
    for line in (text or "").splitlines():
        match = _WELL_CONDITION_RE.match(line) or _WELL_CONDITION_REV_RE.match(line)
        if not match:
            continue
        well = re.sub(r"[ \t]+", "", match.group("well"))
        if well in seen_wells:
            continue
        seen_wells.add(well)
        conditions.append(
            {
                "label": f"{well} ({match.group('index')})",
                "text": match.group("text").strip(),
                "well": well,
                "index": match.group("index"),
            }
        )
    return conditions


class NeutralElnConditions:
    """Generic plate-map conditions + neutral naming/schema ids."""

    sidecar_schema: str = NEUTRAL_SIDECAR_SCHEMA
    index_schema: str = NEUTRAL_INDEX_SCHEMA

    def folder_name(self, doc_id: str, slug: str) -> str:
        """Return the neutral payload-folder name ``<doc_id>_<slug>``."""
        return f"{doc_id}_{slug}"

    def study_id(self, doc_id: str) -> str:
        """Return the neutral study id ``study_<doc_id>``."""
        return f"study_{doc_id}"

    def extract(self, record: ElnRecord) -> List[Dict[str, str]]:
        """Return generic plate-map conditions mined from *record*.

        Uses ``plain_text`` when present, otherwise strips ``raw_html``.
        ``record.conditions_dropped`` is left untouched: only a profile can
        decide that a non-matching line was an intended plate-map hint.
        """
        text = record.plain_text or strip_html(record.raw_html)
        return neutral_well_conditions(text)

    def extract_with_dropped(
        self, record: ElnRecord
    ) -> tuple[List[Dict[str, str]], List[Dict[str, str]]]:
        """Return ``(conditions, [])`` — the neutral hook has no audit list."""
        return self.extract(record), []


# ---------------------------------------------------------------------------
# Semantics
# ---------------------------------------------------------------------------


def _neutral_narrative(eln: Dict[str, Any]) -> str:
    """Return ELN prose without attachment display-name lines."""
    text = str(eln.get("plain_text") or "")
    names: set = set()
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


def generic_eln_provenance_comments(eln: Dict[str, Any]) -> List[Dict[str, str]]:
    """Return the generic ELN/RSpace provenance and attachment-ledger comments.

    Domain profiles extend this with formulation/diluent/series/observation
    comments; the neutral implementation emits only the facts every ELN
    sidecar carries.
    """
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
        copied = sum(1 for r in records if r.get("copied", r.get("present")))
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
        comments.append({"name": "ELN condition lines", "value": str(condition_count)})
    if str(eln.get("record_name") or ""):
        comments.append({"name": "ELN record XML", "value": str(eln["record_name"])})
    return comments


class NeutralElnSemantics:
    """Generic semantics hooks so the generator can call them unconditionally."""

    def prepare(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """No-op (generic: keep every detected protein variant)."""
        return None

    def post_extract(
        self,
        exp_meta: Dict[str, Any],
        eln: Dict[str, Any],
        condition_values: Dict[str, Any],
        condition_combos: List[Dict[str, Any]],
        text_values: Dict[str, Any],
        text_combos: List[Dict[str, Any]],
    ) -> None:
        """No-op (generic: no spelling/series/absence normalisation)."""
        return None

    def note_only(self, eln: Dict[str, Any]) -> bool:
        """Return whether *eln* has no condition lines and no lab narrative."""
        if eln.get("conditions"):
            return False
        return len(_neutral_narrative(eln)) < 80

    def control_formulations(self, text: str) -> List[Dict[str, Any]]:
        """Return no prose-declared control formulations."""
        return []

    def prune_construct_treatments(
        self, values: Dict[str, Any], combos: List[Dict[str, Any]]
    ) -> None:
        """No-op."""
        return None

    def apply_combo(
        self,
        combo: Dict[str, Any],
        text: str,
        doc_text: str,
        control_formulations: List[Dict[str, Any]],
        arm_excipients: Optional[List[str]] = None,
    ) -> None:
        """No-op."""
        return None

    def inherit_vh_semantics(self, combos: List[Dict[str, Any]], texts: List[str]) -> None:
        """No-op."""
        return None

    def enrich_metadata(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """No-op (generic: the default cell-type/organism sources are used)."""
        return None

    def post_process(
        self,
        exp_meta: Dict[str, Any],
        eln: Dict[str, Any],
        condition_values: Dict[str, Any],
        condition_combos: List[Dict[str, Any]],
        text_values: Dict[str, Any],
        text_combos: List[Dict[str, Any]],
    ) -> None:
        """Pass the extracted condition combinations through unchanged."""
        exp_meta["factor_combinations"] = [dict(combo) for combo in condition_combos]

    def finalize(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """No-op (generic: no pruning, grades or construct panel)."""
        return None

    def treatment_panel(self, exp_meta: Dict[str, Any]) -> Optional[List[str]]:
        """Return ``None`` — use the generic detected treatment list."""
        return None

    def attachment_assay_keys(self, eln: Dict[str, Any], frap_series: bool = False) -> List[str]:
        """Return ``[]`` — no opinion; the built-in MIME routing applies."""
        return []

    def provenance_comments(self, eln: Dict[str, Any]) -> List[Dict[str, str]]:
        """Return the generic ELN provenance and attachment-ledger comments."""
        return generic_eln_provenance_comments(eln)

    def study_description(
        self,
        eln: Dict[str, Any],
        default: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Return *default* unchanged."""
        return default
