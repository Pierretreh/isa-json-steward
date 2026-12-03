# Setup Guide

> **Last updated**: 2026-09-17
>
> **Quick reference.** For a detailed, platform-aware install — profiles and
> their selection order, first launch, both data workflows, storage,
> configuration, and troubleshooting — use the
> **[Installation Guide](INSTALLATION.md)** instead. Where the two disagree,
> the installation guide wins. To prepare source data for a first conversion,
> see [Data Conventions](walkthrough/conventions.md).

## Prerequisites

- Python 3.11 or higher (3.11 and 3.12 are the verified versions)
- Git

## Installation

### Clone and Install

```bash
git clone <repository-url>
cd isa-json-steward

# Install in editable mode
pip install -e .

# Optional: install development dependencies
pip install -e ".[dev]"

# Optional: install file conversion extras (CZI, FCS support)
pip install -e ".[conversion]"
```

### Launch the GUI

```bash
python -m gui.main
```

The GUI automatically creates the required directory structure on first launch.

## Profiles and plugins

The core ships neutral defaults only. Project-specific concepts are supplied
by an **external profile** directory that is never committed to the core repo:

```text
my-profile/
├── profile.json     # optional "plugins" and "schemas" blocks
├── config/          # experiment patterns, factor rules, assay registry, ...
├── templates/       # assay / protocol templates
└── scripts/         # optional Python plugin modules
```

`profile.json` may declare plugin modules (paths relative to the profile root)
and schema ids; every key is optional:

```json
"plugins": {
  "eln_parser": "scripts/eln_parser.py",
  "eln_conditions": "scripts/eln_conditions.py",
  "eln_semantics": "scripts/eln_semantics.py",
  "rule_helpers": "scripts/rule_helpers.py"
},
"schemas": {
  "eln_document": "isa-steward/eln-document/1",
  "eln_document_index": "isa-steward/eln-document-index/1",
  "eln_attachment_ledger": "isa-steward/eln-attachment-ledger/1"
}
```

`ProfileLoader` caches each loaded plugin; a missing or malformed plugin logs a
warning and falls back to the core neutral implementation (`strict=True` raises
`ProfileConfigError` instead, for CI and production profiles). Config files
missing from the profile fall back to the core `config/` with a warning, so an
incomplete profile is easy to spot.

Select a profile in any of these ways:

```bash
# GUI
python -m gui.main --profile ./path/to/profile/

# Batch pipeline
isa-json-steward-batch --data-root ./data --output-dir ./output --profile ./path/to/profile/

# Environment variable (used when --profile is omitted)
export ISA_STEWARD_PROFILE=./path/to/profile/
```

**With no profile**, the GUI and batch pipeline still run against the built-in
neutral `config/`: generic classification and factor rules apply, ELN prose
mining is skipped, and ELN semantics are no-ops. Profile-dependent features
degrade gracefully — they never crash.

### Profile identity and investigation bindings

`profile.json` may carry a stable `"id"` next to its `"name"` (both optional):

```json
{
  "id": "neutral",
  "name": "default",
  "namespace": "https://example.org/onto#",
  "version": "1.0.0"
}
```

When `id` is absent, a slug of `name` is used; with no `profile.json` at all the
identity is `neutral` with source `core`. The GUI shows this identity in the
status bar, dashboard and settings page.

An investigation may carry an optional top-level `profile` block recording
which profile produced it:

```json
{
  "identifier": "inv_example",
  "title": "Example investigation",
  "profile": {"id": "neutral", "name": "default", "namespace": "https://example.org/onto#", "version": "1.0.0"},
  "studies": []
}
```

Investigations without the block are *unbound* (legacy) and remain usable. The
block is additive: nothing requires it, and reading it never raises.

Bindings are written only on explicit actions — creating a new investigation in
the GUI, the Studies page's *Bind to active profile* button, or the batch
pipeline's opt-in flag:

```bash
# Record the active profile identity in the generated investigation JSON.
# Off by default; study output is unchanged either way.
isa-json-steward-batch --data-root ./data --output-dir ./output --bind-profile
```

Re-running a conversion without `--bind-profile` is byte-identical to previous
output.

## ELN archive flow (one step in the GUI)

A ResearchSpace ELN export is not a data root, but the GUI handles both
phases for you:

1. Open **Dashboard → Run Batch Pipeline**.
2. Select the **unzipped** export folder (containing `manifest.txt` and the
   `doc_*` records). A nested archive root is detected and descended to
   automatically.
3. The dialog shows the **ELN archive** panel with an auto-computed
   user-writable staging folder, an optional **Include empty records** checkbox
   (default off) and a **Keep staging tree** option (default on). Investigation
   id/title are derived from the archive name and remain editable.
4. Choose the output directory and press **Start**. Progress shows
   `Preparing ELN archive… n/N`, then the normal `Stage 1/7 …` pipeline; the
   usual results view follows and displays the staging folder path.

Selecting an already materialized staging tree (detected as `eln_staging`)
skips materialization and converts its payload folders directly. Staging is
never written inside the selected archive, and an existing non-empty staging
folder is never overwritten (a suffixed sibling is used instead).

The importer CLI remains available for scripts/CI:

