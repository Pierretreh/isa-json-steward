# Profile separation refactor — keep the core universal, move all domain specifics into external profiles

Status: **plan (not implemented)**.
Scope: `utils/`, `gui/`, `config/`, `tests/`, `plans/`, `scripts/` in the core repo **and**
the external profile repo `domain-profile/` (a separate Git repository).

## 1. Goal

Make the core software domain-agnostic:

- The core ships **generic mechanisms + neutral defaults only**.
- Every project-specific concept (ELN record layout, condition mining, factor semantics,
  assay vocabulary, naming conventions, schema ids, organism hints) is supplied by an
  **external profile** the deployer points at with `--profile` / `ISA_STWARD_PROFILE`.
- No private profile name, path, author, construct, drug, or dataset name remains anywhere in
  the core repo — source, tests, plans, or scripts.

The concrete trigger is the `inv_inm` work, which embedded BILLARD/INM/GLUE specifics in core
code and tests and depended on the private `domain-profile/` and `glue-profile/` directories.
Those tests skip on a clean CI checkout, which breaks the `no-skip` job.

## 2. Principles

1. **Mechanism in core, vocabulary in profile.** Core parses formats, applies generic rules,
   merges data, and emits ISA-JSON. The profile names the concepts.
2. **Neutral defaults must run.** With no profile, the GUI and batch pipeline still work;
   profile-dependent features degrade to generic/no-op behavior, never to a crash.
3. **External profile = code + config.** A profile may ship JSON config, templates, and
   Python plugin modules. The core discovers them through an explicit `plugins` block in
   `profile.json`; there is no magic module name and no repo-root globbing in core logic.
4. **Tests are hermetic.** Core tests use committed neutral fixtures only; they never read
   `domain-profile/`, `glue-profile/`, `investigations/`, or source data.
5. **Behavior preservation.** The real `inv_inm` and `inv_ukf` conversions must remain
   byte-identical after the refactor. The moved profile code is verified against saved outputs.
6. **No commit/push.** The requester controls Git operations.

## 3. Current-state audit

| Location | Private-profile coupling |
|---|---|
| [`utils/batch/eln_archive.py`](../utils/batch/eln_archive.py) | ~3,223 lines, of which ~186 lines reference `INM`/`pVV`/`Eylea`/`PPEP1`; `folder_name_for()` hardcodes `INM<docId>_<slug>`, `_LYSATE_CONTROL_TYPES = {"023", "006"}`, sidecar schema `isa-inm/...`, condition miners for grouped defects |
| [`utils/batch/isa_json_generator.py`](../utils/batch/isa_json_generator.py) | ~6,293 lines; ~144 INM/GLUE-specific references; `_integrate_eln_sidecar`, `_apply_condition_semantics`, `_normalize_pvv_*`, `_eln_is_lysate`, `_eln_source_kind`, `_eln_construct_fallback`, `_eln_document_*`, `_eln_series_hints`, `_build_eln_study_*` |
| [`utils/batch/factor_rules.py`](../utils/batch/factor_rules.py) | ~48 references; hardcoded `_FILE_DONOR_RE`, `_strip_date_stamp`, `_dual_concentrations`, `_leading_concentration`, `_enumerated_proteins`, `_eylea_cotreatment_modifier`, `_ohne_construct_modifier`, `normalize == "protein"` |
| [`utils/batch/metadata_extractor.py`](../utils/batch/metadata_extractor.py) | Freiburg/HRMVEC/porcine organism hints hardcoded |
| [`utils/batch/batch_processor.py`](../utils/batch/batch_processor.py), [`gui/`](../gui) | `inv_inm_path` API + CLI + GUI field, `--inv-inm-path`, help text naming `^(INM\d+)` |
| [`utils/batch/file_organizer.py`](../utils/batch/file_organizer.py) | `create_material_references()` assumes `<dir>/inv_inm/inv_inm.json`; ledger schema `isa-inm/...` |
| [`utils/file_manager.py`](../utils/file_manager.py), [`utils/isa_json_preview_helpers.py`](../utils/isa_json_preview_helpers.py), GUI pages | comments/docstrings name `inv_ukf`/`inv_inm`/`INM` |
| Tests | 8 new INM files (~93 tests) depend on `domain-profile/`; [`tests/batch_processing/test_profile_extensibility_fixes.py`](../tests/batch_processing/test_profile_extensibility_fixes.py) (~24 tests) depends on `glue-profile/`; [`tests/test_eln_archive.py`](../tests/test_eln_archive.py) is entirely INM-specific; GUI tests synthesize `inv_ukf`/BILLARD data |
| Legacy tests | [`tests/test_lab_book_xml_parser.py`](../tests/test_lab_book_xml_parser.py), [`tests/test_parse_microscopy_docx.py`](../tests/test_parse_microscopy_docx.py), [`tests/test_parse_excel_metadata.py`](../tests/test_parse_excel_metadata.py), [`tests/test_link_microscopy_files.py`](../tests/test_link_microscopy_files.py) import profile `scripts/` and skip when absent |
| Plans/scripts | [`plans/inv_inm-conversion-plan.md`](../plans/inv_inm-conversion-plan.md), [`plans/inv_inm/eln_document_index.json`](../plans/inv_inm/eln_document_index.json), [`scripts/verify_inv_inm.py`](../scripts/verify_inv_inm.py), [`scripts/verify_inv_ukf.py`](../scripts/verify_inv_ukf.py) are private-dataset artifacts |

