"""
Declarative factor-extraction engine for experiment folders.

This module implements the rule schema defined in
``config/factor_extraction_rules.json`` (overridable by a profile's
``config/factor_extraction_rules.json``).  The engine is pure and
deterministic: it performs no I/O, takes the parsed rules as input, and
can be unit-tested in isolation.

Two rule schemas are supported:

* **Full schema** (preferred)::

    {
        "rules": [
            {
                "name": "explant_facs_treatment_donor",
                "match_experiment_name": {"contains_all": [...], "contains_any": [...]},
                "min_factors_to_match": 2,
                "scan_subfolders": false,
                "factors": [
                    {"name": "donor", "regex": "_([AB])_", "group": 1},
                    ...
                ]
            }
        ],
        "factor_aliases": {"treatment": {"control": ["control", ...]}, ...}
    }

* **Legacy schema** (minimal core default)::

    {
        "rules": [
            {"pattern": "^(?P<experiment_id>[A-Z]+)\\d+",
             "extract": {"experiment_id": "str"}}
        ]
    }

Regexes are applied with :func:`re.search` against the raw name *and* the
``pathlib.Path(name).stem`` (which strips the extension) so that
``$``-anchored patterns work on both file names and plain strings.
"""

import itertools
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

__all__ = ["FactorRulesExtractor", "WORKFLOW_SAMPLE_ID"]

#: Token delimiter pattern for file-to-sample matching.  Digits, letters,
#: and commas are kept inside tokens so values like "0,1um" survive.
_TOKEN_RE = re.compile(r"[^0-9A-Za-z,]+")

#: Donor letter in the date position of a FACS export
#: ("L D_091225_C_cleav ...").  Reading the donor from its fixed position
#: (after the 6-digit date, before the condition) makes it a HARD routing
#: restriction: a C file can never be dragged onto a B sample of the same
#: condition (E97/E100 misroutes).  The leading "L D_" prefix is ignored.
_FILE_DONOR_RE = re.compile(r"_\d{6}_([A-H])_", re.IGNORECASE)

#: A condition tail carries a concentration when it has a "X zu Y" dilution
#: or a number glued to a uM/mM unit (e.g. "15mM Amfenac", "cleav 05 zu 4").
_TAIL_CONCENTRATION_RE = re.compile(
    r"\d+(?:[,.]\d+)?\s*(?:zu\s+\d+(?:[,.]\d+)?\s*(?:uM|mM|µM)?|(?:uM|mM|µM))",
    re.IGNORECASE,
)

#: "X zu Y" dilution: X (the number BEFORE "zu") is the stock / working
#: concentration that the dilution sample is named after.
_TAIL_DILUTION_RE = re.compile(
    r"(\d+(?:[,.]\d+)?)\s*zu\s+\d+(?:[,.]\d+)?\s*(uM|mM|µM)?", re.IGNORECASE
)

#: Direct "N uM/mM" concentration (no dilution).
_TAIL_DIRECT_CONC_RE = re.compile(r"(\d+(?:[,.]\d+)?)\s*(uM|mM|µM)", re.IGNORECASE)

#: The target ("Y") of a "X zu Y" dilution, used by the protein-attribution
#: pass: a protein-less dilution inherits the protein of its sibling
#: dilutions that share the same target.
_DILUTION_TARGET_RE = re.compile(
    r"(?:\d+(?:[,.]\d+)?\s*(?:uM|mM|µM)?|0\d|0[,.]\d+)\s*zu\s+(\d+(?:[,.]\d+)?)",
    re.IGNORECASE,
)

#: Sentinel sample id returned by :meth:`FactorRulesExtractor.map_file_to_sample`
#: for workflow / analysis files (``.wsp`` workspaces, ``Auswertung`` exports)
#: that carry no condition information at all.  Downstream process builders
#: group these into their own bucket instead of treating them as unmatched.
WORKFLOW_SAMPLE_ID = "#workflow"


#: Pyramidal tile / channel-split suffix: ``_c0x0-1388y0-1040`` (a channel
#: index plus x/y pixel RANGES).  The y-range may end in a second ``-<n>``
#: segment (``y0-1040``), which the original ``y\d+`` form failed to cover —
#: so the tile suffix survived stripping and its ``1040`` leaked into factor
#: extraction as a phantom concentration (glue defect: ``1040ug/ml``).
_TILE_SUFFIX_RE = re.compile(r"_c\d+x\d+-\d+y\d+(?:-\d+)?(?=_|\Z)")


def _name_variants(name: str) -> List[str]:
    """Return the extension-less stem first, then the raw name.

    The stem is preferred so that ``$``-anchored patterns (e.g. a
    treatment rule) are not contaminated by the file extension; the raw
    name is kept as a fallback for patterns that depend on it.

    Pyramidal tile suffixes (``..._c0x0-1388y0-1040``) are stripped as well:
    a channel-split sidecar of the same image must not look like a new
    condition to a factor rule.
    """
    name = name or ""
    stem = Path(name).stem
    if stem != name:
        tile = _TILE_SUFFIX_RE.sub("", stem)
        if tile != stem:
            return [tile, stem, name]
    return [name] if stem == name else [stem, name]


_DATE_STAMP_RE = re.compile(r"\d{6}_\d{3}")


def _strip_date_stamp(name: str) -> str:
    """Strip embedded ``DDMMYY_frame`` date stamps (e.g. ``251004_001``).

    German camera exports glue a 6-digit date (``251004`` = 04-10-25) and a
    3-digit frame counter (``001``) onto the specimen label
    (``pVV021`` + ``251004_001`` = ``pVV021251004_001``).  Without this the
    treatment rule reads the whole glued string as one phantom protein
    (``pVV021251004``).  Stripping the stamp restores the true label.
    """
    return _DATE_STAMP_RE.sub("", name or "")


#: Trailing parenthetical marker that is a bookkeeping/export note, not a
#: sample condition (e.g. "..._2020-07-21 (Modified)_20260410_152611.xlsx").
#: Stripped before factor scanning so the "modifier" factor does not fire on
#: the word "modified" and spawn a phantom ``Sample_Modified`` (Fix 4).
_PARENTHETICAL_MARKER_RE = re.compile(r"\s*\([^()]+\)\s*(?=_|\Z)")


def _strip_parenthetical_marker(name: str) -> str:
    """Strip a trailing parenthetical export marker from *name*.

    German plate-reader / analysis exports append a bookkeeping note in
    parentheses (e.g. ``(Modified)``) that is not part of the sample
    condition.  Removing it (together with any following date stamp) keeps
    the factor rules from reading the note as a condition.  The marker is
    only removed when it sits at the END of the label (before a trailing
    ``_``-separated date stamp or the string end) so a genuine
    ``(n=1)``-style condition in the middle of a name is preserved.
    """
    cleaned = _PARENTHETICAL_MARKER_RE.sub("", name or "")
    return cleaned


def _normalize_factor_value(value: str) -> str:
    """Normalise a raw factor value for de-duplication.

    * Decimal commas become dots (``0,1`` -> ``0.1``).
    * A unit glued to the number (``10uM``, ``0.5 µM``) is lower-cased so
      ``10uM`` and ``10um`` collapse to the same key.
    * Leading-zero decimals (``0015`` -> ``0.0015``) are re-interpreted:
      German lab notes write ``0,0015`` with the comma sometimes lost to a
      space (``0 0015``), which the tokenizer turns into ``0015``; without
      this fix the same condition spawns TWO samples (``Sample_0015mm``
      vs ``Sample_0.0015mm``).

    The result is used both as the de-dup key and as the emitted value, so
    case-duplicate conditions no longer spawn two samples.
    """
    value = (value or "").strip()
    value = value.replace(",", ".")
    # Micro-sign (µ/μ) is normalised to "u" so "1µm" and "1um" collapse to
    # the same key (German exports mix the two spellings, e.g.
    # "cleaving 1µM zu 20µM" next to "cleav 05 zu 20uM").
    value = value.replace("µ", "u").replace("μ", "u")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([A-Za-zµμ/]+)$", value)
    if m:
        num = m.group(1)
        # Leading-zero decimals (German "0,X" with the decimal comma lost):
        #   "05"   -> "0.5"    (comma between "0" and "5" was stripped)
        #   "0015" -> "0.0015" (comma between "0" and "015" was stripped)
        # The single "0" is the integer part; the remaining digits are the
        # fractional part.  A lone "05" (0 + one digit) therefore means
        # 0.5, while "0015" (0 + two or more digits) means 0.0015.
        if re.fullmatch(r"0\d", num):
            num = "0." + num[1:]
        elif re.fullmatch(r"0\d\d+", num):
            num = "0." + num
        value = f"{num}{m.group(2).lower()}"
    else:
        # Bare number without unit: apply the same leading-zero rule so
        # "05" and "0.5" (and "0015" and "0.0015") collapse to one key.
        if re.fullmatch(r"0\d", value):
            value = "0." + value[1:]
        elif re.fullmatch(r"0\d\d+", value):
            value = "0." + value
    return value