```bash
python -m utils.batch.eln_archive --archive "path/to/export" --staging ./staging
python -m utils.batch --data-root ./staging --output-dir ./output --folders <exact-staged-folder> ...
```

Detection is generic and works without a profile. The importer writes one
folder per record (`<docId>_<slug>` with neutral defaults), copies attachments
under `attachments/`, and writes a `<folder>.eln.json` sidecar holding the
extracted conditions that the generator merges into studies.

## Directory Initialization

The directory structure is managed by [`utils/directory_manager.py`](../utils/directory_manager.py).
Launching the GUI does **not** scaffold every directory up front:

- `investigations/` — created when the first investigation is written (GUI
  creation or batch output); gitignored.
- `config/` — the neutral core configuration shipped with the package.
- `docs/` — documentation, present in the checkout.
- `templates/` and `ontologies/` — supplied by the active **profile**, not by
  the core checkout. An empty Templates or Ontology page usually means no
  complete profile is active.
- `exports/` and `archive/` — optional roots from the directory configuration;
  created on demand.

See [Where data lives](INSTALLATION.md#6-where-data-lives) for the full
generated/ignored inventory and backup guidance.

## Ontology Pipeline

The domain ontology is profile-supplied, and the scripts below belong to the
profile/ontology tooling rather than to the neutral core checkout. To
regenerate a domain ontology from templates (in the environment that ships
those scripts):

```bash
# 1. Download/update external ontologies
python scripts/cache_ontologies.py --force

# 2. Generate ontology (includes verification + OWL axioms)
python scripts/generate_ontology.py

# 3. Generate SHACL shapes and validate
python scripts/generate_shacl.py --validate ontologies/onto.ttl

# 4. Run HermiT reasoner
python scripts/validate_reasoner.py

# 5. Review verification report
cat ontologies/validation_report.json
```

## Batch Data Processing

To process experimental data into ISA-JSON, run the 7-stage batch pipeline (scan → classify → extract → convert → generate → organize → validate). Both `--data-root` and `--output-dir` are **required**:

```bash
# Process all experiment folders found in the data directory
isa-json-steward-batch --data-root "path/to/data" --output-dir ./output

# Or using the module invocation
python -m utils.batch --data-root "path/to/data" --output-dir ./output

# Process with a domain profile and skip conversion
isa-json-steward-batch --data-root "path/to/data" --output-dir ./output \
    --profile ./path/to/profile/ --skip-conversion
```

### Batch CLI Options

| Option | Description |
|--------|-------------|
| `--data-root` *(required)* | Root directory containing experiment folders (named `E1`, `E2`, …) |
| `--output-dir` *(required unless `--detect-only`)* | Output directory for the processed investigation |
| `--profile` | Path to a domain profile directory; defaults to the built-in neutral `config/` |
| `--investigation-id` | Investigation identifier (default: from the profile's investigation defaults) |
| `--reference-investigation` | Optional path to an existing investigation whose materials the new studies reference |
| `--detect-only` | Report the detected input kind (ELN archive, experiment folders, ISA-JSON, profile) and exit |
| `--json` | With `--detect-only`, print the detection report as JSON |
| `--skip-conversion` | Skip the file format conversion stage |
| `--skip-validation` | Skip the validation stage |

The output investigation is written to `{--output-dir}/{investigation_id}/`, and a `processing_report.json` summary is written to `{--output-dir}/`.

## Running Tests

Core tests are hermetic: they use committed neutral fixtures and never read an
external profile directory, `investigations/`, or source data.
[`tests/test_core_is_profile_agnostic.py`](../tests/test_core_is_profile_agnostic.py)
enforces that no private domain token leaks into core.

```bash
# Install with dev dependencies
pip install -e ".[dev]"

# Run all tests
pytest

# Run with coverage
pytest --cov=utils --cov-report=html

# Run specific test categories
pytest tests/batch_processing/     # Batch pipeline tests
pytest tests/utils/                # Utility module tests
pytest tests/integration/          # Integration tests
pytest tests/e2e/                  # End-to-end tests (requires representative data)
```

## Troubleshooting

**Issue: `ModuleNotFoundError` when running scripts**
- Ensure you installed with `pip install -e .` from the project root

**Issue: GUI doesn't launch**
- Check Python version: `python --version` (must be 3.11+)
- Check PyQt6 is installed: `pip show PyQt6`
- More failure modes: [Troubleshooting](INSTALLATION.md#8-troubleshooting)

**Issue: Tests skip with "Representative data not available"**
- The E2E tests require the representative dataset in `tests/batch_processing/fixtures/` (or set the `ISA_STEWARD_DATA` environment variable to a local data directory)
- Run unit and integration tests instead: `pytest -m "not requires_data"`

## References

- [README](../README.md) — Project overview
- [Installation Guide](INSTALLATION.md) — Detailed install, profiles, workflows
- [Data Conventions](walkthrough/conventions.md) — Prepare data for a first conversion
- [Walkthrough index](walkthrough/README.md) — Guided path (illustrated walkthrough coming next)
- [Directory Structure](DIRECTORY_STRUCTURE.md) — Full directory layout
- [User Workflow Guide](USER_WORKFLOW_GUIDE.md) — Scientist workflow guide