Already good: [`config/assay_types.json`](../config/assay_types.json) and
[`config/factor_extraction_rules.json`](../config/factor_extraction_rules.json) carry neutral
defaults, and [`tests/batch_processing/fixtures/synthetic_profile/`](../tests/batch_processing/fixtures/synthetic_profile/profile.json)
is a committed project-agnostic fixture.

## 4. Target architecture

```mermaid
flowchart LR
    subgraph CORE[Core repo]
        P[ProfileLoader]
        PA[plugin_api protocols]
        EP[eln_parser generic RSpace XML]
        EA[eln_archive generic loader materializer]
        FR[factor_rules engine]
        GEN[isa_json_generator generic orchestration]
        ND[neutral defaults]
        CFG[config neutral JSON]
    end
    subgraph PROF[External profile repo]
        PJ[profile.json plugins block]
        PC[eln_conditions plugin]
        PS[eln_semantics plugin]
        PH[rule_helpers plugin]
        PT[templates and JSON config]
    end
    PJ --> P
    P --> PA
    P --> EP
    P --> EA
    P --> FR
    P --> GEN
    ND --> P
    PC --> EA
    PS --> GEN
    PH --> FR
    PT --> CFG
```

### 4.1 Core responsibilities

- Parse ResearchSpace-style ELN XML into generic records (`eln_parser.py`).
- Load an archive, materialize payload folders, write sidecars and an index (`eln_archive.py`).
- Scan experiment folders and run the batch pipeline.
- Apply generic factor rules, aliases, cross-product, required merge, and file-to-sample mapping.
- Load ELN sidecars and merge condition/text factors into studies.
- Emit ISA-JSON, provenance comments, and attachment ledgers.
- Provide neutral plugin defaults that make every feature run with no profile.

### 4.2 Profile responsibilities

- Declare plugin modules and schema ids in `profile.json`.
- Mine condition lines and prose into generic `conditions[]` payloads.
- Provide naming rules (`folder_name`, `study_id`) and sidecar/index schema ids.
- Provide ELN semantics hooks (component removal, agent ratios, control typing, provenance).
- Provide rule-helper hooks (name cleaning, dual-value expansion, label normalization).
- Provide assay registry, factor rules, templates, cell types, organism hints, people, etc.

## 5. Plugin contract

### 5.1 `profile.json` additions (all optional)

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

Paths are relative to the profile root. `ProfileLoader.get_plugin(name)` loads and caches the
module with `importlib`; a missing/malformed plugin logs a warning and falls back to the core
neutral implementation. `strict=True` may raise instead.

### 5.2 Protocols (`utils/batch/plugin_api.py`)

