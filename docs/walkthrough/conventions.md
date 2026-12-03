# Data Conventions — Prepare for a Clean First Conversion

> **Status**: current. Companion to the [installation guide](../INSTALLATION.md)
> and the [walkthrough index](README.md). These are **recommendations**, not
> validation rules: the importer and pipeline stay permissive, and a messy
> source usually still converts — it just converts into something you then have
> to fix by hand.

This document is the "read this before you point the tool at a folder"
checklist. It explains what the detector recognises, how to lay out experiment
folders, how to format ELN records so conditions parse cleanly, how the parsed
values land in ISA-JSON, and what goes wrong most often in real conversions.

All examples are deliberately generic placeholders. Your profile supplies the
real vocabulary — construct names, agent names, assay keywords, naming rules.

---

## 1. What "a perfect first conversion" means

A clean first pass usually means all five of these are true:

1. The detector names the input kind correctly on the first try.
2. Sample count, assay count, and file count match what you expect before you
   look at the output.
3. Factor values (treatment, concentration, controls, time points, …) are
   parsed from the source, not invented or dropped.
4. Validation reports no blocking errors — warnings you can explain.
5. Nothing needs renaming after the run to be understandable.

Each convention below exists to protect one of those outcomes.

---

## 2. Dataset formats the detector recognises

Run detection before anything else:

```bat
isa-json-steward-batch --data-root "C:\path\to\input" --detect-only
python -m utils.batch --data-root "C:\path\to\input" --detect-only --json
```

| Detected kind | What it looks like | Next step |
|---------------|--------------------|-----------|
| `experiment_folders` | Top-level folders whose names match the experiment pattern (neutral default `^E(\d+)`), each holding data files | Run the batch pipeline directly. |
| `researchspace_eln` | `doc_*` folders of `archivalDocument` XML, optionally with `manifest.txt`, `documentSchema.xsd`, `folderTree.xml` | Select it in the GUI batch dialog and press Start (materializes + converts). Headless: `python -m utils.batch.eln_archive` then batch the staging tree. |
| `eln_staging` | A tree materialized by `utils.batch.eln_archive`: payload folders with sibling `<folder>.eln.json` sidecars | Select it directly; the GUI passes the exact staged folder names to the pipeline (no pattern needed). |
| `investigation` | A JSON document containing a `studies` array | Open/inspect it; it is an output, not a data root. |
| `profile` | A directory with `profile.json` and `config/` | Pass it with `--profile`; it is not a data root. |
| `mixed` | Several families side by side | Select the specific root instead of the parent. |
| `empty` / `not_found` / `unknown` | Nothing to see, wrong path, or no known signature | Fix the path or prepare the folder as below. |

**Keep one dataset family per root.** A folder that contains both a
`doc_*` ELN export and `EXP…` experiment folders detects as `mixed`, and
`mixed` is a stop sign, not a merge instruction.

**The experiment pattern is yours to set.** Detection and the pipeline use the
profile's `experiment_folder.pattern` (neutral default `^E(\d+)`). The GUI batch
dialog has an **Experiment folder pattern** field for exceeding that default
(for example `^(EXP\d+)`); the CLI equivalent is `--experiment-pattern`.
Materialized ELN staging no longer needs a pattern override: the GUI (and
`--folders`) pass the exact staged folder names. Leaving the field at the
profile default is the right choice when the profile already declares the
naming rule.

---

## 3. Experiment-folder conventions

### 3.1 One experiment per top-level folder

```text
dataset/
├── EXP001_FACS_dose-response/
│   ├── FACS/
│   │   └── EXP001_PROT-A_AGENT-X_10uM_rep1.fcs
│   └── NOTES/
│       └── acquisition_notes.txt
├── EXP002_microscopy_time-course/
│   └── ...
└── EXP003_ELISA_cytokine-panel/
    └── ...
```

Rules of thumb:

- **One experiment = one folder** at the top level. Do not nest a second
  dataset inside it; nested/duplicated exports are the most common source of
  doubled file counts.
- **One prefix, one style.** Choose `EXP<number>_` (or the pattern your
  profile declares) and keep it for every folder in the dataset.
- **ASCII and underscores.** `EXP001_FACS_dose-response` is safe.
  `EXP001 FACS (Dosis–Response)` invites shell, regex and encoding problems.
  Avoid spaces, commas, parentheses, `µ`, and locale-specific decimal commas
  in folder and file names.
- **No version suffixes.** `_final`, `_neu`, `_v2`, `_copy` belong in the ELN,
  not in the folder name; they break the stable experiment-id match.
- **One assay family per folder.** If a single experiment really contains
  FACS plus microscopy, split the data into `FACS/`, `Microscopy/`, `ELN/`
  subfolders so classification and file-to-sample mapping stay unambiguous.

