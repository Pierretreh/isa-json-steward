# Qt binding licensing — options memo and PySide6 migration assessment

Status: **analysis only. No code, dependency, or packaging changes were made.**
Scope: the `PyQt6` (GPLv3 / commercial) versus `PySide6` (LGPLv3) decision for a
project that publishes under MIT and may ship a Windows binary to two users.

> **Not legal advice.** This is an engineering risk assessment written by a
> maintainer. The licence analysis below is a starting point for counsel, not a
> substitute for it. Before a binary leaves the building, have someone with
> authority over the institution's OSS policy confirm the chosen path, and
> confirm it *in writing* for the distribution model you actually use.

---

## 0. Verdict in one paragraph

The technical cost of moving to PySide6 is **far lower than the current plan
assumes**, and the licence outcome is strictly better for an MIT project. The
codebase is already written in the modern, scoped-enum style that PySide6 also
accepts, imports `QAction` from the correct module, uses `exec()` rather than
`exec_()`, and depends on no PyQt-only third-party package. The real work is
**mechanical**: 58 files of import rewrites, 32 signal/slot sites, three semantic
gaps (`sip`, `PYQT_VERSION_STR`, the test-harness availability gate), a
re-baseline of the 20 visual goldens, and a small LGPL compliance pack. Keeping
PyQt6 and shipping GPLv3 binaries is cheaper today but changes what "MIT
software" means for every recipient and for every downstream packager.

---

## 1. Verified facts

### 1.1 Installed binding and versions

| Fact | Value | Evidence |
|------|-------|----------|
| Python | 3.12.10 | [`reports/fixcheck.txt`](reports/fixcheck.txt:2) (`platform win32 -- Python 3.12.10`) |
| PyQt6 | **6.11.0** | [`reports/fixcheck.txt`](reports/fixcheck.txt:3) (`PyQt6 6.11.0`) |
| Qt runtime / compiled | **6.11.2 / 6.11.0** | same line: `Qt runtime 6.11.2 -- Qt compiled 6.11.0` |
| Recorded visual fingerprint | `pyqt6: 6.11.0`, `qt: 6.11.0` | [`tests/gui/baselines/fingerprint_windows.json`](tests/gui/baselines/fingerprint_windows.json:9) |
| Runtime dependency | `PyQt6>=6.6.0` | [`pyproject.toml`](pyproject.toml:30) |
| Dev-only cap | `PyQt6>=6.6.0,<6.12` | [`pyproject.toml`](pyproject.toml:63) — workaround for 6.12.0 shipping unparseable stubs |
| Declared project licence | `MIT`, `license-files = ["LICEN[CS]E*"]` | [`pyproject.toml`](pyproject.toml:10) |
| PySide6 installed? | **No** — zero imports anywhere; not in any dependency list | repo-wide search for `PySide`/`shiboken` returned no source hits |

The `<6.12` cap is worth noticing on its own: it exists because PyQt6's *type
stubs* broke `mypy`, not because of runtime behaviour. PySide6 ships its own
stubs and has no equivalent cap, so the port also retires a standing tooling
work-around.

### 1.2 Where the licence actually comes from

Verified against Riverbank's own page:

- PyQt is **dual licensed under GNU GPL v3 and the Riverbank Commercial
  License**, and "**unlike Qt, PyQt is not available under the LGPL**".
- Binary wheels of the GPL edition of PyQt6 **bundle the LGPL edition of Qt** —
  i.e. the Qt DLLs are LGPL, but the *bindings* are GPLv3, and the bindings are
  what the app links against. The combined program is therefore GPLv3.

So the "but Qt is LGPL" intuition does not rescue a PyQt6 binary. The GPL comes
from the binding layer, not from Qt.

PySide6, verified from PyPI package metadata (6.12.1, and 6.11.x likewise):

- Licence expression: **`LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`**
- Description: "available under both Open Source (LGPLv3 or GPLv2 or GPLv3) and
  commercial license".
- `PySide6-Essentials` (the narrow wheel) includes exactly the modules this app
  uses: **QtCore, QtGui, QtWidgets, QtSvg, QtTest, QtXml, QtNetwork** and more.

Choosing the **LGPLv3** branch leaves the application's own code MIT and places
obligations only on the Qt/PySide6 components you redistribute.

### 1.3 How the project is distributed today

**Source only.** [`pyproject.toml`](pyproject.toml:97) declares console scripts
and a setuptools backend; `.gitignore` already ignores `dist/` and `*.spec`
([`.gitignore`](.gitignore:31)); there is no `packaging/` directory and no built
artifact in the repo. [`plans/windows-packaging-plan.md`](plans/windows-packaging-plan.md:1)
is explicitly a *plan*, not an implemented build.

