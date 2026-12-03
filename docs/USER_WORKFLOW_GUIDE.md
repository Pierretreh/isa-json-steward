# User Workflow Guide

> **Last updated**: 2026-09-17

This guide provides step-by-step instructions for scientists to enter experimental data into the ISA-JSON Data Steward.

## Overview

The ISA-JSON Data Steward uses ISA-JSON format for FAIR data management. There are two ways to create ISA-JSON studies:

1. **GUI** — Interactive desktop application for manual data entry
2. **Batch pipeline** — Automated conversion of experiment folders

## GUI Workflow

### Launch

```bash
python -m gui.main
```

### Creating a Study

1. **Investigations page**: Create or select an investigation
2. **Studies page**: Create a new study within the investigation
3. **Materials page**: Add sources, samples, and other materials with ontology-linked characteristics
4. **Process Sequence page**: Build process chains linking materials through protocols
5. **Assays page**: Configure assay workflows from templates (FACS, microscopy, ELISA, etc.)
6. **Files page**: Attach, convert, and manage data files
7. **Ontology Browser**: Browse and search the domain ontology, OBI, and UO ontologies for term selection

### Key Features

- **Template system**: Pre-configured templates for 22 assay types, 16 protocol types, and common materials
- **Ontology integration**: All terms can be linked to the domain ontology, OBI, UO, ChEBI, and NCBITaxon
- **ISA-JSON export**: Studies are exported as valid ISA-JSON files
- **Dark/light theme**: Toggle via settings page

### Profiles in the GUI

The active profile is reported, never guessed:

- **Active profile badge** — the status bar shows `Profile: <name> (<id>)`, or
  `Profile: neutral (core)` when no external profile is loaded; hover it for the
  profile root, source, namespace and fallback files. The dashboard's *Current
  Context* and the Settings page carry the same identity.
- **Bound / unbound / other** — the Studies tree has a *Profile* column:
  `This profile` (the investigation is bound to the active profile),
  `Unbound (legacy)` (no `profile` block; created by older tooling) or
  `Other profile: <name>` (bound to a different profile). Use the
  *Profile filter* combo (All / This profile / Unbound) to narrow the list; the
  choice is remembered between sessions.
- **Read-only mismatch flow** — opening an investigation bound to a different
  profile asks what to do:
  - *Read-only* (default) disables Save/Add/Delete/Validate on every page and
    stops auto-save, so nothing can be written under the wrong profile;
  - *Continue anyway* re-enables editing for this session;
  - *Switch profile & restart* is offered only when an explicit profile
    directory is active and explains the `--profile` restart (nothing is
    written automatically).

  Opening a matching or unbound investigation restores editing.
- **Bind to active profile** — for unbound or mismatched investigations the
  details panel shows *Bind to active profile*. It asks for confirmation and
  then writes the active profile identity into that investigation's JSON. The
  binding is never rewritten without this explicit action.
- **Ontology source** — the Ontology Browser shows
  `Ontology source: <profile name> — <file>`, or
  `Ontology source: none (no ontology found)` when the profile ships no
  ontology.
- **Batch bind checkbox** — *Run Batch Pipeline* has an optional
  *Bind investigation to active profile* checkbox (off by default). It records
  provenance in the generated investigation JSON only; study output is
  unchanged.

## Batch Pipeline Workflow

For converting experiment folders (CZI, FCS, XLSX files) into ISA-JSON studies:

```bash
# Process all experiments (both --data-root and --output-dir are required)
isa-json-steward-batch --data-root "path/to/data" --output-dir ./output --investigation-id inv_001

# Or using the module invocation
python -m utils.batch --data-root "path/to/data" --output-dir ./output --investigation-id inv_001

# Process with a domain profile
isa-json-steward-batch --data-root "path/to/data" --output-dir ./output --profile ./path/to/profile/
```

The pipeline runs seven stages:
1. **Scan** — Discovers experiment folders (named `E1`, `E2`, …) and inventories their files
2. **Classify** — Determines each experiment's assay type from folder names, file types, and subdirectory structure
3. **Extract** — Reads metadata from proprietary files (CZI, FCS, XLSX)
4. **Convert** — Converts files to open standards (TIFF, CSV)
5. **Generate** — Creates ISA-JSON studies using the active profile's templates
6. **Organize** — Writes the investigation, per-study JSONs, and original/converted files
7. **Validate** — Checks the ISA-JSON structure, data files, and metadata

The investigation is written to `{--output-dir}/{investigation_id}/` and a `processing_report.json` summary is written to `{--output-dir}/`.

### Profiles

The core is domain-agnostic; project-specific vocabulary (experiment
patterns, factor rules, assay/protocol templates, ontology references, ELN
plugins) lives in an **external profile** directory that is never committed to
the core repo.

```bash
# Point at a profile explicitly
isa-json-steward-batch --data-root "path/to/data" --output-dir ./output --profile ./path/to/profile/

# Or set the environment variable (used when --profile is omitted)
export ISA_STEWARD_PROFILE=./path/to/profile/
```

With **no profile**, the built-in neutral `config/` is used: the GUI and batch
pipeline still run, generic classification/extraction/template defaults apply,
and ELN-specific condition mining and semantics degrade to no-op/neutral
behaviour (never a crash). A GUI agent boot may auto-discover a `*-profile/`
directory in the repository root.

The archive importer also accepts `--profile` for profile-specific ELN parsing
and naming.

### How experiments are classified