### 3.2 Put conditions in names you control

Folders and files are metadata inputs. A file name that states the condition
converts better than one that comments "see lab book".

Recommended file-name shape:

```text
<sample>_<agent>_<concentration><unit>_<timepoint>_<replicate>.<ext>

sample_A_control_0uM_24h_rep1.fcs
sample_B_AGENT-X_10uM_24h_rep1.fcs
sample_C_AGENT-X_10uM_48h_rep2.fcs
```

- **One biological sample per file.** Do not encode two conditions in one
  name or one file.
- **State the unit** in the name when the name carries a concentration
  (`10uM`, `0.5mM`, `1mg/ml`, `2%`).
- **Name controls explicitly**: `control`, `vehicle`, `untreated`,
  `pos-control`, `neg-control`. A control that is only described in prose is
  usually parsed as an ordinary sample.
- **Name timepoints consistently**: `0h`, `6h`, `24h`, `48h`. Mixed forms
  (`24hr`, `day1`, `d1`) are harder to normalise.
- **Include a replicate token** (`rep1`, `n1`, `_1of3`) when replicates are
  separate files.

### 3.3 Raw versus derived, and attachments

- Keep **raw acquisitions** and **derived/processed** outputs in separate
  subfolders (`FACS/` vs `FACS/processed/`, `Microscopy/raw` vs
  `Microscopy/derived`). Mixing them inflates file counts and confuses the
  original/converted split.
- **One acquisition per file.** Do not export several wells/fields into one
  vendor file unless that is genuinely one acquisition.
- **Remove temp and lock files** before conversion: `~$*` (Office lock),
  `*.tmp`, `*.bak`, `Thumbs.db`, `.DS_Store`. These are counted as data.
- **Attachments**: give the companion document the same stem as the data it
  describes (`EXP001_conditions.xlsx` next to the `EXP001_*` files), and keep
  it inside the experiment folder rather than in a shared "documents" tree.
- **Supported raw types**: FCS, PNG/TIFF/JPG, XLSX/CSV, DOCX for narrative, and
  CZI/SVS/NDPI/LIF when the `conversion` extra is installed.

### 3.4 What to check before pointing the pipeline at a dataset

```bat
REM Expect experiment_folders, with the folder and file counts you anticipate
isa-json-steward-batch --data-root "C:\path\to\dataset" --detect-only
```

If the detected count is much larger than the number of experiments you
intended, look for nested exports or a duplicated backup folder before
converting.

---

## 4. ELN record formatting

The ELN importer and the generator are tolerant, but they can only parse what
the record actually states. A record written for a human reader implicitly
assumes context the parser does not have.

### 4.1 Export the complete archive

Export so the archive contains everything the importer needs:

- the archive **manifest** / document index;
- the **schema** file (`documentSchema.xsd`) if the export produces one;
- one **document folder per record** (`doc_*`);
- the **attachment binaries** alongside the document XML;
- inline images, if the record uses them.

A record whose XML is present but whose attachment binary is missing still
materializes, but the attachment ledger will mark it missing. Check the export
summary line ("attachments present / missing") before converting.

The GUI one-step flow is **Run Batch Pipeline → select the unzipped export →
Start**; the optional headless preview is:

```bat
python -m utils.batch.eln_archive --archive "C:\path\to\eln-export" --staging ".\staging" --dry-run
```

`--dry-run` prints the plan and writes only the index; run it first every time.

### 4.2 One document per experiment

- **One record = one experiment** (or one coherent condition series). Splitting
  a single experiment across several records produces several studies you then
  have to reconcile.
- **Remove or mark empty records.** Empty documents are skipped by default;
  `--include-empty` forces them through and usually creates noise studies. If a
  record is a placeholder, delete it from the export or leave it empty on
  purpose.
- **Do not duplicate a record** to add a variant. Variants belong in the
  condition list of the original.

### 4.3 A descriptive title template

Use a title that states the science, not just a date:

```text
PROT-A + AGENT-X dose response in assay-A (2026-01-15)
PROT-B vehicle control series — assay-B — 24 h (2026-02-03)
```

A recommended generic structure:

```text
<construct/protein> + <agent> <concentration> — <assay> — <timepoint> (<date>)
```

The date alone is the weakest possible title: it tells the parser and the
reader nothing about the factor axis.

### 4.4 Condition lines in one consistent grammar

Pick one grammar per ELN export and apply it to every condition line:

```text
Well (n) treatment dose + agent dose + excipient dose
```

Example block:

```text
Well 1  PROT-A 10 uM + vehicle 0.1 %                — 24 h, 37 °C
Well 2  PROT-A 10 uM + AGENT-X 1 uM + vehicle 0.1 % — 24 h, 37 °C
Well 3  PROT-A 10 uM + AGENT-X 3 uM + vehicle 0.1 % — 24 h, 37 °C
Well 4  control (untreated)                          — 24 h, 37 °C
```

