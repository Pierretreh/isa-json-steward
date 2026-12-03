# User Walkthrough Plan — illustrated install, GUI tour, and two live conversions

Status: **implemented**. Scope held: documentation and demo-workspace work
only — no product code, profile, data or test changes. The plan body below is
the planning-time record and is left unedited except for the status note and a
genericization pass that removes private dataset identifiers (study slugs, ELN
document ids, organism/substance hints) so the text passes the denylist guard
([`tests/test_core_is_profile_agnostic.py`](tests/test_core_is_profile_agnostic.py))
when committed.

## Final artifacts

| Artifact | Path | Delivered |
|----------|------|-----------|
| Core install guide | [`docs/INSTALLATION.md`](docs/INSTALLATION.md) | Requirements, extras, profile selection order, both data workflows, data locations, troubleshooting |
| Core data conventions | [`docs/walkthrough/conventions.md`](docs/walkthrough/conventions.md) | Experiment-folder and ELN-record conventions, condition grammar, units, ISA-JSON mapping, pre-conversion checklist, rework-frequency table |
| Core walkthrough index | [`docs/walkthrough/README.md`](docs/walkthrough/README.md) | Reading order, and why the illustrated guide ships with the profile (with the denylist rationale) |
| Core README pointers | [`README.md`](README.md) | Installation / conventions / walkthrough index links, incl. the generic `<profile-root>/docs/walkthrough/README.md` pointer |
| Illustrated guide (private) | `<profile-root>/docs/walkthrough/README.md` | 11 sections; 34 embedded PNGs; 20-row GUI-surface → JSON-key map; three source→JSON traces; full validation-report walkthrough |
| Images + legend sidecars (private) | `<profile-root>/docs/walkthrough/images/` | 40 PNGs (6 deliberately unembedded duplicates); every annotated capture paired with a `.legend.json` |
| Study examples (private) | `<profile-root>/docs/walkthrough/examples/study_a.json`, `…/study_b.json` | Complete, unedited outputs — dataset A 59,134 B / 2,209 lines, dataset B 41,693 B / 1,501 lines |
| Capture manifests (private) | `<profile-root>/docs/walkthrough/capture-manifest.md` and `.json` | Filename → surface → theme → annotated → source/notes, exact commands, environment versions, run counts, `investigations/` before/after fingerprint |
| Capture script (private) | `<profile-root>/scripts/walkthrough_capture.py` | Reproduces every image, both examples and the manifest; flags `--skip-convert`, `--study-folder`, `--doc-id` |

Verified deliverables: all 34 image references resolve to non-empty PNGs
(40 captured, 34 embedded); both example JSONs parse and match the guide's
counts (dataset A: 10 samples, 2 factors, 2 assays, 25 data files, 10 process
steps, 6 comments; dataset B: 6 samples, 10 factors, 3 assays, 3 attachments,
4 process steps, 16 comments; 6/6 validation layers each); every cited
`study.json` line resolves to the claimed key; all relative links and internal
anchors resolve; every documented CLI flag exists in the current parsers
(`utils.batch` and `utils.batch.eln_archive`).

## Known limitations (as shipped)

- **Batch dialog has no folder picker.** The GUI cannot restrict a run to one
  experiment folder; the walkthrough stages a one-folder data root instead,
  and shows `--folders` only for the CLI path. (Plan gap 3.5.3 remains open;
  gap 3.5.2 — experiment-pattern field — was closed: the dialog now has
  `dialog.batchProcessing.experimentPatternField`.)
- **The illustrated guide is intentionally external/private.** Real dataset,
  document, sample and author names cannot live in the core repository, so the
  core docs only point at `<profile-root>/docs/walkthrough/README.md`; a reader
  with the core checkout alone gets the generic path in `docs/walkthrough/`.
- **The ELN record has no raw images**, so the Images page is empty for
  dataset B — a documented gap, not a failure.
- **Status-bar and report lines can contain absolute machine paths** in the
  captures; acceptable because the whole directory is profile-side/private.
- **The GUI demo investigations root is a helper-only override** used by the
  capture script; product configuration is never changed, and both conversions
  use `--no-link-output` so `investigations/` stays untouched.
- **Numbers are run-specific.** Counts, warning totals and durations in the
  guide come from the recorded runs; they will drift if the source data or the
  profile templates change.

## 0. Purpose and success criteria

Produce a user-facing, illustrated walkthrough that lets a new user:

1. Install and launch the application on a supported platform.
2. Understand the GUI surfaces and what each one is for.
3. Convert one small study from dataset A and one small ELN record from dataset B (partner ELN export).
4. See how the source study is represented in ISA-JSON and where each JSON structure appears in the GUI.
5. Validate the result and read the processing report.
6. Prepare source folders and ELN records so the next conversion is smoother.

Success means a reader can reproduce both conversions from a clean checkout and a private data root, with no writes to the real `investigations/` tree and no private identifiers in committed core text.

## 1. Constraints discovered during investigation

### 1.1 The core-repo denylist is a hard documentation constraint

[`tests/test_core_is_profile_agnostic.py`](tests/test_core_is_profile_agnostic.py:55) scans every text file Git would commit (`git ls-files --cached --others --exclude-standard`) for private dataset, author, construct, drug, location, and profile-directory tokens. Images are skipped by suffix, but Markdown, JSON, CSV, and XML are scanned case-insensitively.

Consequences for this walkthrough:

- Real dataset roots, study IDs, author names, construct names, drug names, and profile directory names **must not appear in committed text**.
- The plan therefore uses three local variables everywhere: `$DS_A_ROOT` (dataset A source root), `$DS_B_ROOT` (dataset B ELN export root), and `$PROFILE_ROOT` (the active external profile directory).
- Demo investigation IDs are neutral: `inv_a_demo` and `inv_b_demo`.
- The actual private mapping lives in `tmp/walkthrough/env.local` (gitignored) and is never committed.
- Real-data JSON excerpts and screenshots that visibly contain private names belong in `private-data/walkthrough/` or the external profile repository, not in `docs/walkthrough/`.

This is the main reason to split the deliverable into a **committed neutral guide** and a **private illustrated appendix**. See section 11.

### 1.2 Runtime verification was static in this planning session

This mode has no terminal tool, so the commands below are verified against the CLI parsers, the `HeadlessGui` API, and the existing GUI/toolkit tests, not by execution. The first implementation task is a read-only smoke test (`pages`, `dump`, `screenshot`) and is a hard gate before writing docs around the commands.

Evidence used:

