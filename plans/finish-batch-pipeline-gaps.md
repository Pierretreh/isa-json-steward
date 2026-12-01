# Finish Batch Pipeline Gaps (GAP-3/4/6/7, DEFECT-1/2) — Completion Plan

Status: plan (implementation not started). Scope: batch pipeline only (`utils/batch/`,
[`utils/directory_manager.py`](../utils/directory_manager.py), tests) — no GUI code changes.

## 0. Context

- Branch `master` at `15209f9` (upstream GUI/agent-tooling commits — no overlap with `utils/batch/`).
- Working tree has **staged-but-uncommitted** WIP (462 ins / 28 del) in [`.gitignore`](../.gitignore),
  [`utils/batch/batch_processor.py`](../utils/batch/batch_processor.py),
  [`utils/batch/folder_scanner.py`](../utils/batch/folder_scanner.py),
  [`utils/batch/format_converter.py`](../utils/batch/format_converter.py),
  [`utils/batch/isa_json_generator.py`](../utils/batch/isa_json_generator.py).
  **All changes are currently staged; this plan performs no git operations — the requester
  decides when to commit.**
- Untracked local data: [`batch_run_log.txt`](../batch_run_log.txt) (pre-fix defect-repro run,
  UTF-16 PowerShell transcript: Step 7 `schema`/`data_file` FAILED then
  `Permission denied: 'investigations\inv_example'` (DEFECT-1) and `UnicodeEncodeError '\u2717'`
  (DEFECT-2)) and `data_root/` (real E1–E10 dataset). **Neither may ever be committed.**
- The WIP is a batch-pipeline gap/defect-fix batch with 6 tracked items (GAP-3/4/6/7, DEFECT-1/2).
  DEFECT-1 and DEFECT-2 are **already fixed** in the WIP; the remaining work is: two CLI bugs,
  the dangling GAP-7 API, dead code, zero test coverage for all new behavior, and a post-fix
  verification run.

### Confirmed-gap → work-item map

| # | Item | Work item |
|---|------|-----------|
| 1 | BUG: GAP-3 CLI crash — [`main()`](../utils/batch/batch_processor.py:896) passes `args.folders` as `experiment_pattern` → `re.compile(list)` `TypeError` | WI-1 |
| 2 | BUG: same block — [`", ".join(selected)`](../utils/batch/batch_processor.py:915) over `list[Path]` → `TypeError` | WI-1 |
| 3 | GAP-7 dangling API: [`register_investigation_link`](../utils/directory_manager.py) does not exist | WI-2, WI-3 |
| 4 | Dead code: [`FolderScanner._candidate_dirs()`](../utils/batch/folder_scanner.py:287) never called | WI-4 |
| 5 | Zero test coverage for all new behavior | WI-1 (part), WI-2 (part), WI-5..WI-8 |
| 6 | No GUI parity for GAP-3 ([`gui/batch_runner.py:114`](../gui/batch_runner.py:114)) | Optional scope (OS-1, defer) |
| 7 | No post-fix verification run | WI-10 |
| 8 | Tracking-label gap: `GAP-1/2/5` / `DEFECT-3` external, status unknown | Optional scope (OS-3) |
| 9 | Minor: `.gitignore` housekeeping | WI-9 |

```mermaid
flowchart TD
    WI-1[WI-1 CLI fixes for bugs 1 and 2]
    WI-2[WI-2 register_investigation_link API]
    WI-3[WI-3 GAP-7 call-site wiring]
    WI-4[WI-4 remove dead _candidate_dirs]
    WI-5[WI-5 GAP-3 library and result tests]
    WI-6[WI-6 GAP-6 inventory tests]
    WI-7[WI-7 DEFECT-1 and DEFECT-2 regression tests]
    WI-8[WI-8 GAP-4 generator and converter tests]
    WI-9[WI-9 gitignore housekeeping]
    WI-10[WI-10 end-to-end verification run]
    WI-1 --> WI-5
    WI-2 --> WI-3
    WI-3 --> WI-10
    WI-5 --> WI-10
    WI-6 --> WI-10
    WI-7 --> WI-10
    WI-8 --> WI-10
    WI-4 --> WI-10
```

---

## Work items (dependency order)

### WI-1 — Fix the two GAP-3 CLI bugs in [`main()`](../utils/batch/batch_processor.py:838)

