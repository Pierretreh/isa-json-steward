# Windows packaging plan — a double-clickable build for two Windows users

Status: **plan (not implemented)**. No code, spec file, or build output was created for this
document; it is a feasibility assessment plus an executable plan.

Scope: how to turn this repository into a distributable Windows application for the two
Windows users, what it costs in change surface, and what must be decided before a binary
leaves the building.

---

## 1. Verdict

**Yes — realistic, with one code change that must happen first and one licensing decision
that must be made before distribution.**

Recommended shape:

| Layer | Choice |
|-------|--------|
| Freezer | **PyInstaller 6.x, `--onedir`** (not onefile) |
| Artifacts | **three exes from one tree**: `ISA-Steward.exe` (windowed), `isa-steward-batch.exe` (console), `isa-steward-eln.exe` (console) |
| Installer | **Inno Setup 6**, per-user install, Start-menu shortcuts |
| Data root | `%LOCALAPPDATA%\ISA-JSON Data Steward\` (portable override next to the exe) |
| Profile | **external, never baked into the artifact** |
| Optional second channel | zip of the same `--onedir` tree as a portable build |

Why not the obvious alternatives:

- **`--onefile`** repacks ~300 MB into `%TEMP%` on *every* launch: multi-second startup, a new
  directory each run (antivirus re-scan), no stable path for `config/` or `gui/resources/`,
  and `Path(__file__)`-relative reads point into a temp dir that disappears. For a PyQt6 app
  of this size it is a user-experience regression, not a simplification.
- **Nuitka** would work (`--standalone --enable-plugin=pyqt6`) and gives faster startup and
  better AV behaviour, but the build needs an MSVC/MinGW toolchain, each iteration takes many
  minutes, and the data-inclusion problems below (isatools, pandas, pyshacl) do not disappear —
  they only move into `--include-package-data` flags. It is the right *upgrade* path if the
  PyInstaller output is too slow or keeps tripping antivirus; it is the wrong *first* path.
- **MSIX** is attractive on paper (per-user, clean uninstall) but requires a trusted signing
  certificate just to sideload, and package virtualization interacts badly with a frozen
  runtime that wants to read `sys._MEIPASS`-relative data and to load profile plugins from an
  arbitrary directory. Defer.
- **Briefcase** is a project template that owns the app layout; this repo already has two entry
  points and a source-tree-shaped config layout, so it fights the existing structure.
- **pynsist** (an installer that bundles the *interpreter* plus wheels) is a genuinely good
  plan B — see §7.2 — but it does not produce a compiled exe, which is what was asked for.

The one mandatory code change is that the current code resolves its writable roots through
`Path(__file__)`, which inside a frozen `--onedir` build is `...\_internal\` — under
`C:\Program Files` that directory is read-only. Details and exact call sites in §2.3.

The one mandatory decision is **PyQt6's GPLv3 licence** (§5.1). It does not block a build; it
blocks handing the binary to a second legal entity.

---

## 2. Current-state findings that drive the design

### 2.1 Build inputs

| Fact | Where | Consequence |
|------|-------|-------------|
| Python `>=3.11`; classified 3.11 and 3.12 | [`pyproject.toml`](pyproject.toml:12) | Freeze on **3.12** (best PyInstaller/Qt wheel coverage); do not use 3.13. |
| Build backend `setuptools.build_meta` | [`pyproject.toml`](pyproject.toml:1) | `copy_metadata("isa-json-steward")` works in the spec; needed for version reporting. |
| Runtime deps: PyQt6, rdflib, Biopython, Pillow, openpyxl, pandas, **isatools**, python-docx | [`pyproject.toml`](pyproject.toml:29) | isatools + pandas dominate size and hidden-import risk. |
| Extras `dev`, `agent`, `ontology` (owlready2, pyshacl<0.40), `conversion` (czifile, fcsparser, tifffile, openslide-python, openslide-bin, readlif) | [`pyproject.toml`](pyproject.toml:40) | Three packaging flavours are possible; `dev`/`agent` must not ship. |
| Two console entry points | [`pyproject.toml`](pyproject.toml:97) | Two console-script targets; in a frozen build they become two **separate exes**. |
| Package data: `gui = resources/styles/*.qss`, `config = *.json` | [`pyproject.toml`](pyproject.toml:110) | Only GUI assets are two QSS files. Sidebar icons are Qt standard icons ([`gui/widgets/sidebar.py`](gui/widgets/sidebar.py:95)), so there is **no icon theme to bundle**; the `.ico` for the exe/shortcut must be authored. |

### 2.2 Runtime shape

- GUI entry: [`gui/main.py`](gui/main.py:28) → profile discovery → `create_app()` →
  `MainWindow` → `app.exec()`. Diagnostics (event log + crash hooks) install on startup
  ([`gui/main.py`](gui/main.py:90)).
- Batch entry: [`utils/batch/batch_processor.py`](utils/batch/batch_processor.py:1092) with a
  long `argparse` surface (`--data-root`, `--output-dir`, `--profile`, `--detect-only`, …).
- ELN importer entry: [`utils/batch/eln_archive.py`](utils/batch/eln_archive.py:652)
  (`--archive`, `--staging`, `--index`, `--dry-run`).
- The GUI runs the batch pipeline **in-process** in a `QThread`
  ([`gui/batch_runner.py`](gui/batch_runner.py:71)), so the GUI build needs the full pipeline —
  there is no "GUI-only, light" build.
- The only genuine external-process dependency is the agent tooling
  ([`gui/agent_tools/mcp_server.py`](gui/agent_tools/mcp_server.py:324) shells out with
  `sys.executable -m pytest`). Everything else is library calls.

### 2.3 Every writable path currently hangs off `Path(__file__)` — the blocking issue

| Location | Resolves to when frozen | Failure mode |
|----------|------------------------|--------------|
| [`utils/config_loader.py`](utils/config_loader.py:639) `_PROJECT_ROOT` | `_internal\` | Read-only core config is fine; `get_investigations_root()` ([line 989](utils/config_loader.py:989)) then tries to **write investigations under Program Files**. |
| [`utils/config_loader.py`](utils/config_loader.py:664) default `_profile_root` | `_internal\` | Core `config/` fallback works; the `*-profile/` auto-discovery in [`discover_profile_dir()`](utils/config_loader.py:1547) globs a directory users can never populate. |
| [`utils/directory_manager.py`](utils/directory_manager.py:60) `base_path` default | `_internal\` | Study/assay directory creation, `investigations/` scaffolding, junction registration all fail with `PermissionError` / silently swallow into logs. |
| [`gui/pages/settings.py`](gui/pages/settings.py:38) `_settings_config_path()` | `_internal\config\settings.json` | **Save Settings fails** on a Program Files install. This is the U-02 single persistence path, so settings appear not to stick. |
| [`gui/main.py`](gui/main.py:50) `Path("isa_steward.log")` | process CWD | A Start-menu shortcut's CWD is the install dir → log write fails; otherwise the log lands somewhere unpredictable. |
| [`gui/agent_tools/events.py`](gui/agent_tools/events.py:63) `reports/gui_events.jsonl` | process CWD | Same as above; also splits diagnostics away from crash bundles. |
| [`gui/agent_tools/crash.py`](gui/agent_tools/crash.py:56) `crash_reports/` | process CWD | A crash bundle that cannot be written is the worst possible time to discover a permissions problem. |
| [`gui/app.py`](gui/app.py:65), [`gui/agent_tools/screenshot.py`](gui/agent_tools/screenshot.py:107), [`gui/agent_tools/runtime.py`](gui/agent_tools/runtime.py:122) QSS path | `_internal\gui\resources\styles\*.qss` | **Works** if the QSS files are added as data. Verified read-only reads are fine. |

Neither `MainWindow` nor `DirectoryManager` takes an injection point for a data root today, so
this is a **small, well-bounded refactor** (one resolution module + call-site defaults), not a
redesign. It is also worth doing regardless of packaging: it is what makes a portable build
possible at all.

### 2.4 Dynamic imports and lazy heavy dependencies

| Mechanism | Where | Frozen behaviour |
|-----------|-------|------------------|
| Profile plugin load via `importlib.util.spec_from_file_location` | [`utils/config_loader.py`](utils/config_loader.py:1062) | **Works.** Source `.py` files are compiled at runtime; nothing needs to be known at freeze time. Constraint: ship plugins as `.py` (a `.pyc`-only profile will not load), and anything the plugin itself imports must be bundled. |
| `isatools` | lazy, [`utils/batch/validation_layers.py`](utils/batch/validation_layers.py:616) | PyInstaller's bytecode analysis **does** see function-level imports, so it is collected — but isatools carries resource/JSON-schema data that needs explicit collection. |
| `pyshacl` | lazy, [`utils/batch/validation_layers.py`](utils/batch/validation_layers.py:1421) | Its own assets must be collected; missing → the layer reports `skipped` (documented degrade, not a crash). |
| `owlready2` | via the `ontology` extra | Collect-all; it needs `sqlite3` (always present). |
| `QSvgGenerator` | lazy, [`gui/widgets/graph_widget.py`](gui/widgets/graph_widget.py:1087) | Collected by static analysis; **verify it is not in the exclude list** or the graph "Export SVG" action dies at runtime. |
| Conversion stack `czifile`/`tifffile`/`openslide`/`readlif`/`fcsparser` | lazy, [`utils/batch/format_converter.py`](utils/batch/format_converter.py:375) | `openslide-bin` ships DLLs as package data — the classic "works in dev, `Couldn't locate OpenSlide DLL` after freezing" failure. Needs explicit binary collection. |
| `Biopython` | **module-level** import in [`gui/dialogs/study_wizard.py`](gui/dialogs/study_wizard.py:8) | Loaded at GUI import time; cannot be an optional extra. Must be in every flavour. |
| `readlif` | lazy import inside function | Must be at least importable; verify the package's data files. |
| `importlib.metadata.version("isa-json-steward")` | [`utils/config_loader.py`](utils/config_loader.py:47) | Returns `None` unless the dist-info is copied in, which **silently disables the profile `min_core_version` guard** ([line 879](utils/config_loader.py:879)). A correctness bug that only shows up in the packaged build. |
| `sys.executable -m pytest` / `-m gui.agent_tools` | [`gui/agent_tools/mcp_server.py`](gui/agent_tools/mcp_server.py:325) | In a frozen app `sys.executable` is the app exe, so `-m` is meaningless. Agent tooling must be excluded from v1 or shipped as its own exe. |

### 2.5 Profiles, privacy, and selection

- A profile is an external private directory (config + templates + ontologies + Python
  plugins), gitignored as `*-profile/` ([`.gitignore`](.gitignore:118)) and documented as
  "never part of the core repo" ([`docs/INSTALLATION.md`](docs/INSTALLATION.md:191)).
- Selection differs per surface ([`docs/INSTALLATION.md`](docs/INSTALLATION.md:226)):
  the **GUI** takes `--profile` → `ISA_STEWARD_PROFILE` → first `*-profile/` in the project
  root; the **batch CLI** takes only `--profile`. Both behaviours survive freezing, but the
  auto-discovery rule becomes useless (a frozen user will not drop a `*-profile/` folder next
  to `_internal`).
- The GUI has **no profile selector** ([`docs/INSTALLATION.md`](docs/INSTALLATION.md:261)).
  A first-run picker is therefore new code, not a configuration change. The zero-code
  workaround that fits the existing rules: pass `--profile` in the shortcut arguments.
- Profile identity feeds `setOrganizationName` ([`gui/app.py`](gui/app.py:33)), which changes
  the `QSettings` namespace. Switching profile therefore also switches window geometry, theme,
  and last-investigation state — acceptable, but it should be a documented consequence rather
  than a surprise.

---

## 3. Bundling matrix

```mermaid
flowchart LR
  B[Installer or portable zip] --> R[Read-only RESOURCE_ROOT inside the app tree]
  B --> D[Writable APP_HOME in LocalAppData]
  R --> R1[core config JSON defaults]
  R --> R2[gui QSS styles]
  R --> R3[Qt plugins and DLLs]
  R --> R4[third-party package data]
  D --> D1[settings.json user copy]
  D --> D2[investigations and outputs]
  D --> D3[reports crash_reports logs]
  P[External profile folder] --> D
```

### 3.1 Bundled (read-only, ships inside the artifact)

| Item | Mechanism | Notes |
|------|-----------|-------|
| `gui/`, `utils/` code | PyInstaller analysis | Includes all 10 pages, 10 dialogs, widgets, agent_tools (unless excluded). |
| `gui/resources/styles/light.qss`, `dark.qss` | `datas` | The only GUI assets in the repo. |
| `config/*.json` (neutral defaults incl. `profile.json`, `settings.json`, `directory_structure.json`, `assay_types.json`, …) | `datas` | These are the **fallback defaults** a partial profile is served from ([`utils/config_loader.py`](utils/config_loader.py:700)). Never edited at runtime in the new layout. |
| `isa-json-steward` dist-info | `copy_metadata("isa-json-steward")` | Makes `_get_core_version()` real → `min_core_version` enforcement and a truthful version in logs. |
| Qt 6 runtime | PyInstaller PyQt6 hook | `platforms/qwindows.dll`, `styles/`, `imageformats/`, `iconengines/`, `Qt6Core/Gui/Widgets/Svg`. |
| Python runtime + VC++ CRT | PyInstaller | No separate redistributable step needed. |
| isatools + its schemas/resources | `collect_all("isatools")` | Needed for the `isa_validation` layer. |
| pandas, numpy, `tzdata`, openpyxl, python-docx, Pillow, rdflib, Biopython | hooks / collect | pandas needs `tzdata` on Windows. |
| pyshacl, owlready2 | `collect_all` (ontology flavour) | Without them those validation layers degrade to `skipped`. |
| czifile, tifffile, fcsparser, readlif, openslide + **openslide-bin DLLs** | collect + `collect_dynamic_libs` | Only in the `full` flavour. |
| `LICENSE`, `THIRD_PARTY_LICENSES.md`, `README.txt` | `datas` (outside `_internal`) | Kept at the visible top level, not buried in `_internal`. |
| `docs/*.md` (optional) | `datas` | Only if a Help menu is added; nothing in the GUI links to `docs/` today. |

### 3.2 Kept external (never in the artifact)

| Item | Why |
|------|-----|
| Any `*-profile/` directory | Private domain vocabulary, explicitly excluded from core (profile separation plan, [`plans/profile-separation-refactor.md`](plans/profile-separation-refactor.md:4)). Baking it into a public artifact would publish config, templates, ontology IRIs, and plugin code. |
| `investigations/`, `--output-dir`, `exports/`, `archive/`, `staging/` | User data, machine-specific, potentially sensitive ([`docs/INSTALLATION.md`](docs/INSTALLATION.md:478)). |
| `config/settings.json` as a **user** file | Written by the Save Settings button; must be writable and per-user. Bundled copy is only the first-run seed. |
| `reports/`, `crash_reports/`, `isa_steward.log` | Diagnostics, regenerable, per-user. |
| `tests/`, `scripts/`, `plans/`, `.github/`, `.mcp.json` | Development surface. |
| `ontologies/`, `templates/` | Supplied by the profile; not core content. |
| MCP SDK (`mcp`) | Optional extra; the server depends on `-m` subprocess semantics that do not exist frozen. |

### 3.3 Path semantics after freezing

Target layout (single resolution module, e.g. `utils/paths.py`):

| Symbol | Frozen | Source | Rule |
|--------|--------|--------|------|
| `RESOURCE_ROOT` | `Path(sys._MEIPASS)` | repo root | Read-only bundled data. |
| `APP_HOME` | `%LOCALAPPDATA%\ISA-JSON Data Steward` | temp/home for dev | Overridable by `ISA_STEWARD_HOME`, or by a `isa-steward-portable.txt` marker next to the exe. |
| `CONFIG_DIR` | `<APP_HOME>\config` | `<repo>\config` | Seed from `RESOURCE_ROOT\config` on first run; all writes go here. |
| `INVESTIGATIONS_ROOT` | `<APP_HOME>\investigations` | `<repo>\investigations` | Still overridable from the Settings page (`directories.investigations_root`). |
| `DIAGNOSTICS_ROOT` | `<APP_HOME>` | repo root | `reports/`, `crash_reports/`, `logs/` all under it. |

Core-default **reads** must keep pointing at `RESOURCE_ROOT\config` so an incomplete profile
still falls back to shipped neutrals, while **writes** go to `APP_HOME\config`. That split is
the single most important behavioural detail of the whole plan.

---

## 4. Build spec outline

### 4.1 Layout

```text
packaging/
  windows/
    isa-steward.spec
    version_info.txt          # generated from pyproject version
    ISA-Steward.ico           # to be authored; none exists in the repo today
    runtime_hook_paths.py     # sets RESOURCE_ROOT/APP_HOME env for the frozen process
    build.ps1                 # venv + pip install + pyinstaller + sign + iscc
    installer/
      isa-steward.iss
      LICENSE.txt
      THIRD_PARTY_LICENSES.md
```

`.gitignore` already ignores `*.spec` and `dist/`, so the spec must be committed with a
negation (`!packaging/windows/*.spec`) or renamed to a tracked path.

### 4.2 Spec skeleton (two-EXE, one COLLECT)

```python
# packaging/windows/isa-steward.spec
from PyInstaller.utils.hooks import collect_all, collect_data_files, copy_metadata
from PyInstaller.utils.win32.versioninfo import ...

datas  = [("../../config", "config"), ("../../gui/resources/styles", "gui/resources/styles")]
datas += copy_metadata("isa-json-steward")

for pkg in ("isatools", "pyshacl", "owlready2"):
    d, b, h = collect_all(pkg); datas += d; binaries += b; hiddenimports += h
binaries += collect_dynamic_libs("openslide")
hiddenimports += ["PyQt6.QtSvg"]          # lazy import inside graph_widget export

excludes = [
  "tkinter", "pytest", "mypy", "IPython", "notebook",
  "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebEngineQuick",
  "PyQt6.QtQuick", "PyQt6.QtQml", "PyQt6.QtMultimedia", "PyQt6.QtCharts",
  "PyQt6.QtDataVisualization", "PyQt6.Qt3DCore", "PyQt6.QtPdf", "PyQt6.QtDesigner",
]                                          # never exclude QtSvg

gui   = Analysis(["gui/main.py"], datas=datas, binaries=binaries,
                 hiddenimports=hiddenimports, excludes=excludes)
batch = Analysis(["utils/batch/batch_processor.py"], ...)
eln   = Analysis(["utils/batch/eln_archive.py"], ...)

EXE(gui.coll, name="ISA-Steward", console=False, icon="ISA-Steward.ico",
    version="version_info.txt", runtime_hooks=["runtime_hook_paths.py"])
EXE(batch.coll, name="isa-steward-batch", console=True, ...)
EXE(eln.coll,   name="isa-steward-eln",   console=True, ...)

COLLECT(gui + batch + eln, name="ISA-Steward", upx=False)
```

Key decisions encoded here:

- **Two/three `EXE`s over one `COLLECT`** — a single shared `_internal/` tree, not three
  duplicated 300 MB folders. `console=True` for batch/ELN is mandatory: their contract is JSON
  on stdout.
- **`upx=False`** — UPX-compressed PyInstaller bootloaders are the single most common
  antivirus false-positive trigger.
- **`console=False` on the GUI** — a `--windowed` build has no console window; every log line
  therefore must reach a file handler, which is why §2.3's logging fix is a prerequisite and
  not a nicety.
- **`runtime_hooks=["runtime_hook_paths.py"]`** — the one place that sets
  `ISA_STEWARD_RESOURCE_ROOT` / `ISA_STEWARD_HOME` before any `utils` import runs. It also
  calls `multiprocessing.freeze_support()` defensively and drops a stray
  `QT_QPA_PLATFORM=offscreen` inherited from a developer machine (see §5.4).

### 4.3 Build flavours

| Flavour | Contents | When |
|---------|----------|------|
| `full` (recommended default) | core + ontology extra + conversion extra | The two users convert microscopy/FCS data and validate studies. Expect roughly 250–450 MB installed before compression. |
| `core` | core + ontology, no conversion libs | If the users' data is already TIFF/PNG/CSV and CZI/LIF/SVS never appears. Saves ~40–60 MB and the whole openslide DLL problem. |
| `bundle-profile` | as `full` + `--add-data <profile>` + shortcut arg into the bundle | **Only with explicit written consent from the profile owner.** Recommended against: it freezes the profile to the release cadence and publishes private vocabulary. |

Version stamping: `version_info.txt` is generated from `pyproject.toml`'s version so the
installer, the exe properties, Add/Remove Programs and the profile `min_core_version` check all
agree.

---

## 5. Risks and mitigations

### 5.1 PyQt6 is GPLv3 or commercial — decide before distributing

`pyproject.toml` declares `license = "MIT"` ([`pyproject.toml`](pyproject.toml:11)), but PyQt6
itself is dual-licensed GPLv3 / Riverbank commercial. Those are compatible in one direction:
MIT code can be combined into a GPLv3 work, but the **resulting binary is GPLv3**, so MIT
cannot be the licence of the distributed artifact.

| Option | Cost | Consequence |
|--------|------|-------------|
| A. Ship the binary as GPLv3 and offer the full corresponding source | Free | Users get GPLv3 rights to the whole binary. Fine if the repo is already public, but the *combined* distribution is no longer MIT. |
| B. Buy a Riverbank commercial PyQt licence | Paid, per developer | Keeps the binary proprietary; the usual route for closed-source desktop apps. |
| C. Treat it as internal use inside one legal entity | Free | GPL obligations attach to *distribution*. Passing a copy to colleagues inside the same organization is normally internal use; passing it to a different institution is distribution. Get this confirmed by whoever owns the institution's OSS policy — do not assume. |
| D. Port to PySide6 (LGPLv3) | Large code change | The only licence-clean rewrite: import paths, signal syntax edge cases, and the whole test suite change. Out of scope here. |

Practical note for two users: option C is likely what applies, and it should be recorded in the
release notes. If the two users are at different institutions, plan for A or B before the first
binary leaves your machine.

### 5.2 Writable locations

The `Path(__file__)` table in §2.3 is the real risk: every one of those failures is silent or
looks like a data bug (investigations "missing", settings "not saving") rather than a
permissions error. Mitigation is the `utils/paths.py` refactor plus one verification step that
installs into `C:\Program Files` (the worst case) rather than `%LOCALAPPDATA%`.

### 5.3 Dynamic profile plugins

`spec_from_file_location` keeps working when frozen, but three things change:

- the plugin's *own* imports are resolved against the frozen bundle — a plugin importing a
  library that is not bundled fails at `exec_module`, and the loader downgrades it to a
  `WARNING` + neutral fallback ([`utils/config_loader.py`](utils/config_loader.py:1070)), which
  is easy to miss in a `--windowed` build with no console;
- `.pyc`-only plugins no longer load;
- the plugin path is resolved against the *profile* root, which is external and therefore fine.

Mitigation: a `--self-test` flag (see §6.3) that prints the active profile identity, every
declared plugin role, whether it loaded or fell back, and the resolved root paths. That single
flag turns "it silently used neutral rules" into one line of output.

### 5.4 Qt platform plugin

The most common field failure is an inherited `QT_QPA_PLATFORM` (from a dev machine or a
terminal profile) making the packaged GUI abort with *"could not find or load the Qt platform
plugin windows"*. [`gui/main.py`](gui/main.py:35) only strips whitespace today. Mitigation: the
frozen runtime hook clears `QT_QPA_PLATFORM` unless an explicit opt-in env var is set. Do not
"fix" it by shipping an offscreen default — that is an agent-tooling concern, not a user one.

### 5.5 Antivirus and SmartScreen

Unsigned, freshly built PyInstaller executables get flagged routinely. Ordered mitigations:
`--onedir` + `upx=False`; consistent `AppId`/version/company metadata across releases; sign the
exes and the installer; build reputation over releases; submit false positives to Microsoft.
SmartScreen will still warn on an unsigned binary with no reputation — that is a UX fact to
document, not a bug to fix.

### 5.6 Frozen `sys.executable`

Agent tooling assumes an interpreter (`-m pytest`, `-m gui.agent_tools`). Do not ship it in v1;
add an explicit guard that reports "agent tooling is not available in the packaged build"
instead of spawning the app exe with `-m`. If maintainers want it later, it is a fourth exe
(`isa-steward-agent.exe`), not a flag.

### 5.7 Size, startup, and dependencies

- isatools + pandas + numpy are the bulk. Startup on an SSD from `--onedir` should be
  ~1–3 s; measure it rather than assume.
- `openslide-bin` DLL discovery is the highest-probability third-party breakage. Verify CZI/LIF/
  SVS conversion explicitly, or ship the `core` flavour and declare those formats out of scope.
- `tzdata` absence makes pandas datetime operations raise at runtime, not at import — verify
  with a run that produces a timestamped output.

### 5.8 Profile privacy

A build must never include `*-profile/`, `investigations/`, or any generated JSON. Add a
release-gate check that scans the built tree for those names and fails the build if found
(cheap, and it is the only defence that survives a careless `--add-data .`).

### 5.9 Smaller, real items

| Risk | Mitigation |
|------|------------|
| `min_core_version` silently ignored (no dist-info) | `copy_metadata`; assert in the self-test that `_get_core_version()` is not `None`. |
| QSettings namespace shifts with profile `org_name` | Accept and document, or pin a constant org name in the frozen build. |
| Frozen teardown hazard (known Qt-at-exit crash class) | Not reachable from the real entry points; still verify a clean exit and that no `crash_reports/` bundle appears on a normal close. |
| Elevated vs per-user install | Prefer per-user (`PrivilegesRequired=lowest`); a per-machine install must be tested for the read-only case. |
| High-DPI | Visual baselines only cover 100 %; check 125 % and 150 % manually, both themes. |
| `--windowed` hides exceptions | Crash hooks write bundles ([`gui/agent_tools/crash.py`](gui/agent_tools/crash.py:56)); verify a forced exception produces a bundle in `APP_HOME`, and add a "Open log folder" action to the Settings page. |

---

## 6. Verification plan

### 6.1 Clean-room gate

Build on a **clean Windows 11 VM with no Python installed**, copy only the `dist/` tree (or run
the installer), and execute this list in order. A build is not shippable until every line passes.

| # | Check | Pass condition |
|---|-------|----------------|
| 1 | GUI launches from Start menu | Window appears, dashboard renders, status bar shows `Profile: … (neutral)` or the profile name. |
| 2 | `isa-steward-batch.exe --help` | Lists `--data-root`, `--output-dir`, `--profile`, `--detect-only`, `--folders`, `--experiment-pattern`, `--no-link-output`, `--bind-profile` (the parity list in [`docs/INSTALLATION.md`](docs/INSTALLATION.md:153)). |
| 3 | `isa-steward-batch.exe --detect-only --json <fixture>` | Valid JSON, kind detected, exit code 0. |
| 4 | Batch-convert the committed neutral fixture | Output tree complete (`investigation.json`, per-study JSON, `files/original`, `processing_report.json`). |
| 5 | **Parity**: diff frozen output vs source-run output on the same fixture | Identical after normalizing `generated_at`/absolute paths. This is the single most valuable test — it catches missing data files and silent plugin fallbacks. |
| 6 | `--profile <test-profile>` with a plugin that declares each role | Plugin loads; identity printed; no "falling back to core config" warnings for files the profile provides. |
| 7 | Profile with `min_core_version` newer than the build | Fails fast with `ProfileConfigError` — proves `copy_metadata` landed. |
| 8 | `isa-steward-eln.exe --archive <fixture> --staging tmp --dry-run` | Non-zero-free run, staging tree + `.eln.json` sidecars. |
| 9 | Ontology page with a real profile | OWL/TTL parsed via rdflib; graph view populated. |
| 10 | Validation with pyshacl/owlready2 present | Layers report `pass`/`fail`, never `skipped`. |
| 11 | Save Settings | Writes `<APP_HOME>\config\settings.json`; restart preserves the value; nothing written into the install dir. |
| 12 | Create an investigation + study from the GUI | Directory tree created under `<APP_HOME>`, no `PermissionError` in the log. |
| 13 | Forced exception | `crash_reports/<ts>/` bundle under `APP_HOME` with `exception.json`, `widget_tree.*`, `screenshot.png`, `events.jsonl`, `meta.json`. |
| 14 | Install into `C:\Program Files` (admin) and repeat 1, 11, 12 | Same results — this is the read-only regression test for §2.3. |
| 15 | Portable zip mode | With `isa-steward-portable.txt` next to the exe, all writes land beside it. |
| 16 | Display scaling 100 / 125 / 150 %, both themes | No clipped labels or overlapping widgets. |
| 17 | Uninstall | Binaries and shortcuts removed; `<APP_HOME>` user data preserved. |
| 18 | Fresh-machine startup with `QT_QPA_PLATFORM=offscreen` inherited | GUI still starts (hook clears it). |

### 6.2 Headless smoke testing a frozen build

`QT_QPA_PLATFORM=offscreen` still works for the frozen GUI exe, but there is no
`python -m …` to invoke. Two options, both small additions:

- ship a `--self-test` flag on `ISA-Steward.exe` that boots `MainWindow` offscreen, dumps the
  widget tree, prints JSON, and exits 0 — this reuses the existing
  [`dump_widget_tree()`](gui/agent_tools/dump.py) and is the only way to smoke-test a frozen GUI
  in CI;
- keep batch/ELN verification console-only (they need no Qt at all) and run it on every build.

### 6.3 Optional CI job

Add a `windows-latest` job that: creates a venv on Python 3.12, `pip install -e ".[ontology,conversion]"`
+ `pyinstaller`, builds, then runs checks 2, 3, 4, 5 and the batch half of 6. Do **not** attempt
to run the visual-regression suite against the frozen app — the baselines are tied to a Qt/font
fingerprint ([`tests/gui/visual.py`](tests/gui/visual.py:92)) and a frozen Qt may not match.

---

## 7. Rollout plan

### 7.1 Phases

Effort is given as relative sizing and iteration counts only; calendar estimates are omitted
deliberately.

| Phase | Work | Size | Exit criterion |
|-------|------|------|----------------|
| P0 | Commit `packaging/` skeleton: spec, version_info generator, `.ico`, `build.ps1`, `README` note in `.gitignore` | S | `git status` shows a tracked spec and an ignored `dist/`. |
| P1 | **Minimal freeze**: `--onedir`, GUI exe only, QSS + `config/` data, no extras | S/M | GUI launches from `dist/` on the dev box. This proves the toolchain before anything else is touched. |
| P2 | Path abstraction: `utils/paths.py` + six call sites (§2.3) | S/M | Tests green; GUI launched from `dist/` writes settings/investigations to `APP_HOME`. |
| P3 | Batch + ELN exes; hidden imports for isatools/pandas; parity diff vs source run | M | Check 5 (§6.1) passes. |
| P4 | Ontology/conversion collect (pyshacl, owlready2, openslide-bin); CZI/LIF and SHACL checks | M | Checks 9, 10 pass; `core` flavour still builds. |
| P5 | `--self-test` flag + release-gate scan for leaked profile/investigations paths | S | Checks 6, 7, 8 automated. |
| P6 | Inno Setup script: shortcuts, per-user install, uninstall, profile page, logging | S/M | Installer installs/uninstalls cleanly on the VM. |
| P7 | Clean-VM verification pass (§6.1), both themes and two DPI settings | M | All 18 checks recorded. |
| P8 | Signing + AV/SmartScreen pass, third-party licence file, release notes | S + external lead time | Signed artifacts, documented SmartScreen note. |

**Decision gate after P3:** if isatools/pandas collection is still not green after two focused
iterations, stop and switch to plan B (§7.2). Do not burn a third pass on `--collect-all`
whack-a-mole.

### 7.2 Plan B — the low-risk fallback

A bundled interpreter, no freezer:

- ship `python-3.12-embed-amd64` + a `site-packages` tree populated from the built wheel
  (`pip install --target`), laid out under `{app}\runtime\`;
- launchers: `ISA-Steward.vbs`/`ISA-Steward.bat` calling `runtime\pythonw.exe -m gui.main`,
  and `isa-steward-batch.bat` calling `runtime\python.exe -m utils.batch`;
- same Inno Setup installer, same `APP_HOME` rules, same profile handling.

Pros: no hidden-import or data-collection work at all; `-m` semantics and `sys.executable`
keep working, so agent tooling and plugin diagnostics behave exactly as in development;
updates are a `pip install` away. Cons: it is a real Python install (~1 GB with pandas/isatools),
source is readable, and it is not "a compiled exe". Given the number of `Path(__file__)`
assumptions in this codebase, plan B is *structurally* the safer option; PyInstaller is the
better product answer. Build P1 first and let the result decide.

---

## 8. First executable step

Do this first, in this order:

1. Create `packaging/windows/isa-steward.spec` with only the GUI `EXE` (+ `COLLECT`), `--onedir`,
   `upx=False`, `datas = [("config","config"), ("gui/resources/styles","gui/resources/styles")]`,
   PyQt excludes **except `QtSvg`**, `copy_metadata("isa-json-steward")`.
2. Build on a Python 3.12 venv: `pip install -e .` then `pyinstaller packaging/windows/isa-steward.spec`.
3. Launch `dist/ISA-Steward/ISA-Steward.exe` and confirm: window renders, both themes apply,
   status bar shows the neutral profile, and the log files are created (even if in the wrong
   place — that is expected until P2).
4. Only then start P2 (the `APP_HOME` refactor).

Rationale for doing the freeze before the refactor: it proves Qt, the QSS data, and the
`_internal` layout in one short loop, and it makes the P2 bugs obvious (settings still land in
`_internal` = the refactor is not wired, not "packaging is broken").

---

## 9. Questions for the user (defaults pre-filled)

1. **Ship the private profile inside the build, or keep it external?**
   Default: **external**. The installer asks for / takes a profile path and bakes it into the
   GUI shortcut's `--profile` argument; the profile folder lives outside the install tree and
   is never in the artifact. Bundling is available as a separate `bundle-profile` flavour but
   freezes the profile to the release cadence and publishes private vocabulary.

2. **Is a code-signing certificate available?**
   Default: **no**. Ship unsigned first, document the SmartScreen warning, and structure the
   build script so `signtool` can be slotted in later for both exes and the installer.
   If a certificate is or can be bought, sign from the first public release — reputation only
   accumulates from signed binaries.

3. **Installer or portable?**
   Default: **both from one tree**. Inno Setup per-user install (`%LOCALAPPDATA%\Programs\…`,
   no admin) as the primary channel, plus a zip of the same `--onedir` tree with an
   `isa-steward-portable.txt` marker for a no-install copy. The read-only `Program Files`
   install remains the verification case, not the default target.

4. **Is an auto-update mechanism needed?**
   Default: **no** for v1. Versioned installer + a "check for updates" note in the release
   README. If the two users will run this for months, the cheapest next step is a
   version-check URL on startup that opens the download page — not a self-updating binary,
   which would need signing and a stable update feed to be worth the risk.

---

## 10. Summary

Making a Windows build is realistic; the app is a normal PyQt6 desktop app whose only unusual
packaging pressures are isatools/pandas data collection and a set of `Path(__file__)`-based
writable-root assumptions. The recommended path is PyInstaller `--onedir` with three exes, an
Inno Setup per-user installer, and external profiles. The prerequisite work is a small path
abstraction so user data never lands inside the install directory, and the prerequisite
decision is how PyQt6's GPLv3 licence applies to these two users.