- [`gui/agent_tools/cli.py`](gui/agent_tools/cli.py:41) defines `pages`, `dump`, `screenshot`, `click`, `set-text`, `get-state`, `mcp-serve`.
- [`gui/agent_tools/runtime.py`](gui/agent_tools/runtime.py:302) exposes `navigate`, `find`, `click`, `set_text`, `get_state`, `dump`, `screenshot`, and the live `window`.
- [`tests/gui/test_agent_tools.py`](tests/gui/test_agent_tools.py:393) exercises the CLI screenshot path; [`tests/gui/test_agent_tools.py`](tests/gui/test_agent_tools.py:224) exercises page/widget capture.
- [`gui/main_window.py`](gui/main_window.py:336) exposes `set_investigation()` and [`gui/main_window.py`](gui/main_window.py:359) exposes `set_study()`, which the CLI does not expose.
- [`gui/dialogs/batch_processing.py`](gui/dialogs/batch_processing.py:96) is a `QDialog`; it must be shown with `show()`, never `exec()`, for capture.

### 1.3 Two real first-run/documentation mismatches

- [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md:249) says Python 3.9+, while [`pyproject.toml`](pyproject.toml:12) requires `>=3.11`.
- [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md:158) says the GUI creates `investigations/`, `templates/`, and `ontologies/` on first launch. In the current code, `MainWindow` constructs `DirectoryManager` but does not call `ensure_structure_exists()`; `investigations/` appears when the first investigation is created or the batch pipeline writes output. The core repo also has no top-level `templates/` or `ontologies/` directories; those live in the active profile.
- [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md:24) advertises `.[conversion]`; the actual extras in [`pyproject.toml`](pyproject.toml:40) are `dev`, `ontology`, `conversion`, and `agent`.

The installation guide must correct these rather than copy them forward.

## 2. Installation reality to document

### 2.1 Supported environment

| Item | Reality | Documentation treatment |
|------|---------|--------------------------|
| Python | `>=3.11`; classified 3.11/3.12 | State 3.11 or 3.12; mark 3.13 unverified |
| OS | Windows 11 primary dev box; PyQt6 is cross-platform | Windows-first commands; Linux/macOS notes where they differ |
| GUI toolkit | PyQt6 >= 6.6; dev extra caps `<6.12` for parseable mypy stubs | Mention the cap only in the developer section |
| Entry points | `isa-json-steward-gui = gui.main:main`; `isa-json-steward-batch = utils.batch.batch_processor:main` | Show both console scripts and `python -m` forms |
| Core data | No top-level `templates/` or `ontologies/` in this checkout | Explain profile-supplied templates/ontologies and graceful neutral mode |
| Profiles | `--profile`, `ISA_STEWARD_PROFILE`, then sorted `*-profile/` in repo root | Warn that auto-discovery picks the alphabetically first profile |

### 2.2 Extras and what they buy

| Extra | Packages | When needed |
|-------|----------|-------------|
| `dev` | pytest, pytest-qt, pytest-xdist, black, isort, mypy, flake8, pre-commit | Contributors and test runs |
| `agent` | `mcp>=1.2,<2` | `python -m gui.agent_tools mcp-serve` only; one-shot CLI/dump/screenshot works without it |
| `ontology` | `owlready2`, `pyshacl<0.40` | SHACL/OWL validation layers; layers skip gracefully when absent |
| `conversion` | `czifile`, `fcsparser`, `tifffile`, `openslide-python`, `openslide-bin`, `readlif` | CZI, whole-slide, LIF, heavy FCS conversion; the selected dataset A study uses FCS/PNG and does not need it |

Recommended install lines:

```bat
python -m pip install -e ".[dev,agent]"
python -m pip install -e ".[dev,agent,conversion,ontology]"
```

### 2.3 Profile setup

```bat
set "PROFILE_ROOT=<path to the external profile directory>"
set "ISA_STEWARD_PROFILE=%PROFILE_ROOT%"
isa-json-steward-gui --profile "%PROFILE_ROOT%"
```

Explain:

- A profile directory contains `profile.json`, `config/`, `templates/`, `ontologies/`, and optional Python plugins.
- Missing profile config files fall back to core `config/` with a warning.
- `strict=True` is for CI/production profiles only.
- `HeadlessGui.start()` also auto-discovers `*-profile/`; with two profiles present, sorted order decides.
- The status bar, dashboard, and Settings page report the active profile identity; the GUI has **no profile selector**.

### 2.4 First launch and first-run checklist

1. `python -m pip show PyQt6` or `isa-json-steward-gui --help` sanity check.
2. Launch `isa-json-steward-gui` or `python -m gui.main`.
3. Capture/verify the dashboard and the status-bar profile badge.
4. Open Settings and confirm the read-only Active Profile section.
5. Create `investigations/` manually if it does not exist, or create an investigation in the GUI (which creates it).
6. If templates or ontology are empty, confirm a profile is active and its `templates/`/`ontologies/` are populated.

### 2.5 Common failure modes

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Qt aborts with “no Qt platform plugin” | `QT_QPA_PLATFORM` has a trailing space from `set VAR=value && ...` | Use `set "QT_QPA_PLATFORM=offscreen"` |
| `ModuleNotFoundError: gui` | Not installed editable | `pip install -e .` from repo root |
| `ImportError: mcp` on `mcp-serve` | `agent` extra not installed | `pip install -e ".[agent]"` |
| Empty Templates/Ontology pages | Neutral core has no templates/ontologies | Point `--profile` at a complete profile |
| Profile warning “falling back to core config” | Incomplete profile | Add the missing file to the profile `config/` |
| `ProfileConfigError` on startup | `min_core_version` or strict load failure | Fix the profile or use the matching core version |
| Validation layer skipped | Optional `pyshacl`/shapes file absent | Install `ontology` extra or accept the skip |
| CZI conversion fails | `conversion` extra missing | Install `.[conversion]` |
| Long/Unicode paths fail on Windows | Console encoding or path length | `set "PYTHONUTF8=1"`, shorten roots |

What to screenshot vs show as command blocks:

- **Screenshots:** first-launch dashboard, status-bar profile badge, Settings → Active Profile, batch dialog detection/results.
- **Command blocks:** installation, extras, profile selection, batch commands, validation commands, troubleshooting.
- Do not screenshot terminals; command text is searchable and copyable.

## 3. GUI surface inventory

### 3.1 Pages