```python
class ElnParser(Protocol):
    def list_records(self, archive_root: Path) -> list[Path]: ...
    def parse(self, record_path: Path) -> ElnRecord: ...
    def strip_html(self, raw_html: str) -> str: ...

class ElnConditions(Protocol):
    sidecar_schema: str
    index_schema: str
    def folder_name(self, doc_id: str, slug: str) -> str: ...
    def study_id(self, doc_id: str) -> str: ...
    def extract(self, record: ElnRecord) -> list[dict]: ...

class ElnSemantics(Protocol):
    def prepare(self, exp_meta: dict, eln: dict) -> None: ...
    def enrich_metadata(self, exp_meta: dict, eln: dict) -> None: ...
    def post_process(self, exp_meta: dict, eln: dict, condition_values: dict,
                     condition_combos: list[dict], text_values: dict,
                     text_combos: list[dict]) -> None: ...
    def apply_combo(self, combo: dict, text: str, doc_text: str,
                    control_formulations: list[dict]) -> None: ...
    def provenance_comments(self, eln: dict) -> list[dict]: ...
    def study_description(self, eln: dict, default: str) -> str: ...

class RuleHelpers(Protocol):
    def strip_patterns(self) -> list[str]: ...
    def normalize_value(self, factor_def: dict, value: str) -> str: ...
    def name_modifiers(self, name: str) -> list[tuple[str, str]]: ...
    def expand_dual(self, name: str, factor: str) -> list[str]: ...
    def file_modifiers(self, filename: str) -> list[tuple[str, str]]: ...
    def donor_gate(self, filename: str) -> str | None: ...
```

Neutral defaults live in `utils/batch/eln_defaults.py` and `utils/batch/rule_defaults.py`:
generic plate-map parsing, no prose mining, `folder_name = f"{doc_id}_{slug}"`,
`study_id = f"study_{doc_id}"`, no-op semantics, no-op rule helpers.

### 5.3 Where the moved code lands (profile repo)

| New profile module | Moved from core |
|---|---|
| `domain-profile/scripts/eln_conditions.py` | all `_well_conditions`, `_prose_conditions`, `_group6_*`, `_group7_*`, `_agent_*`, `_excipient_*`, `_protein_*`, `_dose*`, `_pvv*` helpers; `folder_name_for`, `study_id`, schema ids |
| `domain-profile/scripts/eln_semantics.py` | `_apply_condition_semantics`, `_condition_dilution`, `_inherit_vh_semantics`, `_eln_control_formulations`, `_normalize_pvv_*`, `_strip_series_modifiers`, `_eln_record_absence_modifiers`, `_eln_is_lysate`, `_eln_source_kind`, `_eln_construct_fallback`, `_eln_document_protein_dose`, `_eln_additive_free`, `_eln_excipient_grades`, `_apply_excipient_grades`, `_eln_series_hints`, `_eln_buffer_recipe`, `_eln_stated_doses`, `_build_eln_study_comments`, `_build_eln_study_description`, `_eln_global_incubation`, `_eln_document_controls`, `_eln_observation_comments`, `_prune_construct_treatments`, `_normalize_pvv_label` |
| `domain-profile/scripts/rule_helpers.py` | `_FILE_DONOR_RE`, `_strip_date_stamp` policy, `_dual_concentrations`, `_leading_concentration`, `_enumerated_proteins`, `_eylea_cotreatment_modifier`, `_ohne_construct_modifier`, protein label normalizer |
| `domain-profile/scripts/lab_book_xml_parser.py` | becomes a thin shim re-exporting `utils.batch.eln_parser` for backward compatibility |

## 6. Work breakdown

### Phase 0 — Baseline and guardrails

1. Record the current full-suite result and `inv_inm`/`inv_ukf` output hashes (the existing
   `investigations/` trees are the behavior golden).
2. Add a reusable scratch-conversion command to the profile repo (not core) so the real
   conversion can be re-run and byte-diffed after the refactor.

### Phase 1 — Unblock CI with hermetic tests first

Goal: `pytest tests/batch_processing tests/e2e tests/integration` has **zero skips** without any
external profile.

3. Create `tests/batch_processing/fixtures/neutral_eln_profile/` with neutral config, templates,
   and plugin modules (`eln_conditions.py`, `eln_semantics.py`, `rule_helpers.py`) built on the
   core `plugin_api`.
4. Rewrite the 8 new INM test files and the `glue-profile` test file against the neutral fixture:
   - `tests/batch_processing/test_inm_eln_rules.py` → `test_eln_rules_core.py`
   - `test_inm_group2..7_generator.py` → `test_eln_generator_core.py`
   - `test_profile_extensibility_fixes.py` → `test_profile_extensibility_core.py`
   - `tests/integration/batch_pipeline/test_inm_eln_conversion.py` → `test_eln_conversion_core.py`
   - delete the `pytest.skip("domain-profile not available")` guards.