That matters legally: publishing MIT source that `import`s PyQt6 at runtime is
not the same act as conveying a frozen binary. The moment a PyInstaller/Inno
artifact is handed to a second legal entity, the GPL question becomes concrete.

### 1.4 What this mode could not inspect, and the exact commands that can

Two environment limits applied while writing this memo: the architect mode has
no shell, and the filesystem MCP server is sandboxed to `Documents`, `Desktop`
and `GameProject1`, so `site-packages` was not readable. The version numbers
above therefore come from the repo's own recorded test header and baseline
fingerprint rather than from `METADATA`. To close that gap before acting:

```bash
python -m pip show PyQt6 PyQt6-Qt6 PyQt6-sip          # version + License field
python -c "import importlib.metadata as m; print(m.metadata('PyQt6')['License-Expression'])"
python -c "from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR; print(PYQT_VERSION_STR, QT_VERSION_STR)"
python -m pip show PySide6                            # expect: not installed today
```

Also confirm the *wheel* you install rather than the project page: the licence
string on PyPI can lag a release, and `License-Expression` in the installed
`METADATA` is the value that travels with the artifact you ship.

---

## 2. Coupling inventory

### 2.1 Import surface

| Scope | Files importing `PyQt6` | Notes |
|-------|------------------------|-------|
| `gui/` | **39** of ~50 `.py` files | all 10 pages, all 10 dialogs, 6 widgets, 13 agent-tool modules, `app.py`, `main_window.py`, `batch_runner.py` |
| `tests/` | **19** (`tests/gui/`) | 18 test modules + `conftest.py`; `tests/gui/visual.py` is imported by `test_visual_regression.py` |
| `utils/`, `scripts/`, `config/` | **0** | the core pipeline is deliberately Qt-free — the single most valuable property to preserve |
| **Total** | **58 files** | 115 individual `from PyQt6...` statements |

Qt modules actually used: `QtCore`, `QtGui`, `QtWidgets`, `QtSvg` (one lazy
`QSvgGenerator`), `QtTest` (`QTest` in the agent runtime and one test). No
`QtNetwork`, `QtSql`, `QtQml`, `QtQuick`, `QtWebEngine`, `QtCharts`.

### 2.2 PyQt6-only API usage — exact counts

| Pattern | Count | Locations | PySide6 portability |
|---------|-------|-----------|---------------------|
| `from PyQt6...` imports | 115 statements / 58 files | everywhere in `gui/`, `tests/gui/` | **rewrite** (mechanical) |
| `pyqtSignal(...)` declarations | **22** | 15 in `gui/` ([`gui/batch_runner.py`](gui/batch_runner.py:82) alone has 6), 7 in tests | **rename** to `Signal` |
| `@pyqtSlot(...)` decorators | **10** | [`gui/main_window.py`](gui/main_window.py:225) (2), [`gui/dialogs/batch_processing.py`](gui/dialogs/batch_processing.py:708) (8) | **rename** to `Slot` |
| `from PyQt6 import sip` / `sip.isdeleted` | **1** | [`gui/dialogs/batch_processing.py`](gui/dialogs/batch_processing.py:635) | **rewrite** to `shiboken6.isValid()` |
| `PYQT_VERSION_STR` | **2** | [`gui/agent_tools/crash.py`](gui/agent_tools/crash.py:174), [`tests/gui/visual.py`](tests/gui/visual.py:257) | **rewrite** to `PySide6.__version__`; also renames a fingerprint key |
| `.exec()` (dialogs, app loop) | **18** | e.g. [`gui/main.py`](gui/main.py:103), all dialog call sites | **already portable** — no `exec_()` anywhere |
| `QAction` | 2 files | [`gui/widgets/graph_widget.py`](gui/widgets/graph_widget.py:16), [`gui/pages/files.py`](gui/pages/files.py:13) — both import from `QtGui` | **already portable** |
| Scoped enums (`Qt.AlignmentFlag.X`, `Qt.ItemDataRole.X`, `Qt.Orientation.X`, `QFrame.Shape.X`, `QFormLayout.FieldGrowthPolicy.X`, `QTreeWidget.DragDropMode.X`) | ~80 sites | throughout `gui/` | **already portable** (PySide6 6.4+ accepts fully-qualified enum access) |
| Legacy unscoped enums (`Qt.AlignLeft`) | **0** | — | no work |
| `pyqtProperty` / `Property` | **0** | — | no work |
| `pyqtRemoveInputHook` | **0** | — | no work |
| `QSettings` | 3 runtime sites | [`gui/app.py`](gui/app.py:39), [`gui/agent_tools/runtime.py`](gui/agent_tools/runtime.py:94), [`gui/pages/settings.py`](gui/pages/settings.py:1112) | **portable**; same Windows registry backend, so existing user settings survive |
| `qInstallMessageHandler` | **1** | [`tests/gui/test_pages_ux.py`](tests/gui/test_pages_ux.py:757) | portable |
| `QTest.qWait` | **1** | [`tests/gui/test_theme_contrast.py`](tests/gui/test_theme_contrast.py:236) | portable |
| `.qss` resources | 2 files | `gui/resources/styles/*.qss`, package-data in [`pyproject.toml`](pyproject.toml:111) | unchanged; path logic is Qt-agnostic |