| page_id | Purpose | Key testId anchors | User-critical for walkthrough |
|---------|---------|--------------------|-------------------------------|
| `dashboard` | Counts, quick actions, current context | `page.dashboard.createInvestigationButton`, `.runBatchButton`, `.profileValue` | Yes — first screen |
| `studies` | Investigation/study tree, details, profile filter, bind action | `page.studies.studiesTree`, `.profileFilterCombo`, `.bindProfileButton` | Yes — selection hub |
| `process_sequence` | Process tree, inputs/outputs, parameters, validate | `page.process_sequence.processTree`, `.addProcessButton`, `.validateButton` | Yes — ISA process chain |
| `materials` | Sources/samples/other materials, factor values, derives-from | `page.materials.materialsTable`, `.typeFilter`, `.addButton` | Yes — samples and factors |
| `assays` | Assay table, template combo, detail preview, add/edit | `page.assays.assaysTable`, `.templateCombo`, `.addButton` | Yes — assay representation |
| `files` | Unified file tree, filters, details, image/JSON preview | `page.files.fileTree`, `.filterCombo`, `.searchField`, `.exportButton` | Yes — data files |
| `images` | Raw/processed image lists, import/convert | `page.images.rawImagesList`, `.processedImagesList`, `.convertButton` | Yes, with a noted gap |
| `ontology` | Tree/graph browser, source provenance, search | `page.ontology.ontologyTree`, `.sourceLabel`, `.searchField` | Yes — ontology source |
| `templates` | Template list, create/edit/import/export | `page.templates.templateList`, `.typeCombo`, `.createButton` | Yes — template system |
| `settings` | Theme, directories, URLs, validation, profile identity | `page.settings.saveButton`, `.themeCombo`, `.profileValueLabel` | Yes — profile and theme |

### 3.2 Dialogs

| Dialog | Modal | Use in walkthrough | Capture method |
|--------|-------|--------------------|----------------|
| `BatchProcessingDialog` | Yes | Batch setup, detection label, validation layers, results | Helper `show()` + grab |
| `InvestigationDialog` | Yes | Create investigation | Helper `show()` + grab |
| `StudyWizard` | Yes | Create study | Helper `show()` + grab |
| `MaterialDialog` / `CharacteristicDialog` | Yes | Add/edit material and ontology-linked characteristics | Helper `show()` + grab |
| `AssayDialog` | Yes | Create/edit assay, parameters, input materials | Helper `show()` + grab |
| `MaterialSelectionDialog` | Yes | Pick process inputs/outputs | Optional |
| `AddParameterDialog` / `ParameterDialog` | Yes | Parameter values | Optional |
| `ImageConverterDialog` | Yes | Convert image to TIFF | Optional |
| `TemplateEditorDialog` | Yes | Edit template JSON/parameters | Optional |

### 3.3 Shell

- Sidebar nav: `sidebar.navButton.<page_id>`.
- Status bar: `statusBar.messageLabel`, `.profileLabel`, `.investigationLabel`, `.studyLabel`, `.progressBar`.
- Main window: `window.main`, `window.main.contentStack`.

### 3.4 User-critical screen list

Minimum for the walkthrough: dashboard, studies (with a study selected), materials, process sequence, assays, files, images, ontology, templates, settings, status bar, batch dialog setup/detection/results, investigation dialog, study wizard, material dialog, assay dialog. That is 10 pages + 7 modal/detail surfaces. The remaining dialogs are “advanced” and can be text-only.

### 3.5 GUI gaps to document or adjust later

1. **No GUI profile selector.** Profile is chosen by `--profile`/env/auto-discovery. Document the CLI/env workflow; do not imply a Settings switch.
2. **No experiment-pattern field in the batch dialog.** The partner ELN staging folders may not match `^E(\d+)`. Workaround: CLI `--experiment-pattern "^([A-Za-z]*\d+)"`; future adjustment: add a field or profile setting.
3. **No folder selection in the batch dialog.** Pointing dataset A at its full source root would process all 154 experiment folders. Workaround: stage one folder; future adjustment: folder picker or `--folders` equivalent.
4. **No image zoom/preview.** `ImagesPage` lists files and double-click only writes a status-bar message ([`gui/pages/images.py`](gui/pages/images.py:339)). The Files page has a richer preview. Document this; future adjustment: click-to-preview with zoom.
5. **No standalone validation page.** Validation lives in the batch dialog results and `processing_report.json`; page-level `validateButton` actions exist on selected pages.
6. **No CLI study selection.** `set_investigation()`/`set_study()` are not exposed by the CLI; use the helper.
7. **No deterministic `--name` on the screenshot CLI.** The CLI auto-names with a timestamp; the helper passes `name=` to `gui_screenshot()`.
8. **Modal-opening buttons block the CLI.** `click` on a button that calls `exec()` blocks; use the helper.
9. **Status-bar messages may contain absolute machine paths.** Normalize the status line before capture, or crop it out; the visual-regression suite already normalizes it.

## 4. Representative studies

### 4.1 Selection criteria

Small enough to convert live, but rich enough to show sources/samples, factors/factor values, at least one assay, data files, and (for the ELN record) process steps and attachments. Prefer formats that the core pipeline handles without the `conversion` extra.

### 4.2 Primary and fallback table

| Role | Study | Source subfolder | Output study | `study.json` size | Samples | Factors | Assays | Data files | Why |
|------|-------|------------------|--------------|-------------------|---------|---------|--------|------------|-----|
| A primary | `E20` | `%DS_A_ROOT%\E20_FACS_<experiment-slug>` | `studies/study_E20` | 51,444 B | 10 | 2 (`treatment`, `concentration`) | 1 FACS | 12 FCS + 1 WSP + 12 PNG | Dose series + controls; small JSON; no CZI conversion |
| A fallback 1 | `E100` | `%DS_A_ROOT%\E100_*` (the E100 experiment folder) | `studies/study_E100` | 38,395 B | 8 | 2 | 1 FACS | 8 FCS | Smallest FACS; fewer visual assets |
| A fallback 2 | `E12` | `%DS_A_ROOT%\E12_Explant_DAPI` | `studies/study_E12` | 52,167 B | ~? | ~? | microscopy | ~14 CZI (~5.9 MB each, ~83 MB) | Visual microscopy; heavier and needs conversion extras |
| B primary | doc `<doc-id-1>` | `%DS_B_ROOT%\doc_<slug>-<doc-id-1>` | `studies/study_<docid>` | 41,693 B | 6 | 10 | 3 (microscopy, documentation, fluorescence) | 3 attachments (DOCX/PPTX/XLSX) + 1 converted CSV | Smallest rich ELN record; conditions + attachments + multiple assays |
| B fallback 1 | doc `<doc-id-2>` | `%DS_B_ROOT%\doc_*<doc-id-2>` | `studies/study_<docid>` | 58,568 B | ~? | ~? | ~? | 9 condition lines | Richer conditions, slightly larger |
| B fallback 2 | doc `<doc-id-3>` | `%DS_B_ROOT%\doc_*<doc-id-3>` | `studies/study_<docid>` | 60,859 B | ~? | ~? | documentation | 18 condition lines, 3 process steps | Best process-sequence demo |

Notes:

- Folder descriptive slugs (`<experiment-slug>`, `<slug>`) and ELN document ids are replaced with placeholders: the real names carry private substance/construct vocabulary and study ids. The exact on-disk names are recorded in the local-only `tmp/walkthrough/env.local`. A fallback 1's folder name is elided to `E100_*` for the same reason.
- The B primary source doc folder exposes only XML in this checkout; the attachment binaries are resolved from elsewhere in the export by the archive importer. That is why the materialized staging folder and the study's `files/original/attachments/` contain the real DOCX/PPTX/XLSX.
- `study.json` sizes are measured from the committed clean outputs under `investigations/`; treat them as stable indicators, not guarantees of a fresh conversion.