5. Move the INM/GLUE-specific assertions into the profile repo test suite.

### Phase 2 — Core plugin infrastructure

6. Add `utils/batch/plugin_api.py` (protocols/dataclasses) and `utils/batch/eln_defaults.py`
   + `utils/batch/rule_defaults.py` (neutral implementations).
7. Extend [`ProfileLoader`](../utils/config_loader.py:577) with `get_plugin()`,
   `get_eln_parser()`, `get_eln_conditions()`, `get_eln_semantics()`, `get_rule_helpers()`,
   `get_schema(name, default)`, all cached and strict-aware.
8. Move the generic ResearchSpace parser into `utils/batch/eln_parser.py` (from the profile
   script); keep the profile shim.

### Phase 3 — Extract ELN archive domain logic

9. Reduce [`utils/batch/eln_archive.py`](../utils/batch/eln_archive.py) to the generic loader,
   materializer, index writer, and CLI; delegate condition mining, naming, and schema ids to
   `ElnConditions`.
10. Move every INM condition miner into `domain-profile/scripts/eln_conditions.py`.
11. Replace the `isa-inm/...` ledger schema in [`file_organizer.py`](../utils/batch/file_organizer.py)
    with `profile.get_schema("eln_attachment_ledger", "isa-steward/eln-attachment-ledger/1")`.
12. Rename `inv_inm_path`/`--inv-inm-path` to `reference_investigation`/
    `--reference-investigation` across `batch_processor.py`, `gui/batch_config.py`,
    `gui/batch_runner.py`, `gui/dialogs/batch_processing.py`, and tests; accept a direct
    investigation JSON path or `<dir>/<investigation_id>/<investigation_id>.json`.

### Phase 4 — Extract generator semantics

13. Keep generic sidecar load/merge and provenance scaffolding in
    [`isa_json_generator.py`](../utils/batch/isa_json_generator.py); call `ElnSemantics` hooks.
14. Move all `_eln_*` domain methods listed in section 5.3 into
    `domain-profile/scripts/eln_semantics.py`.
15. Keep generic assay inference driven by `eln_text_assay_keywords` and attachment MIME; move
    any INM-specific keyword/value maps into profile config.

### Phase 5 — Extract factor-rule helpers and organism hints

16. Change [`factor_rules.py`](../utils/batch/factor_rules.py) to call `RuleHelpers` at the
    current hardcoded call sites (lines 567, 705, 911, 942-945, 1202) and delete the embedded
    helpers.
17. Add `organism_hints` to profile config and make
    [`metadata_extractor._detect_organism`](../utils/batch/metadata_extractor.py:1035) read it;
    keep a neutral empty default.
18. Genericize comments/docstrings that name `inv_ukf`, `inv_inm`, `INM`, `GLUE`, `Freiburg`,
    `Eylea`, `PPEP1`, `pVV` across `utils/`, `gui/`, `config/`.

### Phase 6 — Relocate legacy tests, plans, and scripts

19. Move the profile-script tests to the profile repo:
    `test_parse_microscopy_docx.py`, `test_parse_excel_metadata.py`,
    `test_link_microscopy_files.py`, and the profile half of `test_lab_book_xml_parser.py`.
    Core keeps `tests/test_eln_parser.py` for `utils.batch.eln_parser`.
20. Move `plans/inv_inm-conversion-plan.md`, `plans/inv_inm/eln_document_index.json`,
    `scripts/verify_inv_inm.py`, `scripts/verify_inv_ukf.py` to the profile repo; leave neutral
    placeholders or remove them from core.
21. Genericize `plans/finish-batch-pipeline-gaps.md` examples (`inv_ukf`, `staging/` dataset)
    to neutral names.
22. Rename/genericize the GUI converted-data tests:
    `test_inv_ukf_visualization.py` → `test_converted_study_visualization.py`,
    `test_inv_ukf_process_sequence.py` → `test_converted_process_sequence.py`; replace
    `inv_ukf`/BILLARD/pVV/Eylea fixture names with neutral equivalents.

### Phase 7 — Enforcement, verification, docs

