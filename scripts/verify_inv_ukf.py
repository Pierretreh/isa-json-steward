#!/usr/bin/env python
"""Reusable FINAL VERIFICATION for the inv_ukf conversion project (Freiburg batch pipeline).

Run:  python scripts/verify_inv_ukf.py
Output: a structured report printed to stdout AND written to
        reports/verify_inv_ukf_report.txt

This script performs NO fixes and NO reconversions. It only reads the
investigation and reports pass/fail per checklist item.

Checklist:
  1. Completeness   - 154 study refs, 154 folders, source cross-check
  2. Structural sweep (all 154)
       - sequential sample IDs (#sample/1..N, no gaps / named ids)
       - studyFactors declares every referenced factor (0 undeclared)
       - no derivedFromSample='#workflow' placeholders
       - full file partitioning (no ghost / missing files)
       - valid JSON (all parse)
  3. Content spot-checks (~12 studies across the 11 groups)
  4. Processing report (errors / warnings)
  5. Test suite (run separately, recorded here)
  6. Summary statistics (totals + type distribution)
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INV_DIR = os.path.join(ROOT, "investigations", "inv_ukf")
INV_JSON = os.path.join(INV_DIR, "inv_ukf.json")
STUDIES_DIR = os.path.join(INV_DIR, "studies")
SOURCE_DIR = os.path.join(ROOT, "Billard - Jessi Data Freiburg")
PROC_REPORT = os.path.join(ROOT, "investigations", "processing_report.json")
REPORT_OUT = os.path.join(ROOT, "reports", "verify_inv_ukf_report.txt")

EXPECTED_N = 154
GROUPS = [
    (1, 10), (11, 25), (26, 40), (41, 55), (56, 70),
    (71, 85), (86, 100), (101, 115), (116, 130), (131, 145), (146, 154),
]
# Spot-check selection: at least one from each group + diverse types
SPOT_CHECKS = {
    1: "FACS+Calcein (G1)",
    11: "FACS Static DAPI (G2)",
    26: "FACS Annexin (G3)",
    41: "HRMVEC proteins (G4)",
    56: "Fluorescence EtBr (G5)",
    69: "WB NFkB (G6)",
    86: "Slidescanner paraffin (G7)",
    101: "Slidescanner (G8)",
    113: "WB NFkB (G9)",
    123: "rFC/LAL (G10)",
    129: "SA spheroid (G11)",
    19: "TUNEL + H&E (diverse)",
    74: "ELISA IL6 (diverse)",
    117: "rFC Kit (diverse)",
}
# Known-defect signatures to grep (expect 0 hits each)
DEFECT_SIGNATURES = [
    "Maltose",
    "Sample_20",
    "#workflow",
    "Dead control",
    "vehicle_medium",
]
# Assay ontology expectations (substring -> expected OBI accession)
ASSAY_ONTOLOGY = {
    "flow cytometry": "OBI_0000916",
    "FACS": "OBI_0000916",
    "he_staining": "OBI_0000716",
    "H and E": "OBI_0000716",
    "H&E": "OBI_0000716",
    "western blot": "OBI_0000854",
    "WB": "OBI_0000854",
    "ELISA": "OBI_0001222",
    "TUNEL": "OBI_0002946",
    "endotoxin": "OBI_0003583",
    "microscopy": "OBI_0002119",
    "calcein": "OBI_0002119",
}
# Unit term expectations
UNIT_TERMS = {
    "micromolar": "UO_0000026",
    "millimolar": "UO_0000027",
    "percent": "PATO_0000033",
}

lines = []
def emit(s=""):
    lines.append(s)

def load_study(n):
    p = os.path.join(STUDIES_DIR, "study_E%d" % n, "study.json")
    with open(p, "r", encoding="utf-8") as fh:
        return json.load(fh)

def sample_ids(study):
    return study.get("materials", {}).get("samples", [])

def datafile_rows(study):
    """Yield (name, derivedFromSample) for every dataFile in every assay."""
    for a in study.get("assays", []):
        for df in a.get("dataFiles", []):
            dds = "unassigned"
            for c in df.get("comments", []):
                if c.get("name") == "derivedFromSample":
                    dds = c.get("value")
            yield df.get("name"), dds

def original_files(n):
    orig = os.path.join(STUDIES_DIR, "study_E%d" % n, "files", "original")
    files = []
    if os.path.isdir(orig):
        for root, _dirs, fs in os.walk(orig):
            for f in fs:
                rel = os.path.relpath(os.path.join(root, f), orig)
                files.append(rel.replace(os.sep, "/"))
    return files

def converted_file_count(n):
    conv = os.path.join(STUDIES_DIR, "study_E%d" % n, "files", "converted")
    cnt = 0
    if os.path.isdir(conv):
        for root, _dirs, fs in os.walk(conv):
            cnt += len(fs)
    return cnt

# ---------------------------------------------------------------------------
emit("=" * 78)
emit("FINAL VERIFICATION REPORT - inv_ukf (Freiburg batch pipeline)")
emit("=" * 78)

# ---- 1. COMPLETENESS -------------------------------------------------------
emit("")
emit("[1] COMPLETENESS")
with open(INV_JSON, "r", encoding="utf-8") as fh:
    inv = json.load(fh)
study_refs = inv.get("studies", [])
ref_ids = [s.get("identifier") for s in study_refs]
ref_nums = []
bad_ref = []
for rid in ref_ids:
    m = re.match(r"study_E(\d+)$", rid or "")
    if m:
        ref_nums.append(int(m.group(1)))
    else:
        bad_ref.append(rid)
dup_refs = [k for k, v in Counter(ref_nums).items() if v > 1]
expected_set = set(range(1, EXPECTED_N + 1))
missing_refs = sorted(expected_set - set(ref_nums))
extra_refs = sorted(set(ref_nums) - expected_set)
emit("  inv_ukf.json study references: %d (expected %d)" % (len(study_refs), EXPECTED_N))
emit("  missing refs: %s" % (missing_refs if missing_refs else "none"))
emit("  extra refs:   %s" % (extra_refs if extra_refs else "none"))
emit("  duplicate refs: %s" % (dup_refs if dup_refs else "none"))
emit("  non-conforming ref ids: %s" % (bad_ref if bad_ref else "none"))
completeness_refs_ok = (len(study_refs) == EXPECTED_N and not missing_refs
                        and not extra_refs and not dup_refs and not bad_ref)

# folders on disk
disk = {}
for d in sorted(os.listdir(STUDIES_DIR)):
    m = re.match(r"study_E(\d+)$", d)
    if m:
        n = int(m.group(1))
        sj = os.path.join(STUDIES_DIR, d, "study.json")
        disk[n] = os.path.isfile(sj)
disk_missing_sj = [n for n, ok in disk.items() if not ok]
emit("  study folders on disk: %d (expected %d)" % (len(disk), EXPECTED_N))
emit("  folders missing study.json: %s" % (sorted(disk_missing_sj) if disk_missing_sj else "none"))
completeness_folders_ok = (len(disk) == EXPECTED_N and not disk_missing_sj
                           and set(disk.keys()) == expected_set)

# source cross-check
src_nums = set()
for d in os.listdir(SOURCE_DIR):
    m = re.match(r"E(\d+)[_ ]", d)
    if m:
        src_nums.add(int(m.group(1)))
src_missing = sorted(expected_set - src_nums)
src_extra = sorted(src_nums - expected_set)
src_no_study = sorted(expected_set - set(disk.keys()))
emit("  source folders detected: %d (expected %d)" % (len(src_nums), EXPECTED_N))
emit("  source folders with no study: %s" % (src_no_study if src_no_study else "none"))
emit("  source missing (no E folder): %s" % (src_missing if src_missing else "none"))
emit("  source extra: %s" % (src_extra if src_extra else "none"))
completeness_source_ok = (len(src_nums) == EXPECTED_N and not src_no_study
                          and not src_missing and not src_extra)
emit("  RESULT: %s" % ("PASS" if (completeness_refs_ok and completeness_folders_ok
                                  and completeness_source_ok) else "FAIL"))

# ---- 2. STRUCTURAL SWEEP ---------------------------------------------------
emit("")
emit("[2] STRUCTURAL SWEEP (all %d studies)" % EXPECTED_N)
json_fail = []
sample_id_fail = []
factor_fail = []
dds_fail = []
filepart_fail = []
for n in range(1, EXPECTED_N + 1):
    p = os.path.join(STUDIES_DIR, "study_E%d" % n, "study.json")
    # valid JSON
    try:
        with open(p, "r", encoding="utf-8") as fh:
            study = json.load(fh)
    except Exception as e:
        json_fail.append((n, str(e)))
        continue
    samples = sample_ids(study)
    sids = [s.get("@id") for s in samples]
    # sequential check
    expected_sids = ["#sample/%d" % i for i in range(1, len(samples) + 1)]
    if sids != expected_sids:
        sample_id_fail.append((n, sids))
    # declared factors
    declared = set(f.get("@id") for f in study.get("studyFactors", []))
    referenced = set()
    for s in samples:
        for fv in s.get("factorValues", []):
            cat = fv.get("category")
            if isinstance(cat, dict):
                referenced.add(cat.get("@id"))
    undeclared = referenced - declared
    if undeclared:
        factor_fail.append((n, sorted(undeclared)))
    # derivedFromSample check
    valid_sample_ids = set(sids)
    for name, dds in datafile_rows(study):
        if dds == "unassigned":
            continue
        if dds.startswith("#sample/") and dds in valid_sample_ids:
            continue
        dds_fail.append((n, name, dds))
    # file partitioning
    orig = original_files(n)
    dnames = [name for name, _ in datafile_rows(study)]
    so, sd = set(orig), set(dnames)
    ghost = sorted(so - sd)
    missing_f = sorted(sd - so)
    if ghost or missing_f:
        filepart_fail.append((n, {"ghost": ghost, "missing": missing_f}))

emit("  valid JSON: %d/%d parse" % (EXPECTED_N - len(json_fail), EXPECTED_N))
for n, e in json_fail:
    emit("    FAIL study_E%d: %s" % (n, e))
emit("  sequential sample IDs: %s" % ("PASS" if not sample_id_fail else "FAIL"))
for n, sids in sample_id_fail:
    emit("    FAIL study_E%d: %s" % (n, sids[:12]))
emit("  declared-factor references: %s" % ("PASS (0 undeclared)" if not factor_fail else "FAIL"))
for n, u in factor_fail:
    emit("    FAIL study_E%d: undeclared %s" % (n, u))
emit("  derivedFromSample (no '#workflow' / invalid): %s" % ("PASS" if not dds_fail else "FAIL"))
for n, name, dds in dds_fail[:20]:
    emit("    FAIL study_E%d: %s -> %s" % (n, name, dds))
emit("  full file partitioning (no ghost/missing): %s" % ("PASS" if not filepart_fail else "FAIL"))
for n, info in filepart_fail[:20]:
    emit("    FAIL study_E%d: ghost=%s missing=%s" % (n, info["ghost"][:5], info["missing"][:5]))
sweep_ok = not (json_fail or sample_id_fail or factor_fail or dds_fail or filepart_fail)
emit("  RESULT: %s" % ("PASS" if sweep_ok else "FAIL"))

# ---- 3. CONTENT SPOT-CHECKS ------------------------------------------------
emit("")
emit("[3] CONTENT SPOT-CHECKS (%d studies)" % len(SPOT_CHECKS))
for n, why in sorted(SPOT_CHECKS.items()):
    try:
        study = load_study(n)
    except Exception as e:
        emit("  study_E%d [%s]: ERROR loading: %s" % (n, why, e))
        continue
    samples = sample_ids(study)
    treatments = set()
    conc_bad = []
    for s in samples:
        for fv in s.get("factorValues", []):
            cat = fv.get("category", {})
            cid = cat.get("@id") if isinstance(cat, dict) else None
            val = fv.get("value", {})
            av = val.get("annotationValue")
            if cid == "#factor/treatment":
                treatments.add(av)
            if cid == "#factor/concentration":
                # must be clean numeric with unit
                try:
                    float(av)
                except (TypeError, ValueError):
                    conc_bad.append(av)
                unit = val.get("unit")
                if unit:
                    uname = unit.get("annotationValue")
                    uacc = unit.get("termAccession", "")
                    exp = UNIT_TERMS.get(uname)
                    if exp and exp not in uacc:
                        conc_bad.append("%s(unit %s !~ %s)" % (av, uname, exp))
    assays = study.get("assays", [])
    assay_info = []
    for a in assays:
        mt = a.get("measurementType", {})
        assay_info.append((a.get("name"), mt.get("annotationValue"), mt.get("termAccession", "")))
    # check assay ontology
    onto_bad = []
    for aname, mav, mac in assay_info:
        low = (mav or "").lower()
        for key, exp in ASSAY_ONTOLOGY.items():
            if key.lower() in low:
                if exp not in mac:
                    onto_bad.append("%s(%s !~ %s)" % (mav, mac, exp))
                break
    emit("  study_E%d [%s]" % (n, why))
    emit("    title: %s" % study.get("title", "")[:110])
    emit("    samples=%d treatments=%s" % (len(samples), sorted(t for t in treatments if t)))
    emit("    assays: %s" % "; ".join("%s[%s]" % (a[0][:30], a[2].split("/")[-1]) for a in assay_info))
    notes = []
    if conc_bad:
        notes.append("CONC_ISSUES=%s" % conc_bad)
    if onto_bad:
        notes.append("ONTO_ISSUES=%s" % onto_bad)
    emit("    notes: %s" % ("; ".join(notes) if notes else "clean"))

# ---- 3b. DEFECT-SIGNATURE GREP (all 154) -----------------------------------
emit("")
emit("[3b] DEFECT-SIGNATURE GREP (all %d study.json)" % EXPECTED_N)
sig_hits = defaultdict(list)
for n in range(1, EXPECTED_N + 1):
    p = os.path.join(STUDIES_DIR, "study_E%d" % n, "study.json")
    if not os.path.isfile(p):
        continue
    try:
        with open(p, "r", encoding="utf-8") as fh:
            text = fh.read()
    except Exception:
        continue
    for sig in DEFECT_SIGNATURES:
        if sig in text:
            sig_hits[sig].append(n)
for sig in DEFECT_SIGNATURES:
    hits = sig_hits.get(sig, [])
    emit("  '%s': %d hit(s) %s" % (sig, len(hits), ("-> studies " + ",".join(str(x) for x in hits[:15])) if hits else "(clean)"))
grep_ok = all(len(sig_hits.get(sig, [])) == 0 for sig in DEFECT_SIGNATURES)
emit("  RESULT: %s" % ("PASS (0 hits)" if grep_ok else "FAIL"))

# ---- 4. PROCESSING REPORT --------------------------------------------------
emit("")
emit("[4] PROCESSING REPORT")
if os.path.isfile(PROC_REPORT):
    with open(PROC_REPORT, "r", encoding="utf-8") as fh:
        pr = json.load(fh)
    summ = pr.get("summary", {})
    errors = pr.get("errors", [])
    warnings = pr.get("warnings", [])
    emit("  summary: %s" % json.dumps(summ))
    emit("  errors: %d" % len(errors))
    for e in errors:
        emit("    ERROR: %s" % e)
    emit("  warnings: %d" % len(warnings))
    warn_classes = Counter()
    for w in warnings:
        # classify by prefix
        if "Missing technology type term source" in w:
            warn_classes["missing technology type term source"] += 1
        elif "No data files found" in w:
            warn_classes["no data files found"] += 1
        elif "publicReleaseDate" in w or "invalid date" in w:
            warn_classes["invalid/empty publicReleaseDate"] += 1
        elif "template check skipped" in w or "no study found" in w:
            warn_classes["no study found - template check skipped"] += 1
        elif "undeclared factor" in w:
            warn_classes["undeclared factor"] += 1
        else:
            warn_classes["other: " + w[:40]] += 1
    for k, v in warn_classes.most_common():
        emit("    warning class: %s : %d" % (k, v))
    # list non-benign warnings
    benign = ("Missing technology type term source", "No data files found",
              "publicReleaseDate", "invalid date", "template check skipped",
              "no study found")
    nonbenign = [w for w in warnings if not any(b in w for b in benign)]
    emit("  non-benign warnings: %d" % len(nonbenign))
    for w in nonbenign:
        emit("    NB: %s" % w)
else:
    emit("  processing_report.json NOT FOUND")

# ---- 5. TEST SUITE (recorded externally) -----------------------------------
emit("")
emit("[5] TEST SUITE")
emit("  (run separately: pytest tests/batch_processing/ tests/integration/ tests/e2e/ -x -q)")
emit("  expected: 516 passed")

# ---- 6. SUMMARY STATISTICS -------------------------------------------------
emit("")
emit("[6] SUMMARY STATISTICS")
tot_samples = 0
tot_files_orig = 0
tot_files_conv = 0
tot_assays = 0
tot_sources = 0
type_counter = Counter()
for n in range(1, EXPECTED_N + 1):
    p = os.path.join(STUDIES_DIR, "study_E%d" % n, "study.json")
    if not os.path.isfile(p):
        continue
    try:
        with open(p, "r", encoding="utf-8") as fh:
            study = json.load(fh)
    except Exception:
        continue
    samples = sample_ids(study)
    tot_samples += len(samples)
    tot_sources += len(study.get("materials", {}).get("sources", []))
    tot_files_orig += len(original_files(n))
    tot_files_conv += converted_file_count(n)
    assays = study.get("assays", [])
    tot_assays += len(assays)
    # type classification from assay measurementType annotationValues
    desc = (study.get("title", "") + " " + study.get("description", "")).lower()
    assay_types = set()
    for a in assays:
        mt = a.get("measurementType", {})
        assay_types.add((mt.get("annotationValue") or "").lower())
    joined = " ".join(assay_types) + " " + desc
    def has(*subs):
        return any(s in joined for s in subs)
    if has("flow cytometry", "facs"):
        type_counter["FACS"] += 1
    if has("tunel"):
        type_counter["TUNEL"] += 1
    if has("he_staining", "h and e", "h&e", "hematoxylin", "he staining"):
        type_counter["H&E/slides"] += 1
    if has("elisa"):
        type_counter["ELISA"] += 1
    if has("western blot", "wb", "nfkb"):
        type_counter["WB"] += 1
    if has("calcein", "viability"):
        type_counter["Calcein/viability"] += 1
    if has("endotoxin", "rfc", "lal"):
        type_counter["endotoxin/rFC"] += 1
    if has("spheroid", "sa_", "hrmvec_sa"):
        type_counter["SA spheroid"] += 1
    if has("microscopy", "fluorescen", "dapi", "slidescanner", "slide"):
        type_counter["microscopy/slides"] += 1

emit("  total studies: %d" % EXPECTED_N)
emit("  total samples: %d" % tot_samples)
emit("  total sources: %d" % tot_sources)
emit("  total assays: %d" % tot_assays)
emit("  total files (original): %d" % tot_files_orig)
emit("  total files (converted): %d" % tot_files_conv)
emit("  total files (orig+conv): %d" % (tot_files_orig + tot_files_conv))
emit("  experiment type distribution (a study may count in several):")
for k, v in type_counter.most_common():
    emit("    %s : %d" % (k, v))

# ---- OVERALL ---------------------------------------------------------------
emit("")
emit("=" * 78)
overall = (completeness_refs_ok and completeness_folders_ok and completeness_source_ok
           and sweep_ok and grep_ok)
emit("OVERALL: %s" % ("PASS" if overall else "FAIL"))
emit("=" * 78)

report = "\n".join(lines)
os.makedirs(os.path.dirname(REPORT_OUT), exist_ok=True)
with open(REPORT_OUT, "w", encoding="utf-8") as fh:
    fh.write(report + "\n")
print(report)
print("\n[written to %s]" % REPORT_OUT)
sys.exit(0 if overall else 1)