### 4.3 Exact conversion path for A

Stage one folder so the batch pipeline never scans the full 154-folder, ~31k-file, ~435 GB source tree:

```bat
set "DS_A_ROOT=<path to dataset A source root>"
set "PROFILE_ROOT=<path to the external profile>"
mkdir tmp\walkthrough\a_src
xcopy "%DS_A_ROOT%\E20_FACS_<experiment-slug>" "tmp\walkthrough\a_src\E20_FACS_<experiment-slug>" /E /I /H /Y

isa-json-steward-batch ^
  --data-root tmp\walkthrough\a_src ^
  --output-dir tmp\walkthrough\out\a ^
  --profile "%PROFILE_ROOT%" ^
  --investigation-id inv_a_demo ^
  --bind-profile
```

Output:

```text
tmp/walkthrough/out/a/inv_a_demo/inv_a_demo.json
tmp/walkthrough/out/a/inv_a_demo/studies/study_E20/study.json
tmp/walkthrough/out/a/inv_a_demo/studies/study_E20/files/original/...
tmp/walkthrough/out/a/inv_a_demo/studies/study_E20/files/converted/...
tmp/walkthrough/out/a/processing_report.json
```

For a faster screenshot pass, add:

```bat
--validation-layers schema,data_file,template
```

Then run once without that flag for the validation/report section so the layer chips are complete. Do not add `--skip-conversion`; the converted CSV/PNG copies are part of the Files page story.

### 4.4 Exact conversion path for B

```bat
set "DS_B_ROOT=<path to dataset B ELN export root>"

python -m utils.batch --data-root "%DS_B_ROOT%" --detect-only --json > tmp\walkthrough\detect_b.json

python -m utils.batch.eln_archive ^
  --archive "%DS_B_ROOT%" ^
  --staging tmp\walkthrough\b_staging ^
  --only <doc-id-1> ^
  --profile "%PROFILE_ROOT%" ^
  --index tmp\walkthrough\b_index.json

isa-json-steward-batch ^
  --data-root tmp\walkthrough\b_staging ^
  --output-dir tmp\walkthrough\out\b ^
  --profile "%PROFILE_ROOT%" ^
  --investigation-id inv_b_demo ^
  --experiment-pattern "^([A-Za-z]*\d+)" ^
  --bind-profile
```

Why the generic pattern: the batch dialog has no experiment-pattern field, and materialized folders are `<prefix><docid>_<slug>`. `^([A-Za-z]*\d+)` captures either a bare numeric prefix or a letter-prefixed one without hard-coding a private prefix. This is also the workaround to document for GUI users until a field is added.

Output:

```text
tmp/walkthrough/b_staging/<materialized-folder>/
tmp/walkthrough/b_staging/<materialized-folder>.eln.json
tmp/walkthrough/out/b/inv_b_demo/inv_b_demo.json
tmp/walkthrough/out/b/inv_b_demo/studies/study_<docid>/study.json
tmp/walkthrough/out/b/inv_b_demo/studies/study_<docid>/eln/attachment_ledger.json
tmp/walkthrough/out/b/inv_b_demo/studies/study_<docid>/files/original/attachments/...
tmp/walkthrough/out/b/processing_report.json
```

## 5. Demo workspace strategy

### 5.1 Layout

```text
tmp/walkthrough/                    # gitignored scratch; delete after publishing
├── env.local                       # local-only mapping of DS_A_ROOT, DS_B_ROOT, PROFILE_ROOT
├── a_src/                          # staged copy of the one dataset A folder
├── b_staging/                      # ELN materialized folder + .eln.json sidecar
├── out/
│   ├── a/                          # inv_a_demo + processing_report.json
│   └── b/                          # inv_b_demo + processing_report.json
├── gui/
│   └── investigations/             # sibling demo investigations for GUI capture
│       ├── inv_a_demo/
│       └── inv_b_demo/
├── dumps/                          # widget-tree dumps paired with captures
└── shots/                          # raw screenshots before review
```

`tmp/`, `private-data/`, `reports/`, `investigations/`, `staging/`, and `output/` are already gitignored; no new ignore rules are required.

### 5.2 Why the GUI needs a demo root override

`DirectoryManager` resolves `investigations/` under the repository root and is constructed by `MainWindow` as `DirectoryManager()` ([`gui/main_window.py`](gui/main_window.py:49)). There is no environment variable for the investigations root. To keep the real `investigations/` tree untouched, the capture helper sets:

```python
gui.window.dm._config["investigations_root"] = str(Path("tmp/walkthrough/gui/investigations").resolve())
```

`get_investigations_root()` then returns the absolute demo path, while templates/ontologies still resolve from the profile. This is a helper-only monkeypatch, not a product change. Alternative if the helper is rejected: write `inv_a_demo`/`inv_b_demo` under the real (gitignored) `investigations/`, capture, then delete those two IDs. Primary recommendation is the override.

### 5.3 What gets committed

Committed:

- `docs/INSTALLATION.md`
- `docs/walkthrough/README.md`
- `docs/walkthrough/conventions.md`
- `docs/walkthrough/capture-manifest.md`
- `docs/walkthrough/images/*.png` (neutral screenshots only)
- `docs/walkthrough/examples/*.json` or `*.md` (sanitized excerpts only)

Not committed:

- `tmp/walkthrough/**`
- `private-data/walkthrough/**`
- `reports/walkthrough/**`
- Real source data, converted files, attachments, or `processing_report.json` with private paths
- Screenshots that visibly contain private names, author names, or absolute private paths

### 5.4 Cleanup strategy

After the docs and neutral images are reviewed:

```bat
rmdir /S /Q tmp\walkthrough
```

Keep `private-data/walkthrough/` only if the team wants a durable private demo; otherwise delete it too. Never delete or rewrite `investigations/`, `staging/`, or the source roots.

## 6. Screenshot approach and manifest

### 6.1 What the built-in CLI can do

Exact commands to smoke-test feasibility:

```bat
set "QT_QPA_PLATFORM=offscreen"
python -m gui.agent_tools pages
python -m gui.agent_tools dump --page dashboard --text --out reports\walkthrough\dumps\dashboard.json
python -m gui.agent_tools screenshot --page dashboard --theme light --annotate --out reports\walkthrough\raw
python -m gui.agent_tools screenshot --page studies --theme dark --annotate --out reports\walkthrough\raw
```

Expected behavior from [`gui/agent_tools/cli.py`](gui/agent_tools/cli.py:105):

- `pages` prints `{"ok": true, "pages": [...10 ids...], "current": "dashboard"}`.
- `dump --page ... --text` writes `widget_tree.json` plus `widget_tree.txt`.
- `screenshot --page ...` writes a PNG path and, with `--annotate`, a `legend_path` and mark count.
- `--theme` is session-only; the persisted theme is never rewritten.
- `--out` is a directory; the file name is timestamped.