def _tokenize(text: str) -> List[str]:
    """Split *text* into lowercase alphanumeric/comma tokens."""
    return [t.lower() for t in _TOKEN_RE.split(text or "") if t]


def _dilution_target_of(tail: str) -> str:
    """Return the target ("Y") of a "X zu Y" dilution in *tail*, else "".

    The target is what the dilution is made *into*; a protein-less dilution
    (e.g. "1 zu 20uM") is attributed to the protein of its sibling dilutions
    that share the same target (e.g. "cleav 05 zu 20uM" -> cleaved_1).
    """
    m = _DILUTION_TARGET_RE.search(tail or "")
    return _normalize_factor_value(m.group(1)) if m else ""


def _dual_concentrations(name: str) -> List[str]:
    """Return every concentration in a dual ``"X und Y"`` tail.

    German SA folder names join two working concentrations with ``und``
    (E140 ``"0,04µM und 0,004µM"``) or distribute one unit across the two
    parts (E135 ``"0,04 und 0,004µM"``).  The plain concentration rule only
    captures the FIRST match, so the second concentration is lost and the
    study gains a single sample instead of one per concentration.  This
    helper recovers BOTH: it collects the unit-bearing tokens (which define
    the unit) and, for a split part that carries a decimal but no unit,
    inherits that unit.  Returns ``[]`` when the name has no ``und``-
    separated dual concentration so callers fall back to the single match.
    """
    if " und " not in (name or ""):
        return []
    parts = re.split(r"\s+und\s+", name or "")
    if len(parts) < 2:
        return []
    # Unit-bearing tokens (number + uM/mM/µM) — these define the unit.
    token_re = re.compile(r"(\d+(?:[,.]\d+)?)\s*(uM|mM|µM)", re.IGNORECASE)
    unit_tokens: List[Tuple[str, str]] = []
    for p in parts:
        for m in token_re.finditer(p):
            unit_tokens.append((m.group(1), m.group(2)))
    if not unit_tokens:
        return []
    unit = unit_tokens[0][1]
    out: List[str] = []
    for num, u in unit_tokens:
        out.append(_normalize_factor_value(f"{num}{u.lower()}"))
    # A split part with a decimal but no unit inherits the unit (E135
    # "0,04 und 0,004µM" -> the "0,04" part gains µM).
    no_unit_re = re.compile(r"(?<![\d,])(\d+[,.]\d+)(?![\d,])")
    for p in parts:
        if token_re.search(p):
            continue
        for m in no_unit_re.finditer(p):
            out.append(_normalize_factor_value(f"{m.group(1)}{unit.lower()}"))
    seen: Set[str] = set()
    res: List[str] = []
    for v in out:
        if v not in seen:
            seen.add(v)
            res.append(v)
    return res if len(res) >= 2 else []


#: Working concentration of a folder name, sitting immediately before the
#: first enumerated protein ("E149_HRMVEC_SA_4µM pVV019 und pVV021 ...").
_LEADING_CONC_RE = re.compile(
    r"(\d+(?:[,.]\d+)?)\s*(uM|mM|µM)\s*pVV\d+", re.IGNORECASE
)

#: pVV protein label (Group 11: proteins enumerated with "und").
_PROTEIN_RE = re.compile(r"pVV\d+", re.IGNORECASE)

#: "mit und ohne Eylea" co-treatment dimension (Group 11 defect 3).
_EYLEA_COTREATMENT_RE = re.compile(r"mit\s+und\s+ohne\s+Eylea", re.IGNORECASE)

#: Plain (non-SA) construct variant "pVV019 ohne MBP" (Group 11 defect 2).
#: The no-MBP construct modifier survives in the treatment token; it is not
#: the SA+Eylea tail pattern, so the existing modifier rule does not fire.
_OHNE_CONSTRUCT_RE = re.compile(r"ohne\s+(MBP|PPEP1|YFP|ZZ)", re.IGNORECASE)


def _leading_concentration(name: str) -> str:
    """Return the working concentration of a folder name, else "".

    German SA folder names carry a single working concentration that applies
    to ALL proteins enumerated with "und" (Group 11 defect 1: "E149_HRMVEC_SA_
    4µM pVV019 und pVV021 ...").  The concentration sits immediately before
    the first enumerated protein (not at the start of the name — the name
    begins with the experiment number).
    """
    m = _LEADING_CONC_RE.search(name or "")
    if not m:
        return ""
    return _normalize_factor_value(m.group(1) + m.group(2).lower())


def _enumerated_proteins(name: str) -> List[str]:
    """Return the pVV proteins enumerated in a folder name (de-duplicated)."""
    seen: Set[str] = set()
    out: List[str] = []
    for m in _PROTEIN_RE.finditer(name or ""):
        p = m.group(0)
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _eylea_cotreatment_modifier(name: str) -> str:
    """Return the ±Eylea co-treatment modifier of a folder name, else "".

    German SA folder names carry "mit und ohne Eylea" (Group 11 defect 3:
    E149 "4µM pVV019 und pVV021 mit und ohne Eylea").  The source does not
    distinguish with/without Eylea at file level, so the dimension is captured
    as a modifier factor on the protein samples.
    """
    if _EYLEA_COTREATMENT_RE.search(name or ""):
        return "mit und ohne Eylea"
    return ""


def _ohne_construct_modifier(name: str) -> str:
    """Return the plain (non-SA) no-construct modifier of a folder name, else "".

    Non-SA experiments (E146 "pVV019 ohne MBP 4µM", E147/E148 "pVV019 ohne
    MBP") carry a no-MBP construct variant that survives only in the file
    names (Group 11 defect 2).  The existing SA+Eylea modifier rule does not
    fire for these, so the dimension is captured as a modifier factor on the
    protein samples.  The treatment REMAINS pVV019 (never "Maltose Binding
    Protein").
    """
    m = _OHNE_CONSTRUCT_RE.search(name or "")
    if m:
        return f"ohne {m.group(1)}"
    return ""