Target: [`utils/batch/batch_processor.py`](../utils/batch/batch_processor.py) — pre-flight block
lines ~892–916 (call at [line 896](../utils/batch/batch_processor.py:896), join at
[line 915](../utils/batch/batch_processor.py:915)). Confirm the module-level
`from utils.batch.folder_scanner import (...)` block (line 30) includes
[`FolderSelectionError`](../utils/batch/folder_scanner.py:136) and
[`resolve_folder_selection`](../utils/batch/folder_scanner.py:160) (runtime evidence says it does).

**Bug 1** — [`resolve_folder_selection`](../utils/batch/folder_scanner.py:160) has signature
`(data_root, experiment_pattern, folder_names=None, exclude_folder_names=None)`; the call passes
`args.folders` (a `list[str] | None`) as `experiment_pattern`, so `re.compile` raises `TypeError`
before Stage 1 whenever `--folders`/`--exclude-folders` is used. The library callers
([`FolderScanner.scan_experiments()`](../utils/batch/folder_scanner.py:297) and the
[`process_batch()`](../utils/batch/batch_processor.py:115) pass-through) use correct keywords.

**Exact fix** (minimal, keeps the author's structure):

```python
selected, unknown, suggestions = resolve_folder_selection(
    args.data_root,
    profile.get_experiment_folder_pattern()[0],   # compiled re.Pattern from the active profile
    folder_names=args.folders,
    exclude_folder_names=args.exclude_folders,
)
if unknown:
    # resolve_folder_selection returns unknown specs instead of raising;
    # fold them into the existing FolderSelectionError handler below so the
    # pre-flight aborts BEFORE any stage runs (GAP-3 contract).
    raise FolderSelectionError(unknown, suggestions)
```

- `profile` is already bound in [`main()`](../utils/batch/batch_processor.py:838) (line 855) and
  [`get_experiment_folder_pattern()`](../utils/config_loader.py:964) returns
  `tuple[re.Pattern, int]` — pass element `[0]`. This is the same pattern source
  [`FolderScanner`](../utils/batch/folder_scanner.py:264) uses, so CLI and Stage 1 match.
- The existing `except FolderSelectionError` block (lines 901–913) stays unchanged and becomes
  live (today it is dead: `resolve_folder_selection` never raises).
- Alternative (equally valid): replace the `resolve_folder_selection` call with
  `FolderScanner(args.data_root).scan_experiments(folder_names=args.folders,
  exclude_folder_names=args.exclude_folders)` and derive the summary from the returned
  experiment names; the scanner resolves the pattern itself and raises
  `FolderSelectionError`. Pick ONE approach; the signature fix above is the smaller diff.

**Bug 2** — `selected` is `list[Path]` (return type of `resolve_folder_selection`). Fix line 915:

```python
print(
    f"Folder selection:   {len(selected)} folder(s) -> "
    + ", ".join(p.name for p in selected)
)
```

**Tests first (red before the fix)** — new class `TestCliFolderSelection` in
[`tests/batch_processing/test_batch_processor.py`](../tests/batch_processing/test_batch_processor.py)
(markers `@pytest.mark.unit` / `@pytest.mark.batch_component`, style of
[`TestBatchProcessor`](../tests/batch_processing/test_batch_processor.py:14)). Call `main([...])`
in-process (CLI-`main` test precedent:
[`tests/test_link_microscopy_files.py:529`](../tests/test_link_microscopy_files.py:529);
`build_arg_parser` precedent:
[`tests/batch_processing/test_validation_layers.py:697`](../tests/batch_processing/test_validation_layers.py:697))
against a `temp_dir` ([`tests/conftest.py:117`](../tests/conftest.py:117)) with 2–3 tiny `E<n>_*`
folders, `--skip-conversion --skip-validation` to keep runs fast:

1. `--folders E1_x` with a known folder → exit code returned (no `TypeError`), stdout contains
   `Folder selection:   1 folder(s) -> E1_x` (proves bug 2 fixed).
2. `--folders E99_typo` (unknown) → exit `1`, stderr mentions `Unknown experiment folder` and a
   closest match, and nothing runs (proves the pre-flight abort contract).
3. `--exclude-folders E1` alone → exit code returned, selection summary lists the remaining
   folders.
4. Regression docstring on each: "reproduces GAP-3 CLI crash (re.compile(list) TypeError)".

### WI-2 — GAP-7: implement [`DirectoryManager.register_investigation_link()`](../utils/directory_manager.py)

Target: [`utils/directory_manager.py`](../utils/directory_manager.py) (class
[`DirectoryManager`](../utils/directory_manager.py:28)). The GAP-7 block at
[batch_processor.py:309–325](../utils/batch/batch_processor.py:309) calls
`dm.register_investigation_link(self.investigation_id, str(inv_out))` — 0 hits for any such
definition today; the broad `except` swallows the `AttributeError` into a permanent warning.

**Proposed API** (fits existing class patterns: `is_safe_id` validation, `Optional[Path]` return,
log-and-return-`None` on failure):

```python
def register_investigation_link(self, investigation_id: str, target_path: str) -> Optional[Path]:
    """Expose an investigation stored OUTSIDE the investigations root as a link.

    Creates ``investigations/<investigation_id>`` as a directory symlink to the
    resolved ``target_path`` (a directory junction on Windows when symlink
    privileges are unavailable), so ``list_investigations()`` /
    ``list_studies()`` and the GUI pages see batch-created investigations.

    Idempotent: an existing link that resolves to the same target is returned
    as-is.  Refuses (logs and returns None) when the slot holds a real
    directory or a link to a different target — never overwrites real data.

    Returns the link path, or None on refusal/failure.
    """
```

Semantics / implementation sketch:

1. Validate with [`is_safe_id(investigation_id)`](../utils/validation.py) (same as
   [`get_investigation_path()`](../utils/directory_manager.py:103)) → invalid: log + `None`.
2. `target = Path(target_path).resolve()`; must be an existing directory → else log + `None`.
3. `link_path = self.get_investigation_path(investigation_id)`; create the investigations root
   via [`create_directory(self.get_investigations_root())`](../utils/directory_manager.py:193)
   if missing.
4. Existing-entry check (use `link_path.is_symlink() or link_path.exists()` — `exists()` is
   False for dangling symlinks):
   - link/junction whose `os.path.realpath` equals `realpath(target)` → return `link_path`
     (idempotent re-registration);
   - anything else (real dir, or link to a different target) → log error + `None`.
5. Create the link: `link_path.symlink_to(target, target_is_directory=True)`; on `OSError` with
   `os.name == "nt"`, fall back to a junction
   (`subprocess.run(["cmd", "/c", "mklink", "/J", str(link_path), str(target)], check=False)`) —
   junctions need no admin/developer-mode privilege and behave as dirs for `is_dir()`/`iterdir()`.
   Both fail → log + `None` (the batch call site stays non-fatal).

**Link-aware [`delete_investigation()`](../utils/directory_manager.py:430) (required hardening —
without it GAP-7 creates a GUI-visible trap):** [`gui/pages/studies.py:408`](../gui/pages/studies.py:408)
calls `dm.delete_investigation(inv_id)`, and `shutil.rmtree` refuses symlinks (today: silent
`False`) or would delete through junctions. New behavior: when the entry is a link/junction,
`unlink()` **the link only** — the target data is preserved — log
"removed link, data remains at <target>", return `True`. Never `rmtree` through a link.
[`delete_study()`](../utils/directory_manager.py:397) stays transparent (deleting a study through
a link removes the real study folder — document this in its docstring).

**No change needed** to [`list_investigations()`](../utils/directory_manager.py:290) — directory
links satisfy `d.is_dir()`. GUI consumers benefit automatically:
[`gui/pages/studies.py:217`](../gui/pages/studies.py:217),
[`gui/pages/dashboard.py:145`](../gui/pages/dashboard.py:145),
[`gui/dialogs/study_wizard.py:56`](../gui/dialogs/study_wizard.py:56),
[`gui/dialogs/investigation_dialog.py:127`](../gui/dialogs/investigation_dialog.py:127) — a
linked batch investigation shows up in the studies page, dashboard count, study wizard combo and
duplicate-name check with zero GUI changes.

**Tests** — `TestRegisterInvestigationLink` in
[`tests/test_directory_manager.py`](../tests/test_directory_manager.py) using the existing `dm`
fixture ([line 34](../tests/test_directory_manager.py:34)), `tmp_path`-based:

- creates the link; `dm.list_investigations()` contains the id; `dm.list_studies(id)` sees a
  `studies/` dir inside the target;
- idempotent re-register returns the same path;
- refuses a real directory in the slot (returns `None`, dir untouched);
- refuses a link to a different target;
- refuses invalid ids (`"../escape"`);
- missing/invalid target → `None`;
- `delete_investigation` on a linked id returns `True`, removes only the link, target data intact.

### WI-3 — GAP-7 wiring: make the call site correct and testable

Target: [`utils/batch/batch_processor.py:309–325`](../utils/batch/batch_processor.py:309) (the
post-Stage-6 block inside [`process_batch()`](../utils/batch/batch_processor.py:115)).

- Extract the block into `BatchProcessor._register_investigation_link(self, inv_path, result) -> None`
  (keeps [`process_batch()`](../utils/batch/batch_processor.py:115) readable and lets tests target
  it without running the whole pipeline). Behavior unchanged: only link when the resolved output
  is **outside** `DirectoryManager().get_investigations_root()`; append `result.info` on success;
  keep the broad non-fatal `except` with `result.warnings` (link registration must never break a
  run). Add a guard: skip when `inv_path` does not exist.
- Note the existing latent semantics: `DirectoryManager()` is constructed with the repo root as
  `base_path`; that is the intended investigations root (matches
  [`config/directory_structure.json`](../config/directory_structure.json)). Do not change it.

**Tests** — `TestGap7LinkRegistration` in
[`tests/batch_processing/test_batch_processor.py`](../tests/batch_processing/test_batch_processor.py):

- monkeypatch `utils.directory_manager.DirectoryManager` (the GAP-7 block imports it
  function-locally) to a stub rooted at `tmp_path`, with `inv_path` outside the root →
  `register_investigation_link` called with `(investigation_id, str(inv_path))`, `result.info`
  gets the "Registered investigation link" line;
- `inv_path` **inside** the root → no call (no duplicate link);
- `register_investigation_link` raising → `result.warnings` gets "Could not register
  investigation link", run not broken.

### WI-4 — Remove dead [`FolderScanner._candidate_dirs()`](../utils/batch/folder_scanner.py:287)

Decision: **remove** (not wire-in). Candidate enumeration now lives in
[`resolve_folder_selection()`](../utils/batch/folder_scanner.py:160) (lines 199–203) and the inline
scan loop of [`scan_experiments()`](../utils/batch/folder_scanner.py:297); wiring `_candidate_dirs`
in would be a behavior-neutral refactor with zero callers and no test references (confirmed 0 hits
in `tests/`). Keep the diff minimal. Grep after removal to confirm no references.

### WI-5 — GAP-3 library + result-field tests

Target tests in [`tests/batch_processing/test_folder_scanner.py`](../tests/batch_processing/test_folder_scanner.py)
and [`tests/batch_processing/test_batch_processor.py`](../tests/batch_processing/test_batch_processor.py)
(style: `@pytest.mark.unit` + `@pytest.mark.batch_component`, `temp_dir` fixture — see
[`TestFolderScanner`](../tests/batch_processing/test_folder_scanner.py:14)):

- `TestResolveFolderSelection`:
  - exact-name match, case-insensitive, with spaces/umlauts (e.g. `E9_ Explant_Calcein_Sora 5 und 50`);
  - `E<number>` spec matched against the pattern capture group;
  - unknown include → returned in `unknown` with `suggestions` (close matches, `difflib`);
  - unknown exclude → silently dropped from the selection (warning only);
  - both `None` → all candidates; exclusion-only → all minus excluded;
  - accepts a compiled `re.Pattern` and a plain string as `experiment_pattern`.
- `TestFolderSelectionError`: `unknown` / `suggestions` attributes populated; message contains
  unknown names and closest matches.
- `TestScanExperimentsSelection`: `scan_experiments(folder_names=...)` selects; unknown include
  raises [`FolderSelectionError`](../utils/batch/folder_scanner.py:136);
  `exclude_folder_names` removes; no selection kwargs = legacy full scan.
- `TestProcessBatchFolderSelection` (in
  [`test_batch_processor.py`](../tests/batch_processing/test_batch_processor.py)):
  `process_batch(..., skip_conversion=True, skip_validation=True, folder_names=[...])` on a tiny
  `temp_dir` dataset populates [`BatchProcessingResult.selected_folders`](../utils/batch/batch_processor.py:69)
  with folder names and `unknown_folders` on abort; unknown include returns errors
  ("No experiment folders were converted.") with **zero** experiments processed.

### WI-6 — GAP-6 tests (extended [`FileInventory`](../utils/batch/folder_scanner.py:55))

Extend the inventory tests in
[`tests/batch_processing/test_folder_scanner.py`](../tests/batch_processing/test_folder_scanner.py)
(style of [`test_file_inventory_file_types`](../tests/batch_processing/test_folder_scanner.py:79)):
create `.lif`, `.lifext`, `.pzfx`, `.ndpi` files in an experiment folder and assert
`inventory.lif_files`, `inventory.lifext_files`, `inventory.pzfx_files`, `inventory.ndpi_files`
are populated; keep them out of `other_files` if that is the WIP behavior (inspect
[`get_file_inventory()`](../utils/batch/folder_scanner.py) while implementing).

### WI-7 — DEFECT-1 / DEFECT-2 regression tests (lock in the shipped fixes)

New classes in [`tests/batch_processing/test_batch_processor.py`](../tests/batch_processing/test_batch_processor.py).
These pass against the current WIP (the fixes exist); they reproduce the pre-fix failures and
guard against regressions:

- `TestResolveInvestigationFile` (DEFECT-1 — old code passed the investigation **directory** to
  the validators → `Permission denied: 'investigations\inv_example'`):
  - directory containing `<investigation_id>.json` → returns that **file**;
  - directory containing `investigation.json` → returns it;
  - directory with only other `*.json` → first sorted fallback;
  - file path → passthrough unchanged;
  - unresolvable (missing) → returned as-is (validators then report a clean "file not found").
- `TestConsoleSafety` (DEFECT-2 — `UnicodeEncodeError: '\u2717'` on cp1252 consoles):
  - [`_console_safe()`](../utils/batch/batch_processor.py:799) with a fake `sys.stdout` whose
    `encoding` is `cp1252`/`ascii` (monkeypatch `sys.stdout`) maps `✓`→`[OK]`, `✗`→`[FAIL]`,
    `—`→`-`, `·`→`,`;
  - with a UTF-8 stream the text passes through unchanged;
  - `_harden_console_streams()` is callable and non-fatal (smoke).
  - (Optional) a `main()` run with monkeypatched narrow-encoding streams returns without raising.

### WI-8 — GAP-4 / GAP-3 Stage-4 tests

- [`tests/batch_processing/test_isa_json_generator.py`](../tests/batch_processing/test_isa_json_generator.py):
  tile-skip logic keeps channel-split sidecars (`*_metadata.xml`, per-channel `.tif`/`.png`)
  inside `*_files` / `*.tif_files` directories (the GAP-4 change near
  [isa_json_generator.py:1472](../utils/batch/isa_json_generator.py:1472)); assay extension map:
  `.wsp` → calcein/microscopy, `.lif`/`.lifext` → slidescanner/microscopy.
- [`tests/batch_processing/test_format_converter.py`](../tests/batch_processing/test_format_converter.py):
  [`_iter_candidate_files()`](../utils/batch/format_converter.py:958) scopes candidates to
  `include_folders`; `batch_convert_folder(include_folders=...)` converts only the selected
  experiment folders (Stage-4 scoping of GAP-3).

### WI-9 — `.gitignore` housekeeping (small, recommended in-scope)

Target: [`.gitignore`](../.gitignore) (already staged-touched; recent additions `output/`
(line 110) and `.pytest-tmp/` (line 136)):

- add `data_root/` (real experimental dataset — never commit) and `batch_run_log.txt` (local run
  transcript) — e.g. under the existing "Private project data" section;
- restore the missing trailing newline at end of file.

### WI-10 — End-to-end verification run (manual, against untracked `data_root/`)

Run from the repo root (the log's original invocation, plus selection variants). Use an
ignored output dir (`investigations/` or `output/` — both gitignored). Record results in the PR
description / plan notes; **never commit** `data_root/`, [`batch_run_log.txt`](../batch_run_log.txt),
or run artifacts.

1. Full run (mirrors [`batch_run_log.txt`](../batch_run_log.txt)):
   `python -m utils.batch --data-root data_root --output-dir investigations`
   → Step 7 layers `schema` and `data_file` must now PASS (DEFECT-1 fix), verdict prints without
   `UnicodeEncodeError` (DEFECT-2 fix; test in a default Windows/cp1252 PowerShell), exit code 0
   for a clean run.
2. `--folders "E9_ Explant_Calcein_Sora 5 und 50" E10` → exactly 2 experiments processed, summary
   `Folder selection:   2 folder(s) -> ...` prints (proves CLI bugs 1–2 fixed end-to-end).
3. `--exclude-folders E1` (optionally combined with `--folders`) → exclusion honored.
4. `--folders E99_typo` → exit 1, "Unknown experiment folder ... closest matches ...", nothing
   converted (no `TypeError`).
5. GAP-7: run with `--output-dir output` (outside the investigations root) →
   `investigations/<inv_id>` link appears, `DirectoryManager().list_investigations()` sees it;
   `delete_investigation(<inv_id>)` removes only the link, `output/<inv_id>` data intact.
6. Re-run the suite gate below.

---

## Optional scope — open decisions and recommended defaults

### OS-1 — GUI parity for GAP-3 ([`gui/batch_runner.py:114`](../gui/batch_runner.py:114)) — **recommend: DEFER**

[`BatchWorker.run()`](../gui/batch_runner.py:94) calls `process_batch(...)` without
`folder_names`/`exclude_folder_names` (library defaults = process everything — safe). Real parity
needs `BatchConfig` fields ([`gui/batch_config.py`](../gui/batch_config.py)), dialog UI fields with
`testId`/accessibility conventions ([`gui/AGENTS.md`](../gui/AGENTS.md)), worker wiring and GUI
tests — a self-contained follow-up. **Unless the requester flags it trivial-and-required, keep it
out of this batch** and note the hook point: add `folder_names: Optional[List[str]] = None` /
`exclude_folder_names: Optional[List[str]] = None` to `BatchConfig`, pass through at
[`gui/batch_runner.py:114`](../gui/batch_runner.py:114) (one-line each) once UI exists.

### OS-2 — `.gitignore` housekeeping — **recommend: INCLUDE (WI-9)**

Tiny, zero-risk, and prevents accidental commits of `data_root/` / `batch_run_log.txt`. Included as
WI-9; drop only if the requester wants the diff strictly code-only.

### OS-3 — Unknown tracking items `GAP-1/2/5`, `DEFECT-3` — **recommend: OUT OF SCOPE**

These labels appear nowhere in the repo; the source checklist is external and their status is
unknown. Flag to the requester for confirmation of scope/status before any further batch work;
do not invent work items for them.

---

## Validation checklist

Run from the repo root. Batch-only scope ⇒ no headless-GUI conventions needed for the targeted
runs; the **full-suite gate before commit** includes GUI tests and therefore uses the AGENTS.md
headless form.

1. Targeted unit/regression tests (fast loop):
   `python -m pytest tests/batch_processing/ tests/test_directory_manager.py -q`
   — must cover WI-1..WI-8 classes; the WI-1 tests are expected **red before** the CLI fix and
   green after.
2. Integration/e2e:
   `python -m pytest tests/integration/ tests/e2e/ -q`
3. End-to-end manual verification (WI-10 items 1–5) — `schema`/`data_file` PASS, folder selection
   works, clean unknown-name abort, GAP-7 link visible + unlink-only delete, cp1252-safe verdict.
4. **Full-suite gate before commit** (per [`AGENTS.md`](../AGENTS.md) §3/§9):
   `QT_QPA_PLATFORM=offscreen pytest tests/ -n auto --dist loadfile`
   (serial `QT_QPA_PLATFORM=offscreen pytest tests/` is the fallback; on Windows cmd use the
   quoted env form `set "QT_QPA_PLATFORM=offscreen"`).
5. Sanity greps: no references to `_candidate_dirs` remain; `register_investigation_link` has a
   `def` in [`utils/directory_manager.py`](../utils/directory_manager.py);
   `git status` shows `data_root/` and `batch_run_log.txt` ignored.
6. **No git operations are planned.** All current changes stay staged; the requester decides the
   commit. Ensure nothing from `data_root/`, `batch_run_log.txt`, `reports/`, `crash_reports/` is
   ever staged for it.