Limitations for final assets:

- `--page` captures the page widget only, not the sidebar/status bar.
- No deterministic file name.
- No study selection (`set_investigation`/`set_study` not exposed).
- No modal-dialog capture.
- `click` on a modal-opening button blocks.

### 6.2 Helper script design

Add `scripts/walkthrough_capture.py` in the implementation phase (not now). It is a documentation utility, not product code.

Interface:

```text
python scripts/walkthrough_capture.py \
  --investigations-root tmp/walkthrough/gui/investigations \
  --investigation inv_a_demo --study study_E20 \
  --scene materials --theme light --annotate --out docs/walkthrough/images
```

Scenes:

| Scene | Target | Action |
|-------|--------|--------|
| `dashboard`, `studies`, `materials`, `process_sequence`, `assays`, `files`, `images`, `ontology`, `templates`, `settings` | page widget or full window | select investigation/study, navigate, pump events, capture |
| `statusbar` | `window.status_bar` | capture profile/investigation/study labels |
| `batch_setup` | `BatchProcessingDialog` | `show()`, capture empty state |
| `batch_detect_a` | `BatchProcessingDialog` | set data root to `tmp/walkthrough/a_src`, call `_refresh_detection()`, capture |
| `batch_detect_b` | `BatchProcessingDialog` | set data root to `%DS_B_ROOT%`, call `_refresh_detection()`, capture |
| `batch_results` | `BatchProcessingDialog` | run the tiny pipeline or load a saved report, call `_on_succeeded()`, capture results |
| `investigation_dialog`, `study_wizard`, `material_dialog`, `assay_dialog` | dialog | instantiate with parent, `show()`, prefill representative values, capture |

Implementation rules:

- Boot one `HeadlessGui` per process; do not close the window; call `gui.shutdown()` at the end.
- Pass `profile=` explicitly; do not rely on sorted `*-profile/` discovery.
- Stop `window.auto_save_timer`.
- Set the demo investigations root before calling `set_investigation`.
- Use `gui.navigate(page_id)`, then `QApplication.processEvents()` twice.
- Use `gui_screenshot(widget=..., name=..., annotate=..., theme=..., out_dir=...)` for deterministic names.
- For modals, instantiate directly and call `show()`, never `exec()`.
- For `BatchProcessingDialog`, call `_refresh_detection()` directly after setting the path to avoid the 250 ms debounce.
- For results, prefer a real tiny run with `BatchWorker` and a `QEventLoop`; if that is too slow, load `processing_report.json` and populate the results widgets directly (or reconstruct the result object and call `_on_succeeded()`), and label the capture as a replay.
- Pair every annotated PNG with its `.legend.json` and a widget-tree dump in `tmp/walkthrough/dumps/`.

### 6.3 Screenshot manifest

C = committed neutral asset; P = private-data asset (gitignored or external profile repo).

| # | File | Surface | Theme | Annotated | Method | Tier |
|---|------|---------|-------|-----------|--------|------|
| 1 | `01_dashboard_light.png` | Full window, dashboard | light | yes | helper, full window | C |
| 2 | `02_studies_tree_light.png` | Full window, studies, investigation expanded, study selected | light | yes | helper | C |
| 3 | `03_materials_light.png` | Materials page | light | yes | helper, page crop | C |
| 4 | `04_process_sequence_light.png` | Process Sequence page | light | yes | helper, page crop | C |
| 5 | `05_assays_light.png` | Assays page + detail | light | yes | helper, page crop | C |
| 6 | `06_files_light.png` | Files page + tree/details | light | yes | helper, page crop | C |
| 7 | `07_images_light.png` | Images page | light | yes | helper, page crop | C |
| 8 | `08_ontology_light.png` | Ontology page + source label | light | yes | helper, page crop | C |
| 9 | `09_templates_light.png` | Templates page | light | yes | helper, page crop | C |
| 10 | `10_settings_profile_light.png` | Settings, Active Profile section | light | yes | helper, page crop | C |
| 11 | `11_statusbar_light.png` | Status bar crop | light | yes | helper, widget crop | C |
| 12 | `12_batch_setup_light.png` | Batch dialog, empty | light | yes | helper, modal | C |
| 13 | `13_batch_detect_a_light.png` | Batch dialog, data root = staged A | light | yes | helper, modal | C |
| 14 | `14_batch_detect_b_light.png` | Batch dialog, data root = ELN export | light | yes | helper, modal | C |
| 15 | `15_batch_results_light.png` | Batch dialog results + layer chips | light | yes | helper, modal | C |
| 16 | `16_investigation_dialog_light.png` | Create Investigation | light | yes | helper, modal | C |
| 17 | `17_study_wizard_light.png` | Create Study wizard | light | yes | helper, modal | C |
| 18 | `18_material_dialog_light.png` | Add Material + characteristics | light | yes | helper, modal | C |
| 19 | `19_assay_dialog_light.png` | Create Assay + parameters | light | yes | helper, modal | C |
| 20 | `20_dashboard_dark.png` | Full window, dashboard | dark | yes | helper | C |
| 21 | `21_materials_dark.png` | Materials page | dark | yes | helper | C |
| 22 | `a01_a_studies.png` | Real A study in Studies | light | yes | helper | P |
| 23 | `a02_a_materials.png` | Real A Materials | light | yes | helper | P |
| 24 | `a03_a_files.png` | Real A Files | light | yes | helper | P |
| 25 | `a04_a_assays.png` | Real A Assays | light | yes | helper | P |
| 26 | `a05_b_studies.png` | Real B study in Studies | light | yes | helper | P |
| 27 | `a06_b_materials.png` | Real B Materials | light | yes | helper | P |
| 28 | `a07_b_files.png` | Real B Files/attachments | light | yes | helper | P |
| 29 | `a08_b_assays.png` | Real B Assays | light | yes | helper | P |
| 30 | `a09_b_process.png` | Real B Process Sequence | light | yes | helper | P |

Notes:

- Light theme is preferred for OCR; the two dark captures prove theme parity.
- Use 1280×800 for full-window captures; page crops can be larger but are capped at 2048 px by the toolkit.
- Every annotated image must have its `.legend.json` reviewed; badge numbers are the anchor for the JSON-to-GUI map.
- If the real-data screenshots are not allowed in the core repo, host them in the external profile repo and link from the private appendix only.

## 7. Document outline and file layout

### 7.1 Proposed files

```text
docs/
├── INSTALLATION.md                  # detailed install, profile, first launch, troubleshooting
└── walkthrough/
    ├── README.md                    # the illustrated end-to-end walkthrough
    ├── conventions.md               # folder/file/ELN formatting recommendations
    ├── capture-manifest.md          # reproducible capture commands and helper usage
    ├── images/                      # neutral screenshots only
    └── examples/                    # sanitized JSON excerpts and mapping notes
```

