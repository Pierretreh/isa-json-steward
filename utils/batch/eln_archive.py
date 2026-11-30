"""ResearchSpace ELN archive importer.

Converts a ResearchSpace ``Billard - … Data …`` export into a staging tree
the 7-stage batch pipeline can ingest:

* one payload-only folder per ELN record — ``<staging>/INM<docId>_<slug>/``
  containing only the *physically present* inline images (never the
  ``doc_*.xml`` record, never the form XML, never attachment records whose
  binaries are absent from the export);
* one **sibling** sidecar — ``<staging>/INM<docId>_<slug>.eln.json`` — holding
  the record metadata (title, docId, author, dates, folder), the stripped
  prose (``plain_text``), the best-effort condition/well lines
  (``conditions[]``), every attachment *record* and the list of attachment
  binaries missing from the export.

The sidecar deliberately lives beside the folder, never inside it:
``ISAJsonGenerator._list_folder_contents()`` rglobs the payload folder and
would otherwise treat the sidecar as a data file (plan risk R9).

Parsing of the ``doc_*.xml`` format is delegated to the domain profile's
:mod:`lab_book_xml_parser` (one parser for the whole project) — this module
only adds materialization, condition extraction and the sidecar contract.

CLI::

    python -m utils.batch.eln_archive --archive "<export>" --staging staging/inv_inm \\
        --index plans/inv_inm/eln_document_index.json --dry-run
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

#: Sidecar schema id (versioned like the other generated contracts).
SIDECAR_SCHEMA = "isa-inm/eln-document/1"
#: Archive index schema id.
INDEX_SCHEMA = "isa-inm/eln-document-index/1"

#: ``doc_<slug>-<docId>`` document folder name.
_DOC_FOLDER_RE = re.compile(r"^doc_(?P<slug>.+)-(?P<doc_id>\d+)$")

#: A condition line: a well position, a condition index in parentheses and
#: the condition text (``E4 (1) pVV024 40 uM + 32 uM Eylea …``).  Both the
#: 21713-style ``B3 (1) pVV018`` plural lists and the 34260-style
#: ``E4 (1) pVV024 40 uM + …`` grids match.  Wells span a full 384-well
#: plate (rows ``A``–``P``, Group-2 defect: the ``I/J/K/L`` and ``M/N``
#: rows of 27297/27363 were silently unparsed by the old ``[A-H]`` class),
#: and the ``(`` may follow the well with any spacing (``I4(1)``,
#: ``I5 (2)``, ``I11 (8)``).  The row letter and the column number may also
#: be separated by a space (``I 4 (67)``, 33152 Group-3 defect S4).
_CONDITION_RE = re.compile(
    r"^\s*(?P<well>[A-P][ \t]?\d{1,2})\s*\(\s*(?P<index>\d+)\s*\)\s*(?P<text>.+?)\s*$"
)

#: Reverse order variant (``1 (E4) pVV024 …``) used by some plate exports,
#: including the 25404-style ``2( K4) …`` (space INSIDE the parentheses).
_CONDITION_REV_RE = re.compile(
    r"^\s*(?P<index>\d+)\s*\(\s*(?P<well>[A-P][ \t]?\d{1,2})\s*\)\s*(?P<text>.+?)\s*$"
)

#: Tolerant fallback for a line whose closing parenthesis was lost in the
#: export (``C9 (5 pVV024 1 uM + 0.8 uM Eylea …`` — 33152 Group-3 defect
#: S4).  Tried only after the two well-formed patterns fail.
_CONDITION_UNCLOSED_RE = re.compile(
    r"^\s*(?P<well>[A-P][ \t]?\d{1,2})\s*\(\s*(?P<index>\d+)[ \t]+(?P<text>\S.*?)\s*$"
)

#: A placeholder line that is explicitly NOT a sample ("-none too less
#: sample", "... (not enough sample)" — 27917 D9/D12/D14).
_NEGATIVE_CONDITION_RE = re.compile(
    r"none too less|too less sample|no sample available|not enough sample|"
    r"not enough\b",
    re.IGNORECASE,
)

# Characters that are unsafe in a Windows folder name.
_SLUG_BAD_RE = re.compile(r"[^0-9A-Za-z._-]+")

#: Known pVV protein label (bare numbers are accepted, zero-padded).
_PVV_LABEL_RE = re.compile(r"(?<![A-Za-z0-9])pVV[ \t]*0*(\d{1,3})(?![0-9])", re.IGNORECASE)
#: Bare construct number in a title/prose ("Lysate 023 and 006").  A decimal
#: point must not start the token: the old ``(?<!\d)`` look-behind accepted
#: the ``018`` inside ``0.018 g/ml`` and fabricated ``pVV018`` from a mass
#: concentration (Group-2 defect 2).
_BARE_CONSTRUCT_RE = re.compile(
    r"(?<![\d.])(0(?:06|11|18|19|21|22|23|24|46|48))(?!\d)"
)
#: Protein axis tokens (YFP is a measured protein, not a construct number).
_YFP_RE = re.compile(r"(?<![A-Za-z])YFP(?![A-Za-z])")

#: A percentage dose, excluding instrument settings and stock-solution labels.
_PERCENT_TOKEN_RE = re.compile(
    r"(?<![\d.,])(?<!laser )(\d+(?:[.,]\d+)?)[ \t]*%"
    r"(?![ \t]*(?:stock|laser|power|shift|gain|z[ -]?stack))"
)
#: Shared excipient-name alternation.  The ``(?!\s+stock)`` guard keeps the
#: bacterial *glycerol stocks* inoculation note from being mined as a
#: glycerol excipient (Group-2 defect 4).  ``hyaluronic acid`` / ``HA`` are
#: part of the formulation screen (Group-4 defect S6: 79633 lost the
#: ``0.5 % HA`` arm although the prose and the buffer recipe both name it).
_EXCIPIENT_ALT = (
    r"PEG|HPMC|MHPC|HMPC|Hypromellose|Culminal(?:\s*20000)?|"
    r"methylcellulose|hyaluronic(?:\s+acid)?|HA|"
    r"gly(?:cerol)?(?![A-Za-z]|\s+stocks?\b)"
)
#: Excipient name tokens used to attach unnamed percentage doses.
_EXCIPIENT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z])(" + _EXCIPIENT_ALT + r")(?![A-Za-z])",
    re.IGNORECASE,
)
#: "<dose>% <excipient>" adjacency form used by :func:`_excipient_doses`.
_ADJACENT_DOSE_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*(" + _EXCIPIENT_ALT + r")(?![A-Za-z])",
    re.IGNORECASE,
)
#: "X% and Y% <excipient>" / "X%, Y% and Z% <excipient>" two-dose form.
_TWO_DOSE_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*(?:and|,|und)[ \t]*"
    r"(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*(" + _EXCIPIENT_ALT + r")(?![A-Za-z])",
    re.IGNORECASE,
)
#: "1:5", "1:10" dilution ratios.
_DILUTION_TOKEN_RE = re.compile(r"(?<!\d)(1[ \t]*:[ \t]*\d+)(?!\d)")
#: ``+MHPC/ +PPEP1`` style flag lines.
_FLAG_LINE_RE = re.compile(
    r"^\s*(?P<mhpc>[+-])\s*MHPC\s*/\s*(?P<ppep1>[+-])\s*PPEP1\s*$",
    re.IGNORECASE | re.MULTILINE,
)
#: Presence/absence-of-PPEP1 phrasing ("in presence and absence of PPEP1").
_PPEP1_AXIS_RE = re.compile(
    r"presence and absence of PPEP1|with (?:or|and) without PPEP1|"
    r"\bw\s*wo\s+PPEP1|\+/-[ \t]*PPEP1|[±][ \t]*PPEP1",
    re.IGNORECASE,
)
#: Temperature token ("37 °C", "4°C", "RT").
_TEMP_TOKEN_RE = re.compile(
    r"(\d{1,3})[ \t]*(?:°|º)?[ \t]*C(?![A-Za-z])|(?<![A-Za-z])(RT)(?![A-Za-z])",
    re.IGNORECASE,
)
#: Detection of a plate-map line at all (``I4(1)`` / ``I5 (2)`` /
#: ``2( K4)`` / ``I 4 (67)``) — used by the unparsable-map guard: a record
#: that clearly *has* a well map must never fall through to prose
#: protein-name mining (Group-2 defect 2), and by the dropped-condition
#: audit (Group-3 defect S4).  Kept in sync with the condition patterns
#: above (optional row/column space, missing ``)`` tolerated).
_MAP_HINT_RE = re.compile(
    r"(?m)^\s*(?:[A-P][ \t]?\d{1,2}[ \t]*\(|\d{1,3}\s*\(\s*[A-P][ \t]?\d{1,2})"
)
#: Construct-range list line (``40, 41-46`` / ``47, 48-53`` — 24291).  Only
#: digits, commas, whitespace and dashes are allowed, and a range must be
#: present, so a date (``8.12.25``) or a prose list never matches.
_RANGE_LINE_RE = re.compile(r"^[\d,\s\-–]+$")
_RANGE_TOKEN_RE = re.compile(r"(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?")


def _construct_ranges(text: str) -> List[str]:
    """Expand construct-range prose lines into ``pVVNNN`` labels (24291).

    The ELN prose of a transformation record lists the constructs as
    ``40, 41-46`` / ``47, 48-53``.  The old prose fallback only saw the two
    ``pVV`` tokens in the narrative (``pVV040-046`` / ``pVV046/2``) and
    fabricated two samples instead of the 14 constructs pVV040–pVV053.
    Returns the expanded, ordered, de-duplicated labels (empty when the
    record has no range list).
    """
    labels: List[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip().rstrip(".")
        if not stripped or not _RANGE_LINE_RE.match(stripped):
            continue
        if not re.search(r"\d+\s*[-–]\s*\d+", stripped):
            continue
        numbers: List[int] = []
        for match in _RANGE_TOKEN_RE.finditer(stripped):
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else start
            if 1 <= start <= end <= 999 and (end - start) <= 200:
                numbers.extend(range(start, end + 1))
        for number in numbers:
            label = f"pVV{number:03d}"
            if label not in labels:
                labels.append(label)
    return labels


def _excipient_canon(name: str) -> str:
    """Return the canonical excipient label for a raw token."""
    low = (name or "").strip().lower()
    if low.startswith("culminal") or low in ("mhpc", "hmpc"):
        return "MHPC"
    if low == "hpmc":
        return "HPMC"
    if low == "peg":
        return "PEG"
    if low.startswith("hypromellose"):
        return "hypromellose"
    if low.startswith("methylcellulose"):
        return "methylcellulose"
    # Group-4 defect S6: hyaluronic acid is a formulation excipient of the
    # 79633 screen (``0.5 % HA``), not a buffer component.
    if low in ("ha", "hyaluronic acid") or low.startswith("hyaluronic"):
        return "hyaluronic acid"
    if low.startswith("gly"):
        return "glycerol"
    return name.strip()


#: Formulation grade named next to an excipient ("Hypromellose from
#: pharmacy", "Merck Hypromellose", "MHPC (Culminal 20000)").  Group-4
#: defect S10: the grade is part of the condition (pharmacy vs Merck vs
#: Culminal methylcellulose are different materials).
_GRADE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z])(pharmacy|pharma|Merck|Culminal(?:[ \t]*20000)?)(?![A-Za-z])",
    re.IGNORECASE,
)
#: Canonical excipient names a grade can attach to (mirrors the profile's
#: ``inm_llps_conditions`` excipient vocabulary, so the grade map keys line
#: up with the rule-engine factor values).
_GRADE_EXCIPIENT_RE = re.compile(
    r"(?<![A-Za-z])(hypromellose|HPMC|MHPC|HMPC|methylcellulose|"
    r"PEG(?:[ \t]*8000)?|hyaluronic[ \t]+acid|HA)(?![A-Za-z])",
    re.IGNORECASE,
)


def _grade_canon(token: str) -> str:
    """Return the canonical grade label for *token*."""
    low = (token or "").strip().lower()
    if low.startswith("culminal"):
        return "Culminal 20000"
    if low.startswith("pharma"):
        return "pharmacy"
    return token.strip()


def excipient_grade_map(text: str) -> Dict[str, str]:
    """Return ``{excipient: grade}`` for grades named next to an excipient.

    Group-4 defect S10: the same polymer is used in different grades
    (``hypromellose (pharmacy)``, ``hypromellose (Merck)``,
    ``MHPC (Culminal 20000)``, plain ``methylcellulose``).  A grade token is
    attributed to the nearest excipient name on the same line (before or
    after), so ``Hypromellose 0.35 % Hypromellose from pharmacy`` types the
    hypromellose, and ``18 ul HA`` in the buffer recipe never picks up a
    grade from a neighbouring line.  Returns canonical keys matching the
    rule-engine excipient values.
    """
    grades: Dict[str, str] = {}
    for line in (text or "").splitlines():
        excipients = [
            (m.start(), _excipient_canon(m.group(1)))
            for m in _GRADE_EXCIPIENT_RE.finditer(line)
        ]
        if not excipients:
            continue
        for grade_match in _GRADE_TOKEN_RE.finditer(line):
            position = grade_match.start()
            _, nearest = min(
                excipients, key=lambda item: abs(item[0] - position)
            )
            if nearest and nearest.lower() not in grades:
                grades[nearest.lower()] = _grade_canon(grade_match.group(1))
    return grades


def _percent_tokens(text: str) -> List[str]:
    """Return the percentage doses in *text* (order preserved, de-duplicated)."""
    out: List[str] = []
    for match in _PERCENT_TOKEN_RE.finditer(text or ""):
        value = match.group(1).replace(",", ".")
        token = f"{value}%"
        if token not in out:
            out.append(token)
    return out


def _protein_dose_series(text: str) -> List[str]:
    """Return a parenthetical protein-concentration series (36961).

    The record writes the protein dilution series as a parenthetical list
    (``dilution series of 20 uM pVV024 … (20uM, 4uM and 1uM)``).  Only the
    richest parenthetical with two or more µM values is returned, so ordinary
    prose parentheticals (volumes, dilutions) never become an axis.
    """
    best: List[str] = []
    for match in re.finditer(
        r"\(([^()]*\d+(?:[.,]\d+)?[ \t]*(?:uM|µM)[^()]*)\)", text or ""
    ):
        # A YFP calibration / standard-curve series is a measurement extra,
        # never a protein-dose axis (Group-5 defect 112905/89436).
        if _in_calibration_context(text, match.start(), match.end()):
            continue
        values = [
            value.replace(",", ".")
            for value in re.findall(r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)", match.group(1))
        ]
        if len(values) > len(best):
            best = values
    return best


#: A stock declaration for an excipient: ``PEG stock solution was 50%``,
#: ``PEG 8000 stock solution was 50%``, ``from 3% stock solution``,
#: ``50% stock solution``.  Group-7 defect S2/S8: the stock percentage is a
#: reagent-table fact, not a formulation arm (120155/120317/120376 stated
#: ``PEG 50%`` as the stock and the miner emitted a phantom 50 % PEG arm).
_STOCK_PERCENT_RE = re.compile(
    r"(?:(?P<name>PEG(?:[ \t]*\d{3,4})?|HPMC|MHPC|HMPC|hypromellose|"
    r"methylcellulose|hyaluronic[ \t]+acid|HA)"
    r"[^\n.;]{0,40}?stock[ \t]+solution[^\n.;]{0,25}?"
    r"(?P<value>\d+(?:[.,]\d+)?)[ \t]*%"
    r"|(?P<value2>\d+(?:[.,]\d+)?)[ \t]*%[^\n.;%]{0,20}?stock[ \t]+solution)",
    re.IGNORECASE,
)


def _stock_excipient_doses(text: str) -> set:
    """Return the ``(excipient, dose)`` pairs *text* declares as stock.

    The name is canonicalised (``PEG 8000`` → ``PEG``) so a stock line and a
    bare ``PEG 50%`` formulation line key the same pair.  A stock line with
    no excipient name (``from 3% stock solution``) keys ``("", dose)`` so the
    unnamed-dose filter can drop it from whichever excipient owns the
    sentence.
    """
    pairs: set = set()
    for match in _STOCK_PERCENT_RE.finditer(text or ""):
        value = match.group("value") or match.group("value2")
        if not value:
            continue
        dose = value.replace(",", ".") + "%"
        raw = (match.group("name") or "").strip()
        if not raw:
            pairs.add(("", dose))
            continue
        name = "PEG" if raw.lower().startswith("peg") else _excipient_canon(raw)
        pairs.add((name, dose))
    return pairs


def _excipient_doses(text: str) -> List[tuple]:
    """Return ``(excipient, dose)`` pairs mined from prose sentences."""
    doses: List[tuple] = []
    seen: set = set()

    def _add(name: str, dose: str) -> None:
        key = (name, dose)
        if name and dose and key not in seen:
            seen.add(key)
            doses.append(key)

    for sentence in re.split(r"(?<=[.;])\s+|\n+", text or ""):
        if not sentence.strip():
            continue
        # Adjacent form: "1% HPMC", "5% PEG", "0.5% HA" ("36 mg/ml BSA"
        # is handled elsewhere).  Shared with _EXCIPIENT_TOKEN_RE so a new
        # excipient is added in one place only.
        for match in _ADJACENT_DOSE_RE.finditer(sentence):
            _add(_excipient_canon(match.group(2)), match.group(1).replace(",", ".") + "%")
        # Two-dose form: "1% and 0.5% Hypromellose".
        for match in _TWO_DOSE_RE.finditer(sentence):
            name = _excipient_canon(match.group(3))
            _add(name, match.group(1).replace(",", ".") + "%")
            _add(name, match.group(2).replace(",", ".") + "%")
        # Unnamed series in a sentence that names exactly one excipient:
        # "MHPC … concentrations (0.5- 0.062% solution)", "Hypromellose
        # concentration was 1%, 0.75% and 0.5%".
        names = {_excipient_canon(m.group(1)) for m in _EXCIPIENT_TOKEN_RE.finditer(sentence)}
        if len(names) == 1:
            name = next(iter(names))
            # Range form "0.5- 0.062%" -> halving series between the endpoints.
            for match in re.finditer(
                r"(\d+(?:[.,]\d+)?)[ \t]*[-–][ \t]*(\d+(?:[.,]\d+)?)[ \t]*%",
                sentence,
            ):
                hi = float(match.group(1).replace(",", "."))
                lo = float(match.group(2).replace(",", "."))
                if hi > lo > 0:
                    value = hi
                    for _ in range(8):
                        _add(name, f"{value:g}%")
                        value = value / 2.0
                        if value <= lo:
                            break
                    _add(name, f"{lo:g}%")
            for token in _percent_tokens(sentence):
                _add(name, token)
    # Group-7 defect S2/S8: a stock percentage ("PEG 50%", "from 3% stock
    # solution") is starting material, never a formulation dose.
    stock = _stock_excipient_doses(text)
    kept = [
        (name, dose)
        for name, dose in doses
        if (name, dose) not in stock and ("", dose) not in stock
    ]
    return _sort_dose_pairs(kept)


def _dose_number(dose: str) -> float:
    """Return the numeric part of a dose token (``"0.75%"`` -> ``0.75``)."""
    match = re.search(r"\d+(?:[.,]\d+)?", dose or "")
    if not match:
        return -1.0
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:  # pragma: no cover - defensive
        return -1.0


def _sort_dose_pairs(doses: List[tuple]) -> List[tuple]:
    """Sort an excipient-dose series numerically, descending.

    Group-4 defect S13: the prose lists a dose series in its own (always
    descending) order — ``1 %, 0.75 %, 0.5 % 0.3 %`` (89039) and
    ``1.5 %, 1.25 %, 1 %, 0.75 %, 0.5 %, 0.25 %`` (80637) — but the
    sentence-splitting miner emitted them scrambled.  Emitting the series
    highest-to-lowest keeps the sample order faithful to the record.
    """
    return sorted(doses, key=lambda pair: _dose_number(pair[1]), reverse=True)


#: A comma-separated bare protein-dose series (``20,4,0.5 uM``).  Only a
#: DOT decimal is a number here: the comma is the list separator, so the
#: capture splits cleanly into ``20``, ``4`` and ``0.5``.
_PROTEIN_LIST_RE = re.compile(
    r"(?<![\d.,])(\d+(?:\.\d+)?(?:\s*,\s*\d+(?:\.\d+)?)+)\s*(?:uM|µM)(?![A-Za-z])"
)
#: Interleaved time × temperature arm list
#: (``37°C, 1 hour, 25 °C, 1 hour, 25 °C 10 minutes``, 112734).
_TIME_TEMP_PAIR_RE = re.compile(
    r"(\d{1,3})\s*(?:°|º)?\s*C\s*[/,]?\s*(\d+)\s*(hours?|h|std|min(?:utes?)?)(?![A-Za-z])",
    re.IGNORECASE,
)
#: Time-first variant (``60 minutes at 37 °C``, 122150; ``1 hour at 37 °C``).
#: Group-7 defect S6: the record states the incubation time before the
#: temperature, which the temperature-first pattern never saw.  A "for"-led
#: duration (``grew for 5 hours at 18 °C``) stays a growth step, not an arm.
_TIME_FIRST_PAIR_RE = re.compile(
    r"(?<!for[ \t])(\d+)\s*(hours?|h|std|min(?:utes?)?)\s+at\s+"
    r"(\d{1,3})\s*(?:°|º|˚)?\s*C(?![A-Za-z])",
    re.IGNORECASE,
)
#: PPEP1-overload variant (``60 uM protein + 20 uM PPEP1``, 88771).
_OVERLOAD_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s+protein\s*\+\s*"
    r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s*PPEP1",
    re.IGNORECASE,
)
#: Additive-free control statement (``Samples without addition of
#: additives`` 79633, ``Variant without methylcellulose …`` 81048).
_ADDITIVE_FREE_RE = re.compile(
    r"without[ \t]+addition[ \t]+of[ \t]+additives|without[ \t]+additives?|"
    r"no[ \t]+additives?|"
    r"without[ \t]+(?:addition[ \t]+of[ \t]+)?(?:methylcellulose|hypromellose|"
    r"HPMC|MHPC|PEG|HA|hyaluronic[ \t]+acid)(?![A-Za-z])",
    re.IGNORECASE,
)


#: Calibration / standard-curve context (the YFP reference series).  A
#: concentration list that belongs to the calibration curve is a *measurement
#: extra*, never a sample arm (Group-5 defect: 112905 and 89436 used the YFP
#: curve values as protein arms).
_CALIBRATION_RE = re.compile(
    r"calibration|standard[ \t]+curve|concentration[ \t]+curve",
    re.IGNORECASE,
)


def _in_calibration_context(text: str, start: int, end: int, window: int = 80) -> bool:
    """Whether the span ``[start, end)`` sits in a calibration-curve context."""
    text = text or ""
    before = text[max(0, start - window) : start]
    after = text[end : end + window]
    return bool(_CALIBRATION_RE.search(before) or _CALIBRATION_RE.search(after))


#: An explicit "too small to measure" exclusion (``Not in case of 0.5uM it is
#: already too small and not make sense``, 89436).
_TOO_SMALL_RE = re.compile(
    r"too[ \t]+small|already[ \t]+too|not[ \t]+make[ \t]+sense|not[ \t]+in[ \t]+case",
    re.IGNORECASE,
)

#: A numbered arm list line (``1) pVV019 350 uM + 78 uM Eylea …``, 99763).
_NUMBERED_ARM_RE = re.compile(r"^\s*\d{1,2}[).]\s+(?P<body>\S.*)$")

#: A sentence-initial measured-concentration arm (``350 uM was measured …``,
#: ``Maximal measured concentration was 350 uM + only PPEP1 …``, 87241).  A
#: comma right after the unit means the dose is the first member of a list
#: (``50uM, 20uM, 4uM and 0.5uM was measured``, 89436), not a one-arm
#: sentence.
_MEASURED_ARM_RE = re.compile(
    r"^\s*(?:maximal[ \t]+(?:measured[ \t]+)?concentration[ \t]+was[ \t]+)?"
    r"(?P<dose>\d+(?:[.,]\d+)?)[ \t]*(?P<unit>uM|µM|mM)(?![A-Za-z])(?![ \t]*,)",
    re.IGNORECASE,
)

#: ``with or without Hypromellose 0.35 %`` — two excipient variants.
_WITH_OR_WITHOUT_RE = re.compile(
    r"with[ \t]+or[ \t]+without[ \t]+(" + _EXCIPIENT_ALT + r")"
    r"(?:[ \t]+(\d+(?:[.,]\d+)?)[ \t]*%)?",
    re.IGNORECASE,
)

#: ``but not with Hypromellose`` / ``without hypromellose`` — excipient-free.
_EXCIPIENT_ABSENT_RE = re.compile(
    r"(?:not[ \t]+with|without|no)[ \t]+(" + _EXCIPIENT_ALT + r")(?![A-Za-z])",
    re.IGNORECASE,
)

#: ``<dose> % <excipient>[ <grade digits>]`` (``5% PEG 8000``,
#: ``0.75% hypromellose``, ``0.5% hypromellose``).
_NAMED_EXCIPIENT_DOSE_RE = re.compile(
    r"(?<![\d.,])(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*(" + _EXCIPIENT_ALT + r")"
    r"(?:[ \t]*(\d{3,4}))?(?![A-Za-z])",
    re.IGNORECASE,
)

#: ``Protein (20 uM, 4 uM and 0.5 uM)`` — the working-concentration list.
_PROTEIN_PAREN_RE = re.compile(r"Protein[ \t]*\(([^()]*)\)", re.IGNORECASE)

#: ``10 ul + 1 ul PPEP1`` lysate-control dose.
_LYSATE_CONTROL_RE = re.compile(
    r"(?<![A-Za-z])(pVV[ \t]*0*(\d{1,3}))[ \t]*\([^)]*\bPPEP1\b[^)]*\)",
    re.IGNORECASE,
)

#: Documented lysate-control typing (the 29734 c+/c− convention: pVV023 is
#: the positive control, pVV006 the negative one).
_LYSATE_CONTROL_TYPES = {"023": "positive control", "006": "negative control"}

#: One ``<number> uM`` token.
_UM_TOKEN_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)(?![A-Za-z])")
#: Separator allowed between two dose tokens of one series.  ``/`` is NOT a
#: separator: ``480 uM / 320 uM Eylea`` (112905) and ``50/20/40/5 uM``
#: (89436) are different proteins/agents, not a protein-dose series.
_DOSE_GAP_RE = re.compile(r"[ \t]*(?:,|;|and|und|or|&)?[ \t]*", re.IGNORECASE)
#: An agent name that must not be read as a protein-dose series member
#: (``320 uM Eylea`` is a receptor dose, not a protein concentration).
_AGENT_AFTER_RE = re.compile(
    r"\s*(?:Eylea|aflibercept|PPEP1|Avastin|Vabysmo)(?![A-Za-z])", re.IGNORECASE
)


def _protein_dose_list(text: str) -> List[str]:
    """Return a bare protein-concentration series stated in *text*.

    Group-4 defect S2(a)/(b): the records state the protein axis as a bare
    list — ``20,4,0.5 uM was measured`` (88771), ``Protein (40, 20, 4,
    0.5 uM)`` (81048), ``20uM, 4 uM and 0.5 uM`` (87111), ``Protein (20 uM,
    4 uM and 0.5 uM)`` (79633) — not as a dilution series, so the old
    ``len(dilutions) > 1`` branch never fired and the study collapsed to one
    fallback sample.  A single stated dose (the document-level working
    concentration) is *not* a series and returns an empty list.

    Recognised forms, in order of preference:

    1. an unparenthesised comma list with one shared unit
       (``20,4,0.5 uM``);
    2. a run of two or more ``N uM`` tokens separated only by ``,`` /
       ``and`` / ``und`` (``20uM, 4 uM and 0.5 uM``);
    3. the richest parenthetical µM list (``Protein (40, 20, 4, 0.5 uM)``).
    """
    text = text or ""
    values: List[str] = []
    for match in _PROTEIN_LIST_RE.finditer(text):
        # A calibration-curve list is a measurement extra, never an arm axis.
        if _in_calibration_context(text, match.start(), match.end()):
            continue
        # The comma is the LIST separator here ("20,4,0.5 uM"); each part is
        # already a dot-decimal number, so splitting keeps 4 as four, not as
        # the German decimal of 20.4.
        for token in match.group(1).split(","):
            token = token.strip()
            if token and token not in values:
                values.append(token)
    if len(values) < 2:
        # Repeated "<N> uM" tokens separated only by list punctuation and
        # not followed by an agent name ("320 uM Eylea" is a receptor dose).
        best_run: List[re.Match] = []
        run: List[re.Match] = []
        previous_end: Optional[int] = None
        for token in _UM_TOKEN_RE.finditer(text):
            # Skip the YFP calibration/standard-curve series (89436).
            if _in_calibration_context(text, token.start(), token.end()):
                previous_end = None
                continue
            if _AGENT_AFTER_RE.match(text[token.end() :]):
                previous_end = None
                continue
            if previous_end is not None and _DOSE_GAP_RE.fullmatch(
                text[previous_end : token.start()]
            ):
                run.append(token)
            else:
                run = [token]
            previous_end = token.end()
            if len(run) > len(best_run):
                best_run = list(run)
        if len(best_run) > 1:
            start = best_run[0].start()
            end = best_run[-1].end()
            before = text[max(0, start - 30) : start]
            after = text[end : end + 18]
            # The run must be *about the protein*: a YFP calibration-curve
            # list ("YFP: 5 uM, 2.5 uM, …"), an Eylea dilution series
            # ("… and 0.5 uM Eylea", 114768) or a bare concentration list is
            # not a protein-dose axis.
            protein_context = bool(
                re.search(r"protein|\bpVV|\b0\d\d\b|\($", before, re.IGNORECASE)
                or re.search(
                    r"protein|\bpVV|\b0\d\d\b|was\s+(?:measured|detected|mixed)",
                    after,
                    re.IGNORECASE,
                )
            )
            if protein_context:
                values = [m.group(1).replace(",", ".") for m in best_run]
    if len(values) < 2:
        parenthetical = _protein_dose_series(text)
        if len(parenthetical) > len(values):
            values = parenthetical
    return values if len(values) > 1 else []


def _time_temp_pairs(text: str) -> List[tuple]:
    """Return the interleaved ``(temperature, time)`` arm list.

    Group-4 defect S2(c): 112734 states its arm axis as
    ``37°C, 1 hour, 25 °C, 1 hour, 25 °C 10 minutes`` — one experiment per
    pair, not one temperature list crossed with one time list.  Only the
    interleaved ``<temp> °C <time>`` form is recognised, and a single pair is
    not an axis.
    """
    found: List[tuple] = []
    for match in _TIME_TEMP_PAIR_RE.finditer(text or ""):
        unit = "min" if match.group(3).lower().startswith("min") else "h"
        found.append((match.start(), (f"{match.group(1)}°C", f"{match.group(2)}{unit}")))
    # Time-first form ("60 minutes at 37 °C"): the pair is the same
    # (temperature, duration) tuple in the other written order.
    for match in _TIME_FIRST_PAIR_RE.finditer(text or ""):
        unit = "min" if match.group(2).lower().startswith("min") else "h"
        found.append((match.start(), (f"{match.group(3)}°C", f"{match.group(1)}{unit}")))
    pairs: List[tuple] = []
    for _position, pair in sorted(found, key=lambda item: item[0]):
        if pair not in pairs:
            pairs.append(pair)
    return pairs


def _overload_dose(text: str) -> tuple:
    """Return the ``(protein, PPEP1)`` overload variant stated in *text*."""
    match = _OVERLOAD_RE.search(text or "")
    if not match:
        return ()
    return (
        match.group(1).replace(",", "."),
        match.group(2).replace(",", "."),
    )


def _modifiers_in(text: str) -> List[str]:
    """Return the canonical ``ohne <component>`` modifiers stated in *text*.

    Group-7 defect S3: the prose also writes the protease as ``PPEP 1``
    (122150 "with and without PPEP 1"), so the component token accepts an
    optional space before the digit.
    """
    modifiers: List[str] = []
    for match in re.finditer(
        r"(?:wo|ohne|without)[ \t]+(MBP|PPEP[ \t]?1|BSA|YFP)(?![A-Za-z])",
        text or "",
        re.IGNORECASE,
    ):
        value = "ohne " + re.sub(r"[ \t]+", "", match.group(1)).upper()
        if value not in modifiers:
            modifiers.append(value)
    return modifiers


def _single_protein_dose(text: str, protein: str) -> str:
    """Return the single documented protein dose (``"20 uM"``) or ``""``.

    Group-4 defect S4: the record states one working protein concentration
    (``20 uM pVV019 wo MBP was detected`` 112734, ``20 uM was measured``
    89039/88771) that applies to every arm.  Only an unambiguous
    label-adjacent / "was measured" statement is read, so the same value is
    never mistaken for a dilution step.
    """
    if not protein:
        return ""
    label = re.escape(protein)
    patterns = (
        label + r"[ \t]*(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)",
        r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]*" + label,
        r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]+(?:was|is)[ \t]+"
        r"(?:measured|detected|analy[sz]ed)",
    )
    for pattern in patterns:
        match = re.search(pattern, text or "", re.IGNORECASE)
        if match:
            return f"{match.group(1).replace(',', '.')} uM"
    return ""


def _dilutions(text: str) -> List[str]:
    """Return the ``1:N`` dilution ratios in *text* (order preserved)."""
    out: List[str] = []
    for match in _DILUTION_TOKEN_RE.finditer(text or ""):
        token = re.sub(r"[ \t]+", "", match.group(1))
        if token not in out:
            out.append(token)
    return out


def _temperatures(text: str) -> List[str]:
    """Return the temperature tokens in *text* ("37", "4", "RT")."""
    out: List[str] = []
    for match in _TEMP_TOKEN_RE.finditer(text or ""):
        token = match.group(1) or match.group(2)
        token = token.upper() if token and token.lower() == "rt" else token
        if token == "371":  # source typo "371C" = 37 °C
            token = "37"
        if token and token not in out:
            out.append(token)
    return out


def _proteins(text: str) -> List[str]:
    """Return pVV labels (plus YFP when mentioned) in document order."""
    out: List[str] = []
    for match in _PVV_LABEL_RE.finditer(text or ""):
        label = f"pVV{int(match.group(1)):03d}"
        if label not in out:
            out.append(label)
    for match in _BARE_CONSTRUCT_RE.finditer(text or ""):
        label = f"pVV{match.group(1)}"
        if label not in out:
            out.append(label)
    if _YFP_RE.search(text or "") and "YFP" not in out:
        out.append("YFP")
    return out


def _negative_placeholder(text: str) -> bool:
    """Whether *text* is an explicit "not a sample" placeholder."""
    stripped = (text or "").strip(" -–—\t")
    if not stripped:
        return True
    return bool(_NEGATIVE_CONDITION_RE.search(text))


def _match_condition_line(line: str):
    """Return the condition match for *line* (strict, reverse, unclosed)."""
    return (
        _CONDITION_RE.match(line)
        or _CONDITION_REV_RE.match(line)
        or _CONDITION_UNCLOSED_RE.match(line)
    )


def _well_conditions(
    text: str, dropped: Optional[List[Dict[str, str]]] = None
) -> List[Dict[str, str]]:
    """Extract ``well (index) condition`` line conditions.

    Wells are de-duplicated by label, keeping the first occurrence: 27363
    repeats ``N4 (28)`` (a typo for ``N14``; the same pVV056 0.5 µM condition
    already exists at ``M14``), so the duplicate line must not spawn a second
    sample.  A genuine condition at a different well is never dropped.

    Every plate-map hint line that cannot be decoded is appended to
    *dropped* (when given) so the caller can surface the loss instead of
    silently shrinking the sample set (Group-3 defect S4: 33152 lost
    ``C9 (5`` and the ``I 4 (67)``-style spaced wells without a word).
    """
    conditions: List[Dict[str, str]] = []
    seen_wells: set = set()
    for line in text.splitlines():
        match = _match_condition_line(line)
        if not match:
            if dropped is not None and _MAP_HINT_RE.match(line):
                if not _NEGATIVE_CONDITION_RE.search(line):
                    dropped.append(
                        {
                            "line": line.strip()[:240],
                            "reason": "unparsed well-map line",
                        }
                    )
            continue
        if _negative_placeholder(match.group("text")):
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


def _prose_series_arms(
    text: str, title: str, proteins: List[str]
) -> List[tuple]:
    """Mine a series record into one arm per stated condition.

    Group-4 defect S2.  These RD records describe several measurement rounds
    in one narrative, so the arm axis has to be read sentence-by-sentence
    instead of as one document-level cross-product:

    * a bare **protein-dose** axis (``20,4,0.5 uM`` 88771, ``Protein (40, 20,
      4, 0.5 uM)`` 81048, ``Protein (20 uM, 4 uM and 0.5 uM)`` 79633) crossed
      with the record's excipient dose(s);
    * an interleaved **time × temperature** arm list (``37 °C, 1 hour, 25 °C,
      1 hour, 25 °C 10 minutes`` 112734) × the stated dilutions;
    * an **additive-free control** (``Samples without addition of additives``
      79633, ``Variant without methylcellulose and without PPEP1`` 81048);
    * a **PPEP1-overload** variant (``60 uM protein + 20 uM PPEP1`` 88771);
    * a **multi-round excipient screen** (87111: 6 HPMC doses, then 4 doses
      re-prepared from the 1.5 % stock, then a protein-dose series at
      0.75 %).

    Arms that merely restate an existing combination are dropped; an
    excipient-only summary arm is dropped when a later arm carries the same
    excipient dose together with a protein dose (79633's opening sentence).
    Returns an empty list when the record has no such axis, so the legacy
    prose branches keep handling every other document.
    """
    protein_doses_all = _protein_dose_list(text)
    time_temp_all = _time_temp_pairs(text)
    has_excipient_dose = bool(_excipient_doses(text))
    additive_free_doc = bool(_ADDITIVE_FREE_RE.search(text or ""))
    proteins_main = [p for p in proteins if p.upper() != "YFP"] or proteins
    # Gate: only the documented single-protein series shapes fire, so the
    # legacy prose branches keep handling every other record unchanged.  A
    # multi-protein record (37251's six constructs, 120155's two) is an
    # enumerated-protein experiment, not a protein-dose series.
    single_protein = len(proteins_main) == 1
    if not (
        len(time_temp_all) >= 2
        or _OVERLOAD_RE.search(text or "")
        or (single_protein and len(protein_doses_all) > 1 and has_excipient_dose)
        or (single_protein and len(protein_doses_all) > 1 and additive_free_doc)
    ):
        return []
    protein = proteins_main[0] if proteins_main else ""
    modifiers = _modifiers_in(text)
    dilutions = _dilutions(text)
    single_dilution = dilutions[0] if len(dilutions) == 1 else ""
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.;])\s+|\n+", text or "")
        if sentence.strip()
    ]

    arms: List[Dict[str, object]] = []
    current_excipient = ""
    current_doses: List[tuple] = []
    current_protein_doses: List[str] = []

    def _add(
        parts: List[str],
        factors: Dict[str, str],
        key: tuple,
        has_protein: bool,
        order: int = 0,
    ) -> None:
        arms.append(
            {
                "parts": parts,
                "factors": factors,
                "key": key,
                "has_protein": has_protein,
                "order": order,
            }
        )

    for order, sentence in enumerate(sentences):
        protein_doses = _protein_dose_list(sentence)
        excipient_doses = _excipient_doses(sentence)
        if not excipient_doses and current_excipient:
            bare = _percent_tokens(sentence)
            if bare and not re.search(r"\d+(?:[.,]\d+)?\s*(?:uM|µM)", sentence):
                excipient_doses = [(current_excipient, token) for token in bare]
        pairs = _time_temp_pairs(sentence)
        overload = _overload_dose(sentence)
        additive_free = bool(_ADDITIVE_FREE_RE.search(sentence))
        if excipient_doses:
            current_excipient = excipient_doses[0][0]
            current_doses = excipient_doses
        if protein_doses:
            current_protein_doses = protein_doses
        # "Then analyze 1 %, 0.75 % …" re-prepares the same nominal doses from
        # the stock solution: a distinct measurement round, so the arm keeps
        # the (rule-derived) ``from stock`` modifier instead of colliding with
        # the first round's identical dose.
        rerun = bool(re.match(r"\s*then\b", sentence, re.IGNORECASE))

        if overload:
            pdose, ppep1 = overload
            _add(
                [protein, f"{pdose} uM protein", f"{ppep1} uM PPEP1"],
                {
                    "treatment": protein,
                    "protein_concentration": f"{pdose}um",
                    "ppep1_concentration": f"{ppep1}um",
                },
                ("overload", pdose, ppep1),
                True,
                order,
            )
            continue

        if pairs and not protein_doses and not excipient_doses:
            # The time × temperature arm keeps the record-level protein dose
            # and excipient (112734: 20 uM pVV019 in 1 % hypromellose).
            dose_text = _single_protein_dose(text, protein)
            excipient_text = (
                f"{current_doses[0][0]} {current_doses[0][1]}" if current_doses else ""
            )
            dil_axis = dilutions if len(dilutions) > 1 else [single_dilution]
            for temp, duration in pairs:
                for dilution in dil_axis:
                    factors = {
                        "treatment": protein,
                        "incubation_temperature": temp,
                        "incubation_time": duration,
                    }
                    if dilution:
                        factors["dilution_ratio"] = dilution
                    _add(
                        [
                            protein,
                            dose_text,
                            excipient_text,
                            *modifiers,
                            temp,
                            duration,
                            dilution,
                        ],
                        factors,
                        ("time_temp", temp, duration, dilution),
                        bool(dose_text),
                        order,
                    )
            continue

        if additive_free:
            if re.search(r"\bvariants?\b", sentence, re.IGNORECASE):
                dose_axis = current_protein_doses[:1]
            else:
                dose_axis = current_protein_doses or [""]
            for pdose in dose_axis:
                factors: Dict[str, str] = {
                    "treatment": protein,
                    "control_type": "negative control",
                }
                if pdose:
                    factors["protein_concentration"] = f"{pdose}um"
                _add(
                    [
                        protein,
                        f"{pdose} uM" if pdose else "",
                        "without addition of additives",
                    ],
                    factors,
                    ("control", pdose),
                    bool(pdose),
                    order,
                )
            continue

        if protein_doses:
            excipients = excipient_doses or current_doses
            if excipients:
                for name, dose in excipients:
                    for pdose in protein_doses:
                        factors = {
                            "treatment": protein,
                            "protein_concentration": f"{pdose}um",
                        }
                        if name:
                            factors["excipient"] = name
                        _add(
                            [
                                protein,
                                f"{pdose} uM",
                                f"{name} {dose}" if name else "",
                                single_dilution,
                            ],
                            factors,
                            ("arm", pdose, name, dose),
                            True,
                            order,
                        )
            else:
                for pdose in protein_doses:
                    _add(
                        [protein, f"{pdose} uM", *modifiers, single_dilution],
                        {
                            "treatment": protein,
                            "protein_concentration": f"{pdose}um",
                        },
                        ("protein", pdose),
                        True,
                        order,
                    )
            continue

        if excipient_doses and (len(excipient_doses) > 1 or rerun):
            # A single excipient dose carries no arm axis of its own (it is
            # the record-level formulation, merged document-wide); a screen
            # (≥2 doses) or a stock re-run does.
            for name, dose in excipient_doses:
                factors = {"treatment": protein}
                if name:
                    factors["excipient"] = name
                parts = [protein, f"{name} {dose}", single_dilution]
                if rerun:
                    # Keeps the rule engine's `from stock` modifier on the arm
                    # while its factor set is otherwise identical to round 1.
                    parts.append("stock solution")
                    factors["modifier"] = "from stock"
                _add(
                    parts,
                    factors,
                    ("dose", name, dose, "rerun" if rerun else ""),
                    False,
                    order,
                )

    # Dedupe exact arms and drop an excipient-only summary arm that the very
    # next sentence restates with a protein dose (79633's "Analyzed in
    # presence of 5 % PEG8000" opening line).  The proximity rule keeps a
    # later round's identical dose (87111's protein series at 0.75 %) intact.
    protein_excipients = {
        (arm["key"][2], arm["key"][3]): arm["order"]
        for arm in arms
        if arm["key"][0] == "arm"
    }
    seen: set = set()
    result: List[tuple] = []
    for arm in arms:
        key = arm["key"]
        if key in seen:
            continue
        if key[0] == "dose":
            protein_order = protein_excipients.get((key[1], key[2]))
            if protein_order is not None and protein_order <= arm["order"] + 1:
                continue
        seen.add(key)
        result.append((arm["parts"], arm["factors"]))
    return result


#: Agent words that may appear with or without a dose.
_AGENTS = ("eylea", "ppep1")


def _agent_mentions(text: str) -> set:
    """Return the agents *used* by *text* (a reagent-table stock is not use).

    A sentence that declares a stock (``Eylea 40 mg/ml = 348 uM``) is a
    reagent table, not a formulation statement, so it never makes an agent
    "used" by the record.
    """
    used: set = set()
    for sentence in re.split(r"(?<=[.;])\s+|\n+", text or ""):
        if not sentence.strip() or re.search(r"mg/ml", sentence, re.IGNORECASE):
            continue
        low = sentence.lower()
        if re.search(r"eylea|aflibercept", low):
            used.add("eylea")
        if "ppep1" in low:
            used.add("ppep1")
    return used


def _agent_absences(text: str) -> set:
    """Return the agents *text* states as absent.

    Recognises ``Eylea was not added``, ``no Eylea``, ``without PPEP1``,
    ``try not to add the PPEP1`` and ``only PPEP1`` (every other agent is
    absent).  Absence is a presence modifier, never a concentration.
    """
    low = (text or "").lower()
    absent: set = set()
    if (
        re.search(r"eylea[^.;\n]{0,30}not[ \t]+add", low)
        or re.search(r"\bno[ \t]+eylea\b", low)
        or re.search(r"without[ \t]+eylea", low)
    ):
        absent.add("eylea")
    if (
        re.search(r"\bno[ \t]+ppep1\b", low)
        or re.search(r"without[ \t]+ppep1", low)
        or re.search(r"not[ \t]+(?:to[ \t]+)?add[^.;\n]{0,15}ppep1", low)
    ):
        absent.add("ppep1")
    only = re.search(r"\bonly[ \t]+(ppep1|eylea|aflibercept)\b", low)
    if only:
        named = "eylea" if only.group(1) == "eylea" or only.group(1) == "aflibercept" else "ppep1"
        absent |= {"eylea", "ppep1"} - {named}
    return absent


def _too_small_values(text: str) -> set:
    """Return concentrations the record explicitly measures as too small."""
    excluded: set = set()
    for sentence in re.split(r"(?<=[.;])\s+|\n+", text or ""):
        if not _TOO_SMALL_RE.search(sentence):
            continue
        for match in _UM_TOKEN_RE.finditer(sentence):
            excluded.add(match.group(1).replace(",", "."))
    return excluded


def _named_excipient_doses(text: str) -> List[tuple]:
    """Return ``(excipient, dose)`` pairs written ``<dose>% <excipient>``.

    A trailing 3-4 digit number is the polymer grade (``PEG 8000``), so the
    label keeps it (``PEG8000``) instead of collapsing to plain ``PEG``.
    """
    pairs: List[tuple] = []
    for match in _NAMED_EXCIPIENT_DOSE_RE.finditer(text or ""):
        name = _excipient_canon(match.group(2))
        if match.group(3):
            name = f"{name}{match.group(3)}"
        pair = (name, match.group(1).replace(",", ".") + "%")
        if pair not in pairs:
            pairs.append(pair)
    return pairs


def _protein_working_dose(text: str, protein: str = "") -> str:
    """Return the record-level *working* protein dose (``"480 uM"``).

    A stock declaration (``Purified 100 uM pVV022``) is not a working dose;
    the explicit forms are ``480 uM protein`` and the label-adjacent
    ``pVV019 480 uM`` / ``20 uM pVV019`` statements.
    """
    match = re.search(
        r"(\d+(?:[.,]\d+)?)[ \t]*(uM|µM|mM)[ \t]+protein(?![A-Za-z])",
        text or "",
        re.IGNORECASE,
    )
    if match:
        return f"{match.group(1).replace(',', '.')} {match.group(2)}"
    if protein:
        return _single_protein_dose(text, protein)
    return ""


def _working_protein_doses(text: str) -> List[str]:
    """Return the *working* protein concentration set of a record.

    Group-5 defect: the stock concentrations (``Purified 100 uM pVV022``,
    ``38 uM pVV021``, ``Purified 10 uM pVV019``) are starting material, not
    arms, and a YFP calibration curve is a measurement extra.  The working
    set is stated explicitly:

    * ``Protein (20 uM, 4 uM and 0.5 uM)`` (37251/44622/79633),
    * ``Protein (60 uM)`` (38317/39978),
    * ``50uM, 20uM, 4uM and 0.5uM was measured`` (89436),
    * a bare ``20,4,0.5 uM`` series (88771).

    Explicitly-too-small values (``Not in case of 0.5uM it is already too
    small``) are removed.
    """
    text = text or ""
    candidates: List[List[str]] = []
    for match in _PROTEIN_PAREN_RE.finditer(text):
        if _in_calibration_context(text, match.start(), match.end()):
            continue
        values = [
            token.group(1).replace(",", ".")
            for token in _UM_TOKEN_RE.finditer(match.group(1))
        ]
        if values:
            candidates.append(values)
    for match in re.finditer(
        r"(?:^|[.;\n])([^.;\n]*?)\b(?:was|were)[ \t]+measured\b",
        text,
        re.IGNORECASE,
    ):
        if _in_calibration_context(text, match.start(), match.end()):
            continue
        segment = match.group(1) or ""
        values = [
            token.group(1).replace(",", ".")
            for token in _UM_TOKEN_RE.finditer(segment)
            if not _AGENT_AFTER_RE.match(segment[token.end() :])
        ]
        if values:
            candidates.append(values)
    series = _protein_dose_list(text)
    if series:
        candidates.append(series)
    if not candidates:
        return []
    best = max(candidates, key=len)
    excluded = _too_small_values(text)
    working: List[str] = []
    for value in best:
        if value in excluded or value in working:
            continue
        working.append(value)
    return working


def _protein_dose_arm_set(
    text: str, proteins: Sequence[str], doses: Sequence[str], dilutions: Sequence[str]
) -> List[tuple]:
    """Build one arm per (protein × working dose × dilution).

    The arm text carries the exact tokens the rule engine reads: the protein
    dose, the recorded excipient dose/grade, the agent presence markers
    (``Eylea present`` / ``PPEP1 absent`` — never a synthesised dose) and the
    dilution ratio.
    """
    excipient = _excipient_doses(text)
    exc_name, exc_dose = excipient[0] if excipient else ("", "")
    if exc_name == "PEG" and re.search(r"PEG[ \t]*8000", text or "", re.IGNORECASE):
        exc_name = "PEG8000"
    absent = _agent_absences(text)
    present = _agent_mentions(text) - absent
    arms: List[tuple] = []
    for protein in (list(proteins) or [""]):
        for dose in doses:
            for dilution in dilutions:
                parts: List[str] = [protein, f"{dose} uM"]
                modifiers: List[str] = []
                for agent, label in (("eylea", "Eylea"), ("ppep1", "PPEP1")):
                    if agent in present:
                        parts.append(f"{label} present")
                        modifiers.append(f"{label} present")
                    elif agent in absent:
                        parts.append(f"{label} absent")
                        modifiers.append(f"ohne {label}")
                if exc_name:
                    parts.append(f"{exc_name} {exc_dose}".strip())
                if dilution:
                    parts.append(dilution)
                factors: Dict[str, object] = {
                    "treatment": protein,
                    "protein_concentration": f"{dose}um",
                }
                if modifiers:
                    factors["modifier"] = modifiers
                if exc_name:
                    factors["excipient"] = exc_name
                if dilution:
                    factors["dilution_ratio"] = dilution
                arms.append(([part for part in parts if part], factors))
    return arms


def _sentence_measurement_arms(
    text: str,
    protein: str,
    dilutions: Sequence[str],
    dropped: Optional[List[Dict[str, str]]] = None,
) -> List[tuple]:
    """One arm per sentence-initial measured concentration (87241).

    ``350 uM was measured … Eylea was not added``,
    ``200 uM was measured … but not with Hypromellose`` and
    ``150 uM … with or without Hypromellose 0.35%`` are four arms — the
    ``with or without`` sentence is two (with and without the excipient).
    """
    parsed: List[tuple] = []
    for line in (text or "").splitlines():
        match = _MEASURED_ARM_RE.match(line.strip())
        if not match:
            continue
        if not re.search(r"measured|presence|only|without|Eylea|PPEP1", line, re.IGNORECASE):
            continue
        parsed.append((match.group("dose").replace(",", "."), match.group("unit"), line))
    if len(parsed) < 2:
        if parsed and dropped is not None:
            dropped.append(
                {
                    "line": parsed[0][2].strip()[:240],
                    "reason": "single measured-concentration line is not an arm axis",
                }
            )
        return []
    arms: List[tuple] = []
    for dose, unit, line in parsed:
        absent = _agent_absences(line)
        present = _agent_mentions(line) - absent
        # Group-7 defect S1: a line may name its own construct ("350 uM
        # pVV019 was measured"), so the per-line protein wins over the
        # document-level default.
        line_protein = next(iter(_proteins(line)), protein)
        variants: List[tuple] = [(None, None)]
        with_or_without = _WITH_OR_WITHOUT_RE.search(line)
        if with_or_without:
            name = _excipient_canon(with_or_without.group(1))
            raw = with_or_without.group(2)
            variants = [(name, raw.replace(",", ".") + "%" if raw else ""), (None, None)]
        elif _EXCIPIENT_ABSENT_RE.search(line):
            variants = [(None, None)]
        else:
            named = _named_excipient_doses(line)
            if named:
                variants = [named[0]]
        for name, exc_dose in variants:
            # Group-7 defect S1: a dilution-free record is still an arm axis
            # (the dose lines are the axis); only cross the (empty) dilution
            # list when one is stated.
            for dilution in (dilutions or [""]):
                parts: List[str] = [line_protein, f"{dose} {unit}"]
                modifiers: List[str] = []
                for agent, label in (("eylea", "Eylea"), ("ppep1", "PPEP1")):
                    if agent in present:
                        parts.append(f"{label} present")
                        modifiers.append(f"{label} present")
                    elif agent in absent:
                        parts.append(f"{label} absent")
                        modifiers.append(f"ohne {label}")
                if name:
                    parts.append(f"{name} {exc_dose}".strip())
                if dilution:
                    parts.append(dilution)
                factors: Dict[str, object] = {
                    "treatment": line_protein,
                    "protein_concentration": f"{dose}{unit.lower()}",
                }
                if modifiers:
                    factors["modifier"] = modifiers
                if name:
                    factors["excipient"] = name
                if dilution:
                    factors["dilution_ratio"] = dilution
                arms.append(([part for part in parts if part], factors))
    return arms


def _numbered_arm_conditions(
    text: str,
    protein: str,
    dilutions: Sequence[str],
    dropped: Optional[List[Dict[str, str]]] = None,
) -> List[tuple]:
    """One arm per numbered line of a numbered arm list (99763).

    Each line states its own protein/Eylea/PPEP1/excipient doses and may say
    ``without hypromellose`` or ``no Eylea``; an absent agent stays absent
    (no dose is invented).
    """
    numbered = [
        match.group("body")
        for match in (_NUMBERED_ARM_RE.match(line) for line in (text or "").splitlines())
        if match
    ]
    if len(numbered) < 2:
        return []
    parsed: List[tuple] = []
    for body in numbered:
        match = re.search(
            r"(?<![A-Za-z])(pVV[ \t]*0*(\d{1,3}))[ \t]*"
            r"(\d+(?:[.,]\d+)?)[ \t]*(uM|µM|mM)",
            body,
        )
        if not match:
            continue
        parsed.append((match, body))
    if len(parsed) < 2:
        # Only an arm-shaped numbered list (it names a construct) is a miss;
        # an unrelated numbered protocol list is simply not this branch.
        if dropped is not None and any(
            re.search(r"(?<![A-Za-z])pVV[ \t]*0*\d{1,3}", body) for body in numbered
        ):
            dropped.append(
                {
                    "line": (numbered[0] or "").strip()[:240],
                    "reason": "numbered arm list without a parsable protein dose",
                }
            )
        return []
    arms: List[tuple] = []
    for match, body in parsed:
        label = f"pVV{int(match.group(2)):03d}"
        dose = match.group(3).replace(",", ".")
        absent = _agent_absences(body)
        eylea = re.search(
            r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]*(?:Eylea|aflibercept)",
            body,
            re.IGNORECASE,
        )
        ppep1 = re.search(
            r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]*PPEP1", body, re.IGNORECASE
        )
        excipient = _named_excipient_doses(body)
        # Group-7 defect S1: a numbered arm list without a dilution series is
        # still a valid arm axis.
        for dilution in (dilutions or [""]):
            parts: List[str] = [label, f"{dose} uM"]
            modifiers: List[str] = []
            if eylea and "eylea" not in absent:
                parts.append(f"{eylea.group(1).replace(',', '.')} uM Eylea")
            elif "eylea" in absent:
                parts.append("Eylea absent")
                modifiers.append("ohne Eylea")
            if ppep1 and "ppep1" not in absent:
                parts.append(f"{ppep1.group(1).replace(',', '.')} uM PPEP1")
            elif "ppep1" in absent:
                parts.append("PPEP1 absent")
                modifiers.append("ohne PPEP1")
            if excipient:
                parts.append(f"{excipient[0][0]} {excipient[0][1]}")
            if dilution:
                parts.append(dilution)
            factors: Dict[str, object] = {
                "treatment": label,
                "protein_concentration": f"{dose}um",
            }
            if modifiers:
                factors["modifier"] = modifiers
            if excipient:
                factors["excipient"] = excipient[0][0]
            if dilution:
                factors["dilution_ratio"] = dilution
            arms.append(([part for part in parts if part], factors))
    return arms


# ---------------------------------------------------------------------------
# Group-7 FRAP / condensate series arms
# ---------------------------------------------------------------------------
#: An explicit FRAP-series arm line (120155):
#: ``4 uM pVV018 + 5% PEG + PPEP1`` / ``1 uM pVV022 + 10 proc PEG - PPEP 1``.
_G7_ARM_LINE_RE = re.compile(
    r"^\s*(?P<dose>\d+(?:[.,]\d+)?)\s*(?P<unit>uM|µM)\s+"
    r"(?P<protein>pVV[ \t]*0*\d{1,3})\s*\+\s*"
    r"(?P<peg>\d+(?:[.,]\d+)?)\s*(?:%|proc|prozent)\s*"
    r"(?:PEG(?:[ \t]*\d{3,4})?)?\s*"
    r"(?P<sign>[+-])\s*PPEP[ \t]?1\s*$",
    re.IGNORECASE,
)
#: The ±PPEP1 sign axis of a record.  Group-7 defect S3: 122150 writes
#: ``with and without PPEP 1`` and 120317/120376 write ``+ and - PPEP1``;
#: 120155 writes ``+/- PPEP1``.  A record that merely says "in presence of
#: PPEP1" has no sign axis (120220) and must keep its legacy arms.
_G7_PPEP1_SIGN_AXIS_RE = re.compile(
    r"\+\s*/\s*-\s*PPEP|±\s*PPEP|(?:\+|plus)\s*and\s*-\s*PPEP|\+-\s*PPEP|"
    r"with\s+(?:and|or)\s+without\s+PPEP[ \t]?1",
    re.IGNORECASE,
)


def _g7_peg_doses(text: str, title: str = "") -> List[str]:
    """Return the non-stock PEG doses of a FRAP-series record.

    Handles the three written forms of the series: ``5% PEG`` / ``10% PEG``
    (120155, 122150), the German percentage words ``10 proc``, ``5 proc``,
    ``2.5 proc`` / ``Prozent`` (120317, 120376 — defect S8) and the
    ``PEG 50%`` stock line, which :func:`_stock_excipient_doses` removes
    (defect S2).  A ``5 and 10% PEG`` / ``5% or 10% PEG`` series in the title
    or prose expands to both doses.
    """
    combined = f"{title or ''}\n{text or ''}"
    if not re.search(r"(?<![A-Za-z])PEG(?![A-Za-z])", combined, re.IGNORECASE):
        return []
    stock = {dose for _name, dose in _stock_excipient_doses(text)}
    out: List[str] = []

    def _add(value: str) -> None:
        token = f"{value}%"
        if token not in out and token not in stock:
            out.append(token)

    # "5% PEG" / "10% PEG 8000"
    for match in re.finditer(
        r"(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*PEG", combined, re.IGNORECASE
    ):
        _add(match.group(1).replace(",", "."))
    # "5% or 10% PEG" / "5% and 10% PEG"
    for match in re.finditer(
        r"(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*(?:or|and|,|/)[ \t]*"
        r"(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*PEG",
        combined,
        re.IGNORECASE,
    ):
        _add(match.group(1).replace(",", "."))
        _add(match.group(2).replace(",", "."))
    # "5 and 10% PEG" (shared percentage, 122150 title)
    for match in re.finditer(
        r"(\d+(?:[.,]\d+)?)[ \t]*(?:and|or|,)[ \t]*(\d+(?:[.,]\d+)?)[ \t]*%[ \t]*PEG",
        combined,
        re.IGNORECASE,
    ):
        _add(match.group(1).replace(",", "."))
        _add(match.group(2).replace(",", "."))
    # "10 proc", "2.5 Prozent" (German percentage words)
    for match in re.finditer(
        r"(\d+(?:[.,]\d+)?)[ \t]*(?:proc|prozent)(?![A-Za-z])", combined, re.IGNORECASE
    ):
        _add(match.group(1).replace(",", "."))
    return out


def _g7_series_protein_doses(text: str) -> List[str]:
    """Return a working protein-dose series stated for the whole record.

    * ``analysed at 40 uM and 20 uM`` (122150) — two doses for every protein;
    * ``use 7.5 uM protein`` (120376) — one working dose for every protein.

    Returns ``[]`` when the record states no such record-level series, so the
    caller falls back to the per-protein stock line (120317: 60 µM pVV018 /
    100 µM pVV022 via ``use 100 uM stock solution``).
    """
    text = text or ""
    series = re.search(
        r"(?:analys\w*|measured|used)[ \t]+at[ \t]+"
        r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]*(?:and|,|/)[ \t]*"
        r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)",
        text,
        re.IGNORECASE,
    )
    if series:
        return [
            series.group(1).replace(",", "."),
            series.group(2).replace(",", "."),
        ]
    working = re.search(
        r"use[ \t]+(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)[ \t]+protein",
        text,
        re.IGNORECASE,
    )
    if working:
        return [working.group(1).replace(",", ".")]
    return []


def _group7_frap_arms(text: str, title: str, proteins: Sequence[str]) -> List[tuple]:
    """Mine the FRAP/condensate PEG series (Group-7 defects S1/S3/S8).

    The four group-7 records are all *protein × working dose × PEG dose ×
    ±PPEP1* experiment sets, but each writes the design differently:

    * 120155 enumerates the arm lines (``4 uM pVV018 + 5% PEG + PPEP1`` …);
    * 120317 / 120376 state the protein panel, a PEG percentage series
      (``10 proc, 5 proc and 2.5 proc``) and a ``+ and - PPEP1`` sign axis;
    * 122150 states one sentence (``pVV018 and pVV022 analysed at 40 uM and
      20 uM … 5% or 10% PEG with and without PPEP 1``).

    Every arm carries the arm-level PPEP1 sign as a ``modifier`` (never a
    synthesised PPEP1 dose — the 54 µM reagent-table stock is not an arm
    dose, defect S2) and the recorded PEG grade (``PEG8000`` when stated).
    A record with a dilution series, a non-PEG excipient axis, a record-level
    PPEP1 presence without a ± axis, or no PEG dose is not this miner and
    returns ``[]`` so the legacy branches stay in charge.
    """
    text = text or ""
    title = title or ""
    if not _G7_PPEP1_SIGN_AXIS_RE.search(text):
        return []
    if _dilutions(text):
        return []
    doses = _excipient_doses(text)
    if any(not str(name).upper().startswith("PEG") for name, _dose in doses):
        return []
    grade = "PEG8000" if re.search(r"PEG[ \t]*8000", text, re.IGNORECASE) else "PEG"
    extra_modifiers = ["precleaved"] if re.search(r"precleav", text, re.IGNORECASE) else []

    def _make(protein: str, dose: str, peg: str, sign: str) -> tuple:
        parts: List[str] = [
            protein,
            f"{dose} uM",
            f"{peg} {grade}",
            "PPEP1 present" if sign == "+" else "PPEP1 absent",
        ]
        modifiers = ["PPEP1 present" if sign == "+" else "ohne PPEP1"]
        modifiers.extend(extra_modifiers)
        factors: Dict[str, object] = {
            "treatment": protein,
            "protein_concentration": f"{dose}um",
            "excipient": grade,
            "excipient_concentration": peg,
            "modifier": list(modifiers),
        }
        return ([part for part in parts if part], factors)

    # (a) An explicit enumerated arm list (120155).
    line_arms = [
        match
        for match in (_G7_ARM_LINE_RE.match(line) for line in text.splitlines())
        if match
    ]
    if len(line_arms) >= 2:
        arms: List[tuple] = []
        for match in line_arms:
            label = f"pVV{int(re.sub(r'[^0-9]', '', match.group('protein'))):03d}"
            arms.append(
                _make(
                    label,
                    match.group("dose").replace(",", "."),
                    match.group("peg").replace(",", ".") + "%",
                    match.group("sign"),
                )
            )
        return arms

    # (b) A record-level cross-product (120317 / 120376 / 122150).
    peg_doses = _g7_peg_doses(text, title)
    if not peg_doses:
        return []
    proteins_main = [p for p in proteins if p.upper() != "YFP"] or list(proteins)
    if not proteins_main:
        proteins_main = [
            p for p in (_proteins(title) or _proteins(text)) if p.upper() != "YFP"
        ]
    if not proteins_main:
        return []
    series_doses = _g7_series_protein_doses(text)
    arms = []
    for protein in proteins_main:
        if series_doses:
            protein_doses = list(series_doses)
        else:
            explicit = re.search(
                r"(\d+(?:[.,]\d+)?)[ \t]*(?:uM|µM)",
                _protein_dose(text, protein),
            )
            protein_doses = [explicit.group(1).replace(",", ".")] if explicit else []
        for dose in protein_doses:
            for peg in peg_doses:
                for sign in ("+", "-"):
                    arms.append(_make(protein, dose, peg, sign))
    return arms


def _excipient_variant_arms(
    text: str, protein: str, dilutions: Sequence[str]
) -> List[tuple]:
    """A dose-qualified excipient list × the dilution list (112905).

    ``5% PEG 8000, 2.5% PEG 8000, 1% PEG 8000, 0.75% hypromellose,
    0.5% hypromellose`` with a constant protein/Eylea dose is five
    formulations crossed with ``1:10, 1:20, 1:40, 1:80`` = 20 arms.
    """
    if len(dilutions) < 2:
        return []
    pairs = _named_excipient_doses(text)
    doses = {dose for _name, dose in pairs}
    names = {name for name, _dose in pairs}
    if len(pairs) < 3 or len(doses) < 3 or len(names) < 2:
        return []
    protein_dose = _protein_working_dose(text, protein)
    eylea_dose = _eylea_arm_dose(text)
    if not protein_dose or not eylea_dose:
        return []
    absent = _agent_absences(text)
    arms: List[tuple] = []
    for name, exc_dose in pairs:
        for dilution in dilutions:
            parts: List[str] = [protein, protein_dose, f"{eylea_dose} Eylea"]
            modifiers: List[str] = []
            if "ppep1" in absent:
                parts.append("PPEP1 absent")
                modifiers.append("ohne PPEP1")
            parts.append(f"{name} {exc_dose}".strip())
            if dilution:
                parts.append(dilution)
            factors: Dict[str, object] = {
                "treatment": protein,
                "protein_concentration": protein_dose.replace(" ", "").lower(),
                "eylea_concentration": eylea_dose.replace(" ", "").lower(),
                "excipient": name,
            }
            if modifiers:
                factors["modifier"] = modifiers
            if dilution:
                factors["dilution_ratio"] = dilution
            arms.append(([part for part in parts if part], factors))
    return arms


def _eylea_arm_dose(text: str) -> str:
    """Return the Eylea dose written as ``<dose> uM Eylea`` (112905).

    The forward ``Eylea … <dose>`` order is ambiguous once a following
    protein dose is in reach ("320 uM Eylea and 480 uM protein"), so the
    number-before-agent form wins when both exist.
    """
    text = text or ""
    candidates = list(
        re.finditer(
            r"(\d+(?:[.,]\d+)?)[ \t]*(uM|mM)[ \t]*(?:Eylea|aflibercept)(?![A-Za-z])",
            text,
            re.IGNORECASE,
        )
    )
    if candidates:
        # The formulation statement is the one that also names the protein
        # ("320 uM Eylea and 480 uM protein"); a passing mention of the eye
        # concentration ("4 uM Eylea in the eye") is not the arm dose.
        protein_positions = [
            match.start() for match in re.finditer(r"protein", text, re.IGNORECASE)
        ]
        chosen = candidates[0]
        if protein_positions:
            chosen = min(
                candidates,
                key=lambda item: min(
                    abs(item.start() - position) for position in protein_positions
                ),
            )
        return f"{chosen.group(1).replace(',', '.')} {chosen.group(2)}"
    return _agent_dose(text, "Eylea")


def _lysate_control_arms(text: str) -> List[tuple]:
    """Return the prose lysate controls (``pVV023``/``pVV006`` + PPEP1)."""
    arms: List[tuple] = []
    seen: set = set()
    for match in _LYSATE_CONTROL_RE.finditer(text or ""):
        label = f"pVV{int(match.group(2)):03d}"
        if label in seen:
            continue
        seen.add(label)
        control = _LYSATE_CONTROL_TYPES.get(f"{int(match.group(2)):03d}", "negative control")
        arms.append(
            (
                [label, "lysate", control],
                {"treatment": label, "control_type": control},
            )
        )
    return arms


# ---------------------------------------------------------------------------
# Group-6 structured arm miners
# ---------------------------------------------------------------------------
#: ``<dose><unit> <excipient>`` pair (``10% PEG 4000``, ``0.5% hypromellose``).
_G6_DOSE_EXCIPIENT_RE = re.compile(
    r"(?P<dose>\d+(?:[.,]\d+)?)\s*(?P<unit>%|x)\s*"
    r"(?P<name>hypromellose|HPMC|MHPC|HMPC|methylcellulose|"
    r"PEG(?:\s*\d{3,4})?|hyaluronic\s+acid|HA|"
    r"collagen(?:\s+Type\s*2)?|BSA)(?![A-Za-z])",
    re.IGNORECASE,
)
#: ``<excipient> <dose><unit>`` pair (``BSA 1.62 x``, ``HA 8 x``).
_G6_EXCIPIENT_DOSE_RE = re.compile(
    r"(?P<name>hypromellose|HPMC|MHPC|HMPC|methylcellulose|"
    r"PEG(?:\s*\d{3,4})?|hyaluronic\s+acid|HA|"
    r"collagen(?:\s+Type\s*2)?|BSA)"
    r"\s*(?P<dose>\d+(?:[.,]\d+)?)\s*(?P<unit>%|x)(?![A-Za-z])",
    re.IGNORECASE,
)
#: ``<volume> ul <additive>`` in a "Final composition (per 1 ml)" recipe.
_RECIPE_VOLUME_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*ul\s*(BSA|collagen(?:\s+Type\s*2)?|"
    r"hyaluronic\s+acid|HA)(?![A-Za-z])",
    re.IGNORECASE,
)


def _g6_excipient_label(raw: str, grade: str = "") -> str:
    """Return the canonical S9 excipient label for a Group-6 arm.

    ``hypromellose`` keeps its supplier grade (``hypromellose (pharmacy)`` /
    ``hypromellose (Merck)``), ``PEG 4000`` / ``PEG 8000`` keep their numeric
    grade, and ``HA`` / ``Collagen Type 2`` / ``BSA`` use the formulation
    vocabulary spelled out in the record.
    """
    low = re.sub(r"\s+", " ", (raw or "").strip().lower())
    if low.startswith("peg"):
        num = re.search(r"\d{3,4}", low)
        return f"PEG {num.group(0)}" if num else "PEG"
    if low in ("hypromellose", "hpmc", "mhpc", "hmpc"):
        return f"hypromellose ({grade})" if grade else "hypromellose"
    if low.startswith("methylcellulose"):
        return "methylcellulose"
    if low.startswith("hyaluronic") or low == "ha":
        return "HA"
    if low.startswith("collagen"):
        return "Collagen Type 2"
    if low == "bsa":
        return "BSA"
    return (raw or "").strip()


def _g6_protein(text: str, title: str) -> str:
    """Return the construct under study for a Group-6 record."""
    proteins = [p for p in (_proteins(title) or _proteins(text)) if p.upper() != "YFP"]
    return proteins[0] if proteins else ""


def _g6_incubation(text: str) -> Dict[str, str]:
    """Return the record-level ``37 °C`` incubation of a Group-6 record."""
    factors: Dict[str, str] = {}
    if re.search(r"37\s*(?:°|º|˚)?\s*C(?![A-Za-z])", text or "", re.IGNORECASE):
        factors["incubation_temperature"] = "37°C"
    if re.search(
        r"\b(?:an?|one)\s+hour\b|\b1\s*(?:h|hour)\b", text or "", re.IGNORECASE
    ):
        factors["incubation_time"] = "1h"
    elif re.search(r"\b30\s*min", text or "", re.IGNORECASE):
        factors["incubation_time"] = "30min"
    return factors


def _g6_eylea_doses(text: str) -> List[str]:
    """Return the stated Eylea working-dose series (S2 dose-list expansion).

    The series is the line that says how the mixture is *diluted* to reach
    the working Eylea doses ("diluted … according to gain 4 uM Eylea, 2.25 uM
    Eylea, and 0.5 uM Eylea" / "dilutions in order to get 10uM, 4uM 2.25 uM
    and 0.5 uM Eylea"), never the stock/complex statement on the line above it
    (114768's "515 uM in complex with 343 uM Eylea … at 150 uM Eylea").
    """
    doses: List[str] = []
    for line in (text or "").splitlines():
        if not re.search(r"eylea", line, re.IGNORECASE):
            continue
        if not re.search(
            r"to\s+get|according\s+to\s+gain|dilutions?\s+in\s+order|"
            r"diluted\s+into\s+VH\s+buffer\s+according",
            line,
            re.IGNORECASE,
        ):
            continue
        for token in re.findall(
            r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)", line, re.IGNORECASE
        ):
            value = token.replace(",", ".")
            if value not in doses:
                doses.append(value)
        if len(doses) >= 2:
            return doses
    # Fallback: "N uM Eylea" tokens anywhere in the record.
    for match in re.finditer(
        r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s*(?:of\s+)?Eylea",
        text or "",
        re.IGNORECASE,
    ):
        value = match.group(1).replace(",", ".")
        if value not in doses:
            doses.append(value)
    return doses


def _group6_variant_arms(text: str, title: str) -> List[tuple]:
    """Numbered variant list × Eylea dose series × ±PPEP1 (113500/113820).

    ``4 different variants:`` (113500) / ``3 different variants:`` (113820)
    followed by ``1) protein +Eylea +-PPEP1`` … lines.  Defects S2-S4: the
    old prose miner produced three samples from the excipient tokens and
    stamped ``Eylea 4 uM`` / ``ohne PPEP1`` on all of them.  Each variant
    (plain additive-free arm first) is crossed with the stated Eylea doses and
    the ±PPEP1 axis, so 113500 → 4×3×2 = 24 and 113820 → 3×3×2 = 18.
    """
    if not re.search(r"\d+\s+different\s+variants\s*:", text or "", re.IGNORECASE):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    doses = _g6_eylea_doses(text)
    if not doses:
        return []
    variants: List[tuple] = []
    for match in re.finditer(r"(?m)^\s*(\d)\)\s*(.+?)\s*$", text or ""):
        body = match.group(2)
        if "ppep1" not in body.lower():
            continue
        label = dose = ""
        dm = _G6_DOSE_EXCIPIENT_RE.search(body)
        if dm:
            dose = f"{dm.group('dose').replace(',', '.')}{dm.group('unit')}"
            grade_match = re.search(
                r"(?<![A-Za-z])(pharmacy|pharma|Merck|Culminal)(?![A-Za-z])",
                body,
                re.IGNORECASE,
            )
            grade = _grade_canon(grade_match.group(1)) if grade_match else ""
            label = _g6_excipient_label(dm.group("name"), grade)
        variants.append((label, dose))
    if not variants:
        return []
    incubation = _g6_incubation(text)
    arms: List[tuple] = []
    for label, dose in variants:
        for eylea in doses:
            for sign in ("+", "-"):
                factors: Dict[str, Any] = {
                    "treatment": protein,
                    "eylea_concentration": f"{eylea}um",
                    "modifier": "PPEP1 present" if sign == "+" else "ohne PPEP1",
                }
                factors.update(incubation)
                if label:
                    factors["excipient"] = label
                    factors["excipient_concentration"] = dose
                parts = [
                    protein,
                    f"Eylea {eylea} uM",
                    f"{sign} PPEP1",
                    label,
                    dose,
                ]
                arms.append((parts, factors))
    return arms


def _group6_eylea_series_arms(text: str, title: str) -> List[tuple]:
    """pVV022 ±PPEP1 × Eylea series + HPMC-free / high-conc / YFP (114768).

    Defect S1: the record has no parsed conditions.  The core set is
    ±PPEP1 × 10/4/2.25/0.5 µM Eylea (8 samples); the record also documents an
    HPMC-free arm, a higher-concentrated variant and a YFP control series,
    which are emitted as their own arms rather than dropped.
    """
    if not re.search(
        r"variants?\s+with\s+PPEP1\s+and\s+without", text or "", re.IGNORECASE
    ):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    doses = _g6_eylea_doses(text)
    if not doses:
        return []
    incubation = _g6_incubation(text)
    complex_dose = ""
    match = re.search(
        r"analy[sz]ed?\s+at\s+(\d+(?:[.,]\d+)?)\s*(?:uM|µM)",
        text or "",
        re.IGNORECASE,
    )
    if match:
        complex_dose = f"{match.group(1).replace(',', '.')}um"
    hpmc = bool(re.search(r"hypromellose|HPMC", text or "", re.IGNORECASE))
    arms: List[tuple] = []
    for eylea in doses:
        for sign in ("+", "-"):
            factors: Dict[str, Any] = {
                "treatment": protein,
                "eylea_concentration": f"{eylea}um",
                "modifier": "PPEP1 present" if sign == "+" else "ohne PPEP1",
            }
            if complex_dose:
                factors["protein_concentration"] = complex_dose
            if hpmc:
                factors["excipient"] = "hypromellose (pharmacy)"
            factors.update(incubation)
            arms.append(
                (
                    [protein, f"Eylea {eylea} uM", f"{sign} PPEP1"],
                    factors,
                )
            )
    # Documented additive-free / HPMC-free arm.
    free: Dict[str, Any] = {
        "treatment": protein,
        "modifier": ["ohne HPMC", "Eylea present"],
    }
    if complex_dose:
        free["protein_concentration"] = complex_dose
    free.update(incubation)
    arms.append(([protein, "without HPMC"], free))
    # Documented higher-concentrated variant (the stated stock complex).
    high_dose = ""
    match = re.search(
        r"pVV\d+\s+(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s+in\s+complex",
        text or "",
        re.IGNORECASE,
    )
    if match:
        high_dose = f"{match.group(1).replace(',', '.')}um"
    high: Dict[str, Any] = {
        "treatment": protein,
        "modifier": ["higher concentrated", "Eylea present"],
        "eylea_concentration": f"{doses[0]}um",
    }
    if high_dose:
        high["protein_concentration"] = high_dose
    high.update(incubation)
    arms.append(([protein, "higher concentrated variant"], high))
    # YFP control series (same Eylea dose list, PPEP1-free specificity control).
    for eylea in doses:
        arm: Dict[str, Any] = {
            "treatment": "YFP",
            "control_type": "negative control",
            "modifier": "ohne PPEP1",
            "eylea_concentration": f"{eylea}um",
        }
        arm.update(incubation)
        arms.append((["YFP", f"Eylea {eylea} uM", "- PPEP1"], arm))
    return arms


def _group6_additive_dose_arms(text: str, title: str) -> List[tuple]:
    """S5.3 additive mix with the stated post-additive doses (119100, S1)."""
    if not re.search(r"after\s+additives?", text or "", re.IGNORECASE):
        return []
    if not re.search(r"S5\.3", text or "", re.IGNORECASE):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    protein_dose = eylea_dose = ""
    for line in (text or "").splitlines():
        if not re.search(r"after\s+additives?", line, re.IGNORECASE):
            continue
        pm = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)", line, re.IGNORECASE)
        em = re.search(
            r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s*Eylea", line, re.IGNORECASE
        )
        if pm:
            protein_dose = f"{pm.group(1).replace(',', '.')}um"
        if em:
            eylea_dose = f"{em.group(1).replace(',', '.')}um"
        break
    factors: Dict[str, Any] = {
        "treatment": protein,
        "modifier": "S5.3 additives",
    }
    if protein_dose:
        factors["protein_concentration"] = protein_dose
    if eylea_dose:
        factors["eylea_concentration"] = eylea_dose
    factors.update(_g6_incubation(text))
    return [([protein, "Eylea", "S5.3 additives"], factors)]


def _group6_samples_tested_arms(text: str, title: str) -> List[tuple]:
    """``7 samples were tested`` → one arm per composition (114797, S1)."""
    match = re.search(r"(\d+)\s+samples?\s+were\s+tested", text or "", re.IGNORECASE)
    if not match:
        return []
    count = int(match.group(1))
    if count < 1 or count > 96:
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    dilutions = _dilutions(text)
    incubation = _g6_incubation(text)
    arms: List[tuple] = []
    for index in range(1, count + 1):
        factors: Dict[str, Any] = {
            "treatment": protein,
            "modifier": "Eylea present",
        }
        if dilutions:
            factors["dilution_ratio"] = dilutions[0]
        factors.update(incubation)
        arms.append(([f"S{index}", protein, "Eylea"], factors))
    return arms


def _group6_s5_optimisation_arms(text: str, title: str) -> List[tuple]:
    """Repeat/optimise S5 with the recipe's additive concentrations (114959)."""
    if not (
        re.search(r"repeat\s+and\s+optimi[sz]ed\s+the\s+S5", text or "", re.IGNORECASE)
        or re.search(r"tuning\s+of\s+S5|fine\s+tuning\s+S5", text or "", re.IGNORECASE)
    ):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    incubation = _g6_incubation(text)
    arms: List[tuple] = [
        (
            [protein, "S5 repeat", "Eylea"],
            dict({"treatment": protein, "modifier": "Eylea present"}, **incubation),
        )
    ]
    # The "Final composition (per 1 ml)" recipe states the additive volumes:
    # 90 ul BSA, 65 ul collagen, 18 ul HA per ml -> 9 %, 6.5 %, 1.8 % v/v.
    for match in _RECIPE_VOLUME_RE.finditer(text or ""):
        volume = float(match.group(1).replace(",", "."))
        label = _g6_excipient_label(match.group(2))
        dose = f"{volume / 10:g}%"
        factors: Dict[str, Any] = {
            "treatment": protein,
            "modifier": "Eylea present",
            "excipient": label,
            "excipient_concentration": dose,
        }
        factors.update(incubation)
        arms.append(([protein, f"{label} {dose}", "Eylea"], factors))
    return arms if len(arms) > 1 else []


def _group6_timepoint_arms(text: str, title: str) -> List[tuple]:
    """S5.3 repeat + YFP control read at 1 h and 2 h (117661, S1/S7)."""
    if not re.search(r"repeat\s+S5\.3\s+again", text or "", re.IGNORECASE):
        return []
    if not re.search(r"1\s*hour\s+and\s+2\s*hours", text or "", re.IGNORECASE):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    arms: List[tuple] = []
    for timepoint in ("1h", "2h"):
        factors: Dict[str, Any] = {
            "treatment": protein,
            "modifier": "Eylea present",
            "incubation_temperature": "37°C",
            "incubation_time": timepoint,
        }
        arms.append(([protein, "S5.3 repeat", timepoint], factors))
        control: Dict[str, Any] = {
            "treatment": "YFP",
            "control_type": "negative control",
            "modifier": "ohne PPEP1",
            "incubation_temperature": "37°C",
            "incubation_time": timepoint,
        }
        arms.append((["YFP", "control with additives", timepoint], control))
    return arms


def _group6_ppepex_absence_arms(text: str, title: str) -> List[tuple]:
    """±PPEP1 with a record-wide ``ohne BSA`` absence (115076/117905, S4/S5)."""
    if not re.search(
        r"with\s+(?:and|or)\s+without\s+PPEP1", text or "", re.IGNORECASE
    ):
        return []
    if not re.search(
        r"without\s+(?:addition\s+of\s+)?BSA", text or "", re.IGNORECASE
    ):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []
    incubation = _g6_incubation(text)
    arms: List[tuple] = []
    for sign in ("+", "-"):
        modifiers = ["PPEP1 present" if sign == "+" else "ohne PPEP1", "ohne BSA"]
        factors: Dict[str, Any] = {
            "treatment": [protein, "Eylea"],
            "modifier": modifiers,
        }
        factors.update(incubation)
        arms.append(([protein, f"{sign} PPEP1", "Eylea", "ohne BSA"], factors))
    return arms


def _group6_condition_matrix_arms(text: str, title: str) -> List[tuple]:
    """``Condition A: … Condition D: …`` matrix (121735, S6)."""
    if not re.search(r"(?im)^\s*condition\s+A\s*:", text or ""):
        return []
    protein = _g6_protein(text, title)
    if not protein:
        return []

    def _dose(pattern: str) -> str:
        match = re.search(pattern, text or "", re.IGNORECASE)
        return f"{match.group(1).replace(',', '.')}um" if match else ""

    protein_dose = _dose(r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s*pVV\d+")
    eylea_dose = _dose(r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s*Eylea")
    ppep1_dose = _dose(r"(\d+(?:[.,]\d+)?)\s*(?:uM|µM)\s*PPEP1")
    dilutions = _dilutions(text)
    arms: List[tuple] = []
    for match in re.finditer(
        r"(?im)^\s*condition\s+([A-D])\s*:\s*(.+?)\s*$", text or ""
    ):
        letter, body = match.group(1), match.group(2)
        excipients: List[str] = []
        for pair in _G6_EXCIPIENT_DOSE_RE.finditer(body):
            label = _g6_excipient_label(pair.group("name"))
            excipients.append(
                f"{label} {pair.group('dose').replace(',', '.')}{pair.group('unit')}"
            )
        factors: Dict[str, Any] = {
            "treatment": protein,
            "incubation_temperature": "37°C",
            "incubation_time": ["30min", "1h"],
        }
        if protein_dose:
            factors["protein_concentration"] = protein_dose
        if eylea_dose:
            factors["eylea_concentration"] = eylea_dose
        if ppep1_dose:
            factors["ppep1_concentration"] = ppep1_dose
        if excipients:
            factors["excipient"] = excipients
        if dilutions:
            factors["dilution_ratio"] = dilutions[0]
        arms.append(([f"Condition {letter}", body], factors))
    return arms


def _prose_conditions(
    text: str,
    title: str = "",
    dropped: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    """Synthesise conditions from a prose ELN record (no plate map).

    Recognised prose formats (the pilot defect set S3):

    * flag lines ``+MHPC/ +PPEP1`` × dilution series (82064),
    * excipient dose series × dilution series (112858: 3 × 3),
    * HPMC/MHPC dose series (81930) and hypromellose dose series × 4
      dilutions (113338: 3 × 4, plus the PEG follow-up),
    * ±PPEP1 × temperature axis + control (95587),
    * multi-protein formulation records (120220).

    Returns an empty list when no such axis is present, so a note-only
    record never fabricates conditions.
    """
    # The ELN title is the authoritative protein declaration ("pVV018 and
    # pVV022 + 5% PEG", "Lysate 023 and 006"); prose mentions of prior work
    # ("previous results … pVV024") must not become formulations.
    proteins = _proteins(title) or _proteins(text)
    proteins_main = [p for p in proteins if p.upper() != "YFP"] or proteins
    doses = _excipient_doses(text)
    dilutions = _dilutions(text)
    flags = [
        (m.group("mhpc"), m.group("ppep1")) for m in _FLAG_LINE_RE.finditer(text or "")
    ]
    temps = _temperatures(text)
    conditions: List[Dict[str, str]] = []

    def _add(
        parts: List[str],
        factors: Dict[str, Any],
        authoritative: bool = False,
        series: str = "",
    ) -> None:
        body = " ".join(part for part in parts if part)
        if not body.strip():
            return
        condition: Dict[str, Any] = {
            "label": f"condition {len(conditions) + 1}",
            "text": body.strip(),
            "factors": factors,
        }
        if authoritative:
            # The structured factors are the ground truth for this arm: the
            # generator must not re-derive (and collapse) them from the text
            # (Group-6 defects S1-S6).  Only the structured miners set this.
            condition["authoritative"] = True
        if series:
            # Group-7 defect S4: the series tag lets the generator route the
            # record's imaging deck to the series assay (``frap``) without
            # guessing from the prose.
            condition["series"] = series
        conditions.append(condition)

    # Construct-range list ("40, 41-46" / "47, 48-53", 24291): expand to one
    # condition per construct instead of fabricating samples from the two
    # ``pVV`` tokens that happen to appear in the narrative.
    ranges = _construct_ranges(text)
    if len(ranges) > 1:
        for label in ranges:
            _add([label], {"treatment": label})
        return conditions

    # Group-6 structured arms (defects S1-S6): a numbered variant list, a
    # ``Condition A-D`` matrix, an ``N samples were tested`` count, an S5
    # optimisation, a 1 h/2 h time-point series, a ±PPEP1 + ``ohne BSA``
    # absence pair, or the 114768 Eylea series.  These carry explicit
    # ``factors`` (authoritative=True) so the multi-agent doses survive the
    # rule engine's last-value-wins collapse.
    for miner in (
        _group6_condition_matrix_arms,
        _group6_additive_dose_arms,
        _group6_samples_tested_arms,
        _group6_s5_optimisation_arms,
        _group6_timepoint_arms,
        _group6_ppepex_absence_arms,
        _group6_variant_arms,
        _group6_eylea_series_arms,
    ):
        structured = miner(text, title)
        if structured:
            for parts, factors in structured:
                _add(parts, factors, authoritative=True)
            return conditions

    # Group-7 FRAP/condensate PEG series (120155/120317/120376/122150):
    # protein × working dose × PEG dose × ±PPEP1.  Runs before the legacy
    # dilution/prose branches because the record's PEG-dose and ±PPEP1 axes
    # are the whole design, and before the stock-only fallback (defect S1).
    frap_arms = _group7_frap_arms(text, title, proteins_main)
    if frap_arms:
        for parts, factors in frap_arms:
            _add(parts, factors, authoritative=True, series="frap")
        return conditions

    protein = proteins_main[0] if proteins_main else ""
    lysate_controls = _lysate_control_arms(text)

    # Sentence-initial measured-concentration arms (87241): one arm per
    # "350 uM was measured …" line, honouring "only PPEP1", "Eylea was not
    # added", "but not with Hypromellose" and "with or without Hypromellose
    # 0.35%" (the last one is two arms), crossed with the record's dilution
    # list.
    sentence_arms = _sentence_measurement_arms(text, protein, dilutions, dropped)
    if sentence_arms:
        for parts, factors in sentence_arms:
            _add(parts, factors)
        for parts, factors in lysate_controls:
            _add(parts, factors)
        return conditions

    # Numbered arm list (99763): "1) pVV019 350 uM + 78 uM Eylea + 18 uM
    # PPEP1 + 0.5% hypromellose pharmacy" … "4) … (no Eylea …)" × the
    # record-level dilution list.
    number_arms = _numbered_arm_conditions(text, protein, dilutions, dropped)
    if number_arms:
        for parts, factors in number_arms:
            _add(parts, factors)
        for parts, factors in lysate_controls:
            _add(parts, factors)
        return conditions

    # Dose-qualified excipient variants × dilutions (112905): a constant
    # protein/Eylea dose with ``5% PEG 8000 … 0.5% hypromellose``.
    variant_arms = _excipient_variant_arms(text, protein, dilutions)
    if variant_arms:
        for parts, factors in variant_arms:
            _add(parts, factors)
        for parts, factors in lysate_controls:
            _add(parts, factors)
        return conditions

    # Protein concentration series × dilution series (36961: "(20uM, 4uM and
    # 1uM)" × "1:5, 1:10, 1:20, 1:80").  This record has no plate map and no
    # excipient dose axis, so without this branch the document-level text
    # cross-product fabricates samples from the buffer recipe (Group-3 defect
    # S2: 28 samples instead of the true 12 tuples).  Group-5: the arms now
    # also carry the recorded excipient dose/grade, the agent presence
    # markers and the prose lysate controls (44622).
    dose_series = _protein_dose_series(text)
    if len(dose_series) > 1 and len(dilutions) > 1 and len(proteins_main) == 1:
        for parts, factors in _protein_dose_arm_set(
            text, proteins_main, dose_series, dilutions
        ):
            _add(parts, factors)
        for parts, factors in lysate_controls:
            _add(parts, factors)
        return conditions

    # Protein-list × working-concentration-list × dilution-list (37251,
    # 38317, 44622, 89436).  Only the *working* concentrations are arms: the
    # stock declarations ("Purified 100 uM pVV022", "38 uM pVV021") and the
    # YFP calibration curve are excluded, and values the record explicitly
    # calls too small (89436's 0.5 uM) are dropped.
    working_doses = _working_protein_doses(text)
    if working_doses and len(dilutions) > 1 and (
        len(proteins_main) > 1 or len(working_doses) > 1
    ):
        for parts, factors in _protein_dose_arm_set(
            text, proteins_main, working_doses, dilutions
        ):
            _add(parts, factors)
        for parts, factors in lysate_controls:
            _add(parts, factors)
        return conditions

    # Series records: a bare protein-dose axis (88771/81048/79633), an
    # interleaved time × temperature axis (112734) or a multi-round excipient
    # screen (87111).  Group-4 defect S2: the legacy branches around this one
    # require a multi-dilution axis or ≥2 excipient doses and silently
    # produced zero conditions for these records.  The series miner handles
    # them sentence-by-sentence, so each stated sub-experiment becomes its own
    # arm; it runs after the protein-dose × dilution branch so 36961 keeps its
    # 12 dilution tuples.
    series = _prose_series_arms(text, title, proteins)
    if series:
        for parts, factors in series:
            _add(parts, factors)
        return conditions

    if flags:
        prots = proteins or [""]
        dil_axis: List[str] = dilutions if len(dilutions) > 1 else [""]
        for mhpc_sign, ppep_sign in flags:
            for dilution in dil_axis:
                for protein in prots:
                    parts = [
                        protein,
                        "MHPC" if mhpc_sign == "+" else "-MHPC",
                        "PPEP1" if ppep_sign == "+" else "-PPEP1",
                        dilution,
                    ]
                    factors = {"treatment": protein} if protein else {}
                    if dilution:
                        factors["dilution_ratio"] = dilution
                    _add(parts, factors)
        if conditions:
            return conditions

    if len(doses) > 1 and len(dilutions) > 1:
        protein = proteins_main[0] if proteins_main else ""
        for name, dose in doses:
            for dilution in dilutions:
                _add(
                    [protein, f"{name} {dose}", dilution],
                    {"treatment": protein, "excipient": name},
                )
        conditions.extend(_peg_followup_conditions(text))
        return conditions

    # Multi-protein formulations whose only doses are the PEG stock (120220).
    # Group-7 defect S2: the stock percentage is now excluded, so a record
    # that names its PEG dose only in the title ("… + 5% PEG for frap") is
    # still this branch — the title dose is the working dose, never the stock.
    title_peg = next((tok for tok in _percent_tokens(title) if tok), "")
    if (
        len(proteins) > 1
        and all(name == "PEG" for name, _dose in doses)
        and (title_peg or doses)
    ):
        for protein in proteins:
            concentration = _protein_dose(text, protein)
            # Group-7 defect S2: the record only states PPEP1 *presence*
            # ("Everything was in presence of PPEP1"); the 54 µM value in the
            # ``Concentrations`` reagent block is the stock, never an arm dose.
            ppep1_parts = "PPEP1 present" if "ppep1" in _agent_mentions(text) else ""
            peg = title_peg or (
                "5%" if any(dose == "5%" for _n, dose in doses) else doses[0][1]
            )
            parts = [
                concentration or protein,
                ppep1_parts,
                peg + " PEG",
            ]
            _add([p for p in parts if p], {"treatment": protein})
        return conditions

    if len(doses) > 1:
        protein = proteins_main[0] if proteins_main else ""
        # A single stated dilution ("diluted into vitreous humor buffer in
        # 1:1 ratio", 81930) applies to the whole dose series; keep it in the
        # arm text so the per-arm derivation still records it.
        single_dilution = dilutions[0] if len(dilutions) == 1 else ""
        for name, dose in doses:
            _add(
                [protein, f"{name} {dose}", single_dilution],
                {"treatment": protein, "excipient": name},
            )
        conditions.extend(_peg_followup_conditions(text))
        return conditions

    if _PPEP1_AXIS_RE.search(text or "") and temps:
        protein = proteins_main[0] if proteins_main else ""
        for sign in ("+", "-"):
            for temp in temps:
                temp_label = temp if temp.upper() == "RT" else f"{temp}°C"
                _add(
                    [protein, f"{sign} PPEP1", temp_label, "cleavage lysis"],
                    {"treatment": protein, "incubation_temperature": temp_label},
                )
        # A construct named as the control is its own sample.
        control = next(
            (p for p in proteins if p.endswith("006")), None
        )
        if control:
            _add([control, "control", "cleavage lysis"], {"treatment": control})
        return conditions

    if len(proteins) > 1:
        for protein in proteins:
            _add([protein], {"treatment": protein})
        return conditions

    return conditions


def _protein_dose(text: str, protein: str) -> str:
    """Return the documented working concentration text for *protein*."""
    label = re.escape(protein)
    # "pVV022 541 uM = use 100 uM stock solution" -> 100 uM (working dose).
    working = re.search(
        label + r"[^\n]{0,80}?use[ \t]+(\d+(?:[.,]\d+)?)[ \t]*(uM|mM|µM)",
        text or "",
        re.IGNORECASE,
    )
    if working:
        return f"{protein} {working.group(1).replace(',', '.')} {working.group(2)}"
    explicit = re.search(
        label + r"[^\n]{0,40}?(\d+(?:[.,]\d+)?)[ \t]*(uM|mM|µM)",
        text or "",
        re.IGNORECASE,
    )
    if explicit:
        return f"{protein} {explicit.group(1).replace(',', '.')} {explicit.group(2)}"
    return protein


def _agent_dose(text: str, agent: str) -> str:
    """Return the documented dose of *agent* (e.g. PPEP1 54 uM).

    Group-5: the Eylea HD records write the dose *before* the agent
    (``320 uM Eylea``, 112905), so Eylea also accepts the reverse order.
    The forward order stays authoritative.

    Group-7 defect S2: the ``Concentrations`` block is a reagent table
    (``PPEP1 = 54 uM = 1.3 mg/ml (stock solution 0.13 mg/ml)``).  A line
    that also states a ``mg/ml`` stock conversion is starting material, so
    its µM value is never an arm dose — the dose must come from the arms
    (or a ``use <N> uM stock`` working statement, handled by
    :func:`_protein_dose`).
    """
    for sentence in re.split(r"\n+|(?<=[;])\s+", text or ""):
        if not sentence.strip():
            continue
        if re.search(r"mg/ml", sentence, re.IGNORECASE):
            continue
        match = re.search(
            re.escape(agent)
            + r"[^\n\d]{0,40}?(\d+(?:[.,]\d+)?)[ \t]*(uM|mM|µg/ml|ug/ml|%)",
            sentence,
            re.IGNORECASE,
        )
        if match:
            return f"{match.group(1).replace(',', '.')} {match.group(2)}"
    if agent.lower() in ("eylea", "aflibercept"):
        for sentence in re.split(r"\n+|(?<=[;])\s+", text or ""):
            if re.search(r"mg/ml", sentence, re.IGNORECASE):
                continue
            reverse = re.search(
                r"(\d+(?:[.,]\d+)?)[ \t]*(uM|mM)[ \t]*(?:Eylea|aflibercept)(?![A-Za-z])",
                sentence,
                re.IGNORECASE,
            )
            if reverse:
                return f"{reverse.group(1).replace(',', '.')} {reverse.group(2)}"
    return ""


def _peg_followup_conditions(text: str) -> List[Dict[str, str]]:
    """Return the PEG follow-up dose series (113338: 10%, 5%, 2.5%)."""
    match = re.search(r"PEG[\s\S]{0,200}?\(([^)]*%[^)]*)\)", text or "", re.IGNORECASE)
    if not match:
        return []
    conditions: List[Dict[str, str]] = []
    proteins = [p for p in _proteins(text) if p.upper() != "YFP"]
    protein = proteins[0] if proteins else ""
    for token in _percent_tokens(match.group(1)):
        conditions.append(
            {
                "label": f"condition {len(conditions) + 1}",
                "text": " ".join(p for p in [protein, f"PEG {token}"] if p),
                "factors": {"treatment": protein, "excipient": "PEG"},
            }
        )
    return conditions


def slugify(text: str, max_length: int = 70) -> str:
    """Return a filesystem-safe slug for *text*.

    Whitespace and punctuation collapse to ``_``; the result is truncated to
    *max_length* characters (Windows path budget — plan risk R13).
    """
    slug = _SLUG_BAD_RE.sub("_", (text or "").strip())
    slug = re.sub(r"_+", "_", slug).strip("._-")
    return slug[:max_length].rstrip("._-") or "record"


def folder_name_for(doc_id: str, slug: str) -> str:
    """Return the materialized folder name ``INM<docId>_<slug>``."""
    return f"INM{doc_id}_{slug}"


# ---------------------------------------------------------------------------
# Parser discovery
# ---------------------------------------------------------------------------


def _candidate_parser_paths() -> List[Path]:
    """Return candidate paths of the profile's ``lab_book_xml_parser.py``."""
    candidates: List[Path] = []
    repo_root = Path(__file__).resolve().parent.parent.parent
    env_profile = os.environ.get("ISA_STEWARD_PROFILE", "")
    if env_profile:
        candidates.append(Path(env_profile) / "scripts" / "lab_book_xml_parser.py")
    candidates.extend(
        sorted(repo_root.glob("*-profile/scripts/lab_book_xml_parser.py"))
    )
    try:  # The active profile may live outside the repo root.
        from utils.config_loader import get_profile

        candidates.append(
            Path(get_profile().get_profile_root()) / "scripts" / "lab_book_xml_parser.py"
        )
    except Exception:  # pragma: no cover - defensive
        pass
    return candidates


def load_parser_module():
    """Import the profile's :mod:`lab_book_xml_parser` module.

    Resolution order: an already-importable module, the ``ISA_STEWARD_PROFILE``
    scripts directory, ``*-profile/scripts`` under the repo root, then the
    active profile root.  Raises :class:`ImportError` when none is found.
    """
    try:
        import lab_book_xml_parser as module  # type: ignore

        return module
    except ImportError:
        pass

    for path in _candidate_parser_paths():
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location("lab_book_xml_parser", path)
        if spec is None or spec.loader is None:  # pragma: no cover - defensive
            continue
        module = importlib.util.module_from_spec(spec)
        # dataclasses resolves the defining module through ``sys.modules``;
        # register it *before* executing the module body.
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    raise ImportError(
        "lab_book_xml_parser not found (expected <profile>/scripts/lab_book_xml_parser.py)"
    )


# ---------------------------------------------------------------------------
# Condition extraction
# ---------------------------------------------------------------------------


def extract_conditions(
    raw_html: str,
    title: str = "",
    attachment_names: Optional[Sequence[str]] = None,
    dropped: Optional[List[Dict[str, str]]] = None,
) -> List[Dict[str, str]]:
    """Extract condition lines from an ELN record's HTML ``fieldData``.

    A record can carry:

    * a **plate map** — ``well (index) condition`` paragraphs
      (``E4 (1) pVV024 40 uM + 32 uM Eylea + 2 uM PPEP1 + 10% gly``), or the
      reverse ``index (well)`` variant.  These are returned verbatim (the
      21713/24105/34260 pilot well maps must not be re-derived);
    * **prose conditions** — dose series, ``+MHPC/-PPEP1`` flag lines,
      dilution series, ±PPEP1/temperature axes, construct-range lists and
      multi-protein records.  These are synthesised into one condition per
      axis tuple (:func:`_prose_conditions`).

    *attachment_names* (the sidecar's attachment display names/file names)
    are removed before scanning: an attachment title like
    ``…_pVV019_…_YFP_….xlsx`` must never be mined as a protein/condition
    (Group-2 defect 2 — fabricated ``YFP`` samples).

    When a plate map is *detected* but yields no parsable line, a single
    documentation placeholder is returned instead of falling through to
    prose protein-name mining, which would fabricate pseudo-conditions.

    Negative placeholders (``-none too less sample``,
    ``… (not enough sample)``) are never samples.  Returns an empty list for a
    note-only record with no recognisable axes.

    *dropped* (when given) collects every plate-map hint line that could not
    be decoded, so the caller can write them into the sidecar and log a
    WARNING instead of silently losing conditions (Group-3 defect S4).
    """
    if not raw_html:
        return []
    strip_html = load_parser_module().strip_html
    text = strip_html(raw_html)
    if attachment_names:
        names: set = set()
        for name in attachment_names:
            name = str(name or "").strip()
            if not name:
                continue
            names.add(name)
            stem = Path(name).stem
            if stem:
                names.add(stem)
        kept: List[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped and (stripped in names or Path(stripped).stem in names):
                continue
            kept.append(line)
        text = "\n".join(kept)
    dropped_lines: List[Dict[str, str]] = dropped if dropped is not None else []
    well_conditions = _well_conditions(text, dropped_lines)
    if well_conditions:
        return well_conditions
    if _MAP_HINT_RE.search(text):
        # A well map is present but unparsable: document it, never invent
        # protein samples from the surrounding prose.
        return [
            {
                "label": "condition 1",
                "text": "unparsable plate map — no condition decoded",
                "factors": {},
                "unparsable": True,
            }
        ]
    return _prose_conditions(text, title, dropped_lines)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ElnDocument:
    """One ELN record (a ``doc_*`` folder) prepared for staging."""

    doc_id: str
    title: str
    slug: str
    author: str
    creation_date: str
    last_modified_date: str
    folder_id: str
    folder_name: str
    plain_text: str
    raw_html: str
    conditions: List[Dict[str, str]] = field(default_factory=list)
    conditions_dropped: List[Dict[str, str]] = field(default_factory=list)
    images: List[Dict[str, Any]] = field(default_factory=list)
    attachment_records: List[Dict[str, Any]] = field(default_factory=list)
    missing_binaries: List[str] = field(default_factory=list)
    source_xml_path: Optional[Path] = None
    source_folder: Optional[Path] = None

    @property
    def study_id(self) -> str:
        """Return the deterministic study id ``study_INM<docId>``."""
        return f"study_INM{self.doc_id}"

    @property
    def staging_name(self) -> str:
        """Return the materialized folder name ``INM<docId>_<slug>``."""
        return folder_name_for(self.doc_id, self.slug)

    @property
    def is_empty(self) -> bool:
        """Whether the record carries no narrative, attachments or images."""
        return not (self.plain_text.strip() or self.attachment_records or self.images)

    def sidecar(self) -> Dict[str, Any]:
        """Return the ``.eln.json`` sidecar payload."""
        record_name = (
            self.source_xml_path.name if self.source_xml_path is not None else ""
        )
        return {
            "schema": SIDECAR_SCHEMA,
            "docId": self.doc_id,
            "studyId": self.study_id,
            "title": self.title,
            "slug": self.slug,
            "folder": self.staging_name,
            "author": self.author,
            "creationDate": self.creation_date,
            "lastModifiedDate": self.last_modified_date,
            "folderId": self.folder_id,
            "folderName": self.folder_name,
            "plain_text": self.plain_text,
            "conditions": list(self.conditions),
            "conditions_dropped": list(self.conditions_dropped),
            "images": list(self.images),
            "attachment_records": list(self.attachment_records),
            "missing_binaries": list(self.missing_binaries),
            "record_xml": str(self.source_xml_path) if self.source_xml_path else "",
            "record_name": record_name,
            "status": "empty" if self.is_empty else "ok",
        }


@dataclass
class ElnArchive:
    """A loaded ResearchSpace export."""

    root: Path
    documents: List[ElnDocument] = field(default_factory=list)

    def by_id(self, doc_id: str) -> Optional[ElnDocument]:
        """Return the document with *doc_id*, or ``None``."""
        for doc in self.documents:
            if doc.doc_id == str(doc_id):
                return doc
        return None

    def inventory(self) -> Dict[str, Any]:
        """Return per-document classification counts for a dry run."""
        total = len(self.documents)
        with_conditions = sum(1 for d in self.documents if d.conditions)
        condition_lines = sum(len(d.conditions) for d in self.documents)
        conditions_dropped = sum(len(d.conditions_dropped) for d in self.documents)
        attachments = sum(len(d.attachment_records) for d in self.documents)
        missing = sum(len(d.missing_binaries) for d in self.documents)
        images_present = sum(
            1 for d in self.documents for img in d.images if img.get("present")
        )
        empty = [d.doc_id for d in self.documents if d.is_empty]
        return {
            "total_documents": total,
            "with_conditions": with_conditions,
            "condition_lines": condition_lines,
            "conditions_dropped": conditions_dropped,
            "documents_with_attachments": sum(
                1 for d in self.documents if d.attachment_records
            ),
            "attachment_records": attachments,
            "attachment_binaries_present": sum(
                1 for d in self.documents for rec in d.attachment_records if rec.get("present")
            ),
            "missing_binaries": missing,
            "images_present": images_present,
            "empty_documents": empty,
        }

    def index(self) -> Dict[str, Any]:
        """Return the frozen archive index (document map + counts)."""
        documents: List[Dict[str, Any]] = []
        for doc in sorted(self.documents, key=lambda d: d.doc_id):
            documents.append(
                {
                    "docId": doc.doc_id,
                    "studyId": doc.study_id,
                    "folder": doc.staging_name,
                    "title": doc.title,
                    "creationDate": doc.creation_date,
                    "lastModifiedDate": doc.last_modified_date,
                    "author": doc.author,
                    "conditions": len(doc.conditions),
                    "conditions_dropped": len(doc.conditions_dropped),
                    "attachments": len(doc.attachment_records),
                    "missing_binaries": list(doc.missing_binaries),
                    "images": [img.get("fileName", "") for img in doc.images],
                    "status": "empty" if doc.is_empty else "ok",
                }
            )
        return {
            "schema": INDEX_SCHEMA,
            "archive": str(self.root),
            "generated": datetime.now(timezone.utc).isoformat(),
            "counts": self.inventory(),
            "documents": documents,
        }


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _attachment_record(att, source_folder: Optional[Path]) -> Dict[str, Any]:
    """Convert a parser attachment dataclass to a sidecar record dict.

    ``present`` records whether the attachment binary exists in the export.
    The ledger is authoritative either way: documents whose binary is absent
    (the common ResearchSpace export case) list the file name in
    ``missing_binaries``; present binaries are still not imported as payload
    or ``dataFiles`` (the pilot payload contract is inline images only).
    """
    file_name = getattr(att, "file_name", "")
    present = bool(source_folder and file_name and (source_folder / file_name).is_file())
    return {
        "id": getattr(att, "id", ""),
        "fileName": file_name,
        "name": getattr(att, "display_name", ""),
        "contentType": getattr(att, "content_type", ""),
        "extension": getattr(att, "extension", ""),
        "creationDate": getattr(att, "creation_date", ""),
        "modificationDate": getattr(att, "modification_date", ""),
        "createdBy": getattr(att, "created_by", ""),
        "present": present,
        # Ledger flag: the binary is copied into staging (and later into the
        # study's ``eln/attachments/``) only when present in the export.
        "copied": present,
    }


def _image_record(img, source_folder: Optional[Path]) -> Dict[str, Any]:
    """Convert a parser image dataclass to a sidecar record dict."""
    file_name = getattr(img, "file_name", "")
    present = bool(source_folder and file_name and (source_folder / file_name).is_file())
    return {
        "id": getattr(img, "id", ""),
        "fileName": file_name,
        "name": getattr(img, "display_name", ""),
        "contentType": getattr(img, "content_type", ""),
        "extension": getattr(img, "extension", ""),
        "creationDate": getattr(img, "creation_date", ""),
        "createdBy": getattr(img, "created_by", ""),
        "present": present,
    }


def _slug_from_folder(folder: Optional[Path], doc_id: str, title: str) -> str:
    """Derive the slug from the ``doc_<slug>-<docId>`` folder, else the title."""
    if folder is not None:
        match = _DOC_FOLDER_RE.match(folder.name)
        if match and match.group("doc_id") == str(doc_id):
            return match.group("slug")[:70].rstrip("._-") or "record"
    return slugify(title)


def load_archive(archive_root: "str | Path") -> ElnArchive:
    """Load every ``doc_*.xml`` record from *archive_root*.

    Uses the profile's :class:`LabBookXMLParser` for the XML structure, then
    adds slug/condition/attachment-ledger information.  Malformed records are
    skipped by the parser (with a warning), matching the parser contract.

    Raises:
        FileNotFoundError: When *archive_root* is not a directory.
        ImportError: When the profile parser cannot be located.
    """
    root = Path(archive_root)
    if not root.is_dir():
        raise FileNotFoundError(f"ELN archive not found: {root}")

    parser_module = load_parser_module()
    parser = parser_module.LabBookXMLParser(root)

    documents: List[ElnDocument] = []
    for entry in parser.parse_all():
        folder = Path(entry.source_folder) if entry.source_folder else None
        doc_id = str(entry.doc_id)
        images = [_image_record(img, folder) for img in entry.images]
        attachments = [_attachment_record(att, folder) for att in entry.attachments]
        attachment_names: List[str] = []
        for att in entry.attachments:
            for value in (
                getattr(att, "display_name", ""),
                getattr(att, "file_name", ""),
            ):
                if value:
                    attachment_names.append(str(value))
        missing = [
            record["fileName"]
            for record in attachments
            if record["fileName"] and not (folder and (folder / record["fileName"]).is_file())
        ]
        dropped: List[Dict[str, str]] = []
        conditions = extract_conditions(
            entry.raw_html,
            title=entry.name,
            attachment_names=attachment_names,
            dropped=dropped,
        )
        if dropped:
            logger.warning(
                "ELN %s (%s): %d line(s) could not be decoded: %s",
                doc_id,
                entry.name,
                len(dropped),
                "; ".join(
                    f"{item['line']} ({item.get('reason', '')})" for item in dropped
                ),
            )
        documents.append(
            ElnDocument(
                doc_id=doc_id,
                title=entry.name,
                slug=_slug_from_folder(folder, doc_id, entry.name),
                author=entry.created_by,
                creation_date=entry.creation_date,
                last_modified_date=entry.last_modified_date,
                folder_id=entry.folder_id,
                folder_name=entry.folder_name,
                plain_text=entry.plain_text,
                raw_html=entry.raw_html,
                conditions=conditions,
                conditions_dropped=dropped,
                images=images,
                attachment_records=attachments,
                missing_binaries=missing,
                source_xml_path=Path(entry.source_xml_path) if entry.source_xml_path else None,
                source_folder=folder,
            )
        )
    documents.sort(key=lambda d: d.doc_id)
    return ElnArchive(root=root, documents=documents)


# ---------------------------------------------------------------------------
# Materialization
# ---------------------------------------------------------------------------

def materialize(
    archive: ElnArchive,
    staging_dir: "str | Path",
    only: Optional[Sequence[str]] = None,
    include_empty: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Materialize payload folders and sidecars under *staging_dir*.

    Args:
        archive: Loaded archive (see :func:`load_archive`).
        staging_dir: Staging root (created when missing).
        only: Optional doc-id selection; ``None`` = all non-empty documents.
        include_empty: Also materialize documents with no narrative,
            attachments or images (the two empty ``Untitled document``
            records are excluded by default).
        dry_run: Compute the plan without touching the filesystem.

    Returns:
        A JSON-friendly summary: ``counts``, ``written`` (folder + sidecar
        paths), ``skipped`` (doc ids with the reason) and ``inventory``.
    """
    staging = Path(staging_dir)
    selected: List[ElnDocument] = []
    skipped: List[Dict[str, str]] = []
    wanted = {str(doc_id) for doc_id in (only or [])}

    for doc in archive.documents:
        if wanted and doc.doc_id not in wanted:
            continue
        if doc.is_empty and not include_empty:
            skipped.append({"docId": doc.doc_id, "reason": "empty document"})
            continue
        selected.append(doc)

    if not dry_run:
        staging.mkdir(parents=True, exist_ok=True)

    written: List[Dict[str, Any]] = []
    for doc in selected:
        target = staging / doc.staging_name
        payload: List[str] = []
        if not dry_run:
            target.mkdir(parents=True, exist_ok=True)
            for img in doc.images:
                if not img.get("present"):
                    continue
                source = (doc.source_folder or Path(".")) / img["fileName"]
                dest = target / img["fileName"]
                shutil.copy2(source, dest)
                payload.append(img["fileName"])
            # Attachment binaries that ARE present in the export are imported
            # into an ``attachments/`` subfolder of the payload (never the
            # ``doc_*.xml`` record, never the form XML).  The generator then
            # records them as data files and routes them by extension/MIME
            # (xlsx -> fluorescence measurement, pptx -> microscopy gallery,
            # docx -> protocol/documentation).  The 151/151 present binaries in
            # the pilot export are thus no longer discarded.
            att_dir = target / "attachments"
            for record in doc.attachment_records:
                if not record.get("present"):
                    continue
                file_name = record.get("fileName") or ""
                if not file_name:
                    continue
                source = (doc.source_folder or Path(".")) / file_name
                att_dir.mkdir(parents=True, exist_ok=True)
                dest = att_dir / file_name
                shutil.copy2(source, dest)
                payload.append(f"attachments/{file_name}")
            # Authoritative presence (Group-4 defect S1): the ledger is
            # recomputed from the filesystem — archive folder first, then the
            # materialized staging copy — so a stale ``present`` flag can
            # never survive into the sidecar or the study's dataFiles.
            still_missing: List[str] = []
            for record in doc.attachment_records:
                file_name = record.get("fileName") or ""
                if not file_name:
                    continue
                on_archive = bool(
                    doc.source_folder and (doc.source_folder / file_name).is_file()
                )
                in_staging = att_dir.is_dir() and (att_dir / file_name).is_file()
                record["present"] = on_archive or in_staging
                record["copied"] = in_staging
                if not record["present"]:
                    still_missing.append(file_name)
            if still_missing != doc.missing_binaries:
                logger.info(
                    "ELN %s: attachment presence recomputed — %d present, %d missing",
                    doc.doc_id,
                    sum(1 for r in doc.attachment_records if r.get("present")),
                    len(still_missing),
                )
            doc.missing_binaries = still_missing
            sidecar_path = staging / f"{doc.staging_name}.eln.json"
            sidecar_path.write_text(
                json.dumps(doc.sidecar(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        else:
            payload = [img["fileName"] for img in doc.images if img.get("present")]
            payload.extend(
                f"attachments/{record['fileName']}"
                for record in doc.attachment_records
                if record.get("present") and record.get("fileName")
            )
            sidecar_path = staging / f"{doc.staging_name}.eln.json"
        written.append(
            {
                "docId": doc.doc_id,
                "studyId": doc.study_id,
                "folder": str(target),
                "sidecar": str(sidecar_path),
                "payload": payload,
                "conditions": len(doc.conditions),
                "conditions_dropped": len(doc.conditions_dropped),
                "attachments": len(doc.attachment_records),
                "missing_binaries": len(doc.missing_binaries),
            }
        )

    return {
        "schema": SIDECAR_SCHEMA,
        "staging": str(staging),
        "dry_run": bool(dry_run),
        "counts": archive.inventory(),
        "selected": len(selected),
        "written": written,
        "skipped": skipped,
    }


def write_index(archive: ElnArchive, index_path: "str | Path") -> Path:
    """Write the frozen archive index to *index_path* and return its path."""
    path = Path(index_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(archive.index(), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for the ELN archive importer."""
    parser = argparse.ArgumentParser(
        prog="python -m utils.batch.eln_archive",
        description=(
            "Materialize a ResearchSpace ELN export into staging payload folders "
            "plus .eln.json sidecars for the 7-stage batch pipeline."
        ),
    )
    parser.add_argument("--archive", required=True, help="ResearchSpace export root")
    parser.add_argument("--staging", required=True, help="Staging output directory")
    parser.add_argument(
        "--index",
        default=None,
        help="Optional path for the frozen ELN document index JSON",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        default=None,
        metavar="DOCID",
        help="Materialize only these RSpace docIds",
    )
    parser.add_argument(
        "--include-empty",
        action="store_true",
        help="Also materialize records with no narrative/attachments/images",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report the plan and write the index only; do not copy/write sidecars",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the ELN archive importer CLI.

    Returns:
        Process exit code: 0 on success, 1 on failure.
    """
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        archive = load_archive(args.archive)
    except (FileNotFoundError, ImportError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1

    result = materialize(
        archive,
        args.staging,
        only=args.only,
        include_empty=args.include_empty,
        dry_run=args.dry_run,
    )
    if args.index:
        write_index(archive, args.index)
    result["ok"] = True
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