23. Add `tests/test_core_is_profile_agnostic.py`: scan core source/tests/plans/scripts for a
    denylist (`INM`, `inv_inm`, `inv_ukf`, `BILLARD`, `pVV\d+`, `Eylea`, `PPEP1`, `Veronika`,
    `Saarbruecken`, `Freiburg`, `domain-profile`, `glue-profile`) and fail on any hit. Allow
    neutral fixture directories and the `plans/profile-separation-refactor.md` audit table.
24. Run the CI-equivalent locally: full suite with coverage, GUI suite, flake8, pre-commit,
    mypy. Fix all failures, including pre-existing ones caused by the refactor.
25. Re-run the real `inv_inm` and `inv_ukf` conversions with the external profile plugins into a
    scratch directory and byte-diff against `investigations/`; the moved verify scripts must
    report PASS.
26. Update [`AGENTS.md`](../AGENTS.md) and docs with the plugin contract, the neutral-default
    rule, and the statement that profiles are external/private and never shipped.
27. Final `git status` review: only generic core changes remain; private plans/scripts/data are
    absent or ignored. Do not commit or push.

## 7. Test plan (core, hermetic)

| Test module | Covers |
|---|---|
| `tests/test_eln_parser.py` | generic ResearchSpace XML parser; no profile |
| `tests/batch_processing/test_eln_archive_core.py` | load/materialize/sidecar/index with the neutral plugin; missing payload; naming hooks |
| `tests/batch_processing/test_eln_rules_core.py` | rule schema, aliases, cross-product, required merge, `scan_text`, `split_concentration`, `RuleHelpers` hooks |
| `tests/batch_processing/test_eln_generator_core.py` | sidecar integration, note-only, provenance, semantics hooks, factor declaration |
| `tests/batch_processing/test_profile_extensibility_core.py` | neutral regressions previously pinned against `glue-profile` |
| `tests/integration/batch_pipeline/test_eln_conversion_core.py` | synthetic archive → neutral profile → ISA-JSON end to end |
| `tests/gui/test_converted_study_visualization.py` | bare-study rendering, nested attachments, converted sets |
| `tests/gui/test_converted_process_sequence.py` | bare-study process sequence rendering |
| `tests/test_core_is_profile_agnostic.py` | denylist guard |

## 8. Verification and behavior preservation

- **Core CI parity:** `QT_QPA_PLATFORM=offscreen pytest tests/ -n auto --dist loadfile --cov=utils --cov-fail-under=60`,
  `pytest -m gui -q`, `flake8`, `pre-commit run --all-files`, `mypy gui/ utils/ --ignore-missing-imports`.
- **Zero-skip:** `pytest tests/batch_processing tests/e2e tests/integration -rs -q` must report
  no skips on a clean checkout.
- **Real conversion:** use the external profile's plugin modules and verification scripts; diff
  every `study.json` and the investigation JSON against the saved `inv_inm`/`inv_ukf` outputs.
  Any diff is a regression to fix before sign-off.

## 9. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Moving 2k+ lines of condition mining breaks edge cases | Move functions verbatim, keep names, add adapter tests for each group; byte-diff real output |
| Plugin import failures at runtime | `ProfileLoader` caches and logs; neutral fallback; `strict=True` for CI/production profiles |
| Circular imports (`config_loader` ↔ plugins) | Keep protocols/dataclasses in a dependency-free `plugin_api.py`; plugins import core parser/config only |
| Neutral tests drift from real behavior | Profile repo keeps the real tests; core keeps mechanism tests; real-conversion byte-diff is the gate |
| Denylist guard false positives | Word-boundary regex + explicit allowlist for the refactor plan document and neutral fixtures |
| GUI/QSettings test isolation | Keep `synthetic_profile`/`_restore_default_profile` fixtures; plugin load is cached per profile loader |
| Large single change hard to review | Land in the phase order above; each phase leaves the suite green |

## 10. Commit scope (user-controlled)

- **Core repo:** `utils/`, `gui/`, `config/`, `tests/`, `plans/` (neutral docs only), `AGENTS.md`,
  `docs/`, `pytest.ini`, `pyproject.toml`, `.flake8`, `.mcp.json`, `.gitignore`.
- **Never in core:** `domain-profile/`, `glue-profile/`, `investigations/`, `staging/`,
  `reports/`, `crash_reports/`, source datasets, private verification scripts, private plans.
- **Profile repo:** the moved plugin modules, profile config/templates, and the moved tests and
  verification scripts.