Optionally, real assets live in:

```text
private-data/walkthrough/
├── images/
├── examples/
└── env.local
```

### 7.2 Document outline with rough length

| Section | Content | Words | Images |
|---------|---------|-------|--------|
| Install | Prerequisites, OS/Python matrix, extras, profile, ontology/templates, first launch, failure table | ~1,400 | 3 |
| 1. Overview | Who this is for, two-dataset story, what you will build | ~200 | 1 diagram |
| 2. Data preparation and ELN conventions | Source folder expectations, ELN export vs experiment folders, detect-only, staging, and a summary of the folder/file/ELN conventions | ~1,000 | 2 |
| 3. GUI tour | Sidebar, dashboard, studies, materials, process sequence, assays, files, images, ontology, templates, settings, status bar | ~1,300 | 12 |
| 4. Dataset A conversion | E20 source → stage → batch → output tree → what changed | ~650 | 3 |
| 5. Dataset B conversion (partner ELN) | detect → materialize → batch → output tree → attachment ledger | ~750 | 3 |
| 6. Study JSON anatomy | Eight excerpts mapped to GUI surfaces and badges | ~1,000 | 8 callouts |
| 7. Validation and report | Layer table, results chips, report fields, single-file validator | ~450 | 2 |
| 8. Checklist and troubleshooting | Pre-flight, post-flight, failure table, cleanup | ~500 | 0 |
| 9. Conventions appendix | Full folder/file/ELN recommendations; section 2 carries the summary | ~900 | 2 |
| 10. Next steps | Profile repo, templates, ontology, more studies | ~150 | 0 |

Target total: ~6,000–7,000 words plus 25–30 images. The walkthrough should link to [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md:1) and [`docs/USER_WORKFLOW_GUIDE.md`](docs/USER_WORKFLOW_GUIDE.md:1) for reference instead of duplicating them.

### 7.3 Reuse / update / supersede matrix

| Existing doc | Action |
|--------------|--------|
| [`README.md`](README.md:1) | Keep short; add links to `docs/INSTALLATION.md` and `docs/walkthrough/README.md`; fix the `.[dev]`-only install line if a fuller demo install is expected |
| [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md:1) | Update Python 3.9→3.11, extras names, and first-launch directory claims; or mark it superseded by `INSTALLATION.md` and keep it as a quick reference |
| [`docs/USER_WORKFLOW_GUIDE.md`](docs/USER_WORKFLOW_GUIDE.md:1) | Keep as the conceptual workflow guide; the walkthrough is the illustrated hands-on path |
| [`docs/DIRECTORY_STRUCTURE.md`](docs/DIRECTORY_STRUCTURE.md:1) | Update profile/templates/ontologies reality and the output tree; link the walkthrough |
| [`AGENTS.md`](AGENTS.md:1), [`gui/AGENTS.md`](gui/AGENTS.md:1) | No change; use the testId and capture conventions as written |
| [`tests/gui/baselines/`](tests/gui/baselines) | No change; do not regenerate goldens for documentation captures |

## 8. JSON-to-GUI mapping plan

### 8.1 Excerpt set

Use eight small excerpts, each hand-trimmed to the relevant keys. Keep exact `@id` values so a reader can follow references.

| # | JSON pointer / excerpt | GUI surface | Anchor | What to show |
|---|------------------------|-------------|--------|--------------|
| 1 | `materials.sources[]` | Materials page | `page.materials.materialsTable` | Source row, organism/characteristics, `@id` |
| 2 | `materials.samples[]` | Materials page | `page.materials.materialsTable` | Sample rows, names, `derivesFrom` |
| 3 | `samples[].factorValues[]` | Materials page → Factor Values column | `page.materials.materialsTable` | Factor label, value, unit/accession |
| 4 | `studyFactors[]` | Materials page factor labels + tooltips | `page.materials.materialsTable` | Factor definitions and factor types |
| 5 | `assays[]` | Assays page | `page.assays.assaysTable` | `measurementType`, `technologyType`, `parameters` |
| 6 | `assays[].dataFiles[]` | Files page | `page.files.fileTree` | Raw vs derived, `comments` (`Original file`, `File format`, `derivedFromSample`) |
| 7 | `assays[].processSequence[]` and top-level `processSequence[]` | Process Sequence page | `page.process_sequence.processTree` | Protocol, inputs/outputs, parameter values, assay context |
| 8 | `comments[]` and `materials.otherMaterials[]` | Study details / Files details / Materials Other rows | `page.studies.studiesTree`, `page.files.fileTree`, `page.materials.materialsTable` | Experiment ID, original folder name, attachment ledger context |

Optional ninth excerpt: the investigation `profile` block, mapped to `statusBar.profileLabel` and `page.settings.profileValueLabel`.

### 8.2 How to tie an excerpt to a screenshot

1. Capture the GUI with `annotate=True`; keep the `.legend.json`.
2. Pick the badge number whose `test_id` is the anchor in the table above.
3. Label the JSON excerpt with the same number, e.g. `Excerpt (3) — materials.samples[].factorValues`.
4. In prose: “Badge 3 in the legend is `page.materials.materialsTable`; the Factor Values column renders `samples[].factorValues`.”
5. Also dump the widget tree next to the capture (`tmp/walkthrough/dumps/`), so the geometry and enabled state are reproducible.

### 8.3 Sanitization rules

- Public examples replace private values with stable placeholders: `construct-A`, `agent-Y`, `partner-protein`, `D<docid>`.
- Keep the JSON shape, key names, `@id` patterns, units, and accessions. Only the human/private values change.
- Private examples may keep exact values but live in `private-data/walkthrough/examples/` or the external profile repo.
- Validate pure-JSON examples with `python -m json.tool`; for annotated snippets use Markdown code fences with `// (n)` markers.

## 9. Folder and ELN formatting recommendations to draft later

These belong in `docs/walkthrough/conventions.md` and should be written as recommendations, not enforced rules.

### 9.1 Experiment folders

| Rule | Recommendation | Reason |
|------|----------------|--------|
| Prefix | `E<number>_` for experiment folders | Matches the neutral `^E(\d+)` pattern |
| Separator | Underscores, ASCII only | Avoid spaces, commas, `µ`, umlauts in paths |
| Content | `<organism>_<assay>_<short-purpose>` | e.g. `E20_<organism>_FACS_<assay-purpose>` |
| One assay family per folder | Put mixed data in `FACS/`, `Microscopy/`, `ELN/` subfolders | Classification and file-to-sample mapping stay reliable |
| No version suffixes | No `_neu`, `_final`, `_2.0` | Versioning belongs in the ELN, not the folder name |
| Stable ID | Folder prefix = ELN doc ID = study ID suffix | Traceability |

### 9.2 File naming