Classification combines three signals, all configurable through the active profile's `experiment_patterns` section:

- **Folder name keywords** (e.g. `facs`, `calcein`, `tunel`)
- **File-type indicators** (e.g. `.fcs` → FACS, `.czi`/`.tiff` → microscopy, `.xlsx` → ELISA)
- **Subdirectory structure** — subdirectory names that indicate assay types (`FACS/`, `ELISA/`, …), timepoints (`D0`, `Day1`, `T2`, …), or processing states (`filtriert`, `unfiltered`, `raw`, compensation runs). The structure signal corroborates an already-agreed type with a modest confidence boost and breaks near-ties when the name and file heuristics disagree — it never overrides a clear winner.

### Input detection

Before converting anything, the tooling reports which kind of folder you
selected. Detection is generic (it recognises format families, never a
particular project) and works with or without a profile.

| Kind | What it looks like | What to do |
|------|--------------------|------------|
| ResearchSpace ELN archive | `doc_*` folders of `archivalDocument` XML (optionally `manifest.txt`, `documentSchema.xsd`, `folderTree.xml`) | Select it in the batch dialog and press Start: the GUI materializes and converts it automatically |
| Experiment folders | Top-level folders matching the profile's experiment pattern (`^E\d+` by default), each with data files | Run the batch pipeline directly |
| ISA-JSON investigation | A JSON document containing `studies` (e.g. `investigation.json`) | Open/export it; batch conversion expects experiment folders |
| Domain profile | `profile.json` plus a `config/` directory | Pass it with `--profile`; it is not a data root |
| Mixed / empty / unknown | Several families at once, no entries, or no known signature | Select the specific root explicitly |

In the GUI, the **Batch Pipeline** dialog inspects the *Data root* field
automatically (debounced, so typing a path does not scan on every keystroke)
and shows a one-line summary, for example:

```
Detected: ResearchSpace ELN archive — 3 documents, 3 attachments (1 missing), 1 inline image, 0 empty records
Detected: Experiment folders — 154 folders (E1–E154) containing 31,338 files
```

The tooltip on that label carries the per-check details, counts and the
recommended next action. Unknown or empty folders get a neutral
“Unrecognised input” / “Empty folder” message; detection never blocks the
dialog.

The same detector is available on the command line. `--detect-only` prints a
full report and exits without running the pipeline, and `--json` prints the
machine-readable form:

```bash
# Human-readable detection report (full details + counts)
python -m utils.batch --data-root "path/to/data" --detect-only

# JSON form, for scripts and tests
python -m utils.batch --data-root "path/to/data" --detect-only --json
```

A normal batch run also prints one detection line before the pipeline. The
GUI performs ELN materialization itself (see the ELN flow below); the optional
headless importer prints the detection summary (documents, attachments
present/missing, inline images, empty records) to stderr at startup, keeping
its JSON result on stdout machine-parseable:

```bash
python -m utils.batch.eln_archive --archive "path/to/export" --staging ./staging --dry-run
```

Detection scans are bounded (top-level entries, directories and files) so a
very large tree cannot stall the GUI or CLI; the reported file count is a
lower bound once the scan cap is reached.

### ELN archive flow (one step in the GUI)

A ResearchSpace ELN export is not a data root, but you no longer need to
materialize it in a terminal:

1. **Dashboard → Run Batch Pipeline**.
2. Select the **unzipped** export folder (the one with `manifest.txt` and
   `doc_*` records). Detection reports `ResearchSpace ELN archive`; a nested
   archive root one level down is detected and used automatically.
3. The **ELN archive** panel shows the auto-computed staging folder
   (`%LOCALAPPDATA%\ISA-JSON Data Steward\staging\<archive>-<timestamp>` on
   Windows; XDG/`~/.local/share` elsewhere). Edit it if needed; choose
   **Include empty records** (default off) and **Keep staging tree** (default
   on). Investigation id/title come from the archive name and stay editable.
4. Pick the output directory and press **Start**. The log/progress bar show
   `Preparing ELN archive… n/N` then the normal `Stage 1/7 …` pipeline. The
   results view appears as usual and shows the staging path; the staging tree
   is kept by default (also on failure) for diagnosis.

Selecting an already materialized staging tree (detected as `eln_staging`)
skips materialization and converts its payload folders directly, so no
`--experiment-pattern` guess is needed. Staging is never written inside the
selected archive, and an existing non-empty staging folder is never
overwritten.

The profile supplies the archive's naming/condition/mining plugins; with no
profile the importer still materializes records using neutral defaults
(`<docId>_<slug>` folders, generic plate-map conditions, no prose mining).
Attachments land under `attachments/` next to the materialized record, and a
sidecar `<folder>.eln.json` carries the extracted conditions the generator
merges into studies. The importer CLI remains available for scripts/CI.

## Tips for Scientists

- **Material naming**: Use descriptive names that include key identifiers (e.g., "compound_A_4uM", not "sample_1")
- **Ontology terms**: Always prefer ontology-linked values over free text when possible
- **Templates**: Start from templates rather than building from scratch — they include correct ontology references
- **Validation**: Check the validation output after export to catch missing metadata early

## References

- [README](../README.md) — Project overview and installation
- [Setup Guide](SETUP_GUIDE.md) — Installation and configuration
- [Directory Structure](DIRECTORY_STRUCTURE.md) — File organization
- [ISA-JSON Specification](https://isa-specs.readthedocs.io/) — Format reference