def _split_tail_concentration(
    tail: str, alias_map: Dict[str, Dict[str, List[str]]]
) -> Tuple[Optional[str], Optional[str]]:
    """Split a condition tail into (treatment keyword, concentration).

    The tail is the part of a file name AFTER the donor prefix
    (e.g. "15mM Amfenac", "cleav 05 zu 4", "pVV021 4uM", "Control").
    Returns ``(None, None)`` when the tail carries no concentration; the
    keyword is resolved through the active profile's treatment aliases so
    the emitted value is the canonical treatment (longest canonical wins,
    so "cleaved" beats "cleav").
    """
    tail = (tail or "").strip()
    if not _TAIL_CONCENTRATION_RE.search(tail):
        return None, None
    # Dilution: the number BEFORE "zu" is the working concentration.
    dm = _TAIL_DILUTION_RE.search(tail)
    if dm:
        concentration = _normalize_factor_value(dm.group(1))
    else:
        cm = _TAIL_DIRECT_CONC_RE.search(tail)
        concentration = _normalize_factor_value(cm.group(1) + cm.group(2))
    # Keyword = the tail with the concentration token removed.
    keyword = _TAIL_DILUTION_RE.sub("", tail) if dm else _TAIL_DIRECT_CONC_RE.sub("", tail)
    keyword = re.sub(r"\s+", " ", keyword).strip(" -_")
    if not keyword:
        return None, concentration
    # Resolve the keyword against the treatment aliases (longest canonical
    # wins so "cleaved" beats "cleav" for the same keyword).
    canon_map = (alias_map or {}).get("treatment", {})
    best: Optional[str] = None
    for canonical, alias_list in canon_map.items():
        keywords = {canonical.lower()}
        keywords.update(a.lower() for a in alias_list)
        for kw in keywords:
            if kw and (kw == keyword.lower() or kw in keyword.lower()):
                if best is None or len(canonical) > len(best):
                    best = canonical
    return (best or keyword), concentration