Rules that make the grammar parse reliably:

- **One condition per line.** Do not describe three wells inside one sentence.
- **Explicit units** on every quantity: `µM`, `mM`, `nM`, `%`, `mg/ml`, `h`,
  `°C`. Write `10 µM`, not `10` and not `ten micromolar`.
- **Consistent decimals and separators**: `0.5`, `1.0`, `1:10`. Avoid a
  decimal comma in a comma-separated line; the parser has to guess which comma
  is which.
- **Say whether a concentration is stock or working.** "10 mM stock, used at
  10 µM" is unambiguous; "10 mM" alone may be read as the working dose.
- **State dilution ratios explicitly** when a sample is diluted: `1:10`,
  `1:2 in medium`.
- **Mark controls explicitly**: `C+`, `C-`, `vehicle`, `untreated`,
  `without AGENT-X`, `ohne AGENT-X`. Absence is a condition and should be
  written, not left as a blank cell.
- **State temperature and time** once per block if they apply to all wells, and
  per line if they differ.
- **Prefer a table or a list** over long prose. A table with a header row is
  the easiest structure to parse and the easiest to review.

Suggested table columns (use the subset that applies):

```text
well | sample_id | treatment | concentration | unit | excipient | control | replicate | time | temperature | dilution | modifier
```

- Put **units in their own column** where the ELN supports columns; otherwise
  attach them to the value.
- Put **modifiers in their own column or token** (`after SEC`, `cleaved`,
  `without MBP`), never concatenated into the treatment name.
- Use one row per condition. `n=3` or `rep1..rep3` belongs in the replicate
  column, not only in file names.

### 4.5 Attachments inside the record

- Attach the **raw data** and the **processed summary**; do not rely on inline
  images alone.
- Name attachments with the same stem as the condition or data file
  (`EXP001_conditions.xlsx`, `EXP001_plate-map.csv`).
- Keep the attachment ledger honest: a missing binary should be reported as
  missing, not silently dropped.
- Record the **instrument, acquisition date, and software version** in the
  narrative or the metadata file; they are part of provenance.

### 4.6 Where the vocabulary comes from

Construct names, agent aliases, assay keywords, control formulations, and
naming rules are **profile vocabulary**. The core guide shows the generic
grammar; the profile decides that `AGENT-X` is a known agent, that `C+` means
positive control, and that `assay-A` maps to a particular template. If a term
is not in the profile, it degrades to free text — not to an error.

---

## 5. Mapping to ISA-JSON

### 5.1 One condition line becomes one sample plus factor values

Source line:

```text
Well 3  PROT-A 10 uM + AGENT-X 1 uM + vehicle 0.1 %  — 24 h, 37 °C
```

Conceptual mapping (shape simplified for readability):

```text
materials.samples[]
├── name:            sample_C_AGENT-X_1uM_W3
├── derivesFrom:     source PROT-A (plus the ELN record reference)
└── factorValues[]
    ├── treatment        = AGENT-X            (the agent under test)
    ├── concentration    = 1 micromolar       (AGENT-X, with unit)
    ├── excipient        = vehicle, 0.1 %     (formulation component)
    ├── control_type     = —                  (no control token on this line)
    ├── time_point       = 24 h
    ├── dilution_ratio   = —                  (no dilution stated)
    └── modifier         = —                  (no presence/absence qualifier)
```

The same record's control line:

```text
Well 4  control (untreated) — 24 h, 37 °C
```

maps to a sample whose `control_type` is explicit and which carries the time
point but no treatment concentration.

Factor names the generator understands include `treatment`, `concentration`
(and per-agent `*_concentration` variants), `excipient`, `control_type`,
`time_point`, `dilution_ratio`, `modifier`, `well`, `process_step`, and
`incubation_temperature`. Extra factor names in a profile are carried through
as declared factors.

### 5.2 Attachments and data files become assay data files

```text
assays[]
├── measurementType / technologyType   (from classification + profile template)
├── processSequence[]                  (the steps the record describes)
└── dataFiles[]
    ├── original attachment  → comments: "Original file", "File format: XLSX"
    └── converted derivative → comments: "File format: CSV", "derivedFromSample: …"
```

Practical consequences:

- An attachment that is **not** in the export cannot become a data file; the
  ledger records it as missing.
- A file that is in the folder but **not named after a sample** may attach to
  the record as a whole rather than to a specific sample. Name files after the
  sample they describe if per-sample linkage matters.
- Converted derivatives inherit the original stem, so a clean stem produces a
  clean pair (`…_rep1.fcs` → `…_rep1.csv`).

### 5.3 Process sequence