### 2.3 Three buckets, not one

**Bucket 1 — already portable (no edit needed).** `exec()`, `QAction` from
`QtGui`, all fully-qualified enums, `QSettings`, `qInstallMessageHandler`,
`QTest`, `QThread` subclassing, `.qss` loading. The codebase was written in the
Qt6-era *scoped-enum* style, which is exactly the style PySide6 promotes. This
is the single biggest reason the port is cheaper than the existing packaging
plan assumes (that plan called it a "large code change").

**Bucket 2 — mechanical rename (low risk, high volume).** `from PyQt6` →
`from PySide6`, `pyqtSignal` → `Signal`, `pyqtSlot` → `Slot`. 58 files, ~137
call sites, no design decisions.

**Bucket 3 — semantic gaps (the real work).** Four of them, listed in §6.2.

### 2.4 Third-party packages

None. No `pyqtgraph`, no `matplotlib` Qt backend, no `qdarktheme`, no Qt
Charting/WebEngine package, nothing that pins you to `sip`. Every other runtime
dependency (`rdflib`, `Biopython`, `Pillow`, `openpyxl`, `pandas`, `isatools`,
`python-docx`, `mcp`) is toolkit-agnostic. This removes the usual "some
dependency is PyQt-only" blocker for a port.

### 2.5 Test and tooling coupling — including one silent-green trap

- **`pytest-qt` works with both bindings.** It is already the declared test
  dependency ([`pyproject.toml`](pyproject.toml:44)); it auto-detects a single
  installed binding and accepts `QT_API=pyside6` / `--qt-api=pyside6` when both
  are present. Keep only one binding installed in a given environment, or set
  the variable explicitly in CI.
- **Trap: the GUI suite would go silently green.** [`tests/gui/conftest.py`](tests/gui/conftest.py:19)
  sets `PYQT6_AVAILABLE = False` on `ImportError`/`OSError`, and the test
  modules then `pytest.skip`. Under PySide6-without-PyQt6 that flag is `False`,
  so *every* GUI test would skip while the run reports success. This must be
  rewritten to bind to the new binding **and** to fail loudly (not skip) when it
  is missing, otherwise the port can be "finished" with zero coverage.
- **Visual regression is version-sensitive.** [`tests/gui/visual.py`](tests/gui/visual.py:257)
  records `pyqt6: PYQT_VERSION_STR` in the environment fingerprint. A port
  changes that key *and* the Qt build, so all 20 goldens must be regenerated
  through the `visual-baselines` dispatch job ([`.github/workflows/test.yml`](.github/workflows/test.yml:212)),
  not locally — see §6.4.
- **Mypy:** the PyQt6 `<6.12` cap disappears; PySide6 stubs parse cleanly, but
  the gate must be re-run and re-pinned after the port.
- **Docs mention PyQt6 in prose:** [`docs/INSTALLATION.md`](docs/INSTALLATION.md:19),
  [`docs/SETUP_GUIDE.md`](docs/SETUP_GUIDE.md:268),
  [`docs/DIRECTORY_STRUCTURE.md`](docs/DIRECTORY_STRUCTURE.md:35), plus
  `AGENTS.md` §1–§11 and `pytest.ini`'s marker description
  ([`pytest.ini`](pytest.ini:28)). Pure text churn, but it is the kind that
  quietly rots if not done in the same change.

---

## 3. Options analysis

### 3.1 Comparison table