class FactorRulesExtractor:
    """Evaluate factor-extraction rules from ``factor_extraction_rules.json``.

    The extractor is stateless apart from the rules and aliases it was
    constructed with; all methods are pure and deterministic.

    Args:
        rules: Parsed ``factor_extraction_rules.json`` content (dict with
            a ``rules`` list; may also contain ``factor_aliases``).
        aliases: Optional explicit factor-alias mapping
            (``{factor: {canonical: [aliases]}}``).  When omitted, the
            ``factor_aliases`` section of *rules* is used.
    """

    def __init__(
        self,
        rules: Optional[Dict[str, Any]] = None,
        aliases: Optional[Dict[str, Dict[str, List[str]]]] = None,
    ) -> None:
        self._rules_data = rules or {}
        self._aliases: Dict[str, Dict[str, List[str]]] = (
            dict(aliases)
            if aliases is not None
            else dict(self._rules_data.get("factor_aliases") or {})
        )

    # ── Accessors ────────────────────────────────────────────────────────

    @property
    def rules(self) -> List[Dict[str, Any]]:
        """The list of rule definitions."""
        return list(self._rules_data.get("rules") or [])

    @property
    def aliases(self) -> Dict[str, Dict[str, List[str]]]:
        """Factor aliases: ``{factor_name: {canonical: [alias, ...]}}``."""
        return self._aliases

    # ── Rule gating ──────────────────────────────────────────────────────

    def _rule_matches_experiment(self, rule: Dict[str, Any], exp_name: str) -> bool:
        """Check the rule's ``match_experiment_name`` gate against *exp_name*.

        Besides the substring lists (``contains_all`` / ``contains_any`` /
        ``contains_all_not``), a gate may carry a ``regex`` applied to the
        raw experiment name.  The INM profile uses ``^(INM\\d+)_`` so the
        LLPS rules can never fire on an inv_ukf/GLUE folder name regardless
        of the words it happens to contain (``purified``, ``frap``, ...).
        """
        gate = rule.get("match_experiment_name")
        if not gate:
            return True
        name = (exp_name or "").lower()
        regex = gate.get("regex")
        if regex:
            try:
                if not re.search(str(regex), exp_name or "", re.IGNORECASE):
                    return False
            except re.error:
                return False
        contains_all = gate.get("contains_all") or []
        contains_any = gate.get("contains_any") or []
        contains_all_not = gate.get("contains_all_not") or []
        if contains_all and not all(t in name for t in contains_all):
            return False
        if contains_any and not any(t in name for t in contains_any):
            return False
        # contains_all_not: the rule must NOT fire when any of these substrings
        # is present (e.g. the hrmvec_protein_dose rule is gated off by
        # "ohne mbp" so the construct modifier is not mistaken for the
        # treatment, Group 10 defect 1).
        if contains_all_not and any(t in name for t in contains_all_not):
            return False
        return True

    # ── Factor evaluation ────────────────────────────────────────────────

    def _extract_factor_values(
        self,
        rule: Dict[str, Any],
        exp_name: str,
        file_names: List[str],
        subfolder_names: Optional[List[str]],
        text: Optional[str] = None,
    ) -> Tuple[
        Dict[str, Set[str]],
        Dict[str, List[Tuple[str, str]]],
        Set[str],
        Dict[str, str],
    ]:
        """Run one full-schema rule against the given names.

        Returns:
            ``(factor_values, per_name_matches, matched_names, targets)``
            where ``factor_values`` maps factor name -> set of values
            (including ``default_if_absent`` values), ``per_name_matches``
            maps each scanned name -> ordered list of (factor, value) pairs,
            ``matched_names`` is the set of factor names that were
            *explicitly* matched (defaults excluded) – used for the
            ``min_factors_to_match`` gate – and ``targets`` maps a scanned
            name -> the target ("Y") of its "X zu Y" dilution (for the
            protein-attribution pass).
        """
        scan_subfolders = bool(rule.get("scan_subfolders"))
        names: List[str] = []
        if scan_subfolders:
            names.append(exp_name or "")
        for fn in file_names or []:
            # Screenshot exports ("..._gegeben.jpg" / "..._genommen.jpg")
            # carry no condition of their own; deriving a sample from them
            # spawns garbage (``Sample__A___A_genommen``).  The file is still
            # routed to an existing sample by :meth:`map_file_to_sample`.
            # (Fix 8: the actual word in the Freiburg exports is "genommen",
            # not "gegeben" — check both.)
            #
            # Instrument-gain exports ("..._60% Gain.xlsx", Fix 2): the "X%
            # Gain" number is a plate-reader GAIN setting, NOT a dilution of
            # the sample.  Deriving a sample from them spawns bare-number
            # phantoms (``Sample_60`` / ``Sample_72``) alongside the real
            # dilution series (68/75/80/87%).  The file is still routed to an
            # existing sample by :meth:`map_file_to_sample`.
            low = (fn or "").lower()
            if fn and "gegeben" not in low and "genommen" not in low and not re.search(
                r"(?<![a-z])gain(?![a-z])", low
            ):
                # Strip a trailing parenthetical export marker such as
                # "(Modified)" (Fix 4) so the "modifier" factor does not read
                # the bookkeeping note as a sample condition.
                names.append(_strip_parenthetical_marker(fn))
        if scan_subfolders:
            for sf in subfolder_names or []:
                if sf:
                    names.append(sf)
        # Text scanning (``scan_text: true``): the ELN importer stores the
        # record's stripped prose / condition lines in a sidecar; rules that
        # opt in receive it as one additional scanned "name".  Appended AFTER
        # the folder/file names so name-derived values keep precedence in the
        # emitted combination order.
        text_name: Optional[str] = None
        if rule.get("scan_text") and text:
            # Free text is scanned verbatim: ``_name_variants`` would treat
            # slashes/newlines as path separators and truncate the text to a
            # trailing fragment (which made the first factor match come from
            # an arbitrary later sentence).
            names.append(text)
            text_name = text

        factor_defs: List[Dict[str, Any]] = rule.get("factors") or []
        factor_values: Dict[str, Set[str]] = {}
        per_name: Dict[str, List[Tuple[str, str]]] = {}
        matched_names: Set[str] = set()
        targets_by_name: Dict[str, str] = {}

        for fdef in factor_defs:
            fname = fdef.get("name")
            pattern = fdef.get("regex")
            if not fname or not pattern:
                continue
            try:
                compiled = re.compile(pattern, re.IGNORECASE)
            except re.error:
                continue

            default = fdef.get("default_if_absent")
            # Mass-concentration token ("40mg pro mL" / "40mg per mL"): when a
            # name carries this, the generic uM/mM rule must not also fire on
            # the same name, or a section-thickness token like "Eylea_4um_B"
            # (4 um = micrometres) spawns a phantom 4 um sample alongside the
            # intended 40 um (from "40mg pro mL") (Fix 12).
            mass_conc_re = re.compile(r"\d+(?:[,.]\d+)?\s*mg\s*(?:pro|per)\s*mL", re.IGNORECASE)
            multi_value = bool(fdef.get("multi_value"))
            for name in names:
                # Only the mass rule's pattern contains "mg"; the other
                # concentration rules are suppressed for mass-token names.
                if fname == "concentration" and mass_conc_re.search(name) and "mg" not in pattern:
                    continue
                variants = [name] if name == text_name else _name_variants(name)
                # Multi-value opt-in: an ELN prose/condition scan may carry
                # SEVERAL values of the same dimension ("1%, 0.75% and 0.5%",
                # "5% PEG and 1% Hypromellose").  A `finditer` sweep keeps all
                # of them instead of silently keeping only the first match
                # (last-value-wins defect S1).  Default rules keep the historic
                # single `search()` per scanned name so inv_ukf stays
                # byte-stable.
                matches: List[re.Match] = []
                for v in variants:
                    scanned = _strip_date_stamp(v)
                    if multi_value:
                        matches.extend(compiled.finditer(scanned))
                    else:
                        single = compiled.search(scanned)
                        if single:
                            matches = [single]
                            break
                if not matches:
                    continue
                group = fdef.get("group")
                unit_group = fdef.get("unit_group")
                target_group = fdef.get("target_group")
                for match in matches:
                    value: str
                    if group is not None:
                        try:
                            value = match.group(group)
                        except (IndexError, re.error):
                            value = match.group(0)
                    else:
                        value = match.group(0)
                    value = value.strip()
                    if not value:
                        continue

                    # Dilution target bookkeeping: record the "Y" of a "X zu Y"
                    # dilution per name so the protein-attribution pass can match
                    # a protein-less dilution to its sibling dilutions (E89:
                    # "1 zu 20uM" next to "cleav 05 zu 20uM" -> cleaved_1).
                    if target_group is not None:
                        try:
                            tgt = (match.group(target_group) or "").strip()
                        except (IndexError, re.error):
                            tgt = ""
                        if tgt:
                            targets_by_name[name] = _normalize_factor_value(tgt)

                    # split_concentration: the captured value is a condition TAIL
                    # (the part of the name after the donor prefix, e.g.
                    # "15mM Amfenac", "cleav 05 zu 4", "pVV021 4uM", "Control").
                    # Split it into the treatment keyword (resolved to the
                    # canonical treatment via the profile aliases) and the
                    # working concentration (the number BEFORE "zu" for a
                    # dilution).  The treatment factor emits the keyword; the
                    # concentration is emitted as a separate factor value.
                    if fdef.get("split_concentration"):
                        tail = value
                        # Strip the TUNEL z-stack suffix (a leading or embedded
                        # z<NN>[_ch<NN>]), the LUT export token (ch<NN>LUT), the
                        # Properties export token (Properties[_...]) and a trailing
                        # section digit (Issue 1: E103/E105/E112 TUNEL z-stack
                        # files).  None of these tokens are part of the condition,
                        # so leaving them in the tail spawns one sample per z-stack
                        # / channel / LUT / Properties variant (64 fragment-samples
                        # for E103).  The z<NN> token may sit at the start of the
                        # tail (no section digit, e.g. "..._A_z00") or after a
                        # section digit (e.g. "..._A_1_z00").
                        tail = re.sub(r"(?:^|_)z\d+(?:_ch\d\d)?", "", tail)
                        tail = re.sub(r"ch\dLUT", "", tail)
                        tail = re.sub(r"(?:^|_)Properties(_[A-Za-z0-9]+)*", "", tail)
                        tail = re.sub(r"_\d$", "", tail)
                        # Strip a trailing re-shoot index (a dot-decimal number at
                        # the end, e.g. "Control 2.0" -> "Control"): the re-shoot
                        # is the same condition re-imaged, not a new condition.
                        # Dot-decimals only (dilutions use comma decimals and a
                        # "zu" target, so "cleav 0,5 zu 4uM" is left intact).
                        tail = re.sub(r"\s+\d+\.\d+$", "", tail)
                        tail = tail.strip(" -_")
                        if re.fullmatch(r"\d+", tail):
                            tail = ""
                        # If the tail is empty, the condition was BEFORE the donor
                        # (E103: "..._<condition>_<donor>_<section>_z<NN>").  The
                        # treatment regex only captures the tail AFTER the donor,
                        # so recover the condition from the full name (the last
                        # segment before the trailing "_<donor>_").
                        if not tail:
                            m = re.search(r"(.+)_([A-H])_", name)
                            if m:
                                before = m.group(1)
                                # Strip a trailing well number (the cleav condition
                                # is "cleav 0,5 zu 4uM_21"; the "_21" is the well,
                                # not part of the condition).
                                before = re.sub(r"_\d+$", "", before)
                                cond = re.search(r"([^_/]+(?: [^_/]+)*)$", before)
                                if cond:
                                    tail = cond.group(1)
                        kw, conc = _split_tail_concentration(tail, self._aliases)
                        if kw is None:
                            kw = re.sub(r"\s+", " ", tail).strip()
                        if kw:
                            # Honour the factor's own value_map (e.g.
                            # "cleav" -> "cleaved") before emitting, so the
                            # keyword is the canonical treatment spelling.
                            value_map: Dict[str, str] = fdef.get("value_map") or {}
                            mapped = value_map.get(kw, value_map.get(kw.lower()))
                            if mapped:
                                kw = mapped
                            value = kw
                            factor_values.setdefault(fname, set()).add(value)
                            matched_names.add(fname)
                            # Insert the concentration pair right after this
                            # factor's pair so the per-name ordering stays
                            # treatment-first (required-merge relies on it).
                            pairs = per_name.setdefault(name, [])
                            idx = len(pairs)
                            for i, (pn, _pv) in enumerate(pairs):
                                if pn == fname:
                                    idx = i + 1
                                    break
                            if conc:
                                pairs.insert(idx, ("concentration", conc))
                                factor_values.setdefault("concentration", set()).add(conc)
                                matched_names.add("concentration")
                            pairs.insert(idx, (fname, value))
                        continue

                    value_map = fdef.get("value_map") or {}
                    mapped = value_map.get(value, value_map.get(value.lower()))
                    if not mapped:
                        # Dash/whitespace-insensitive lookup so control signs
                        # ("C +", "C-", "C –") map without enumerating every
                        # Unicode dash in the rule file.  Only applies when a
                        # normalised key exists, so existing maps are unchanged.
                        # Trademark signs are stripped too: the prose writes
                        # "ALCON® BSS Plus®" while the canonical label is
                        # "ALCON BSS plus" (Group-3 defect S10 — the ® broke
                        # the identity match and split the excipient).
                        norm = re.sub(r"[\u2010-\u2015\u2212]", "-", value.lower())
                        norm = norm.replace("®", "").replace("™", "")
                        norm = re.sub(r"\s+", " ", norm).strip()
                        mapped = value_map.get(norm)
                    value = mapped if mapped else value
                    # Protein-label normalisation (S2/S4): the ELN text mixes
                    # "pVV 018", "pVV19" and "pVV019"; normalise the shorthand
                    # to the canonical zero-padded label so the same construct
                    # never spawns two treatment values.  Opt-in per factor def
                    # so no other rule's values are rewritten.
                    if fdef.get("normalize") == "protein":
                        pm = re.match(r"^pvv[ \t]*0*(\d+)$", value, re.IGNORECASE)
                        if pm:
                            value = f"pVV{int(pm.group(1)):03d}"
                    suffix = fdef.get("suffix")
                    if suffix:
                        value = f"{value}{suffix}"
                    if unit_group is not None:
                        # Number group + unit group: re-attach the unit in
                        # lower-case so "10uM" and "10um" normalise identically.
                        unit = ""
                        try:
                            unit = (match.group(unit_group) or "").lower()
                        except (IndexError, re.error):
                            unit = ""
                        value = _normalize_factor_value(value + unit)
                    else:
                        value = _normalize_factor_value(value)

                    factor_values.setdefault(fname, set()).add(value)
                    matched_names.add(fname)
                    per_name.setdefault(name, []).append((fname, value))

            if default and fname not in factor_values:
                factor_values[fname] = {str(default)}

        return factor_values, per_name, matched_names, targets_by_name

    # ── Main API ─────────────────────────────────────────────────────────

    def extract(
        self,
        exp_name: str,
        file_names: List[str],
        subfolder_names: Optional[List[str]] = None,
        text: Optional[str] = None,
    ) -> Optional[Tuple[Dict[str, Set[str]], List[Dict[str, str]]]]:
        """Extract factors from file/subfolder names (and optional text).

        Args:
            exp_name: Experiment (folder) name used for rule gating and,
                when ``scan_subfolders`` is set, as a scanned name.
            file_names: File names (with or without extensions) to scan.
            subfolder_names: Subdirectory names to scan (only honoured by
                rules with ``scan_subfolders: true``).
            text: Optional free text (e.g. an ELN record's stripped prose or
                one condition line).  Only rules with ``scan_text: true``
                scan it; name-derived combinations keep precedence because
                text is appended after the folder/file/subfolder names.

        Returns:
            ``(factor_values, combinations)`` where ``factor_values`` maps
            factor name -> set of values and ``combinations`` is an ordered,
            de-duplicated list of per-name factor dicts; or ``None`` when no
            rule fires.
        """
        rules = [r for r in self.rules if isinstance(r, dict)]
        for rule in rules:
            if not self._rule_matches_experiment(rule, exp_name):
                continue

            targets_by_name: Dict[str, str] = {}
            if rule.get("factors"):
                factor_values, per_name, matched, targets_by_name = (
                    self._extract_factor_values(
                        rule, exp_name, file_names, subfolder_names, text=text
                    )
                )
            elif rule.get("pattern"):
                factor_values, per_name, matched = self._extract_legacy_rule(
                    rule, exp_name, file_names, subfolder_names
                )
            else:
                continue

            # Gate on explicitly matched factors only – default_if_absent
            # values must not count toward the minimum.
            min_factors = int(rule.get("min_factors_to_match") or 1)
            if len(matched) < min_factors:
                continue

            # Protein attribution for protein-less dilutions: a dilution
            # name that carries a concentration but no treatment (e.g.
            # "1 zu 20uM") inherits the treatment of its sibling dilutions
            # that share the same dilution target (e.g. "cleav 05 zu 20uM"
            # -> target 20 -> cleaved_1).  Runs BEFORE combo construction so
            # the added treatment pair flows into the per-name combos.
            if rule.get("attribute_dilution_protein") and targets_by_name:
                self._attribute_dilution_protein(
                    per_name, targets_by_name, factor_values
                )

            combos: List[Dict[str, str]] = []
            seen = set()
            if rule.get("cross_product"):
                # Cartesian-product schema: emit one combination per value
                # tuple across the rule's factor names (e.g. plate A/B x
                # treatment cleaved/PP/11/NFkB for a western-blot plate,
                # where the file names carry the plate letter but NOT the
                # treatment).  Factor values come from the union of every
                # matched value; factors with no match are omitted.
                names = [f.get("name") for f in (rule.get("factors") or [])]
                value_lists = [sorted(factor_values.get(n, set())) for n in names]
                for values in itertools.product(*value_lists):
                    combo = {n: v for n, v in zip(names, values) if v}
                    key = tuple(sorted(combo.items()))
                    if key in seen:
                        continue
                    seen.add(key)
                    combos.append(combo)
            else:
                # Only factor defs that opt in to BOTH multi-value collection
                # and dimension expansion participate in the cross product; a
                # multi-value factor with ``"expand": false`` (process_step,
                # modifier, temperature/time, excipient dose) keeps all its
                # values in ``factor_values`` but does not multiply samples.
                multi_factors = {
                    f.get("name")
                    for f in (rule.get("factors") or [])
                    if f.get("multi_value") and f.get("expand", True)
                }
                for name, pairs in per_name.items():
                    if not multi_factors:
                        combo = dict(pairs)
                        key = tuple(sorted(combo.items()))
                        if key in seen:
                            continue
                        seen.add(key)
                        combos.append(combo)
                        continue
                    # Multi-value dimensions (opt-in): the scanned name carries
                    # several values for one dimension (3 excipients, 4
                    # dilutions, ...).  Emit one combination per distinct value
                    # tuple instead of the historic last-value-wins collapse
                    # (defect S1: 112858 modifier/excipient/dilution, 81930/
                    # 82064/113338 PPEP1).
                    base: Dict[str, str] = {}
                    multi_order: List[str] = []
                    multi_values: Dict[str, List[str]] = {}
                    for fname, val in pairs:
                        if fname in multi_factors:
                            if fname not in multi_order:
                                multi_order.append(fname)
                            bucket = multi_values.setdefault(fname, [])
                            if val not in bucket:
                                bucket.append(val)
                        else:
                            # Last match wins, matching the historic
                            # ``dict(pairs)`` semantics so factor-definition
                            # ordering still expresses precedence (the
                            # after-PPEP1 rule overrides the number-before
                            # rule, e.g. "pVV018 60 uM PPEP1 54 uM").
                            base[fname] = val
                    if not multi_order:
                        combo = dict(base)
                        key = tuple(sorted(combo.items()))
                        if key in seen:
                            continue
                        seen.add(key)
                        combos.append(combo)
                        continue
                    for values in itertools.product(
                        *[multi_values[n] for n in multi_order]
                    ):
                        combo = dict(base)
                        combo.update(zip(multi_order, values))
                        key = tuple(sorted(combo.items()))
                        if key in seen:
                            continue
                        seen.add(key)
                        combos.append(combo)

            # Required-factor merging: a combo that lacks a factor marked
            # ``required: true`` (e.g. a file carrying only a concentration)
            # is merged into the closest complete combination by shared
            # factor values, so it no longer spawns a treatment-less phantom
            # sample (``Sample_10uM``).  A combo with no overlapping complete
            # counterpart is kept as-is.
            required = {
                f.get("name")
                for f in (rule.get("factors") or [])
                if f.get("required")
            }
            if required:
                complete = [c for c in combos if required.issubset(c.keys())]
                for combo in combos:
                    if required.issubset(combo.keys()):
                        continue
                    best = None
                    best_shared = -1
                    for cand in complete:
                        shared = sum(1 for k, v in combo.items() if cand.get(k) == v)
                        if shared > best_shared:
                            best_shared = shared
                            best = cand
                    if best is not None and best_shared > 0:
                        for k, v in combo.items():
                            best.setdefault(k, v)
                        continue
                    complete.append(combo)
                combos = complete

            # Dual-concentration cross-product (Group 10 defect 2): when the
            # experiment name joins two working concentrations with "und"
            # (E140 "0,04µM und 0,004µM" / E135 "0,04 und 0,004µM"), emit one
            # combination per concentration instead of only the first match.
            dual = _dual_concentrations(exp_name)
            if dual:
                factor_values.setdefault("concentration", set()).update(dual)
                expanded: List[Dict[str, str]] = []
                seen2: Set[Tuple[str, str]] = set()
                for combo in combos:
                    base = {k: v for k, v in combo.items() if k != "concentration"}
                    for conc in dual:
                        new_combo = dict(base)
                        new_combo["concentration"] = conc
                        key = tuple(sorted(new_combo.items()))
                        if key in seen2:
                            continue
                        seen2.add(key)
                        expanded.append(new_combo)
                if expanded:
                    combos = expanded

            # Leading-concentration binding to all enumerated proteins
            # (Group 11 defect 1) + ±Eylea co-treatment dimension
            # (Group 11 defect 3) + plain no-construct modifier
            # (Group 11 defect 2): the experiment name carries a working
            # concentration that applies to ALL proteins enumerated with
            # "und" (E149 "4µM pVV019 und pVV021 ..."), may carry a
            # "mit und ohne Eylea" co-treatment dimension (E149-E154) and may
            # carry a plain "pVV019 ohne MBP" no-construct variant (E146-
            # E148).  Ensure every enumerated-protein combo carries the
            # working concentration (the second protein's file name often
            # omits it) and capture the Eylea / no-construct dimensions as a
            # modifier factor on the protein samples.  The treatment REMAINS
            # the protein label (never "Maltose Binding Protein").
            lead_conc = _leading_concentration(exp_name)
            proteins = _enumerated_proteins(exp_name)
            eylea_mod = _eylea_cotreatment_modifier(exp_name)
            ohne_mod = _ohne_construct_modifier(exp_name)
            if (lead_conc or eylea_mod or ohne_mod) and proteins:
                for combo in combos:
                    tv = combo.get("treatment", "")
                    if tv not in proteins:
                        continue
                    if lead_conc and not combo.get("concentration"):
                        combo["concentration"] = lead_conc
                        factor_values.setdefault("concentration", set()).add(lead_conc)
                    mod = eylea_mod or ohne_mod
                    if mod:
                        combo["modifier"] = mod
                        factor_values.setdefault("modifier", set()).add(mod)

            return factor_values, combos

        return None

    # ── Protein attribution ──────────────────────────────────────────────

    @staticmethod
    def _has_treatment(pairs: List[Tuple[str, str]]) -> bool:
        return any(name == "treatment" for name, _value in pairs)

    def _attribute_dilution_protein(
        self,
        per_name: Dict[str, List[Tuple[str, str]]],
        targets_by_name: Dict[str, str],
        factor_values: Dict[str, Set[str]],
    ) -> None:
        """Attribute a protein to protein-less dilutions (in place).

        A dilution name that carries a concentration but NO treatment
        (e.g. ``L D_181125_A_ 1 zu 20uM`` -> ``{"concentration": "1"}``)
        is a dilution of a known protein whose keyword was not repeated in
        the file name.  It inherits the treatment of its sibling dilutions
        that share the same dilution target (e.g. ``A_cleav 05 zu 20uM``
        -> target 20 -> ``cleaved``), so the sample is named
        ``cleaved_1`` instead of the opaque ``Sample_1``.  The attribution
        is only applied when the target maps to EXACTLY one treatment
        (ambiguous targets are left untouched).
        """
        # Collect, per target, the set of treatments seen on dilutions that
        # DO carry a treatment.
        target_to_treatments: Dict[str, Set[str]] = {}
        for name, pairs in per_name.items():
            target = targets_by_name.get(name)
            if not target:
                continue
            for pname, pvalue in pairs:
                if pname == "treatment":
                    target_to_treatments.setdefault(target, set()).add(pvalue)
        for name, pairs in per_name.items():
            target = targets_by_name.get(name)
            if not target:
                continue
            if self._has_treatment(pairs):
                continue
            treatments = target_to_treatments.get(target)
            if not treatments or len(treatments) != 1:
                continue
            treatment = next(iter(treatments))
            # Insert the treatment pair at the FRONT (treatment-first
            # ordering, mirroring the split_concentration insertion).
            pairs.insert(0, ("treatment", treatment))
            factor_values.setdefault("treatment", set()).add(treatment)

    # ── Legacy schema ────────────────────────────────────────────────────

    def _extract_legacy_rule(
        self,
        rule: Dict[str, Any],
        exp_name: str,
        file_names: List[str],
        subfolder_names: Optional[List[str]],
    ) -> Tuple[Dict[str, Set[str]], Dict[str, List[Tuple[str, str]]], Set[str]]:
        """Evaluate a legacy ``pattern``/``extract`` rule.

        The pattern is applied (``re.search``) against the experiment name
        and each scanned name; named groups are converted per the
        ``extract`` spec (``"int"`` / ``"str"``).
        """
        pattern = rule.get("pattern")
        if not pattern:
            return {}, {}, set()
        try:
            compiled = re.compile(pattern, re.IGNORECASE)
        except re.error:
            return {}, {}, set()
        extract_spec: Dict[str, str] = rule.get("extract") or {}

        names = _name_variants(exp_name)
        for fn in file_names or []:
            if fn:
                names.extend(_name_variants(fn))
        if rule.get("scan_subfolders"):
            for sf in subfolder_names or []:
                if sf:
                    names.extend(_name_variants(sf))

        factor_values: Dict[str, Set[str]] = {}
        per_name: Dict[str, List[Tuple[str, str]]] = {}
        for name in names:
            if not name:
                continue
            match = compiled.search(name)
            if not match:
                continue
            groups: Dict[str, str] = {}
            for gname, _g in match.groupdict().items():
                if _g is None:
                    continue
                spec = extract_spec.get(gname, "str")
                raw = _g.strip()
                if spec == "int":
                    try:
                        groups[gname] = str(int(raw))
                    except (TypeError, ValueError):
                        groups[gname] = raw
                else:
                    groups[gname] = raw
            if not groups:
                continue
            for gname, value in groups.items():
                factor_values.setdefault(gname, set()).add(value)
            per_name.setdefault(name, []).extend(groups.items())

        return factor_values, per_name, set(factor_values.keys())

    # ── File-to-sample mapping ───────────────────────────────────────────

    def map_file_to_sample(
        self,
        filename: str,
        samples: List[Dict[str, Any]],
        aliases: Optional[Dict[str, Dict[str, List[str]]]] = None,
    ) -> Optional[str]:
        """Map a file name to the best-matching sample ``@id``.

        Matching is delimited-token based with exact matches scoring higher
        than partial (substring) matches, so e.g. a single-letter donor
        token never matches inside a longer word, and factor ``Control``
        beats the partial ``Control erneut`` for a plain "Control" file.

        Args:
            filename: File name (extension included or not).
            samples: Sample dicts as produced for study export, each with
                ``@id`` and ``factorValues`` entries of the form
                ``{"category": {"@id": "#factor/<name>"},
                "value": {"annotationValue": ...}}``.
            aliases: Optional factor-alias mapping; defaults to the
                extractor's aliases.

        Returns:
            The ``@id`` of the best-matching sample, or ``None`` when no
            sample scored above zero.  Ties resolve to the first sample.
        """
        if not samples:
            return None
        if len(samples) == 1:
            return samples[0].get("@id")

        # Auxiliary analysis files (Group 10 defect 3): ``.wsp`` workspaces
        # and top-level ``.lif`` / ``.lifext`` exports carry a treatment
        # keyword (e.g. "Auswertung pVV024 ...",
        # "TUNEL001_pVV019 ohne MBP.lif", "TUNEL001_pVV019 ohne MBP.lifext")
        # but no condition of their own.  If they scored like normal files
        # they would drag a treatment-only phantom sample into existence
        # (Sample_pVV024 / Sample_pVV019).  Route them straight to the
        # workflow bucket so the phantom combination is orphan-dropped.
        # Donor-less ``.fcs`` files (e.g. "Compensation Controls_... Control",
        # a "Ctrl"-aliased control export) are scored normally below so alias
        # expansion can bind them to the real sample (tests
        # TestAliases::test_alias_expansion_in_mapper and
        # TestMapper::test_unmatched_returns_none); the E137/E143 phantoms
        # came from the ``.wsp`` / uncleaved reference images, not the ``.fcs``.
        aux_suffix = Path(filename or "").suffix.lower()
        if aux_suffix in (".wsp", ".lif", ".lifext"):
            return WORKFLOW_SAMPLE_ID
        # Western-blot reference images of the (un)cleaved protein
        # ("pVV019 ohne MBP_ uncleaved_deutsch.tif") carry a treatment keyword
        # but no condition of their own; if they scored like normal files they
        # would keep a treatment-only phantom sample alive (E143
        # Sample_pVV019).  Route them to the workflow bucket (Group 10
        # defect 3).
        if "uncleaved" in Path(filename).stem.lower():
            return WORKFLOW_SAMPLE_ID

        # Calcein positive/negative control folders (``+_1_80uL`` / ``-_2``)
        # carry no treatment keyword of their own; route them straight to the
        # Positive/Negative control sample so they do not collapse into the
        # only protein sample (E78: all 50 files landed on cleaved_4um).
        # The files are named ``+_1_200uL.tif`` (plus, then an underscore,
        # then the well index), so the lookahead allows an optional ``_``.
        for part in Path(filename).parts:
            if re.match(r"^[+](?=_?\d|$)", part):
                for s in samples:
                    if self._treatment_value_of(s) == "Positive control":
                        return s.get("@id")
                break
            if re.match(r"^[-](?=_?\d|$)", part):
                for s in samples:
                    if self._treatment_value_of(s) == "Negative control":
                        return s.get("@id")
                break

        alias_map = self._aliases if aliases is None else (aliases or {})
        stem = Path(filename).stem
        # Normalise German decimal commas in the tokens BEFORE matching
        # (Fix 10): "Amfenac 0,015uM.ndpi" must bind to the 0.015um sample,
        # not the 15um one.  The tokenizer keeps commas inside tokens
        # ("0,015um"), which would otherwise never equal the normalised
        # sample value ("0.015um").
        #
        # Tokenise the FULL subfolder-relative path (not just the stem) so a
        # file's parent folder contributes its condition: flat camera images
        # live in a condition-named subfolder ("Eylea_B/Image_20250918_1.jpg")
        # whose bare file name carries no treatment of its own (Fix 6).
        # Guard the empty-string case: Path("") is "." and with_suffix("") raises.
        if filename:
            path_no_ext = Path(filename).with_suffix("")
            # Normalise every token (decimal commas, leading-zero decimals,
            # glued units) so a file token "05" matches the sample value
            # "0.5" and "0,5" matches "0.5" (Fix 10 + leading-zero rule).
            tokens = [_normalize_factor_value(t) for t in _tokenize(path_no_ext.as_posix())]
        else:
            tokens = []
        if not tokens:
            return None

        # Treatment-aware routing: when the file names a recognised treatment,
        # only samples carrying that treatment are eligible.  This stops a file
        # whose treatment was previously unrecognised from being dragged onto a
        # same-concentration sample of a different treatment (e.g. a pVV011
        # file landing on the MBP 10uM sample).  When the file names no
        # treatment, the original nearest-sample scoring is kept.
        candidates = samples
        recognised_no_sample = False
        mentioned = self._mentioned_treatments(tokens, samples, alias_map)
        if mentioned:
            restricted = [s for s in samples if self._treatment_value_of(s) in mentioned]
            if restricted:
                candidates = restricted
        elif self._names_recognised_treatment(tokens, alias_map):
            # The file names a recognised treatment but none of it has a
            # sample.  Fall back to "unassigned" instead of nearest-sample
            # scoring, which could drag the file onto a different treatment's
            # sample via a shared concentration (Fix 9).
            candidates = []
            recognised_no_sample = True

        # Hard donor restriction: when the file names a donor in its date
        # position ("L D_091225_C_...") and the samples carry a donor factor,
        # only same-donor samples stay eligible.  This is stricter than token
        # scoring (where the "L D_" prefix pollutes the tokens with a stray
        # "d") and stops a C file being dragged onto a B sample of the same
        # condition (E97/E100).
        file_donor = _FILE_DONOR_RE.search(filename)
        if file_donor:
            donor_letter = file_donor.group(1).upper()
            if any(self._donor_value_of(s) for s in samples):
                same = [s for s in candidates if self._donor_value_of(s) == donor_letter]
                if same:
                    candidates = same

        # Mass-concentration bonus (Fix 12): a file whose condition names a
        # mass concentration ("Eylea 40mg pro mL") means the numeric part is a
        # MICROMOLAR working concentration (40 mg/mL of Eylea ≈ 40 um), even
        # though the mass rule itself emits "40" with a millimolar unit.  The
        # generic uM/mM rule is suppressed for these names (to avoid the
        # "_4um_" section-thickness phantom), so without this bonus the file
        # would be dragged onto the 4um sample by the glued "4um" token.
        mass_match = re.search(
            r"(\d+(?:[,.]\d+)?)\s*mg\s*(?:pro|per)\s*mL", filename or "", re.IGNORECASE
        )
        mass_number = mass_match.group(1).replace(",", ".") if mass_match else ""

        # Condition-folder preference (Issue 3: E112 TUNEL prefix-protein
        # misrouting).  When a file lives in a condition-named folder
        # ("C_pVV022 4uM/TUNEL_pVV048 und pVV022_C_pVV022 4uM_z00.tif"), the
        # folder's treatment (pvv022) is the real condition, while the
        # file-stem treatment (pvv048) is only the TUNEL header protein.
        # Both are "mentioned", so plain scoring ties and the tie resolves to
        # the first sample (pVV048_4um), misrouting every pVV022 file.  Bonus
        # a sample whose treatment is named by the file's PARENT folder (not
        # just the stem), so the condition-folder treatment wins the tie.
        folder_tokens: List[str] = []
        parts = Path(filename).parts
        if len(parts) > 1:
            folder_path = "/".join(parts[:-1])
            folder_tokens = [
                _normalize_factor_value(t) for t in _tokenize(folder_path)
            ]

        best_id: Optional[str] = None
        best_score = 0
        for sample in candidates:
            score = self._score_sample(tokens, sample, alias_map)
            if mass_number:
                for fv in sample.get("factorValues") or []:
                    cat = (fv.get("category") or {}).get("@id", "")
                    if cat.rsplit("/", 1)[-1] != "concentration":
                        continue
                    conc = str((fv.get("value") or {}).get("annotationValue", ""))
                    if (
                        conc
                        and conc.replace(".", "").isdigit()
                        and float(conc) == float(mass_number)
                    ):
                        score += 2 * len(mass_number) + 8
                    break
            if folder_tokens:
                tv = self._treatment_value_of(sample)
                if tv and self._treatment_in_tokens(tv, folder_tokens, alias_map):
                    score += 16
            if score > best_score:
                best_score = score
                best_id = sample.get("@id")

        if best_score > 0:
            return best_id

        # Workflow / analysis files carry no condition information at all:
        # route them to their own bucket instead of reporting "unmatched",
        # so process builders can attribute them explicitly.
        lower = stem.lower()
        if Path(filename).suffix.lower() == ".wsp" or "auswertung" in lower:
            return WORKFLOW_SAMPLE_ID

        if recognised_no_sample:
            # Recognised treatment with no sample: report "unassigned" so the
            # file is never silently attributed to a different treatment.
            return "unassigned"
        return None

    def _names_recognised_treatment(
        self,
        tokens: List[str],
        alias_map: Dict[str, Dict[str, List[str]]],
    ) -> bool:
        """Return True when *tokens* contain a recognised treatment keyword.

        Unlike :meth:`_mentioned_treatments` this does NOT depend on the
        sample list: it checks the file's tokens against every treatment
        alias in the active profile.  Used by :meth:`map_file_to_sample` to
        decide whether a file that names a treatment should fall back to
        "unassigned" (treatment recognised but no sample for it) rather than
        being dragged onto a different treatment's sample (Fix 9).
        """
        canon_map = (alias_map or {}).get("treatment", {})
        for canonical, alias_list in canon_map.items():
            keywords = {canonical.lower()}
            keywords.update(a.lower() for a in alias_list)
            for word in tokens:
                if not word:
                    continue
                for kw in keywords:
                    if not kw:
                        continue
                    if word == kw:
                        return True
                    if len(kw) >= 3 and kw in word:
                        # Substring: "isoprop" inside "isopropanol"
                        return True
                    if len(word) >= 3 and word in kw:
                        # Reverse containment: word is a piece of the keyword
                        return True
        return False

    def _expand_values(
        self,
        value: str,
        factor_name: str,
        alias_map: Dict[str, Dict[str, List[str]]],
    ) -> List[str]:
        """Return *value* plus its aliases (lower-cased, de-duplicated).

        For concentration values the unit-glued spelling of the same number
        is added as well (``15`` also expands to ``15mm`` / ``15um``), so a
        file token that still carries the glued unit keeps matching the
        clean numeric sample value after the unit was split off into the
        factor value's ``unit`` term (Fix 3).
        """
        out = [value.lower()]
        canon_map = (alias_map or {}).get(factor_name, {})
        for canonical, alias_list in canon_map.items():
            if value.lower() == canonical.lower():
                out.extend(a.lower() for a in alias_list)
        if factor_name == "concentration":
            for suffix in self._unit_suffixes:
                out.append(f"{value.lower()}{suffix}")
        seen: List[str] = []
        for v in out:
            if v and v not in seen:
                seen.append(v)
        return seen

    @property
    def _unit_suffixes(self) -> List[str]:
        """Glued unit suffixes for concentration values.

        Derived from the unit terms the active profile's ontology declares
        (micromolar -> ``um``, millimolar -> ``mm``); the built-in
        :data:`isa_json_generator.ONTOLOGY` mapping is the default.
        """
        try:
            from utils.batch.isa_json_generator import ONTOLOGY

            suffixes: List[str] = []
            for key, suffix in (("micromolar", "um"), ("millimolar", "mm")):
                term = ONTOLOGY.get(key)
                if term and term.get("termAccession"):
                    suffixes.append(suffix)
            return suffixes or ["um", "mm"]
        except Exception:  # pragma: no cover - defensive
            return ["um", "mm"]

    def _score_sample(
        self, tokens: List[str], sample: Dict[str, Any], alias_map: Dict[str, Dict[str, List[str]]]
    ) -> int:
        """Score a sample against the file's tokens (higher = better)."""
        score = 0
        for fv in sample.get("factorValues") or []:
            cat = (fv.get("category") or {}).get("@id", "")
            factor_name = cat.rsplit("/", 1)[-1] if cat else ""
            raw_value = (fv.get("value") or {}).get("annotationValue", "")
            if not raw_value:
                continue
            for value in self._expand_values(str(raw_value), factor_name, alias_map):
                v = value.strip().lower()
                if not v:
                    continue
                words = [w for w in v.split() if w] or [v]
                for i, word in enumerate(tokens):
                    if word == v:
                        # Exact token match (single-word value or full token)
                        score += len(v)
                        break
                    if (
                        len(words) > 1
                        and i + len(words) <= len(tokens)
                        and all(tokens[i + j] == words[j] for j in range(len(words)))
                    ):
                        # Contiguous multi-word run, e.g. "control erneut"
                        score += len(v)
                        break
                    if len(word) >= 3 and len(v) >= 3 and v in word:
                        # Substring: "isoprop" inside "isopropanol"
                        # (single/double-letter values never match inside words)
                        score += max(1, len(v) // 2)
                        break
                    if len(word) >= 3 and len(v) >= 4 and word in v:
                        # Reverse containment: word is a piece of the value
                        score += max(1, len(word) // 8)
                        break
                    # Glued treatment+dose token (GLUE full-run defect):
                    # "PP10" tokenises as one token, so neither the treatment
                    # value ("PP") nor the concentration ("10") matched it and
                    # the file fell onto the first same-timepoint sample.  A
                    # treatment keyword glued to a digit run scores the
                    # treatment; the concentration suffix then scores the dose.
                    if (
                        factor_name == "treatment"
                        and len(words) == 1
                        and len(v) >= 2
                        and word.startswith(v)
                        and word[len(v):].isdigit()
                    ):
                        score += len(v)
                        break
                    if (
                        factor_name == "concentration"
                        and v.isdigit()
                        and word.endswith(v)
                        and word[: len(word) - len(v)]
                        and self._is_treatment_keyword(
                            word[: len(word) - len(v)], alias_map
                        )
                    ):
                        score += len(v)
                        break
        return score

    @staticmethod
    def _is_treatment_keyword(
        word: str, alias_map: Dict[str, Dict[str, List[str]]]
    ) -> bool:
        """Whether *word* is a treatment keyword (canonical or alias)."""
        canon_map = (alias_map or {}).get("treatment", {})
        for canonical, alias_list in canon_map.items():
            if word == canonical.lower():
                return True
            if word in {a.lower() for a in alias_list}:
                return True
        return False

    @staticmethod
    def _treatment_value_of(sample: Dict[str, Any]) -> str:
        """Return the value of the sample's ``treatment`` factor ("" if none)."""
        for fv in sample.get("factorValues") or []:
            cat = (fv.get("category") or {}).get("@id", "")
            factor_name = cat.rsplit("/", 1)[-1] if cat else ""
            if factor_name == "treatment":
                return (fv.get("value") or {}).get("annotationValue", "")
        return ""

    @staticmethod
    def _donor_value_of(sample: Dict[str, Any]) -> str:
        """Return the value of the sample's ``donor`` factor ("" if none)."""
        for fv in sample.get("factorValues") or []:
            cat = (fv.get("category") or {}).get("@id", "")
            factor_name = cat.rsplit("/", 1)[-1] if cat else ""
            if factor_name == "donor":
                return (fv.get("value") or {}).get("annotationValue", "")
        return ""

    def _treatment_in_tokens(
        self,
        tv: str,
        tokens: List[str],
        alias_map: Dict[str, Dict[str, List[str]]],
    ) -> bool:
        """Return True when the treatment value *tv* is named by *tokens*.

        Reuses the delimited-token / alias-expansion logic of
        :meth:`_mentioned_treatments` (without the sample loop) so a treatment
        is "named" exactly when a file would score it.  Used by
        :meth:`map_file_to_sample` to detect the condition-folder treatment
        (Issue 3).
        """
        for value in self._expand_values(tv, "treatment", alias_map):
            v = value.strip().lower()
            if not v:
                continue
            words = [w for w in v.split() if w] or [v]
            for i, word in enumerate(tokens):
                if word == v:
                    return True
                if (
                    len(words) > 1
                    and i + len(words) <= len(tokens)
                    and all(tokens[i + j] == words[j] for j in range(len(words)))
                ):
                    return True
                if len(word) >= 3 and len(v) >= 3 and v in word:
                    return True
                if len(word) >= 3 and len(v) >= 4 and word in v:
                    return True
        return False

    def _mentioned_treatments(
        self,
        tokens: List[str],
        samples: List[Dict[str, Any]],
        alias_map: Dict[str, Dict[str, List[str]]],
    ) -> Set[str]:
        """Return the set of sample treatment values named by *tokens*.

        Uses the same delimited-token / alias-expansion logic as
        :meth:`_score_sample` so a treatment is "mentioned" exactly when a
        file would score it.  Returns the *canonical* treatment values of the
        samples (so callers can compare against :meth:`_treatment_value_of`).
        """
        mentioned: Set[str] = set()
        for sample in samples:
            tv = self._treatment_value_of(sample)
            if not tv:
                continue
            for value in self._expand_values(tv, "treatment", alias_map):
                v = value.strip().lower()
                if not v:
                    continue
                words = [w for w in v.split() if w] or [v]
                for i, word in enumerate(tokens):
                    if word == v:
                        mentioned.add(tv)
                        break
                    if (
                        len(words) > 1
                        and i + len(words) <= len(tokens)
                        and all(tokens[i + j] == words[j] for j in range(len(words)))
                    ):
                        mentioned.add(tv)
                        break
                    if len(word) >= 3 and len(v) >= 3 and v in word:
                        mentioned.add(tv)
                        break
                    if len(word) >= 3 and len(v) >= 4 and word in v:
                        mentioned.add(tv)
                        break
                    # Glued treatment+dose token ("pp10"): the treatment is
                    # named even though the dose digits are attached.
                    if (
                        len(words) == 1
                        and len(v) >= 2
                        and word.startswith(v)
                        and word[len(v):].isdigit()
                    ):
                        mentioned.add(tv)
                        break
                if tv in mentioned:
                    break
        return mentioned