- `<date>_<sample>_<treatment>_<concentration><unit>_<replicate>.<ext>`.
- One biological sample per file; do not encode two conditions in one file name.
- Put the condition in the name, not only inside the acquisition software.
- Keep the raw file name; converted files inherit the stem and add `_metadata.json`/`.csv`.
- Avoid parentheses, slashes, and locale-specific decimal commas in file names.

### 9.3 ELN document titles and records

- Title: `<short assay> — <matrix> — <readout> — <n>`; not a date alone.
- One record per experiment or per condition series.
- State the protein/construct, agent, concentration, unit, time, temperature, and vehicle/control explicitly.
- Put the condition table in the narrative or an attached XLSX; the parser can mine either.
- Name attachments with the same stem as the data file.

### 9.4 Condition lines and tables

Recommended columns:

```text
sample_id | treatment | concentration | unit | control | replicate | time | temperature | modifier | well
```

Rules:

- Units in their own column, normalized to UO terms (`micromolar`, `percent`, `hour`).
- `Control`, `Vehicle`, `Untreated`, `Positive control`, `Negative control` are explicit values.
- Modifiers are separate factor values (`after SEC`, `without <tag>`, `cleaved`), not concatenated into the treatment name.
- Include `n=` or a replicate column; do not encode replicates only in the file name.
- Use one row per condition; avoid prose-only condition lists when a table is possible.

### 9.5 Attachments and provenance

- Attach raw and processed files; do not rely on inline images alone.
- Keep the ELN attachment ledger (`eln/attachment_ledger.json`) with `present`/`copied` flags.
- Record the instrument, acquisition date, and software version in the ELN or metadata file.
- If a binary is missing from the export, record it as missing rather than silently dropping it.

## 10. Risks and adjustments

| Risk | Severity | Impact | Mitigation |
|------|----------|--------|------------|
| Core denylist blocks private names in docs | High | Committed walkthrough cannot quote real roots/IDs/constructs | Split neutral vs private; use `$DS_A_ROOT`, `$DS_B_ROOT`, `$PROFILE_ROOT`, `inv_a_demo`, `inv_b_demo`; run [`tests/test_core_is_profile_agnostic.py`](tests/test_core_is_profile_agnostic.py:1) before commit |
| No GUI profile selector | Medium | Users may think they can switch profiles in Settings | Document CLI/env/auto-discovery; show the read-only profile panel |
| Auto-discovery sorts `*-profile/` | Medium | Two profiles present → alphabetically first wins silently | Always pass `--profile` for the walkthrough and captures; document the order |
| Batch dialog has no folder picker | Medium | Pointing at the full dataset A root would process 154 folders | Stage one folder; document the staging step |
| Batch dialog has no experiment-pattern field | Medium | Materialized partner folders may not match `^E(\d+)` | CLI `--experiment-pattern "^([A-Za-z]*\d+)"`; future GUI field |
| Modal dialogs block CLI `click` | Medium | Cannot capture batch/study/material dialogs with `click` | Helper `show()` + grab; never `exec()` |
| No image zoom/preview | Low–Medium | Images page looks less useful than expected | Document the Files preview; list as future improvement |
| Real screenshots contain private text | High | Privacy leak / denylist intent violation | Keep real images in `private-data/` or external profile repo; review every image |
| Huge dataset A root | High | Time/disk/scan cost | Never point batch at the root; copy one folder; `tmp/` cleanup |
| Heavy CZI conversion | Medium | Fallback E12 needs `conversion` extra and ~83 MB | Primary E20 avoids it; document fallback cost |
| Absolute paths in status bar | Low | Screenshots look machine-specific | Normalize or crop; the visual suite already normalizes |
| Two `MainWindow` lifecycles in one process | Medium | Teardown access violation risk | One lifecycle per capture process; do not close the window; `shutdown()` only |
| QSettings side effects | Low | Theme/selection persisted unexpectedly | `HeadlessGui` theme is session-only; helper stops auto-save and sets demo root |
| Visual baselines drift | Low | Accidental golden regeneration | Do not run `ISA_STEWARD_UPDATE_BASELINES`; docs captures are separate |
| Runtime commands unverified in this plan | High | Documentation could describe a command that fails | Task 0 is a runtime smoke test; only then write the command transcript |

## 11. Publication strategy: neutral guide vs private appendix

Because the core repository is explicitly domain-agnostic, the illustrated walkthrough has two tiers:

**Tier 1 — committed neutral guide (`docs/walkthrough/`)**

- Installation, GUI tour with neutral demo data or placeholder labels.
- Sanitized JSON excerpts with stable shapes and placeholder values.
- Batch dialog detection generic examples.
- No private roots, authors, constructs, drugs, or profile directory names.

**Tier 2 — private illustrated appendix (`private-data/walkthrough/` or external profile repo)**

- Real dataset A/B study screenshots.
- Exact JSON excerpts and `processing_report.json`.
- Commands with the real `$DS_A_ROOT`/`$DS_B_ROOT`/`$PROFILE_ROOT` values.
- This is the version that answers “show me the real studies,” without contaminating the core.

Recommendation: commit Tier 1 in core; keep Tier 2 in the external profile repository (the natural home for domain vocabulary) and link to it from the private operations notes. If the user wants the real walkthrough in core anyway, the only compliant option is a documented allowlist change to the denylist test, which is out of scope for this planning task.

## 12. Task breakdown

| ID | Task | Output | Depends on |
|----|------|--------|------------|
| T0 | Runtime smoke test and privacy decision | `pages`/`dump`/`screenshot` JSON + chosen tier | — |
| T1 | Write `docs/INSTALLATION.md` | Install guide with corrected facts | T0 |
| T2 | Create demo workspace scaffold and `tmp/walkthrough/env.local` | `tmp/` layout, env mapping, cleanup script | T0 |
| T3 | Convert dataset A primary study | `tmp/walkthrough/out/a/inv_a_demo` + report | T2 |
| T4 | Detect + materialize + convert dataset B primary record | `tmp/walkthrough/out/b/inv_b_demo` + report | T2 |
| T5 | Implement `scripts/walkthrough_capture.py` | Deterministic captures for pages, full window, modals | T0 |
| T6 | Capture neutral GUI tour | 21 committed PNGs + dumps/legends | T5 |
| T7 | Capture private real-data screenshots | 9 private PNGs + dumps/legends | T3, T4, T5 |
| T8 | Write GUI tour and conversion sections | `docs/walkthrough/README.md` sections 2–5 | T3, T4, T6 |
| T9 | Write study-JSON anatomy and mapping | Eight excerpts + `examples/` + badges | T7, T8 |
| T10 | Write validation/report and troubleshooting | README sections 7–8 | T3, T4 |
| T11 | Write folder/ELN conventions | `docs/walkthrough/conventions.md` | T3, T4 |
| T12 | Review and gate | Denylist test, link check, image audit, reproducibility pass | All |