| # | Option | Licence of the *distributed binary* | App source stays | Direct cost | Change surface | Risk |
|---|--------|-------------------------------------|------------------|--------------|----------------|------|
| **A** | **Port to PySide6, choose LGPLv3** | **LGPLv3** for Qt/PySide components; app remains MIT | **MIT** | none | 58 files, ~137 mechanical sites, 4 semantic gaps, compliance pack | **Low–medium**, bounded and test-covered |
| B | Keep PyQt6, ship GPLv3 binaries | **GPLv3** (whole combined work) | MIT text kept, but binaries GPLv3 | none | zero code change; notices + source offer | **High**, but reputational/positioning rather than technical |
| C | Buy Riverbank commercial PyQt | Proprietary-permissive | MIT | per-developer fee | zero code change | **High**, and per-seat licences undermine "anyone can fork and build" |
| D | Internal use only, no public binary | n/a — GPL attaches on conveyance | MIT | none | none | **High**; "internal" collapses the moment a build is posted or shared across institutions |
| E | Rewrite on another toolkit | depends (Tk/BSD/MIT) | MIT | none | rewrite of 39 GUI files + layout/theming/`QGraphicsView` | **Very high**, orders of magnitude more work than A |
| F | Source-only MIT, user installs PyQt6 | user's own combination is GPLv3 | MIT | none | docs only | **Medium**; defers the problem to users and downstream packagers |

### 3.2 Option A — PySide6 under LGPLv3 (recommended)

**Licensing mechanics.** PySide6 is offered under `LGPL-3.0-only OR GPL-2.0-only
OR GPL-3.0-only`; elect the **LGPLv3** branch. LGPLv3 is a set of *additional
permissions* on top of GPLv3, so the obligations are narrower: you must let
recipients replace and relink the LGPL-covered libraries, ship the licence texts
and notices, and make the corresponding source of those libraries available.
**Your application code is not forced to LGPL or GPL** — it stays MIT. That is
the whole point, and it is the standard pattern for permissively licensed Qt
applications.

**PyInstaller shape matters.** `--onedir` keeps `Qt6*.dll`, the `pyside6*.pyd`
extension modules, and `platforms/qwindows.dll` as ordinary files in `_internal`,
which a user can replace — that is the relink right satisfied in the normal way.
`--onefile` repacks everything into a temp directory and deletes it on exit,
which makes replacement impractical and turns a clean compliance story into an
argument. The repo's packaging plan already chose `--onedir`
([`plans/windows-packaging-plan.md`](plans/windows-packaging-plan.md:21)) for UX
reasons; LGPL is a second, independent reason to keep it.

**Packaging hygiene.** Depend on **`PySide6-Essentials`**, not the `PySide6`
meta-package. Essentials contains exactly the modules used here (QtCore, QtGui,
QtWidgets, QtSvg, QtTest) and structurally excludes `PySide6-Addons`, which is
where GPL-only Qt modules (Charts, Data Visualization, Virtual Keyboard, …) live.
Shipping them without using them is wasteful; accidentally *using* one silently
relicenses your binary. Essentials is about 82 MB on win_amd64 versus the full
meta-package.

**Compatibility shim.** Do not build a fake `PyQt6` package that aliases
`PySide6` at import time — it hides behavioural differences and will break on
the first PySide6 release that renames something. Do the honest rewrite, and
centralise only the four genuine divergences in a ~30-line
`gui/qt_binding.py`: `Signal`/`Slot` re-exports, `is_deleted(obj)` over
`shiboken6.isValid`, `QT_VERSION`/`BINDING_VERSION`, and `BINDING = "PySide6"`.
Everything else imports `PySide6` directly.

**Pros:** MIT binaries are lawful; no per-seat cost; forks, CI and downstream
packagers (conda-forge, Homebrew, Linux distros) can build without a licence;
retires the `PyQt6<6.12` mypy cap; Qt is the official Qt Company binding.
**Cons:** a bounded port plus a compliance pack you must maintain per release;
PySide6's stricter signal-arity checks can surface latent bugs; visual goldens
must be re-baselined.

### 3.3 Option B — keep PyQt6, ship GPLv3 binaries

MIT is one-way compatible with GPLv3: you may combine MIT code into a GPLv3
work, and the result is GPLv3. Practically that means:

- The **source in the repo can stay MIT** (keep `LICENSE`, keep the MIT header);
  add a clear `NOTICE`/`COPYING.GPLv3` saying the *distributed binary* is GPLv3
  and pointing at the corresponding source.
- Every recipient of the binary gets **GPLv3 rights to the whole binary**,
  including your app code, and may redistribute it under GPLv3.
- You must convey the **complete corresponding source** (your repo suffices if
  the binary is built from a tagged commit) and the GPLv3 text.
- You may not add terms that further restrict redistribution.

What stays MIT: your repository's source, for people who only take the source.
What recipients get: a GPLv3 program. "MIT software" then describes the source
only, and any README claim of "MIT licensed application" is at best imprecise.

