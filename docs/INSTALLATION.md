# Installation Guide

> **Status**: current. This is the detailed, platform-aware installation guide.
> [`SETUP_GUIDE.md`](SETUP_GUIDE.md) remains as a short quick-reference; where
> the two disagree, this guide wins (see [What this guide supersedes](#what-this-guide-supersedes)).

This guide takes you from a clean machine to a running ISA-JSON Data Steward:
the desktop GUI, the batch pipeline, the optional observability tooling, an
external profile, and a first conversion from either of the two supported data
workflows.

Nothing here modifies product code, and no part of the install writes into a
dataset you point at.

---

## 1. Overview and requirements

ISA-JSON Data Steward is a PyQt6 desktop application plus a command-line
toolkit for producing ISA-JSON investigation metadata from experimental data.
It is **domain-agnostic by design**: the core ships neutral mechanisms and
neutral defaults. Anything project-specific — assay vocabulary, factor rules,
templates, ontologies, ELN parsing — is supplied by an **external profile**
([section 3](#3-profiles)).

### 1.1 Minimum requirements

| Requirement | Value | Notes |
|-------------|-------|-------|
| Python | **3.11 or 3.12** | [`pyproject.toml`](../pyproject.toml) declares `requires-python = ">=3.11"` and classifies 3.11 and 3.12. 3.13 is not verified. |
| pip | Recent `pip` inside a virtual environment | The commands below use `python -m pip` so the interpreter is unambiguous. |
| Git | Any recent version | Needed to clone the repository. |
| Disk | ~1 GB for the install; data-dependent beyond that | Converted microscopy files can be large — see [section 6](#6-where-data-lives). |
| Network | Optional | Only needed for `pip install`, and for the optional OLS validation layer. Everything else runs offline. |

### 1.2 Operating systems

| OS | Status | Notes |
|----|--------|-------|
| Windows 10/11 | Primary development platform | Commands below are shown in `cmd.exe` form. PowerShell notes are inline where they differ. |
| macOS | Supported by PyQt6 | Qt on macOS may require the usual OS-level toolkit permissions for GUI apps; no extra project steps. |
| Linux | Supported by PyQt6 | A desktop session (X11/Wayland) is required for the GUI; headless servers need the offscreen platform, see [section 8](#8-troubleshooting). |

### 1.3 Two ways to run, one code base

| Surface | Entry point | Typical use |
|---------|-------------|-------------|
| GUI | `isa-json-steward-gui` (`gui.main:main`) | Inspect, edit, validate, and drive the batch pipeline interactively. |
| Batch / CLI | `isa-json-steward-batch` (`utils.batch.batch_processor:main`) | Scriptable, repeatable conversion of experiment folders or materialized ELN records. |

Both read the same configuration and the same profile.

---

## 2. Installation

### 2.1 Clone the repository

```bat
git clone <repository-url> isa-json-steward
cd isa-json-steward
```

On Windows, if Git refuses to operate inside a mounted or network share with a
"dubious ownership" error, mark the checkout trusted once:

```bat
git config --global --add safe.directory "%CD%"
```

### 2.2 Create and activate a virtual environment

Windows `cmd.exe`:

```bat
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
```

PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

macOS / Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

### 2.3 Install the package (editable)

```bash
python -m pip install -e .
```

This installs the runtime dependencies (PyQt6, rdflib, Biopython, Pillow,
openpyxl, pandas, isatools, python-docx) and both console scripts.

**Install from the repository root.** The `-e .` form is what puts `gui` and
`utils` on the import path; running the commands from another directory
produces `ModuleNotFoundError: gui`.

### 2.4 Optional extras

Extras are declared in [`pyproject.toml`](../pyproject.toml). Install only what
you need; they are additive.

| Extra | What it adds | When you need it |
|-------|--------------|------------------|
| `dev` | pytest, pytest-qt, pytest-xdist, pytest-cov, black, isort, mypy, flake8, bandit, safety, pre-commit | Contributors and test runs. |
| `agent` | `mcp` (1.x FastMCP line) | `python -m gui.agent_tools mcp-serve`. The one-shot toolkit commands (`pages`, `dump`, `screenshot`) work **without** it. |
| `ontology` | `owlready2`, `pyshacl` | SHACL and OWL validation layers. Without it those layers report `skipped`, they do not fail. |
| `conversion` | `czifile`, `fcsparser`, `tifffile`, `openslide-python`, `openslide-bin`, `readlif` | CZI, whole-slide (`svs`/`ndpi`), LIF and heavy FCS conversion. Plain FCS/PNG/TIFF/XLSX work without it. |

Recommended combinations:

```bat
REM GUI + batch + developer tooling + observability (most common)
python -m pip install -e ".[dev,agent]"

REM Everything, including microscopy conversion and ontology validation
python -m pip install -e ".[dev,agent,conversion,ontology]"
```

macOS / Linux use the same quoted form:

```bash
python -m pip install -e ".[dev,agent]"
```

> The `dev` extra pins `PyQt6<6.12` so the mypy gate can parse the shipped
> type stubs. Runtime installs that omit `dev` are not affected by the cap.

### 2.5 Verify the installation

```bat
python -m pip show isa-json-steward
python -c "import PyQt6; print(PyQt6.QtCore.PYQT_VERSION_STR)"

isa-json-steward-gui --help
isa-json-steward-batch --help
python -m utils.batch --help
```

All three `--help` calls should print usage and exit 0 without opening a
window. A successful `isa-json-steward-batch --help` lists `--data-root`,
`--output-dir`, `--profile`, `--detect-only`, `--folders`,
`--experiment-pattern`, `--no-link-output`, and `--bind-profile` — if those are
missing you are running a different installation.

Optional observability smoke test (boots the real GUI offscreen, prints JSON,
exits):

```bat
set "QT_QPA_PLATFORM=offscreen"
python -m gui.agent_tools pages
```

### 2.6 Updating the install

```bash
git pull
python -m pip install -e ".[dev,agent]"
```

Re-running `pip install -e` after a dependency change is what refreshes the
extras; pulling code alone does not install new packages.

### 2.7 Uninstalling

```bash
python -m pip uninstall isa-json-steward
```

Uninstalling removes the package and the two console scripts. It does **not**
touch your data: `investigations/`, `staging/`, your `--output-dir`, external
profile directories, and datasets are ordinary files outside the package.
Delete the virtual environment to undo every dependency.

---

## 3. Profiles

A profile is a **separate, private directory** — typically its own repository —
and is never committed to the core project. It carries the domain vocabulary
the neutral core deliberately does not have.

### 3.1 Profile layout

```text
my-profile/
├── profile.json          # id/name/version/namespace, optional plugins + schemas
├── config/               # experiment patterns, factor rules, assay registry, ...
├── templates/            # assay / protocol templates
├── ontologies/           # OWL/Turtle ontology and SHACL shapes
└── scripts/              # optional Python plugin modules
```

`profile.json` keys are all optional except that the file is what marks a
directory as a profile. The neutral core profile is
[`config/profile.json`](../config/profile.json) (`"id": "neutral"`,
`"name": "default"`). A real profile sets a stable `id` and a human `name`:

```json
{
  "id": "example-profile",
  "name": "Example domain profile",
  "version": "1.0.0",
  "namespace": "https://example.org/onto#"
}
```

### 3.2 Selection order (varies slightly by entry point)

This follows the code, not the older docs:

| Surface | Order |
|---------|-------|
| **GUI** (`isa-json-steward-gui`, `python -m gui.main`) | 1. `--profile PATH` → 2. `ISA_STEWARD_PROFILE` → 3. alphabetically first `*-profile/` directory in the repo root → 4. neutral core. |
| **Batch** (`isa-json-steward-batch`, `python -m utils.batch`) | `--profile PATH`, otherwise the neutral core. The batch CLI does **not** read `ISA_STEWARD_PROFILE` and does **not** auto-discover `*-profile/`. |
| **ELN archive importer** (`python -m utils.batch.eln_archive`) | `--profile PATH` → `ISA_STEWARD_PROFILE` → neutral. |

Two consequences worth knowing:

- With more than one `*-profile/` directory present, the GUI silently picks the
  alphabetically first one. **Always pass `--profile` explicitly** when the
  choice matters.
- A batch run without `--profile` is not broken, but it uses neutral rules. If
  you expected project vocabulary in the output, check the command line first.

### 3.3 Pointing at a profile

Windows `cmd.exe` (`set "VAR=value"` — the quoted form matters, see
[section 8](#8-troubleshooting)):

```bat
set "PROFILE_ROOT=C:\path\to\my-profile"
set "ISA_STEWARD_PROFILE=%PROFILE_ROOT%"

isa-json-steward-gui --profile "%PROFILE_ROOT%"
isa-json-steward-batch --data-root "C:\path\to\data" --output-dir ".\output" --profile "%PROFILE_ROOT%"
```

macOS / Linux:

```bash
export PROFILE_ROOT=/path/to/my-profile
export ISA_STEWARD_PROFILE="$PROFILE_ROOT"

isa-json-steward-gui --profile "$PROFILE_ROOT"
isa-json-steward-batch --data-root /path/to/data --output-dir ./output --profile "$PROFILE_ROOT"
```

The GUI has **no profile selector**. The active profile is read-only
information, shown in the status bar, the dashboard's *Current Context*, and
the Settings page. Switching profiles means relaunching with a different
`--profile`.

### 3.4 What degrades without a profile

Nothing crashes; specificity drops. With the neutral core:

- experiment classification uses generic name/file-type/structure signals;
- factor extraction uses generic rules, with no project aliases;
- ELN prose mining and ELN semantics are no-ops;
- templates and ontologies pages are empty or minimal;
- the profile identity reads `neutral (core)`.

Missing **individual config files** inside a profile fall back to the core
`config/` with a `WARNING`, so an incomplete profile is visible in the log
rather than silent.

### 3.5 Strict mode

`ProfileLoader(..., strict=True)` raises `ProfileConfigError` instead of
falling back for any config file the profile does not provide. This is for CI
and production profiles where a silent fallback would be a defect. It is not
exposed as a CLI flag or GUI setting; treat it as a library/production-profile
option. A `profile.json` `min_core_version` newer than the installed core also
raises `ProfileConfigError` at startup.

---

## 4. First launch

### 4.1 GUI

```bat
isa-json-steward-gui --profile "%PROFILE_ROOT%"
```

or, equivalently:

```bat
python -m gui.main --profile "%PROFILE_ROOT%"
```

Check, in this order:

1. **Status bar** — a profile badge reading `Profile: <name> (<id>)`, or
   `Profile: neutral (core)`. Hover it for the profile root, source, namespace
   and any files served from the core defaults.
2. **Dashboard** — *Current Context* shows the same identity; counts are
   empty on a fresh checkout, which is expected.
3. **Sidebar** — ten pages: Dashboard, Studies, Process Sequence, Materials,
   Assays, Files, Images, Ontology, Templates, Settings.
4. **Settings** — the *Active Profile* section is read-only and should match
   the status bar.
5. **Templates / Ontology** — empty pages almost always mean "no complete
   profile is active", not a broken install.

There is no automatic directory scaffolding on launch beyond what an action
needs: `investigations/` appears when the first investigation is created (or
the first batch output is written), and `templates/`/`ontologies/` come from
the active profile.

### 4.2 Batch / CLI

```bat
isa-json-steward-batch --help
isa-json-steward-batch --data-root "C:\path\to\data" --detect-only
isa-json-steward-batch --data-root "C:\path\to\data" --detect-only --json
```

`--detect-only` inspects the root, prints what kind of input it is, and exits
without converting anything. `--json` (only valid together with
`--detect-only`) prints the machine-readable report for scripts.

Detected kinds are `researchspace_eln`, `experiment_folders`, `eln_staging`,
`investigation`, `profile`, `mixed`, `empty`, `not_found`, and `unknown`.
Detection is generic and works with or without a profile. `eln_staging` means
the root is a tree materialized by `utils.batch.eln_archive` (payload folders
with sibling `<folder>.eln.json` sidecars); the summary counts documents,
condition lines and attachments (with missing binaries), so it is safe to run
the batch conversion on it once the experiment pattern matches the folder names
(or the profile default does).

---

## 5. Two data workflows

### 5.1 Workflow A — experiment-folder dataset

Use this when your data is already a tree of experiment folders, one per
experiment, each containing its raw files (FCS, CZI/TIFF, XLSX, PNG, …).

```bat
REM 1. Confirm the input kind
isa-json-steward-batch --data-root "C:\path\to\dataset" --detect-only

REM 2. Convert (all folders that match the experiment pattern)
isa-json-steward-batch ^
  --data-root "C:\path\to\dataset" ^
  --output-dir ".\output" ^
  --profile "%PROFILE_ROOT%" ^
  --investigation-id inv_example ^
  --bind-profile
```

Restrict the run without copying data anywhere:

```bat
REM Only these folders (exact name, or an experiment id such as EXP001)
isa-json-steward-batch --data-root "C:\path\to\dataset" --output-dir ".\output" ^
  --folders EXP001 EXP002 --profile "%PROFILE_ROOT%"

REM Everything except these
isa-json-steward-batch --data-root "C:\path\to\dataset" --output-dir ".\output" ^
  --exclude-folders EXP042 --profile "%PROFILE_ROOT%"
```

`--folders` and `--exclude-folders` are the CLI answer to "I only want one
experiment"; the GUI batch dialog currently has no folder picker.

Outputs:

```text
output/
├── processing_report.json
└── inv_example/
    ├── inv_example.json
    ├── directory_manifest.json
    └── studies/
        └── study_EXP001/
            ├── study.json
            ├── files/
            │   ├── original/
            │   └── converted/
            └── assays/
```

By default the pipeline also registers the output directory in
`investigations/` (a directory symlink — a junction on Windows) so the GUI pages
can list batch-created investigations. For scratch or demo output written with
`--output-dir tmp/...`, add `--no-link-output` (GUI: **Do not register output in
investigations**). The output directory, its manifests and
`processing_report.json` are still written; `investigations/` is left untouched.

### 5.2 Workflow B — ResearchSpace ELN archive

A ResearchSpace ELN export is **not** a data root. Detect it, materialize it
into experiment folders, then run the batch pipeline on the materialized tree.

```bat
REM 1. Detect (read-only; prints a summary and exits)
python -m utils.batch --data-root "C:\path\to\eln-export" --detect-only --json

REM 2. Materialize into a staging tree (add --dry-run first to preview)
python -m utils.batch.eln_archive ^
  --archive "C:\path\to\eln-export" ^
  --staging ".\staging" ^
  --profile "%PROFILE_ROOT%" ^
  --dry-run

python -m utils.batch.eln_archive ^
  --archive "C:\path\to\eln-export" ^
  --staging ".\staging" ^
  --profile "%PROFILE_ROOT%" ^
  --index ".\staging\eln_index.json"

REM 3. Convert the materialized folders
isa-json-steward-batch ^
  --data-root ".\staging" ^
  --output-dir ".\output\eln" ^
  --profile "%PROFILE_ROOT%" ^
  --investigation-id inv_eln_example ^
  --experiment-pattern "^([A-Za-z]*\d+)" ^
  --bind-profile
```

Importer flags:

| Flag | Purpose |
|------|---------|
| `--archive` *(required)* | ResearchSpace export root. |
| `--staging` *(required)* | Output tree for materialized records. |
| `--index PATH` | Write the frozen document index JSON. |
| `--profile PATH` | Profile supplying ELN plugins/schemas. |
| `--only DOCID [DOCID …]` | Materialize only these records. |
| `--include-empty` | Also materialize records with no narrative, attachments, or images. |
| `--dry-run` | Report the plan and write only the index; copy nothing. |

Each materialized record becomes a folder named `<docId>_<slug>` with a
sibling `<folder>.eln.json` sidecar holding the extracted conditions, and
attachments under `attachments/`.

**Why the `--experiment-pattern` override in step 3.** The neutral pattern is
`^E(\d+)`. Materialized ELN folders start with a numeric or letter-prefixed
document id, so `^([A-Za-z]*\d+)` captures either form without hard-coding a
project prefix. The same override exists in the GUI: the batch dialog has an
**Experiment folder pattern** field, prefilled from the active profile's
`experiment_folder.pattern` (neutral default `^E(\d+)`), and detection re-runs
when you edit it. A materialized staging root is also recognised directly:
detection reports `eln_staging` (with document, condition-line and attachment
counts) instead of "Unrecognised input".

### 5.3 Validate a single generated study

```bat
python scripts\isa_json_validation.py ".\output\inv_example\studies\study_EXP001\study.json"
```

Full-run validation also happens inside the pipeline (stage 7) and is recorded
per layer in `processing_report.json`.

---

## 6. Where data lives

| Path | Content | Committed? |
|------|---------|------------|
| `investigations/` | GUI-managed investigations and studies, plus the default link/junction to batch outputs written elsewhere (opt out with `--no-link-output`). Created when the first investigation is written. | No — gitignored. |
| `{--output-dir}` (e.g. `output/`) | Batch outputs: investigation JSON, per-study JSON, `files/original`, `files/converted`, `processing_report.json`. | No — gitignored. |
| `staging/` | Materialized ELN records, sidecars and attachments from `eln_archive`. | No — gitignored. |
| `reports/` | Agent-tool artifacts: widget-tree dumps, screenshots, legends, GUI event JSONL. | No — only `reports/.gitkeep` is tracked. |
| `crash_reports/` | Crash bundles written by the diagnostics hooks. | No — gitignored. |
| `exports/`, `archive/` | Optional export and archive roots from the directory configuration. | No — gitignored. |
| `<profile>/` (outside the repo) | Domain config, templates, ontologies, plugins. | Never part of the core repo. |
| `config/` | The neutral core configuration shipped with the package. | Yes. |

**Backup advice.** The durable things are your source datasets, external
profile directory, and generated investigation trees. Back up
`investigations/`, your `--output-dir`, and the profile repository together:
the investigation JSON references profile vocabulary, so a metadata-only
backup without the profile is hard to interpret later. `staging/`, `reports/`
and `crash_reports/` are regenerable or diagnostic and do not need backups.

**Disk expectations.** Raw microscopy series dominate. Whole-slide images and
CZI stacks can be gigabytes per experiment, and conversion writes a second
copy (the open-standard derivative) alongside the original. Reserve several
times the source size when you enable the `conversion` extra, and prefer
converting one experiment folder before converting a full dataset.

---

## 7. Configuration

There are two configuration layers, and they must not be confused:

| Layer | Location | Purpose |
|-------|----------|---------|
| Core defaults | `config/` in the repository/package | Neutral defaults shipped with the core. Never edit these to encode project rules — that is what a profile is for. |
| Profile configuration | `<profile>/config/` | Overrides/extends the core defaults for a domain. A missing file falls back to core with a warning. |

`config/settings.json` holds application settings (directories, URLs, GUI
window and auto-save values, validation toggles, export defaults). Two
behaviors matter:

- **Settings persist only through the explicit Save button** on the Settings
  page. Closing a page or the application does not silently rewrite
  `config/settings.json`; the page's automatic save hook is intentionally a
  no-op.
- The save path honors `ISA_STEWARD_CONFIG_PATH`, so a test or a second
  installation can point at a different settings file. The Save action
  refuses to write if the initial load failed, so a broken file cannot be
  overwritten with defaults.

**Investigation profile binding** is opt-in and additive:

```bat
REM Record the active profile identity in the generated investigation JSON
isa-json-steward-batch --data-root "C:\path\to\data" --output-dir ".\output" ^
  --profile "%PROFILE_ROOT%" --bind-profile
```

The GUI offers the same thing as a *Bind investigation to active profile*
checkbox in the batch dialog and as a *Bind to active profile* button in the
Studies details panel. Without binding, generated JSON is byte-identical to a
previous run; binding never changes study output, only the investigation-level
`profile` block.

---

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Qt cannot initialize the platform plugin (often a "no Qt platform plugin could be initialized" dialog/abort) | `QT_QPA_PLATFORM` picked up a trailing space (common with `set VAR=value && …`) | Use `set "QT_QPA_PLATFORM=offscreen"` and keep the `&&` command on a separate line or quote the value. |
| `ModuleNotFoundError: No module named 'gui'` | Package not installed editable, or wrong working directory | `python -m pip install -e .` from the repository root. |
| `ImportError: mcp` when starting `mcp-serve` | `agent` extra missing | `python -m pip install -e ".[agent]"`. One-shot `pages`/`dump`/`screenshot` do not need it. |
| Templates and Ontology pages are empty | No complete profile is active | Pass `--profile`; confirm the profile has `templates/` and `ontologies/`. |
| Log warnings "falling back to core config" | Incomplete profile | Add the named file to `<profile>/config/`. |
| `ProfileConfigError` at startup | `min_core_version` newer than the core, or a strict load | Update the core, or relax/fix the profile. |
| Validation layer reports `skipped` | `pyshacl`/shapes file absent (`shacl`), or `owlready2` absent (`owl`) | Install the `ontology` extra, or accept the skip. Skips never block export. |
| CZI / whole-slide / LIF conversion fails | `conversion` extra missing | `python -m pip install -e ".[conversion]"`. |
| Very long paths or Unicode paths fail on Windows | Console encoding or `MAX_PATH` | `set "PYTHONUTF8=1"` and use shorter roots (e.g. `C:\data`). |
| Git refuses to work in the checkout ("dubious ownership") | Repository owned by a different user / network share | `git config --global --add safe.directory "<path>"`. |
| Batch warns that the selected root is a ResearchSpace archive | Archive passed straight to the converter | Materialize first: `python -m utils.batch.eln_archive …`, then run batch on the staging tree. |
| Detection says "Unrecognised input" for a materialized ELN folder | The root has neither `<folder>.eln.json` sidecars nor folders matching the experiment pattern | Materialize it with `python -m utils.batch.eln_archive` (the staging root detects as `eln_staging`); if the folders still miss, set the pattern — GUI **Experiment folder pattern** field or `--experiment-pattern "^([A-Za-z]*\d+)"`. |
| Batch output also appears under `investigations/` | Default GAP-7 registration links output directories written elsewhere into `investigations/` | Pass `--no-link-output` (GUI: **Do not register output in investigations**) for scratch/demo output. |
| Only some experiments converted | Not every top-level folder matches the experiment pattern | Use `--folders` to name them explicitly, or widen `--experiment-pattern`. |
| Conversion stalls or is very slow | Pointed at an entire dataset root with thousands of files | Convert one experiment at a time with `--folders`, and note that detection scans are bounded (counts can be a lower bound). |
| Files ignored or copied oddly, `~$…` files appear as data | Office lock/temp files and duplicated nested exports | Remove `~$*`, `*.tmp`, and duplicated export copies before converting. |
| "Permission denied" while reading source files | Source is read-only or owned by another user | Copy the experiment folder to a writable local path first; the tool only reads source data. |
| GUI event filter/crash artifacts appear unexpectedly | A GUI exception was captured by the diagnostics hooks | Read the newest bundle under `crash_reports/<timestamp>/` (`exception.txt`, `events.jsonl`, `meta.json`). |

### 8.1 Reading the run artifacts

- `processing_report.json` (at the `--output-dir` root) is the summary: counts
  of experiments/files, converted files, per-experiment errors and warnings,
  and a `validation` block with one entry per layer (`status`, `errors`,
  `warnings`, `info`, duration). A blocking layer failure sets
  `validation_passed` to `false`; non-blocking layers only warn, and skipped
  layers are reported as skipped rather than as passed.
- Per-study `study.json` describes one experiment; open it in a JSON viewer or
  load the investigation in the GUI's Studies page.
- `reports/gui_events.jsonl` (when diagnostics are enabled) is an append-only
  GUI event stream; useful when a click did something unexpected.
- `crash_reports/<ts>/` holds a bundle with the traceback, a widget-tree dump,
  a screenshot, the last GUI events and environment metadata.

### 8.2 Windows scripting reminder

In `cmd.exe`, `set VAR=value && command` stores `value ` **with a trailing
space**. Quote the assignment:

```bat
set "QT_QPA_PLATFORM=offscreen"
set "PYTHONUTF8=1"
set "ISA_STEWARD_PROFILE=C:\path\to\my-profile"
```

---

## 9. Security and privacy

- **Profiles and datasets stay private.** Keep the profile in its own
  repository or a secure directory; it is never shipped with the core and is
  gitignored as `*-profile/` in this repository.
- Generated investigations contain sample names, conditions and file paths
  from your data. Treat `investigations/`, `--output-dir`, `staging/`, and
  `reports/` as sensitive artifacts; none of them is committed by default.
- Screenshots and widget-tree dumps from the observability tools can include
  absolute paths and visible sample names. Review before sharing them, and
  keep real-data captures outside the core repository.
- The core repository runs a denylist guard
  ([`tests/test_core_is_profile_agnostic.py`](../tests/test_core_is_profile_agnostic.py))
  that fails if project-specific vocabulary leaks into committed core text.
  That is why this guide uses placeholders such as `<repository-url>`,
  `C:\path\to\data`, `inv_example`, and `EXP001`.
- The optional `ols` validation layer makes network calls to the EBI Ontology
  Lookup Service. It is off by default and must be both listed in
  `--validation-layers` and enabled with `--enable-ols`. Leave it off for
  confidential data.

---

## 10. Related documentation

- [README](../README.md) — project overview, features, validation layers.
- [Setup Guide](SETUP_GUIDE.md) — condensed quick reference (see the
  supersession note below).
- [User Workflow Guide](USER_WORKFLOW_GUIDE.md) — conceptual workflow and GUI
  profile behavior.
- [Directory Structure](DIRECTORY_STRUCTURE.md) — repository and output layout.
- [Walkthrough index](walkthrough/README.md) — guided path from install to a
  first conversion.
- [Data conventions](walkthrough/conventions.md) — how to prepare folders and
  ELN records for a clean first conversion.
- Illustrated real-data walkthrough — annotated GUI captures, two real
  conversions and annotated `study.json` excerpts. It is published with the
  **external profile** as a **self-contained package** at
  `<profile-root>/docs/walkthrough/`: the illustrated `README.md`, a
  profile-adapted `installation.md`, the data `conventions.md`, the image set
  and the complete `study.json` examples, all reproducible with the profile's
  `scripts/walkthrough_capture.py`. The documents in this repository remain the
  generic, canonical versions; the profile copies add the real data, images and
  profile-specific commands (private data and images stay out of this
  repository).

### What this guide supersedes

This guide corrects the following claims in [`SETUP_GUIDE.md`](SETUP_GUIDE.md):

| Older claim | Reality |
|-------------|---------|
| "Python 3.9+" in a troubleshooting bullet | The project requires 3.11+ ([`pyproject.toml`](../pyproject.toml)). |
| "First launch creates `investigations/`, `templates/`, `ontologies/`, …" | Launch does not scaffold those directories. `investigations/` is created when an investigation is first written; templates/ontologies come from the active profile. |
| `pip install -e ".[dev]"` as the general install | Bare `pip install -e .` is the runtime install; `.[dev]` is for contributors and `.[agent]` for the MCP server. |
| Environment variable drives every surface | `ISA_STEWARD_PROFILE` is read by the GUI and the ELN importer; the **batch CLI** needs `--profile` (see [section 3.2](#32-selection-order-varies-slightly-by-entry-point)). |

`SETUP_GUIDE.md` remains useful for its profile/plugin reference and test
commands; it is not the authoritative installation path any more.
