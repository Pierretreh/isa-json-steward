# Walkthrough

This directory collects the guided path from a clean checkout to a first
conversion. It is deliberately split into small documents so each one stays
useful on its own.

## Read in this order

1. **[Installation Guide](../INSTALLATION.md)** — requirements, install with
   the right extras, external profiles and their selection order, first launch
   (GUI and CLI), the two data workflows (experiment folders and ResearchSpace
   ELN archives), where data lives, configuration, and troubleshooting.
2. **[Data Conventions](conventions.md)** — how to prepare experiment folders
   and ELN records so the first conversion is clean: naming, condition grammar,
   units, controls, attachments, the ISA-JSON mapping, a pre-conversion
   checklist, and the causes of manual rework.
3. **[User Workflow Guide](../USER_WORKFLOW_GUIDE.md)** — the conceptual
   workflow and GUI profile behavior, for reference rather than step-by-step
   use.
4. **[Directory Structure](../DIRECTORY_STRUCTURE.md)** — repository and
   generated-output layout.
5. **Illustrated real-data walkthrough** — published with the external
   profile, not in this repository (see the next section).

## Illustrated real-data walkthrough (external profile)

Everything **generic** lives in this directory: installation with the right
extras, profile selection, both data workflows, the data conventions, the
ISA-JSON mapping and the pre-conversion checklist. That path is complete — you
do not need anything else to run a first conversion.

Everything **illustrated and real** lives with the external profile, as a
**self-contained package**:

```text
<profile-root>/docs/walkthrough/README.md          # illustrated walkthrough
<profile-root>/docs/walkthrough/installation.md    # profile-adapted install guide
<profile-root>/docs/walkthrough/conventions.md     # profile-adapted data conventions
<profile-root>/docs/walkthrough/images/            # PNGs + legend sidecars
<profile-root>/docs/walkthrough/examples/          # complete study.json examples
<profile-root>/scripts/walkthrough_capture.py      # reproducible capture pipeline
```

That package contains annotated GUI captures of every page and dialog, two real
conversions (one experiment-folder dataset and one ResearchSpace ELN record),
a page-by-page tour of the generated studies, annotated `study.json` excerpts,
a GUI-surface → JSON-key map, and the validation report walkthrough — plus the
installation guide and conventions adapted to the profile's commands and
vocabulary. The documents in this directory remain the generic, canonical
versions.

**Why the split.** This repository must stay domain-agnostic: real sample
names, dataset titles, document ids, author names and absolute machine paths
belong to a profile. The denylist guard
([`tests/test_core_is_profile_agnostic.py`](../../tests/test_core_is_profile_agnostic.py))
scans every committed text file for those tokens, so the screenshot-and-real-data
guide cannot live here. The profile adds pictures and real values, not new
mechanics: if you only have the core checkout, this directory remains the
complete generic guide.

## Scope and privacy

These documents are general-purpose and contain no project-specific vocabulary.
Everything domain-specific — construct names, agent names, assay keywords,
templates, ontologies, naming rules — is supplied by an **external profile**
(see [Profiles](../INSTALLATION.md#3-profiles)). If you are preparing
illustrated material from real datasets, keep those captures outside this
repository: real sample names, paths, and study identifiers belong with the
profile, not in the core docs.