Consequences: no closed-source embedding by anyone; app stores and proprietary
downstream products are blocked; downstream packagers must treat the app as
GPLv3; and the project's own positioning shifts from "permissive, adopt freely"
to "copyleft". Free and technically zero-risk today, but it permanently changes
the project's contract with its users.

### 3.4 Option C — Riverbank commercial licence

Buys the right to distribute proprietary PyQt binaries. For an MIT project it is
a poor fit: PyQt commercial licences are **per developer**, non-transferable, and
do not travel with the source. Anyone who forks the repo and builds a binary
needs their own licence; so does a CI service building releases on your behalf,
unless the terms say otherwise. That means the practical licence of the project
becomes "MIT source, but you must buy PyQt to build a binary" — which is a
stranger proposition than either A or B. Worth pricing only if a *closed-source*
product is planned later; even then, the cost should be compared against A's
one-off port rather than against zero.

### 3.5 Option D — internal use only

GPL obligations attach to **conveyance**, not to use or modification. Running
the app inside a single legal entity, without giving copies outside it, is
generally not distribution. Two caveats decide whether this is real:

1. "Internal" is defined by the legal entity, not by "people I know". Two users
   at **different institutions**, a contractor, a collaborator's lab, or a copy
   on a shared drive all look like conveyance.
2. Posting a build to GitHub Releases is conveyance to the world.

So D is a valid *stopgap* (document it in the release notes, keep the build
inside one entity) but it is not a foundation for an open-source project: it
contradicts the goal, it cannot survive the first public release, and it silently
depends on facts (who employs whom) that no CI job can check.

### 3.6 Option E — a different toolkit

| Toolkit | Licence | Verdict |
|---------|---------|---------|
| Tkinter | PSF | No licence issue, but a rewrite of 39 GUI files, plus losing QSS theming, `QGraphicsView` (the ontology graph in [`gui/widgets/graph_widget.py`](gui/widgets/graph_widget.py:1)), `QSettings`, model/view tables and the whole test suite's `qtbot` idioms. Weeks-to-months, not days. |
| wxPython | wxWindows (LGPL-like, permissive) | Same rewrite cost as Tkinter, different widget vocabulary. |
| Kivy | MIT | Mobile-first; weak tree/table widgets for an ISA-JSON browser. |
| Dear PyGui | MIT | Immediate-mode; no QSS, no accessible widget tree, would break the `testId`/agent-tooling contract in `AGENTS.md` §5. |

None is justified: PySide6 is API-compatible with what is already written, so
every alternative is strictly more work for the same licence outcome.

### 3.7 Option F — source-only MIT, users install PyQt6

This is today's *de facto* position. It is lawful: a user who installs PyQt6 and
runs the app privately is not conveying anything, so no GPL obligation arises for
them. But:

- A pure-Python wheel or sdist that merely *declares* `PyQt6` as a dependency is
  plausibly mere aggregation, not a combined work — however that is exactly the
  kind of question counsel should answer, not a README.
- Anyone who freezes a build and hands it to someone else is conveying a GPLv3
  work and inherits the obligations. The project's docs would have to explain
  GPL compliance to its own users.
- Distribution channels treat the app as GPLv3 in practice. A conda-forge or
  distro packager cannot ship it as MIT, so the "MIT" claim does not survive
  packaging.

It is the cheapest honest option today and the weakest long-term one. It is what
you get by doing nothing — which is why the decision should be explicit.

---

## 4. Recommendation

**Adopt A: port to PySide6, elect LGPLv3, and keep the application MIT.**

The trade-off, stated plainly:

- **A costs a bounded engineering effort** (58 files, mostly find-and-replace,
  four semantic gaps, one re-baseline) **and buys a permanent right to ship MIT
  binaries**, plus the removal of a per-seat dependency and of the mypy cap.
- **B costs nothing today** and gives away the licence story: every binary, and
  every downstream build, becomes GPLv3. For a project whose pitch is "MIT
  desktop app", that is a product decision, not a technical one.
- **C costs money per seat forever** and makes forks second-class.
- **D is a stopgap**, not a strategy, and only defensible while nothing is
  conveyed outside one legal entity.

Operational sequencing if a binary is needed before the port lands: ship it
**inside one legal entity** (D), record that in the release notes, and do not
post it publicly. If a build must go to a second institution before A is
complete, ship it as **GPLv3 (B)** with a correct `NOTICE` and corresponding
source offer — never silently, and never while the README still says "MIT
application".

---

## 5. LGPLv3 compliance checklist — PyInstaller `--onedir` + Inno Setup

Per release, for the Windows artifact:

- [ ] **Elect LGPLv3 explicitly** in the release notes and notices ("PySide6 6.11.x
      is used under the LGPLv3 option"), not merely "open source".
- [ ] **Dynamic linking only.** Qt6 DLLs, `pyside6*.pyd` and Qt plugins stay as
      separate files inside `_internal/`. No static Qt, no single-file repack.
- [ ] **`--onedir`, never `--onefile`**, so recipients can replace Qt/PySide6
      binaries. Document that `_internal/` holds the Qt libraries.
- [ ] **`upx=False`** (already the packaging plan's choice). Compressing or
      patching Qt DLLs is a modification, which drags in a publish-your-modified-
      source obligation. Avoiding UPX avoids the question entirely; the known
      LGPL position is to treat `upx=True` as `upx=False` plus extra work.
- [ ] **Ship the licence texts** in `{app}`: LGPL-3.0 and GPL-3.0
      (`COPYING.LESSER`, `COPYING`), plus the MIT `LICENSE` for the app.
      Inno Setup `LicenseFile` can show the aggregate at install time.
- [ ] **Ship `THIRD-PARTY-NOTICES.txt`** listing PySide6, Shiboken6, Qt and every
      bundled Qt module actually used (QtCore, QtGui, QtWidgets, QtSvg, QtTest),
      with copyright lines and the elected licence.
- [ ] **Expose the same notices in the app** — an About/Help entry with the
      notices text or a path to it. Frozen windowed apps otherwise have no
      discoverable attribution.
- [ ] **Provide the corresponding source for the LGPL components**: either the
      pinned PySide6 sdist/wheel and Qt source tree, or a written offer valid for
      at least three years, or a durable URL to the *exact* pinned versions
      (`pyside-setup` tag `v6.11.x`, Qt `6.11.x` sources). Never point at
      "latest".
- [ ] **Pin the version you offer.** Exactly one PySide6 version per release
      (e.g. `PySide6-Essentials==6.11.x`), recorded in `pyproject.toml`, the
      About box, the notices file, and a build manifest/SBOM.
- [ ] **No GPL-only Qt modules.** Depend on `PySide6-Essentials`; do not add
      Charts / Data Visualization / Virtual Keyboard / other Addons. If an Addon
      is ever needed, re-check its licence before adding it.
- [ ] **No anti-circumvention or anti-reverse-engineering terms.** Do not add an
      EULA clause forbidding decompilation of the Qt libraries or debugging of
      modified versions.
- [ ] **Installation information** (LGPLv3 §4): for an ordinary desktop PC, the
      onedir layout and an uninstaller that leaves user data alone satisfy the
      practical requirement. No tivoization/locked-boot considerations apply.
- [ ] **Third-party notices sweep.** PyInstaller's bootloader is GPLv2 *with an
      exception* that permits frozen proprietary apps — include it in the notices
      so the question is answered before it is asked. Also list Python (PSF),
      pandas/numpy (BSD), rdflib (BSD), isatools, Pillow, openpyxl, python-docx,
      Biopython.
- [ ] **Re-run the frozen smoke test** after any dependency bump; a Qt plugin
      that silently disappears is also a compliance gap (you shipped a different
      set of libraries than the notices describe).

---

## 6. Migration plan for option A

### 6.1 Phases

```mermaid
flowchart LR
    P0[Phase 0 spike in scratch venv] --> P1[Phase 1 binding shim and import rewrite]
    P1 --> P2[Phase 2 signals slots and semantic gaps]
    P2 --> P3[Phase 3 tests and agent tooling]
    P3 --> P4[Phase 4 packaging and notices]
    P4 --> P5[Phase 5 full suite and re-baseline]
```

| Phase | Work | Sizing | Acceptance |
|-------|------|--------|------------|
| **P0 — spike** | Throw-away venv outside the repo; alias-shim boot to enumerate real breakages (§6.3). **No repo edits.** | S | A written list of concrete failures, not guesses |
| **P1 — imports** | `from PyQt6` → `from PySide6` across 58 files; add `gui/qt_binding.py` for `Signal`/`Slot`/`is_deleted`/versions; swap `PyQt6` → `PySide6-Essentials` in [`pyproject.toml`](pyproject.toml:30); delete the dev-only `<6.12` cap | M | `import gui.main` and `import gui.agent_tools.mcp_server` succeed offscreen |
| **P2 — semantics** | 22 `pyqtSignal` → `Signal`, 10 `pyqtSlot` → `Slot`; `sip.isdeleted` → `shiboken6.isValid` at [`gui/dialogs/batch_processing.py`](gui/dialogs/batch_processing.py:635); `PYQT_VERSION_STR` → `BINDING_VERSION` in [`gui/agent_tools/crash.py`](gui/agent_tools/crash.py:174); audit signal emissions for PySide6's stricter arity | S–M | App launches, navigates all 10 pages, opens each dialog |
| **P3 — tests/tools** | Rewrite the [`tests/gui/conftest.py`](tests/gui/conftest.py:19) availability gate to `QT_BINDING_AVAILABLE` that **fails** rather than skips; port `pyqtSignal` in `test_batch_detection.py` / `test_qt_idioms.py`; confirm `QT_API=pyside6`; port `QTest` import; agent tools (`QTest`, `QSignalSpy` if used) | M | `QT_QPA_PLATFORM=offscreen pytest -m gui` runs, not skips — check the skip count, not just the exit code |
| **P4 — packaging** | PyInstaller spec: PySide6 hook, `collect` Qt plugins (`platforms`, `styles`, `imageformats`, `iconengines`), **keep QtSvg**; exclude unused Qt modules; add licence/notices files and an About entry; Inno `LicenseFile` | M | Frozen `--onedir` build launches both themes and survives the smoke test in [`plans/windows-packaging-plan.md`](plans/windows-packaging-plan.md:474) |
| **P5 — baselines** | Re-run the visual suite, then regenerate goldens via the `visual-baselines` dispatch job ([`.github/workflows/test.yml`](.github/workflows/test.yml:212)) after renaming the fingerprint key `pyqt6` → `pyside6`; refresh `fingerprint_windows.json` | M | CI visual job green with a recorded matching fingerprint |
| **P6 — docs** | `docs/INSTALLATION.md`, `docs/SETUP_GUIDE.md`, `docs/DIRECTORY_STRUCTURE.md`, `pytest.ini` marker text, `AGENTS.md` §1–§11, README install snippet | S | No remaining "PyQt6" claim that is now false |

Sizing is relative (S/M/L) rather than calendar days by this repo's planning
convention; the change surface is what to staff against — 58 files, ~137
mechanical sites, 4 semantic gaps, 1 re-baseline.

### 6.2 Riskiest files and patterns

1. [`tests/gui/conftest.py`](tests/gui/conftest.py:19) — the skip-on-import-error
   gate. Highest risk by far, because failure looks like success: a green run
   with every GUI test skipped.
2. [`tests/gui/visual.py`](tests/gui/visual.py:257) + `tests/gui/baselines/` —
   fingerprint key and 20 goldens tied to Qt 6.11/rasterizer. A recorded
   mismatch skips locally and fails in CI; do not re-baseline locally.
3. [`gui/dialogs/batch_processing.py`](gui/dialogs/batch_processing.py:635) —
   the only `sip` usage, inside a debounce callback where a wrong replacement
   produces a silent early return rather than a crash.
4. [`gui/batch_runner.py`](gui/batch_runner.py:82) — six signals on a `QThread`
   worker; the GUI's whole batch path rides on them, and the runner tests use
   `waitSignal(worker.succeeded, timeout=60_000)`.
5. [`gui/widgets/graph_widget.py`](gui/widgets/graph_widget.py:1087) — lazy
   `QSvgGenerator`; if QtSvg is excluded from the frozen build, "Export SVG"
   dies only at runtime.
6. [`gui/agent_tools/crash.py`](gui/agent_tools/crash.py:174) — crash bundles
   report binding versions; a stale key means every future bundle lies about
   what it was produced by.
7. [`gui/app.py`](gui/app.py:39) + [`gui/agent_tools/runtime.py`](gui/agent_tools/runtime.py:94)
   — QSettings org/app names. Same registry backend, so user settings survive;
   verify rather than assume, because a silent path change looks like "my
   preferences reset".

### 6.3 Spike recipe — no repo changes

Run in a scratch venv **outside** the repository so `pyproject.toml` and the
installed environment are untouched:

```bash
python -m venv %TEMP%\qt-port-spike
%TEMP%\qt-port-spike\Scripts\python -m pip install "PySide6-Essentials==6.11.0" pytest pytest-qt
```

Then create `%TEMP%\qt-port-spike\qt6_alias.py` — a throw-away shim that lets the
*existing, unmodified* code import `PyQt6` while the real modules are PySide6:

```python
import sys
from PySide6 import QtCore, QtGui, QtWidgets, QtSvg, QtTest
import PySide6, shiboken6

for name, mod in {
    "PyQt6": PySide6, "PyQt6.QtCore": QtCore, "PyQt6.QtGui": QtGui,
    "PyQt6.QtWidgets": QtWidgets, "PyQt6.QtSvg": QtSvg, "PyQt6.QtTest": QtTest,
}.items():
    sys.modules[name] = mod

QtCore.pyqtSignal = QtCore.Signal
QtCore.pyqtSlot = QtCore.Slot
QtCore.PYQT_VERSION_STR = PySide6.__version__

class _Sip:
    isdeleted = staticmethod(lambda obj: not shiboken6.isValid(obj))

sys.modules["PyQt6.sip"] = _Sip
```

Boot it offscreen against the repo:

```bash
cd /d <repo-root>
set "QT_QPA_PLATFORM=offscreen"
%TEMP%\qt-port-spike\Scripts\python -c "import sys; sys.path.insert(0, r'%TEMP%\qt-port-spike'); import qt6_alias, gui.main; gui.main.main()"
```

Expected outcomes, in order: (a) `Signal`/`Slot` attribute errors if the shim is
incomplete — mechanical; (b) any *runtime* `TypeError` on `setData`/`connect`
arity — the genuine PySide6 differences worth logging; (c) a clean window boot
(offscreen, so it will block; kill it) or a `QSettings`/plugin error — the latter
confirms the port is viable. What the spike **cannot** prove is packaging:
PyInstaller's PySide6 hook and Qt plugin collection must be tested with a real
build in P4.

Because this mode has no shell, the spike above was **not executed**; it is
specified as the first task for the implementation mode.

### 6.4 CI and packaging changes implied

- [`pyproject.toml`](pyproject.toml:30): `PySide6-Essentials>=6.11,<6.12`-style
  pin; drop `PyQt6` from `dev` and the `<6.12` stub-cap comment.
- `.github/workflows/test.yml`: install the new binding, set `QT_API=pyside6`,
  upload `reports/visual_diff/` as today, refresh the fingerprint via the
  existing `visual-baselines` dispatch job.
- `pytest.ini`: marker description text.
- `pyproject.toml` `keywords` still lists `pyqt6` ([`pyproject.toml`](pyproject.toml:16)).
- Packaging spec: PySide6 hook, `collect_data_files("PySide6")`-style plugin
  collection, keep QtSvg, add `THIRD-PARTY-NOTICES.txt` and licence files to
  `datas`, add an About entry in the Settings page.

---

## 7. Open questions

1. **Who owns the OSS-policy decision?** What evidence does the institution (or
   PI) need on file for the chosen licence path — a memo, a signed statement, a
   licence register entry?
2. **Are the two Windows users in the same legal entity?** This single fact
   decides whether option D is even available as a stopgap.
3. **Will there ever be a public binary release (GitHub Releases, installer
   download, conda-forge)?** If yes, A is the only durable path that preserves
   MIT positioning.
4. **Does a commercial PyQt licence need to cover CI?** If C is ever reconsidered,
   confirm whether release automation and forks require their own seats.
5. **Is PySide6 6.11.0 the right pin?** It matches the installed Qt 6.11 line
   (good for visual diff continuity), but 6.12.x is current; pinning 6.11 first
   keeps the port's behavioural diff small, then bump deliberately.
6. **Is anybody relying on PyQt6-specific behaviour we have not spotted?** The
   spike answers the mechanical part; a short beta with the two users answers the
   rest.
7. **Do we want a licence/NOTICE file generation step in the build**, so notices
   cannot drift from the dependency set (an SBOM-style check in CI)?
8. **Does the project accept LGPLv3 as a dependency licence at all?** Some
   downstream users' policies forbid LGPL even when dynamically linked; that is a
   user-relations question, not a legal one, and it is better answered in the
   README than in a support thread.

---

## 8. Sources consulted

- Riverbank, PyQt introduction and licence section — dual GPLv3 / commercial,
  explicitly not LGPL, GPL wheels bundle LGPL Qt.
- PyPI `PySide6` and `PySide6-Essentials` project metadata — licence expression
  `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`; Essentials module list.
- Repo evidence: [`reports/fixcheck.txt`](reports/fixcheck.txt:3),
  [`tests/gui/baselines/fingerprint_windows.json`](tests/gui/baselines/fingerprint_windows.json:9),
  [`pyproject.toml`](pyproject.toml:29),
  [`plans/windows-packaging-plan.md`](plans/windows-packaging-plan.md:289).
- Prior art in this repo: [`plans/windows-packaging-plan.md`](plans/windows-packaging-plan.md:289)
  §5.1 already flags the GPLv3 decision and treats the PySide6 port as "out of
  scope"; this memo revisits that judgement with the actual coupling count, which
  makes the port materially cheaper than that plan assumed.