`processSequence[]` is built from the steps the record states (treatment,
incubation, acquisition, …). Records that describe steps in prose ("cells were
treated, then incubated, then acquired") produce a generic chain; records with
explicit step names and parameters produce a specific one. If the process
chain matters for your use case, write the steps as a list with parameters.

---

## 6. Pre-conversion checklist

Run this before every first conversion of a dataset or ELN archive.

- [ ] **Profile is correct.** The status bar / CLI profile identity is the one
      you intend, and you passed `--profile` explicitly rather than relying on
      auto-discovery.
- [ ] **Detector confirms the kind.** `--detect-only` says
      `experiment_folders`, `researchspace_eln`, or `investigation` — not
      `mixed`, `unknown`, or `empty`.
- [ ] **Dry-run or materialize first** for ELN input
      (`eln_archive --dry-run`), and confirm the record count and attachment
      summary.
- [ ] **Expected counts are known.** You know roughly how many experiments,
      samples, assays, and files should come out; you can compare after the run.
- [ ] **Units and controls are explicit** in names or condition lines, with
      one unit style per dataset.
- [ ] **No lock or temp files** (`~$*`, `*.tmp`, `*.bak`, OS metadata) in the
      source tree.
- [ ] **Attachments are present** and named after the sample/condition they
      describe.
- [ ] **Raw and derived data are separated**, and there is exactly one copy of
      each experiment.
- [ ] **Output location and investigation id are chosen** (`--output-dir`,
      `--investigation-id`), and they do not overwrite an existing run you
      care about.
- [ ] **Profile binding decision made.** Use `--bind-profile` (or the GUI
      checkbox) if this investigation should record which profile produced it.
- [ ] **Validation plan decided.** Default layers, a subset via
      `--validation-layers`, or `--skip-validation` for a quick structural
      check — but review `processing_report.json` before trusting the run.

### After the run

- [ ] Counts match expectations (experiments → studies, files → data files).
- [ ] Factor values are parsed, not blank, and controls are identifiable.
- [ ] `processing_report.json` shows no blocking layer failures; every warning
      has an explanation.
- [ ] Open the investigation in the GUI and spot-check one study's Materials
      and Files pages against the source.

---

## 7. Common causes of manual rework

Observed repeatedly in real conversions, in rough order of frequency:

| Cause | What it produces | Avoid it by |
|-------|------------------|-------------|
| Conditions written only as prose | Samples with a treatment but no concentration/control axis | One condition per line or table row, explicit units. |
| Ambiguous construct vs agent | `treatment` pointing at the wrong molecule | Separate tokens for construct and agent; let the profile declare which is the treatment. |
| Stock and working concentration not distinguished | Concentration off by 1000× | Write "stock … used at …" explicitly. |
| Controls not named | Controls converted as ordinary samples | Use `control`/`vehicle`/`untreated`/`C±` tokens. |
| One file contains several conditions | Fewer samples than conditions | One sample per file. |
| Duplicated or nested exports | Doubled file counts, repeated studies | One copy per experiment; separate root per dataset family. |
| Version-suffixed folder names | Experiment id mismatch, duplicate studies | Put versions in the ELN; keep folder names stable. |
| Missing attachment binaries | Data files silently absent from the study | Export attachments; check "missing" in the dry-run summary. |
| `~$`/lock/temp files in the source | Phantom data files | Clean the tree before scanning. |
| Mixed assay families in one folder | Wrong or generic classification | Split into `FACS/`, `Microscopy/`, `ELISA/` subfolders. |
| Units in inconsistent styles | Unit normalisation guesses | One unit style per dataset; units attached to values. |
| Materialized ELN folders vs `^E(\d+)` | Nothing converts; "unknown folder" | Select the staging root in the GUI; it detects as `eln_staging` and the exact folders are passed automatically. Headless: use `--folders` (exact names) instead of a pattern. |
| Wrong or incomplete profile | Generic classification, empty templates | Pass `--profile` and fix "falling back to core config" warnings. |
| Long/Unicode paths on Windows | Write or read failures | Short ASCII roots, `set "PYTHONUTF8=1"`. |

Most of these are cheaper to fix in the source data than in the generated
JSON. When in doubt, run detection and a dry-run, compare counts, and fix the
source before converting.

---

## 8. Related documentation

- [Installation Guide](../INSTALLATION.md) — install, profiles, both workflows,
  troubleshooting.
- [Walkthrough index](README.md) — the generic guided path. The illustrated
  real-data walkthrough (annotated GUI captures, two real conversions,
  annotated `study.json` excerpts) is published with the external profile at
  `<profile-root>/docs/walkthrough/README.md`.
- [User Workflow Guide](../USER_WORKFLOW_GUIDE.md) — conceptual GUI and batch
  workflow.
- [Directory Structure](../DIRECTORY_STRUCTURE.md) — repository and output
  layout.
