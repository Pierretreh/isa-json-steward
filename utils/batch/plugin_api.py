"""Dependency-free plugin contract between the core and a domain profile.

This module is the *only* shared vocabulary between the core software and a
profile-supplied plugin.  It deliberately imports **nothing** from
:mod:`utils.config_loader` or :mod:`utils.batch.isa_json_generator` so that a
plugin can be loaded by :class:`utils.config_loader.ProfileLoader` without
creating an import cycle (plan risk R3).

What lives here
---------------

* :class:`ElnRecord` (and the two attachment records) — the generic,
  domain-neutral shape of one ResearchSpace ELN document.  The concrete XML
  parsing lives in :mod:`utils.batch.eln_parser`; the archive materializer in
  :mod:`utils.batch.eln_archive` consumes these objects.
* :class:`ElnParser`, :class:`ElnConditions`, :class:`ElnSemantics` and
  :class:`RuleHelpers` — :class:`typing.Protocol` definitions of the four
  profile hooks.  The core ships neutral implementations in
  :mod:`utils.batch.eln_defaults` and :mod:`utils.batch.rule_defaults`.

Plugin resolution convention
----------------------------

``ProfileLoader.get_plugin(name)`` loads a plugin *module*.  The typed getters
(:meth:`~utils.config_loader.ProfileLoader.get_eln_parser` and friends) then
turn that module into an object, in this order:

1. a module-level ``create_plugin()`` callable (called with no arguments;
   use it when the plugin needs profile config or constructor arguments),
2. a module-level instance named ``PLUGIN`` or ``plugin``,
3. a module-level class named after the role
   (``ElnParser``, ``ElnConditions``, ``ElnSemantics`` or ``RuleHelpers``),
   instantiated with no arguments,
4. the module itself (a plugin written as bare module-level functions that
   already satisfy the protocol).

A missing or malformed plugin falls back to the neutral implementation unless
the loader was created with ``strict=True``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

__all__ = [
    "ElnImage",
    "ElnAttachment",
    "ElnRecord",
    "ElnParser",
    "ElnConditions",
    "ElnSemantics",
    "RuleHelpers",
    "PLUGIN_ROLES",
]


# ---------------------------------------------------------------------------
# Generic ELN record shape
# ---------------------------------------------------------------------------


@dataclass
class ElnImage:
    """An image embedded in an ELN record (mirrors the archival XML fields)."""

    id: str = ""
    file_name: str = ""
    display_name: str = ""
    content_type: str = ""
    extension: str = ""
    creation_date: str = ""
    modification_date: str = ""
    created_by: str = ""


@dataclass
class ElnAttachment:
    """A file attached to an ELN record (e.g. XLSX/PPTX/DOCX)."""

    id: str = ""
    file_name: str = ""
    display_name: str = ""
    content_type: str = ""
    extension: str = ""
    creation_date: str = ""
    modification_date: str = ""
    created_by: str = ""


@dataclass
class ElnRecord:
    """Domain-neutral representation of one ELN document.

    Field names follow the plugin contract (``title``/``author``/``created``/
    ``modified``/``folder``/``record_path``).  The legacy archival-parser
    spellings (``name``/``created_by``/``creation_date``/
    ``last_modified_date``/``folder_name``/``source_xml_path``) remain
    available as read/write aliases so existing callers keep working.

    ``conditions`` and ``conditions_dropped`` are populated by the active
    :class:`ElnConditions` implementation: generic plate-map lines in the
    neutral case, mined prose and grouped-defect tracking in a domain profile.
    """

    doc_id: str = ""
    title: str = ""
    author: str = ""
    created: str = ""
    modified: str = ""
    folder: str = ""
    folder_id: str = ""
    record_path: Optional[Path] = None
    source_folder: Optional[Path] = None
    raw_html: str = ""
    plain_text: str = ""
    slug: str = ""
    images: List[ElnImage] = field(default_factory=list)
    attachments: List[ElnAttachment] = field(default_factory=list)
    conditions: List[Dict[str, str]] = field(default_factory=list)
    conditions_dropped: List[Dict[str, str]] = field(default_factory=list)

    # -- legacy archival-parser aliases ---------------------------------

    @property
    def name(self) -> str:
        """Legacy alias of :attr:`title`."""
        return self.title

    @name.setter
    def name(self, value: str) -> None:
        self.title = value

    @property
    def created_by(self) -> str:
        """Legacy alias of :attr:`author`."""
        return self.author

    @created_by.setter
    def created_by(self, value: str) -> None:
        self.author = value

    @property
    def creation_date(self) -> str:
        """Legacy alias of :attr:`created`."""
        return self.created

    @creation_date.setter
    def creation_date(self, value: str) -> None:
        self.created = value

    @property
    def last_modified_date(self) -> str:
        """Legacy alias of :attr:`modified`."""
        return self.modified

    @last_modified_date.setter
    def last_modified_date(self, value: str) -> None:
        self.modified = value

    @property
    def folder_name(self) -> str:
        """Legacy alias of :attr:`folder`."""
        return self.folder

    @folder_name.setter
    def folder_name(self, value: str) -> None:
        self.folder = value

    @property
    def source_xml_path(self) -> Optional[Path]:
        """Legacy alias of :attr:`record_path`."""
        return self.record_path

    @source_xml_path.setter
    def source_xml_path(self, value: Optional[Path]) -> None:
        self.record_path = value

    # -- convenience ----------------------------------------------------

    @property
    def is_empty(self) -> bool:
        """Whether the record carries no prose, attachments or images."""
        return not (self.plain_text.strip() or self.attachments or self.images)


# ---------------------------------------------------------------------------
# Protocols
# ---------------------------------------------------------------------------


class ElnParser(Protocol):
    """Parse a ResearchSpace archive into :class:`ElnRecord` objects."""

    def list_records(self, archive_root: Path) -> List[Path]:
        """Return the record XML paths found under *archive_root*."""
        ...

    def parse(self, record_path: Path) -> ElnRecord:
        """Parse one record XML file into an :class:`ElnRecord`."""
        ...

    def strip_html(self, raw_html: str) -> str:
        """Convert archival HTML content to plain text, one line per block."""
        ...


class ElnConditions(Protocol):
    """Supply naming rules, schema ids and condition extraction.

    ``sidecar_schema`` / ``index_schema`` are the versioned contract ids
    written into the ``.eln.json`` sidecar and the archive index.  A profile
    may also declare them in ``profile.json`` ``schemas`` for the rest of the
    pipeline (``ProfileLoader.get_schema``); the archive reads the attributes
    on this object.

    Call shape (implemented by :mod:`utils.batch.eln_archive`)
    ---------------------------------------------------------

    1. Discovery/parsing is **not** this hook's job: the archive resolves the
       active :class:`ElnParser` (``list_records()`` + ``parse()``, with a
       legacy ``parse_all()`` fallback) and builds one
       :class:`ElnRecord` per document (``raw_html``, ``title``,
       ``plain_text``, ``attachments``, ``images``, …).
    2. For each record the archive calls ``extract_with_dropped(record)`` when
       the object provides it, else ``extract(record)``.
    3. ``extract`` must return a list of JSON-friendly condition dicts
       (``label``/``text`` are the fields the generator reads; ``factors`` is
       optional).  ``extract_with_dropped`` additionally returns the audit
       list of undecodable plate-map hint lines, which the core writes to the
       sidecar as ``conditions_dropped`` and logs as a warning.  A hook that
       only implements ``extract`` may instead assign that list to
       ``record.conditions_dropped``; the adapter honours it either way and
       falls back to an empty audit list.
    4. ``folder_name(doc_id, slug)`` names the materialized payload folder and
       is also written to the sidecar/index; ``study_id(doc_id)`` is the
       ISA-JSON study id.  The neutral defaults are ``f"{doc_id}_{slug}"`` and
       ``f"study_{doc_id}"``.
    """

    sidecar_schema: str
    index_schema: str

    def folder_name(self, doc_id: str, slug: str) -> str:
        """Return the materialized payload-folder name for a record."""
        ...

    def study_id(self, doc_id: str) -> str:
        """Return the deterministic ISA-JSON study id for a record."""
        ...

    def extract(self, record: ElnRecord) -> List[Dict[str, str]]:
        """Return the condition lines mined from *record*."""
        ...

    # Optional extension (not required, probed by the archive adapter):
    # def extract_with_dropped(
    #     self, record: ElnRecord
    # ) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    #     """Return ``(conditions, dropped)``; preferred over ``extract``."""


class ElnSemantics(Protocol):
    """Profile hooks called by the ISA-JSON generator while merging an ELN.

    Every method is optional in practice: the neutral implementation is a
    no-op (or a generic pass-through), so the generator can call the hooks
    unconditionally with ``getattr(...)`` guards.  Only the six methods in
    section 5.2 of the refactor plan are required by the contract; the
    additional hooks below are optional extensions used by the real profile.

    Attachment routing is one of those optional extensions
    (:meth:`attachment_assay_keys`): returning an empty list means "no
    opinion", and the generator keeps its built-in MIME/extension routing.

    Mutation contract
    -----------------
    The hooks mutate the dictionaries passed in — they never return new
    replacements for them.  The generator calls them at fixed points:

    1. :meth:`prepare` — after the sidecar summary is on ``exp_meta["eln"]``
       but **before** condition/text factor extraction.  May rewrite
       ``exp_meta["protein_variants"]`` etc.
    2. :meth:`post_extract` — after condition/text combos are extracted but
       before the generic document-level merge.  May normalise
       ``condition_values`` / ``text_values`` and the combo dicts in place.
    3. :meth:`post_process` — after the generic merge scaffolding is ready
       for a record with condition lines.  May replace
       ``exp_meta["factor_combinations"]`` with the final per-sample seeds.
    4. :meth:`finalize` — after ``exp_meta["factor_values"]`` is assigned and
       before sources/assays are built.  May prune values and attach grades
       or the construct panel.
    5. :meth:`enrich_metadata` — last, after the factor values are final.  The
       profile may stash generator-ready materials (e.g.
       ``exp_meta["eln_source"]`` / ``["eln_source_kind"]``) for
       :meth:`ISAJsonGenerator._build_sources` to consume.
    """

    def prepare(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """Adjust ``exp_meta`` from the sidecar *before* condition processing.

        Typical uses: document-level dose/title normalisation, construct
        hints, record-wide absence modifiers and series hints.
        """
        ...

    def enrich_metadata(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """Add profile metadata after condition values are known.

        Typical uses: source kind/organism/construct panel, lysate handling.
        The generator reads ``exp_meta["eln_source"]`` (a list of source
        material dicts) and ``exp_meta["eln_source_kind"]`` if set.
        """
        ...

    def post_process(
        self,
        exp_meta: Dict[str, Any],
        eln: Dict[str, Any],
        condition_values: Dict[str, Any],
        condition_combos: List[Dict[str, Any]],
        text_values: Dict[str, Any],
        text_combos: List[Dict[str, Any]],
    ) -> None:
        """Rewrite factor values/combinations after generic extraction.

        Typical uses: condition semantics, agent ratios, dilution
        inheritance, control formulations, global incubation, excipient
        grades, buffer recipes and stated doses.  Set
        ``exp_meta["factor_combinations"]`` to the final per-sample seeds.
        """
        ...

    def apply_combo(
        self,
        combo: Dict[str, Any],
        text: str,
        doc_text: str,
        control_formulations: List[Dict[str, Any]],
        arm_excipients: Optional[List[str]] = None,
    ) -> None:
        """Apply profile semantics to a single factor combination.

        *arm_excipients* is the full excipient set the rule engine mined from
        the arm text (the combo keeps only the last match); the neutral and
        real implementations accept ``None`` for callers that pass only the
        four contract arguments.
        """
        ...

    def provenance_comments(self, eln: Dict[str, Any]) -> List[Dict[str, str]]:
        """Return study-level provenance comments for the ELN record.

        Includes ELN/RSpace provenance, the attachment ledger, formulation /
        diluent / series notes and qualitative observations.
        """
        ...

    def study_description(
        self,
        eln: Dict[str, Any],
        default: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Return the profile-specific study description (or *default*).

        *context* carries generator-resolved display helpers
        (``factor_values``, ``assay_types``, ``note_only``, ``protein_names``,
        ``assay_labels``) so a plugin need not import the generator.
        """
        ...

    # -- Optional extension hooks (probed with getattr by the generator) ----

    def note_only(self, eln: Dict[str, Any]) -> bool:
        """Return whether *eln* is a note/results-only record (no lab content)."""
        ...

    def control_formulations(self, text: str) -> List[Dict[str, Any]]:
        """Return the prose-declared control formulations named by *text*."""
        ...

    def prune_construct_treatments(
        self, values: Dict[str, Any], combos: List[Dict[str, Any]]
    ) -> None:
        """Drop construct proteins mentioned only as a removed modifier."""
        ...

    def inherit_vh_semantics(self, combos: List[Dict[str, Any]], texts: List[str]) -> None:
        """Copy a source arm's modifiers/controls onto its diluted row."""
        ...

    def post_extract(
        self,
        exp_meta: Dict[str, Any],
        eln: Dict[str, Any],
        condition_values: Dict[str, Any],
        condition_combos: List[Dict[str, Any]],
        text_values: Dict[str, Any],
        text_combos: List[Dict[str, Any]],
    ) -> None:
        """Normalise spellings/series/absences before the generic merge."""
        ...

    def finalize(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """Prune/grade/complete ``exp_meta["factor_values"]`` after assignment."""
        ...

    def treatment_panel(self, exp_meta: Dict[str, Any]) -> Optional[List[str]]:
        """Return the arm-level treatment panel to use, or ``None``."""
        ...

    def attachment_assay_keys(self, eln: Dict[str, Any], frap_series: bool = False) -> List[str]:
        """Return profile-chosen assay keys for *eln*'s attachments.

        Optional extension: returning an empty list (the neutral default)
        means "no opinion" and leaves the generator's built-in
        MIME/extension routing untouched.  A **non-empty** list *replaces*
        that built-in routing for the whole record (it is not unioned with
        it), so a profile can route an attachment to a key of its own
        without also inheriting the built-in key for the same record.

        *frap_series* is the generator's structured-series hint: whether the
        record's conditions were mined as an imaging time series.
        """
        ...


class RuleHelpers(Protocol):
    """Profile hooks used by the generic factor-rule engine.

    The core engine (:mod:`utils.batch.factor_rules`) owns the generic
    mechanics — regex search/finditer over scanned names, multi-value
    collection, cross-product expansion, required-factor merging, value maps,
    suffixes and unit handling.  A profile supplies only the vocabulary that
    sits on top of those mechanics.  Every method has a neutral no-op
    implementation in :class:`utils.batch.rule_defaults.NeutralRuleHelpers`,
    so the engine runs unchanged with no profile attached.

    Contract (all methods are pure and must never mutate *factor_def*)::

        strip_patterns() -> [regex, ...]
            Regexes applied with ``re.sub(pattern, "", name)`` to every
            scanned name variant *before* a factor regex runs.  Neutral: ``[]``.

        normalize_value(factor_def, value) -> str
            Spot normalisation of one extracted value, called after the
            factor's ``value_map`` lookup and before its ``suffix``/unit
            handling.  Neutral: identity.

        name_modifiers(name) -> [(factor, value), ...]
            Extra ``(factor, value)`` pairs mined from an experiment name.
            The engine applies them only to combos whose ``treatment`` is one
            of :meth:`enumerated_proteins`.  Neutral: ``[]``.

        expand_dual(name, factor) -> [value, ...]
            Additional values for a multi-value axis expressed in the name
            (e.g. two concentrations joined by a conjunction).  The engine
            unions them into ``factor_values[factor]`` and emits one combo per
            value.  Neutral: ``[]``.

        file_modifiers(filename) -> [(factor, value), ...]
            Extra ``(factor, value)`` pairs mined from a file name.
            Neutral: ``[]``.

        donor_gate(filename) -> str | None
            A hard routing key (e.g. a donor/sample letter) parsed from a
            file name.  When set and the samples carry that factor, only
            same-key samples stay eligible in ``map_file_to_sample``.
            Neutral: ``None``.

        enumerated_proteins(name) -> [label, ...]
            The protein/construct labels enumerated in an experiment name.
            Used by the engine to decide which combos receive the leading
            concentration and name modifiers.  Neutral: ``[]``.

        leading_concentration(name) -> str
            A single working concentration in the name that applies to every
            enumerated protein; the engine binds it to combos whose treatment
            is enumerated and that carry no concentration yet.  Neutral: ``""``.
    """

    def strip_patterns(self) -> List[str]:
        """Return regexes stripped from names before factor matching."""
        ...

    def normalize_value(self, factor_def: Dict[str, Any], value: str) -> str:
        """Normalise one extracted factor value according to *factor_def*."""
        ...

    def name_modifiers(self, name: str) -> List[Tuple[str, str]]:
        """Return ``(factor, value)`` modifiers mined from an experiment name."""
        ...

    def expand_dual(self, name: str, factor: str) -> List[str]:
        """Return extra values for a multi-value (e.g. dual) factor axis."""
        ...

    def file_modifiers(self, filename: str) -> List[Tuple[str, str]]:
        """Return ``(factor, value)`` modifiers mined from a file name."""
        ...

    def donor_gate(self, filename: str) -> Optional[str]:
        """Return the donor/sample gate from *filename*, or ``None``."""
        ...

    def enumerated_proteins(self, name: str) -> List[str]:
        """Return the protein/construct labels enumerated in *name*."""
        ...

    def leading_concentration(self, name: str) -> str:
        """Return a working concentration applying to all enumerated labels."""
        ...


#: Role name -> protocol class.  Used by ``ProfileLoader`` to resolve a plugin
#: module into an object and by tests to assert the four hooks exist.
PLUGIN_ROLES: Dict[str, type] = {
    "eln_parser": ElnParser,
    "eln_conditions": ElnConditions,
    "eln_semantics": ElnSemantics,
    "rule_helpers": RuleHelpers,
}