Dependencies in one view:

```mermaid
flowchart LR
    T0[Runtime smoke and privacy choice] --> T1[Installation guide]
    T0 --> T2[Demo workspace scaffold]
    T2 --> T3[Convert dataset A]
    T2 --> T4[Convert dataset B]
    T0 --> T5[Capture helper]
    T3 --> T7[Private screenshots]
    T4 --> T7
    T5 --> T6[Neutral screenshots]
    T5 --> T7
    T3 --> T8[Walkthrough text]
    T4 --> T8
    T6 --> T8
    T7 --> T9[JSON anatomy]
    T8 --> T9
    T3 --> T10[Validation and report]
    T4 --> T10
    T3 --> T11[Conventions]
    T4 --> T11
    T1 --> T12[Review gate]
    T9 --> T12
    T10 --> T12
    T11 --> T12
```

### 12.1 First executable step

Create the scratch workspace and run the two **read-only** detection commands, saving JSON. This validates the private root paths and the expected input kinds before any conversion or screenshot work:

```bat
mkdir tmp\walkthrough
set "DS_A_ROOT=<path to dataset A source root>"
set "DS_B_ROOT=<path to dataset B ELN export root>"
set "PROFILE_ROOT=<path to the external profile>"

python -m utils.batch --data-root "%DS_A_ROOT%" --detect-only --json > tmp\walkthrough\detect_a.json
python -m utils.batch --data-root "%DS_B_ROOT%" --detect-only --json > tmp\walkthrough\detect_b.json
python -m gui.agent_tools pages > tmp\walkthrough\agent_pages.json
```

Expected detection kinds: dataset A → `experiment_folders`; dataset B → `researchspace_eln`. If either differs, stop and fix the root before proceeding.

## 13. Acceptance checklist

- [ ] `tests/test_core_is_profile_agnostic.py` passes with the new committed docs and examples.
- [ ] `QT_QPA_PLATFORM=offscreen pytest tests/ -n auto --dist loadfile` passes (no product code changed, but the gate is still run).
- [ ] Both demo conversions reproduce from `tmp/walkthrough/env.local` alone.
- [ ] `investigations/`, `staging/`, and the source roots are unchanged by the demo.
- [ ] Every committed screenshot has a paired `.legend.json` and a dump in `tmp/walkthrough/dumps/` or `private-data/walkthrough/`.
- [ ] Every JSON excerpt has a badge/testId anchor and a prose explanation.
- [ ] Installation guide matches `pyproject.toml` (Python, extras, entry points) and the real first-launch behavior.
- [ ] Profile behavior is described accurately: `--profile`, `ISA_STEWARD_PROFILE`, sorted `*-profile/`, no GUI selector.
- [ ] Validation layers, blocking vs warning semantics, and `processing_report.json` are documented.
- [ ] Folder/ELN conventions are recommendations, not claims about enforced validation.
- [ ] Private images and exact excerpts are outside `docs/` or in the external profile repo.
- [ ] `tmp/walkthrough/` cleanup is documented and does not touch real investigations.

## Appendix A — command transcript to verify in T0

These are the exact command shapes the docs will use. The only substitutions are the three environment variables and the demo IDs.

```bat
set "QT_QPA_PLATFORM=offscreen"
set "DS_A_ROOT=<dataset A source root>"
set "DS_B_ROOT=<dataset B ELN export root>"
set "PROFILE_ROOT=<external profile root>"

python -m gui.agent_tools pages
python -m gui.agent_tools dump --page dashboard --text --out reports\walkthrough\dumps\dashboard.json
python -m gui.agent_tools screenshot --page dashboard --theme light --annotate --out reports\walkthrough\raw

python -m utils.batch --data-root "%DS_A_ROOT%" --detect-only
python -m utils.batch --data-root "%DS_B_ROOT%" --detect-only --json

mkdir tmp\walkthrough\a_src
xcopy "%DS_A_ROOT%\E20_FACS_<experiment-slug>" "tmp\walkthrough\a_src\E20_FACS_<experiment-slug>" /E /I /H /Y
isa-json-steward-batch --data-root tmp\walkthrough\a_src --output-dir tmp\walkthrough\out\a --profile "%PROFILE_ROOT%" --investigation-id inv_a_demo --bind-profile

python -m utils.batch.eln_archive --archive "%DS_B_ROOT%" --staging tmp\walkthrough\b_staging --only <doc-id-1> --profile "%PROFILE_ROOT%" --index tmp\walkthrough\b_index.json
isa-json-steward-batch --data-root tmp\walkthrough\b_staging --output-dir tmp\walkthrough\out\b --profile "%PROFILE_ROOT%" --investigation-id inv_b_demo --experiment-pattern "^([A-Za-z]*\d+)" --bind-profile

python scripts\isa_json_validation.py "tmp\walkthrough\out\a\inv_a_demo\studies\study_E20\study.json"
```

## Appendix B — capture helper pseudocode

```python
# scripts/walkthrough_capture.py (new file in the implementation phase)
from pathlib import Path
from PyQt6.QtWidgets import QApplication

from gui.agent_tools.runtime import HeadlessGui
from gui.agent_tools.screenshot import gui_screenshot

gui = HeadlessGui(profile=profile_root, theme=theme)
gui.start()
gui.window.auto_save_timer.stop()
gui.window.dm._config["investigations_root"] = str(demo_investigations_root.resolve())
gui.window.set_investigation(investigation_id)
gui.window.set_study(study_id)
gui.navigate(scene_page)
QApplication.processEvents()
result = gui_screenshot(
    widget=gui.window if full_window else gui.window.pages[scene_page],
    out_dir=out_dir,
    name=f"{index:02d}_{scene}_{theme}",
    annotate=True,
    theme=theme,
    max_edge=2048,
)
gui.shutdown()
```

For a modal scene, replace the final `gui_screenshot` target with the dialog instance after `dialog.show()` and `QApplication.processEvents()`; never call `dialog.exec()`.

## Appendix C — study metrics evidence

- Dataset A primary `study.json`: 51,444 B; 10 samples; factors `treatment` and `concentration`; one assay; 12 raw FCS, 1 FlowJo workspace, 12 PNG image files.
- Dataset A fallback `study.json`: 38,395 B; 8 samples; 8 FCS.
- Dataset A fallback `study.json`: 52,167 B; ~14 CZI at ~5.9 MB each (~83 MB).
- Dataset B primary `study.json`: 41,693 B; 6 samples; 10 factor definitions; 3 assays; 3 attachments plus 1 converted CSV.
- Dataset B fallback `study.json`: 58,568 B; 9 condition lines.
- Dataset B fallback `study.json`: 60,859 B; 18 condition lines; 3 process steps.

These values come from the committed clean outputs under `investigations/` and are used only to choose the demo studies and to size the workspace; the walkthrough must not depend on those exact numbers remaining stable.
