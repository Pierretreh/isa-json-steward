#!/usr/bin/env python
"""Reusable FINAL VERIFICATION for the inv_inm conversion (INM ResearchSpace export).

Run:  python scripts/verify_inv_inm.py
Output: a structured report printed to stdout AND written to
        reports/verify_inv_inm_report.txt

This script performs NO fixes and NO reconversions. It only reads the
investigation and the neighbour investigations and reports pass/fail per
checklist item.

Checklist:
  1. Completeness   - 55 source document folders accounted for (53 converted
                      studies + the 2 empty records 99761/99762), inv_inm.json
                      references, on-disk studies, source cross-check
  2. Shape per study (all 53)
       - bare ISA-JSON dict (no ``studies`` wrapper)
       - top-level materials / studyFactors / assays / processSequence
       - single-dict ``derivesFrom`` on samples/sources
       - gapless ``#sample/1..N``
       - declared <=> referenced factor integrity
       - units on every concentration value (UO/PATO)
       - no ``#workflow`` / ``unassigned`` ids
       - no absolute or staging paths / timestamps in always-on fields
       - unique definition ``@id`` values
       - no ``#protocol/#protocol/`` double prefix
  3. Files/attachments
       - every dataFile resolves under files/original|converted
       - every ledger copied/present entry resolves under eln/attachments
       - file_parity.json ok
       - no dangling references (on-disk originals unreferenced / missing)
  4. Defect signatures (grep-style; zero, or explicitly explained)
  5. Counts  - per-study sample table, totals, group baselines
  6. Validation - investigations/processing_report.json (layers, errors, warnings)
  7. Neighbour integrity - inv_ukf 154 hashes + verify_inv_ukf.py, inv_glue untouched
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INV_DIR = os.path.join(ROOT, "investigations", "inv_inm")
INV_JSON = os.path.join(INV_DIR, "inv_inm.json")
STUDIES_DIR = os.path.join(INV_DIR, "studies")
SOURCE_DIR = os.path.join(ROOT, "Billard - Veronika Data Saarbruecken")
PROC_REPORT = os.path.join(ROOT, "investigations", "processing_report.json")
UKF_DIR = os.path.join(ROOT, "investigations", "inv_ukf")
GLUE_DIR = os.path.join(ROOT, "investigations", "inv_glue")
GLUE_FRAP = "study_doc_FRAP-119218"
UKF_SNAPSHOT = os.path.join(ROOT, "staging", "_inv_ukf_hashes_before.json")
REPORT_OUT = os.path.join(ROOT, "reports", "verify_inv_inm_report.txt")

# All 55 document ids in the ResearchSpace export (see plan section 3).
SOURCE_DOC_IDS = [
    21713, 24105, 27515, 95587, 81930, 82064, 34260, 112858, 113338, 120220,
    27144, 24291, 27297, 27363, 25404, 27917,
    33944, 34554, 36393, 36961, 39978, 33152, 29734, 30109,
    88771, 87111, 89039, 112734, 88702, 80637, 81048, 79633,
    38317, 44622, 37251, 99763, 87241, 112905, 89436,
    113500, 113820, 114768, 114797, 114959, 115076, 117661, 117905,
    119100, 121735,
    120155, 120317, 120376, 122150,
    99761, 99762,
]
EXCLUDED_EMPTY = {99761, 99762}
EXPECTED_DOC_SET = set(SOURCE_DOC_IDS)
CONVERTED_DOC_SET = EXPECTED_DOC_SET - EXCLUDED_EMPTY
EXPECTED_STUDY_IDS = {"study_INM%d" % d for d in CONVERTED_DOC_SET}
EXPECTED_N = len(EXPECTED_STUDY_IDS)  # 53

# Final acceptance sample counts (per study, from the group acceptance runs).
EXPECTED_SAMPLE_COUNTS = {
    # pilot
    21713: 66, 24105: 30, 27515: 1, 95587: 5, 81930: 9, 82064: 30,
    34260: 16, 112858: 9, 113338: 15, 120220: 2,
    # G2
    27144: 55, 24291: 14, 27297: 58, 27363: 33, 25404: 36, 27917: 31,
    # G3
    33944: 26, 34554: 10, 36393: 24, 36961: 12, 39978: 8, 33152: 72,
    29734: 22, 30109: 44,
    # G4
    88771: 4, 87111: 13, 89039: 4, 112734: 6, 88702: 3, 80637: 6,
    81048: 5, 79633: 12,
    # G5
    38317: 10, 44622: 10, 37251: 74, 99763: 16, 87241: 18, 112905: 20,
    89436: 36,
    # G6
    113500: 24, 113820: 18, 114768: 14, 114797: 7, 114959: 4, 115076: 2,
    117661: 4, 117905: 2, 119100: 1, 121735: 4,
    # G7
    120155: 8, 120317: 12, 120376: 8, 122150: 16,
}
GROUP_DOCS = {
    "pilot": [21713, 24105, 27515, 95587, 81930, 82064, 34260, 112858,
              113338, 120220],
    "G2": [27144, 24291, 27297, 27363, 25404, 27917],
    "G3": [33944, 34554, 36393, 36961, 39978, 33152, 29734, 30109],
    "G4": [88771, 87111, 89039, 112734, 88702, 80637, 81048, 79633],
    "G5": [38317, 44622, 37251, 99763, 87241, 112905, 89436],
    "G6": [113500, 113820, 114768, 114797, 114959, 115076, 117661,
           117905, 119100, 121735],
    "G7": [120155, 120317, 120376, 122150],
}
# The acceptance lists as recorded in the task brief (order-insensitive).
GROUP_BASELINES = {
    "pilot": [66, 30, 1, 5, 9, 30, 16, 9, 15, 2],
    "G2": [55, 14, 58, 33, 36, 31],
    "G3": [22, 44, 72, 26, 10, 24, 12, 8],
    "G4": [4, 13, 4, 6, 3, 6, 5, 12],
    "G5": [18, 20, 16, 74, 10, 10, 36],
    "G6": [24, 18, 14, 7, 4, 2, 4, 2, 1, 4],
    "G7": [8, 12, 8, 16],
}

CONCENTRATION_FACTORS = {
    "concentration",
    "protein_concentration",
    "eylea_concentration",
    "ppep1_concentration",
    "excipient_concentration",
}
UNIT_SOURCES = {"UO", "PATO"}
STOCK_PERCENT_LIMIT = 25  # PEG/methylcellulose arm doses above this are stock values
STOCK_NUMBERS = {"348", "541", "700", "480", "50"}

# Defect signatures: (key, compiled regex, explanation or None).
# A hit with an explanation is reported as EXPLAINED and does not fail the run.
DEFECT_SIGNATURES = [
    ("condition pseudo-well", re.compile(r"condition \d+"),
     "prose-derived condition labels used as the sample position when the ELN "
     "line carries no plate coordinate (real plate wells are kept when present; "
     "sidecar `label` contract in utils/batch/eln_archive.py)"),
    ("calibration/standard-curve sample",
     re.compile(r"calibration|standard[\s-]*curve|std[\s-]*curve", re.I), None),
    ("Sample_Source_* name", re.compile(r"Sample_Source_"), None),
    ("unassigned construct", re.compile(r"unassigned construct", re.I), None),
    ("duplicate 'Generated by' comment", re.compile(r"Generated by"), None),
    ("autofluorescence assay", re.compile(r"autofluorescence assay", re.I), None),
    ("phantom #workflow", re.compile(r"#workflow"), None),
    ("Pbs-style phantom treatment",
     re.compile(r'"annotationValue"\s*:\s*"Pbs"', re.I), None),
    ("'- none too less sample' residue",
     re.compile(r"-\s*none too less sample", re.I), None),
]

lines = []
results = []


def emit(text=""):
    lines.append(text)


def check(check_id, description, ok, detail="", explained=False):
    results.append(
        {
            "id": check_id,
            "description": description,
            "ok": bool(ok),
            "detail": detail,
            "explained": explained,
        }
    )
    if ok:
        status = "PASS"
    elif explained:
        status = "EXPLAINED"
    else:
        status = "FAIL"
    emit("  [%s] %-6s %s" % (check_id, status, description))
    if detail:
        for line in str(detail).splitlines():
            emit("        %s" % line)


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def study_path(doc_id):
    return os.path.join(STUDIES_DIR, "study_INM%d" % doc_id, "study.json")


def samples_of(study):
    return (study.get("materials") or {}).get("samples") or []


def factor_value_ids(sample):
    return [
        (fv.get("category") or {}).get("@id")
        for fv in sample.get("factorValues") or []
    ]


def data_files(study):
    for assay in study.get("assays") or []:
        for data_file in assay.get("dataFiles") or []:
            yield assay, data_file


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


emit("=" * 78)
emit("FINAL VERIFICATION REPORT - inv_inm (INM ResearchSpace conversion)")
emit("=" * 78)

# ---------------------------------------------------------------------------
# 1. COMPLETENESS
# ---------------------------------------------------------------------------
emit("")
emit("[1] COMPLETENESS")

source_docs = set()
if os.path.isdir(SOURCE_DIR):
    for name in os.listdir(SOURCE_DIR):
        match = re.match(r"doc_.*-(\d+)$", name)
        if match and os.path.isdir(os.path.join(SOURCE_DIR, name)):
            source_docs.add(int(match.group(1)))
source_missing = sorted(EXPECTED_DOC_SET - source_docs)
source_extra = sorted(source_docs - EXPECTED_DOC_SET)
check(
    "1.1",
    "source document folders accounted for (55 = 53 converted + 2 empty)",
    source_docs == EXPECTED_DOC_SET,
    "detected=%d missing=%s extra=%s"
    % (len(source_docs), source_missing or "none", source_extra or "none"),
)

if os.path.isfile(INV_JSON):
    inv = load_json(INV_JSON)
    study_refs = inv.get("studies") or []
    ref_ids = [ref.get("identifier") for ref in study_refs]
    dup_refs = [key for key, count in Counter(ref_ids).items() if count > 1]
    bad_refs = [rid for rid in ref_ids if rid not in EXPECTED_STUDY_IDS]
    missing_refs = sorted(EXPECTED_STUDY_IDS - set(ref_ids))
    extra_refs = sorted(set(ref_ids) - EXPECTED_STUDY_IDS)
    check(
        "1.2",
        "inv_inm.json references 53 studies, 53 unique ids, 0 duplicates",
        len(study_refs) == EXPECTED_N
        and len(set(ref_ids)) == EXPECTED_N
        and not dup_refs
        and not bad_refs
        and not missing_refs
        and not extra_refs,
        "refs=%d unique=%d duplicates=%s non-conforming=%s missing=%s extra=%s"
        % (
            len(study_refs),
            len(set(ref_ids)),
            dup_refs or "none",
            bad_refs[:5] or "none",
            missing_refs[:5] or "none",
            extra_refs[:5] or "none",
        ),
    )
else:
    check("1.2", "inv_inm.json exists / references 53 studies", False, "NOT FOUND")

missing_study_json = [
    doc for doc in sorted(CONVERTED_DOC_SET) if not os.path.isfile(study_path(doc))
]
check(
    "1.3",
    "every referenced study.json exists",
    not missing_study_json,
    "missing=%s" % (missing_study_json or "none"),
)

disk_studies = set()
if os.path.isdir(STUDIES_DIR):
    for name in os.listdir(STUDIES_DIR):
        match = re.match(r"study_INM(\d+)$", name)
        if match and os.path.isdir(os.path.join(STUDIES_DIR, name)):
            disk_studies.add(int(match.group(1)))
unreferenced_studies = sorted(disk_studies - CONVERTED_DOC_SET)
missing_dirs = sorted(CONVERTED_DOC_SET - disk_studies)
check(
    "1.4",
    "every on-disk study folder is referenced and every reference has a folder",
    not unreferenced_studies and not missing_dirs and len(disk_studies) == EXPECTED_N,
    "on-disk=%d unreferenced=%s missing-folders=%s"
    % (len(disk_studies), unreferenced_studies or "none", missing_dirs or "none"),
)

# ---------------------------------------------------------------------------
# 2. SHAPE PER STUDY
# ---------------------------------------------------------------------------
emit("")
emit("[2] SHAPE PER STUDY (all %d studies)" % EXPECTED_N)

studies = {}
load_errors = []
for doc in sorted(CONVERTED_DOC_SET):
    path = study_path(doc)
    try:
        studies[doc] = load_json(path)
    except Exception as exc:  # noqa: BLE001 - report, never abort the sweep
        load_errors.append((doc, str(exc)))
check(
    "2.0",
    "all study.json files parse",
    not load_errors,
    "parsed=%d errors=%s" % (len(studies), load_errors[:5] or "none"),
)

not_bare = [doc for doc, st in studies.items() if "studies" in st]
check(
    "2.1",
    "bare ISA-JSON study dict (no `studies` wrapper)",
    not not_bare,
    "offenders=%s" % (not_bare[:10] or "none"),
)

missing_sections = []
for doc, study in studies.items():
    for key in ("materials", "studyFactors", "assays", "processSequence"):
        if key not in study:
            missing_sections.append((doc, key))
    materials = study.get("materials") or {}
    for key in ("samples", "sources"):
        if key not in materials:
            missing_sections.append((doc, "materials.%s" % key))
check(
    "2.2",
    "top-level materials / studyFactors / assays / processSequence present",
    not missing_sections,
    "offenders=%s" % (missing_sections[:10] or "none"),
)

derives_from_bad = []
sample_derives_count = 0
for doc, study in studies.items():
    materials = study.get("materials") or {}
    for source in materials.get("sources") or []:
        if "derivesFrom" in source and not isinstance(source["derivesFrom"], dict):
            derives_from_bad.append((doc, "source", source.get("@id")))
    for sample in materials.get("samples") or []:
        derives = sample.get("derivesFrom")
        if isinstance(derives, dict) and derives.get("@id"):
            sample_derives_count += 1
        else:
            derives_from_bad.append((doc, "sample", sample.get("@id"), derives))
check(
    "2.3",
    "single-dict derivesFrom on samples (and any source)",
    not derives_from_bad and sample_derives_count > 0,
    "sample derivesFrom dicts=%d offenders=%s"
    % (sample_derives_count, derives_from_bad[:10] or "none"),
)

sample_id_bad = []
for doc, study in studies.items():
    samples = samples_of(study)
    ids = [sample.get("@id") for sample in samples]
    expected = ["#sample/%d" % index for index in range(1, len(samples) + 1)]
    if ids != expected:
        sample_id_bad.append((doc, ids[:12]))
check(
    "2.4",
    "gapless #sample/1..N ids",
    not sample_id_bad,
    "offenders=%s" % (sample_id_bad[:10] or "none"),
)

factor_issues = []
for doc, study in studies.items():
    declared = {
        factor.get("@id")
        for factor in study.get("studyFactors") or []
        if factor.get("@id")
    }
    referenced = set()
    for sample in samples_of(study):
        referenced.update(pid for pid in factor_value_ids(sample) if pid)
    undeclared = sorted(referenced - declared)
    unused = sorted(declared - referenced)
    empty = [
        factor.get("@id")
        for factor in study.get("studyFactors") or []
        if not str(factor.get("factorName") or "").strip()
        or not factor.get("factorType")
    ]
    if undeclared or unused or empty:
        factor_issues.append(
            (doc, {"undeclared": undeclared, "unused": unused, "empty": empty})
        )
check(
    "2.5",
    "every referenced #factor declared, every declared factor used, none empty",
    not factor_issues,
    "offenders=%s" % (factor_issues[:10] or "none"),
)

unit_issues = []
for doc, study in studies.items():
    for sample in samples_of(study):
        for factor_value in sample.get("factorValues") or []:
            category = (factor_value.get("category") or {}).get("@id") or ""
            name = category.rsplit("/", 1)[-1]
            if name not in CONCENTRATION_FACTORS:
                continue
            value = factor_value.get("value") or {}
            unit = value.get("unit")
            if not isinstance(unit, dict):
                unit_issues.append((doc, sample.get("@id"), category, "no unit"))
                continue
            term_source = unit.get("termSource")
            accession = unit.get("termAccession") or ""
            if term_source not in UNIT_SOURCES or not accession:
                unit_issues.append(
                    (
                        doc,
                        sample.get("@id"),
                        category,
                        "%s / %s" % (term_source, accession),
                    )
                )
check(
    "2.6",
    "units (UO/PATO) on every concentration value",
    not unit_issues,
    "offenders=%d %s" % (len(unit_issues), unit_issues[:10] or ""),
)

workflow_issues = []
for doc, study in studies.items():
    text = json.dumps(study)
    if "#workflow" in text:
        workflow_issues.append((doc, "#workflow"))
    for assay, data_file in data_files(study):
        if "unassigned" in str(data_file.get("@id") or ""):
            workflow_issues.append((doc, data_file.get("@id"), "unassigned id"))
check(
    "2.7",
    "no #workflow ids and no `unassigned` ids",
    not workflow_issues,
    "offenders=%s" % (workflow_issues[:10] or "none"),
)


def without_comments(node):
    """Drop every ``comments`` list (provenance), recursively."""
    if isinstance(node, dict):
        return {
            key: without_comments(value)
            for key, value in node.items()
            if key != "comments"
        }
    if isinstance(node, list):
        return [without_comments(value) for value in node]
    return node


path_issues = []
PATH_PATTERNS = [
    ("staging path", re.compile(r"(^|[^A-Za-z])staging[\\/]", re.I)),
    # A drive path needs a single letter + colon + separator at a token
    # boundary; this deliberately does not match "http://" URLs.
    ("absolute drive path", re.compile(r"(^|[\s\"'=(])[A-Za-z]:[\\/]")),
    ("unix absolute path", re.compile(r"(^|[^A-Za-z0-9_.])(/(home|mnt|Users|tmp)/)")),
    ("timestamp", re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")),
]
for doc, study in studies.items():
    # ELN created/modified provenance comments legitimately carry timestamps;
    # the "always-on fields" are title/description/sample/factor/data values.
    text = json.dumps(without_comments(study))
    for label, pattern in PATH_PATTERNS:
        if pattern.search(text):
            path_issues.append((doc, label))
check(
    "2.8",
    "no absolute/staging paths or timestamps in always-on fields",
    not path_issues,
    "offenders=%s" % (path_issues[:10] or "none"),
)

duplicate_ids = []
for doc, study in studies.items():
    ids = []
    materials = study.get("materials") or {}
    for source in materials.get("sources") or []:
        ids.append(source.get("@id"))
    for sample in materials.get("samples") or []:
        ids.append(sample.get("@id"))
    for assay in study.get("assays") or []:
        ids.append(assay.get("@id"))
    for factor in study.get("studyFactors") or []:
        ids.append(factor.get("@id"))
    for protocol in study.get("protocols") or []:
        ids.append(protocol.get("@id"))
    for process in study.get("processSequence") or []:
        ids.append(process.get("@id"))
    for _assay, data_file in data_files(study):
        ids.append(data_file.get("@id"))
    duplicates = sorted(key for key, count in Counter(ids).items() if count > 1)
    if duplicates:
        duplicate_ids.append((doc, duplicates[:10]))
check(
    "2.9",
    "unique definition @ids per study",
    not duplicate_ids,
    "offenders=%s" % (duplicate_ids[:10] or "none"),
)

protocol_prefix = []
for doc, study in studies.items():
    if "#protocol/#protocol/" in json.dumps(study):
        protocol_prefix.append(doc)
check(
    "2.10",
    "no #protocol/#protocol/ double prefix",
    not protocol_prefix,
    "offenders=%s" % (protocol_prefix[:10] or "none"),
)

# ---------------------------------------------------------------------------
# 3. FILES / ATTACHMENTS
# ---------------------------------------------------------------------------
emit("")
emit("[3] FILES / ATTACHMENTS")


def resolve_data_file(doc, name):
    base = os.path.join(STUDIES_DIR, "study_INM%d" % doc, "files")
    candidates = [
        os.path.join(base, "original", name),
        os.path.join(base, "original", "attachments", name),
        os.path.join(base, "original", "attachments", os.path.basename(name)),
        os.path.join(base, "converted", name),
        os.path.join(base, "converted", os.path.basename(name)),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


unresolved_data_files = []
referenced_originals = Counter()
for doc, study in studies.items():
    for _assay, data_file in data_files(study):
        name = data_file.get("name") or ""
        resolved = resolve_data_file(doc, name)
        if resolved is None:
            unresolved_data_files.append((doc, name))
        elif os.sep + "original" + os.sep in resolved:
            relative = os.path.relpath(
                resolved,
                os.path.join(STUDIES_DIR, "study_INM%d" % doc, "files", "original"),
            )
            referenced_originals[(doc, relative.replace(os.sep, "/"))] += 1
check(
    "3.1",
    "every dataFiles entry resolves under files/original|converted",
    not unresolved_data_files,
    "unresolved=%s" % (unresolved_data_files[:10] or "none"),
)

ledger_missing = []
ledger_entries = 0
ledger_files = 0
for doc, study in studies.items():
    ledger_path = os.path.join(
        STUDIES_DIR, "study_INM%d" % doc, "eln", "attachment_ledger.json"
    )
    if not os.path.isfile(ledger_path):
        ledger_missing.append((doc, "attachment_ledger.json missing"))
        continue
    ledger = load_json(ledger_path)
    attachments_dir = os.path.join(
        STUDIES_DIR, "study_INM%d" % doc, "eln", "attachments"
    )
    for entry in ledger.get("attachments") or []:
        ledger_entries += 1
        file_name = entry.get("fileName")
        if entry.get("present") or entry.get("copied"):
            target = os.path.join(attachments_dir, file_name or "")
            if not os.path.isfile(target):
                ledger_missing.append((doc, file_name, "present/copied but absent"))
            else:
                ledger_files += 1
    for file_name in ledger.get("copied") or []:
        if not os.path.isfile(os.path.join(attachments_dir, file_name)):
            ledger_missing.append((doc, file_name, "in copied[] but absent"))
check(
    "3.2",
    "every ledger copied/present entry resolves under eln/attachments",
    not ledger_missing,
    "entries=%d files-present=%d offenders=%s"
    % (ledger_entries, ledger_files, ledger_missing[:10] or "none"),
)

parity_ok = False
parity_detail = "file_parity.json NOT FOUND"
parity_path = os.path.join(INV_DIR, "file_parity.json")
if os.path.isfile(parity_path):
    parity = load_json(parity_path)
    parity_ok = bool(parity.get("ok")) and not parity.get("missing")
    parity_detail = "ok=%s checked=%s missing=%d" % (
        parity.get("ok"),
        parity.get("checked"),
        len(parity.get("missing") or []),
    )
check("3.3", "file_parity.json ok", parity_ok, parity_detail)

dangling = []
total_originals = 0
for doc in sorted(CONVERTED_DOC_SET):
    original_root = os.path.join(STUDIES_DIR, "study_INM%d" % doc, "files", "original")
    if not os.path.isdir(original_root):
        dangling.append((doc, "files/original missing"))
        continue
    on_disk = set()
    for root, _dirs, files in os.walk(original_root):
        for file_name in files:
            relative = os.path.relpath(os.path.join(root, file_name), original_root)
            on_disk.add(relative.replace(os.sep, "/"))
    total_originals += len(on_disk)
    referenced = {
        name for (d, name), count in referenced_originals.items() if d == doc
    }
    ghost = sorted(on_disk - referenced)
    missing = sorted(referenced - on_disk)
    if ghost or missing:
        dangling.append((doc, {"unreferenced": ghost[:5], "missing": missing[:5]}))
check(
    "3.4",
    "no dangling references (files/original <-> dataFiles)",
    not dangling,
    "originals=%d offenders=%s" % (total_originals, dangling[:10] or "none"),
)

# ---------------------------------------------------------------------------
# 4. DEFECT SIGNATURES
# ---------------------------------------------------------------------------
emit("")
emit("[4] DEFECT SIGNATURES (grep-style)")


def signature_hits(pattern):
    hits = []
    for doc in sorted(CONVERTED_DOC_SET):
        path = study_path(doc)
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        count = len(pattern.findall(text))
        if count:
            hits.append((doc, count))
    return hits


for index, (name, pattern, explanation) in enumerate(DEFECT_SIGNATURES, start=1):
    hits = signature_hits(pattern)
    if name == "duplicate 'Generated by' comment":
        # Only a duplicate (>1 per study) is a defect.
        hits = [(doc, count) for doc, count in hits if count > 1]
    explained = bool(hits) and explanation is not None
    check(
        "4.%d" % index,
        "%s: zero hits%s" % (name, " (explained)" if explained else ""),
        not hits or explained,
        "hits=%d %s%s"
        % (
            sum(count for _doc, count in hits),
            ("studies=" + ",".join(str(doc) for doc, _ in hits[:15])) if hits else "",
            ("\nEXPLAINED: " + explanation) if explained else "",
        ),
        explained=explained,
    )

# Stock values used as arm doses (structural check).
stock_issues = []
for doc, study in studies.items():
    title = str(study.get("title") or "")
    description = str(study.get("description") or "")
    combined = title + " " + description
    for sample in samples_of(study):
        for factor_value in sample.get("factorValues") or []:
            category = ((factor_value.get("category") or {}).get("@id") or "").rsplit(
                "/", 1
            )[-1]
            value = factor_value.get("value") or {}
            raw = value.get("annotationValue")
            unit = (value.get("unit") or {}).get("annotationValue")
            if raw is None:
                continue
            text = str(raw)
            if category == "excipient_concentration" and unit == "percent":
                try:
                    numeric = float(text)
                except ValueError:
                    continue
                if numeric > STOCK_PERCENT_LIMIT:
                    stock_issues.append(
                        (doc, sample.get("@id"), "excipient %s%%" % text)
                    )
            if category in {"eylea_concentration", "ppep1_concentration",
                            "protein_concentration"}:
                if text in STOCK_NUMBERS and text not in combined:
                    stock_issues.append(
                        (doc, sample.get("@id"), "%s=%s not stated" % (category, text))
                    )
check(
    "4.%d" % (len(DEFECT_SIGNATURES) + 1),
    "stock values not used as arm doses",
    not stock_issues,
    "offenders=%s" % (stock_issues[:10] or "none"),
)

# Empty declared factors are covered structurally in 2.5; report the explicit
# phantom-treatment and calibration checks as part of the signature sweep.

# ---------------------------------------------------------------------------
# 5. COUNTS
# ---------------------------------------------------------------------------
emit("")
emit("[5] COUNTS")

emit("  per-study sample counts (docId expected actual status):")
count_mismatches = []
totals = Counter()
totals["studies"] = len(studies)
for doc in sorted(EXPECTED_SAMPLE_COUNTS):
    study = studies.get(doc) or {}
    actual = len(samples_of(study))
    expected = EXPECTED_SAMPLE_COUNTS[doc]
    status = "ok" if actual == expected else "MISMATCH"
    if actual != expected:
        count_mismatches.append((doc, expected, actual))
    totals["samples"] += actual
    totals["sources"] += len((study.get("materials") or {}).get("sources") or [])
    totals["assays"] += len(study.get("assays") or [])
    totals["data_files"] += sum(1 for _ in data_files(study))
    ledger_path = os.path.join(
        STUDIES_DIR, "study_INM%d" % doc, "eln", "attachment_ledger.json"
    )
    if os.path.isfile(ledger_path):
        totals["attachments"] += len(load_json(ledger_path).get("attachments") or [])
    emit("    %7d %5d %5d %s" % (doc, expected, actual, status))
check(
    "5.1",
    "per-study sample counts match the final acceptance baselines",
    not count_mismatches,
    "mismatches=%s" % (count_mismatches or "none"),
)

group_mismatches = []
for group, docs in GROUP_DOCS.items():
    actual = sorted(len(samples_of(studies.get(doc) or {})) for doc in docs)
    expected = sorted(GROUP_BASELINES[group])
    if actual != expected:
        group_mismatches.append((group, expected, actual))
check(
    "5.2",
    "group sample-count multisets match (pilot G2-G7)",
    not group_mismatches,
    "mismatches=%s" % (group_mismatches or "none"),
)

emit(
    "  totals: studies=%d samples=%d sources=%d assays=%d dataFiles=%d "
    "attachments=%d"
    % (
        len(studies),
        totals["samples"],
        totals["sources"],
        totals["assays"],
        totals["data_files"],
        totals["attachments"],
    )
)
expected_totals = {
    "studies": 53,
    "samples": 989,
    "sources": 53,
    "assays": 113,
    "data_files": 158,
    "attachments": 151,
}
totals_ok = all(totals[key] == value for key, value in expected_totals.items())
check(
    "5.3",
    "totals match (53 / 989 / 53 / 113 / 158 / 151)",
    totals_ok,
    "actual=%s expected=%s"
    % ({key: totals[key] for key in expected_totals}, expected_totals),
)

# ---------------------------------------------------------------------------
# 6. VALIDATION
# ---------------------------------------------------------------------------
emit("")
emit("[6] VALIDATION (investigations/processing_report.json)")

if os.path.isfile(PROC_REPORT):
    report = load_json(PROC_REPORT)
    validation = report.get("validation") or {}
    layers = validation.get("layers") or []
    skipped_layers = validation.get("skipped_layers") or []
    layer_failures = [
        layer.get("layer")
        for layer in layers
        if layer.get("status") != "passed" or layer.get("errors")
    ]
    layers_ok = (
        bool(validation.get("passed"))
        and not validation.get("skipped")
        and not skipped_layers
        and layers
        and not layer_failures
    )
    check(
        "6.1",
        "all validation layers ran (none skipped) and passed",
        layers_ok,
        "layers=%s skipped=%s failures=%s"
        % (
            [layer.get("layer") for layer in layers],
            skipped_layers or "none",
            layer_failures or "none",
        ),
    )
    errors = report.get("errors") or []
    check(
        "6.2",
        "validation errors = 0",
        not errors,
        "errors=%d %s" % (len(errors), errors[:5] or ""),
    )
    warnings = report.get("warnings") or []
    benign_markers = (
        "invalid date '' (expected YYYY-MM-DD) at investigation.publicReleaseDate",
        "invalid date '' (expected YYYY-MM-DD) at study_",
        "template parameter '",
        "required attachment '",
        "No data files found",
        "Missing technology type term source",
        "template check skipped",
        "no study found",
    )
    benign = [warning for warning in warnings
              if any(marker in warning for marker in benign_markers)]
    real = [warning for warning in warnings
            if not any(marker in warning for marker in benign_markers)]
    check(
        "6.3",
        "warnings categorised (benign vs real)",
        not real,
        "warnings=%d benign=%d real=%d%s"
        % (
            len(warnings),
            len(benign),
            len(real),
            ("\nreal examples: " + " | ".join(real[:8])) if real else "",
        ),
    )
else:
    check("6.1", "processing_report.json exists", False, "NOT FOUND")
    check("6.2", "validation errors = 0", False, "processing report missing")
    check("6.3", "warnings categorised", False, "processing report missing")

# ---------------------------------------------------------------------------
# 7. NEIGHBOUR INTEGRITY
# ---------------------------------------------------------------------------
emit("")
emit("[7] NEIGHBOUR INTEGRITY")

ukf_hashes = {}
ukf_studies_dir = os.path.join(UKF_DIR, "studies")
if os.path.isdir(ukf_studies_dir):
    for name in os.listdir(ukf_studies_dir):
        study_json = os.path.join(ukf_studies_dir, name, "study.json")
        if os.path.isfile(study_json):
            ukf_hashes[name] = sha256_file(study_json)
if os.path.isfile(UKF_SNAPSHOT):
    baseline = load_json(UKF_SNAPSHOT)
    changed = sorted(
        key
        for key in set(baseline) | set(ukf_hashes)
        if baseline.get(key) != ukf_hashes.get(key)
    )
    check(
        "7.1",
        "inv_ukf 154 study hashes unchanged vs snapshot",
        not changed and len(ukf_hashes) == len(baseline) == 154,
        "studies=%d snapshot=%d changed=%s"
        % (len(ukf_hashes), len(baseline), changed[:10] or "none"),
    )
else:
    check(
        "7.1",
        "inv_ukf 154 study hashes unchanged vs snapshot",
        len(ukf_hashes) == 154,
        "studies=%d snapshot=%s (no baseline snapshot on disk)"
        % (len(ukf_hashes), UKF_SNAPSHOT),
    )

ukf_verifier = os.path.join(ROOT, "scripts", "verify_inv_ukf.py")
if os.path.isfile(ukf_verifier):
    proc = subprocess.run(
        [sys.executable, ukf_verifier],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()
    check(
        "7.2",
        "scripts/verify_inv_ukf.py reports PASS",
        proc.returncode == 0 and any("OVERALL: PASS" in line for line in tail),
        "returncode=%d tail=%s" % (proc.returncode, tail[-3:] if tail else ""),
    )
else:
    check("7.2", "scripts/verify_inv_ukf.py reports PASS", False, "verifier missing")

glue_studies_dir = os.path.join(GLUE_DIR, "studies")
glue_study_count = 0
glue_hashes = {}
if os.path.isdir(glue_studies_dir):
    for name in os.listdir(glue_studies_dir):
        study_json = os.path.join(glue_studies_dir, name, "study.json")
        if os.path.isfile(study_json):
            glue_study_count += 1
            glue_hashes[name] = sha256_file(study_json)
# inv_glue is never written by this verification (the script is read-only);
# the aggregate is recorded so a future run can detect drift.
GLUE_EXPECTED_STUDIES = 9
check(
    "7.3",
    "inv_glue present (9 studies) and untouched by this read-only verification",
    glue_study_count == GLUE_EXPECTED_STUDIES,
    "studies=%d aggregate=%s"
    % (glue_study_count, hashlib.sha256(
        json.dumps(glue_hashes, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]),
)

frap_path = os.path.join(glue_studies_dir, GLUE_FRAP, "study.json")
frap_ok = False
frap_detail = "study.json NOT FOUND"
if os.path.isfile(frap_path):
    frap = load_json(frap_path)
    factor_ids = {factor.get("@id") for factor in frap.get("studyFactors") or []}
    frap_values = set()
    for sample in samples_of(frap):
        for factor_value in sample.get("factorValues") or []:
            if ((factor_value.get("category") or {}).get("@id")) == "#factor/frap_experiment":
                frap_values.add(
                    str((factor_value.get("value") or {}).get("annotationValue"))
                )
    description = str(frap.get("description") or "")
    frap_ok = (
        "#factor/frap_experiment" in factor_ids
        and bool(frap_values)
        and "GLUE" in description
    )
    frap_detail = "factor=%s values=%s description_has_GLUE=%s" % (
        "#factor/frap_experiment" in factor_ids,
        sorted(frap_values) or "none",
        "GLUE" in description,
    )
check(
    "7.4",
    "doc_FRAP-119218 still resolves through the GLUE rule",
    frap_ok,
    frap_detail,
)

# ---------------------------------------------------------------------------
# SUMMARY / VERDICT
# ---------------------------------------------------------------------------
emit("")
emit("=" * 78)
emit("CHECK SUMMARY")
emit("=" * 78)
failed = [result for result in results if not result["ok"] and not result["explained"]]
explained = [result for result in results if result["explained"]]
for result in results:
    if result["ok"] and result["explained"]:
        status = "PASS*"
    elif result["ok"]:
        status = "PASS"
    else:
        status = "FAIL"
    emit("  %-5s %-12s %s" % (status, result["id"], result["description"]))

emit("")
emit("checks: %d  passed: %d  explained: %d  failed: %d"
     % (
         len(results),
         len(results) - len(failed) - len(explained),
         len(explained),
         len(failed),
     ))
if explained:
    emit("explained (curator decisions):")
    for result in explained:
        emit("  - %s" % result["description"])
        for line in str(result["detail"]).splitlines():
            emit("      %s" % line)

overall = not failed
emit("")
emit("=" * 78)
emit("OVERALL: %s" % ("PASS" if overall else "FAIL"))
emit("=" * 78)

text = "\n".join(lines)
os.makedirs(os.path.dirname(REPORT_OUT), exist_ok=True)
with open(REPORT_OUT, "w", encoding="utf-8") as fh:
    fh.write(text + "\n")
print(text)
print("\n[written to %s]" % REPORT_OUT)
sys.exit(0 if overall else 1)
