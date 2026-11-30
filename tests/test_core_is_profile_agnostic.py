"""Denylist guard: the core repository must stay domain-agnostic.

The core ships generic mechanisms and neutral defaults only.  Every
project-specific concept (dataset/investigation names, people, drugs,
constructs, cities, private profile directory names) belongs in an
external profile, never in committed core files.  This test fails when a
denylisted token appears in any file that would be committed.

Scan set
--------
The test enumerates the files Git considers part of the working tree
(``git ls-files --cached --others --exclude-standard``), so it runs from a
clean checkout, ignores every ``.gitignore``d/generated tree
(``investigations/``, ``staging/``, ``reports/``, ``crash_reports/``,
``exports/``, ``output/``, ``*-profile/``, caches, ...), and still catches
newly added untracked core files before they are committed.  If Git is not
available, a filesystem walk with the same directory skips is used as a
fallback.

Only text-like files are read; binaries (which cannot meaningfully contain
a token in source) are skipped by suffix and by a NUL-byte sniff.

Case policy
-----------
Patterns are matched case-insensitively (``re.IGNORECASE``) because the
tokens appear in mixed case across prose, file names and identifiers
(``INM``/``inm``, ``Billard``/``BILLARD``, ``Saarbruecken``/``Saarbrücken``).
Every pattern is anchored with word boundaries so substrings such as
``minimum`` (contains ``inm``? no -- boundary blocks it), ``pVV`` inside a
longer identifier, or a directory named ``my-inv_ukf-notes`` are not
matched when they are part of a larger word.  Hyphenated private profile
directory names are matched as whole tokens.

Allowlist
---------
* this guard test itself, and
* ``plans/profile-separation-refactor.md`` -- the refactor audit table and
  risk register necessarily quote the private names they are removing.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Iterator, List, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# Denylist.  Each entry is (label, raw-regex).  Compiled with IGNORECASE and
# matched against whole text files; the label is what the failure report
# shows so a reader need not reverse-engineer the regex.
# ---------------------------------------------------------------------------
DENYLIST: Sequence[Tuple[str, str]] = (
    # Investigation / dataset identifiers
    ("INM", r"\bINM\d*\b"),
    ("inv_inm", r"\binv_inm\b"),
    ("inv_ukf", r"\binv_ukf\b"),
    # People / authors
    ("BILLARD", r"\bBILLARD\b"),
    ("Veronika", r"\bVeronika\b"),
    # Constructs / reagents / drugs
    ("pVV", r"\bpVV\d+\b"),
    ("Eylea", r"\bEylea\b"),
    ("PPEP1", r"\bPPEP1\b"),
    # Locations
    ("Saarbruecken", r"\bSaarbr(?:ue|\u00fc)cken\b"),
    ("Freiburg", r"\bFreiburg\b"),
    # Private profile directory names
    ("domain-profile", r"\bdomain-profile\b"),
    ("glue-profile", r"\bglue-profile\b"),
)

_COMPILED: Sequence[Tuple[str, re.Pattern[str]]] = tuple(
    (label, re.compile(pattern, re.IGNORECASE)) for label, pattern in DENYLIST
)

# Files allowed to mention the denylisted tokens (see module docstring).
ALLOWLIST: frozenset[Path] = frozenset(
    {
        Path("plans/profile-separation-refactor.md"),
        Path("tests/test_core_is_profile_agnostic.py"),
    }
)

# Text suffixes worth scanning.  Everything else (images, archives, office
# binaries, ...) is skipped without opening it.
TEXT_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".md",
        ".rst",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".cfg",
        ".ini",
        ".txt",
        ".qss",
        ".html",
        ".htm",
        ".xml",
        ".ttl",
        ".sh",
        ".ps1",
        ".bat",
        ".csv",
        ".tsv",
        ".mako",
        ".in",
    }
)
# Files with no suffix that are still plain text we ship.
TEXT_NAMES = frozenset({".gitignore", ".flake8", ".mcp.json", "LICENSE"})

# Directory names never scanned by the filesystem fallback (mirrors
# .gitignore + generated artifacts).  The Git enumeration already drops
# ignored paths; this list only matters when Git is unavailable.
SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest-tmp",
        ".tox",
        ".nox",
        ".venv",
        "env",
        "venv",
        "build",
        "dist",
        "htmlcov",
        "investigations",
        "staging",
        "reports",
        "crash_reports",
        "exports",
        "output",
        "private-data",
        "tmp",
    }
)


def _git_candidate_files(root: Path) -> Iterator[Path]:
    """Yield files Git would commit, if Git is available."""
    try:
        completed = subprocess.run(
            [
                "git",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            cwd=str(root),
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return
    for raw in completed.stdout.split(b"\0"):
        if not raw:
            continue
        candidate = root / raw.decode("utf-8", "surrogateescape")
        if candidate.is_file():
            yield candidate


def _walk_candidate_files(root: Path) -> Iterator[Path]:
    """Filesystem fallback used when Git is unavailable."""
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            relative_parts = path.relative_to(root).parts
        except ValueError:
            continue
        skip = any(
            part in SKIP_DIR_NAMES or part.endswith("-profile") or part.endswith(".egg-info")
            for part in relative_parts[:-1]
        )
        if skip:
            continue
        yield path


def _candidate_files(root: Path) -> List[Path]:
    """Return the deduplicated, sorted scan set."""
    files = list(_git_candidate_files(root))
    if not files:
        files = list(_walk_candidate_files(root))
    # Deduplicate (a path can be both tracked and reported) and sort for a
    # stable, readable failure report.
    return sorted({path.resolve() for path in files})


def _is_text_candidate(path: Path) -> bool:
    if path.name in TEXT_NAMES:
        return True
    return path.suffix.lower() in TEXT_SUFFIXES


def _read_text(path: Path) -> str | None:
    """Read a text candidate; return None for binaries/undecodable files."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data:
        return None
    return data.decode("utf-8", "replace")


def _scan(root: Path = REPO_ROOT) -> List[str]:
    """Return a per-hit report line for every denylisted token occurrence."""
    hits: List[str] = []
    for path in _candidate_files(root):
        try:
            relative = path.relative_to(root.resolve())
        except ValueError:  # pragma: no cover - path outside the repo
            relative = Path(path.name)
        if relative in ALLOWLIST:
            continue
        if not _is_text_candidate(path):
            continue
        text = _read_text(path)
        if text is None:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            for label, pattern in _COMPILED:
                if pattern.search(line):
                    hits.append(
                        f"{relative.as_posix()}:{line_number}: [{label}] {line.strip()[:160]}"
                    )
    return hits


def test_core_is_profile_agnostic() -> None:
    """Fail with a per-file hit list when a denylisted token leaks into core."""
    hits = _scan()
    if hits:
        report = "\n".join(hits)
        raise AssertionError(
            "Domain-specific tokens leaked into the core repository. "
            "Move them into an external profile (or a neutral fixture).\n"
            f"{len(hits)} hit(s):\n{report}"
        )


def test_guard_scans_a_non_empty_core_tree() -> None:
    """Sanity check: the guard must actually see core files.

    Guards against a silently empty scan set (e.g. a broken Git invocation
    from a directory that is not the repository root), which would make the
    denylist assertion vacuously pass.
    """
    files = _candidate_files(REPO_ROOT)
    assert files, "denylist guard found no files to scan"
    scanned = [path for path in files if path.is_file() and _is_text_candidate(path)]
    # The core ships well over a hundred Python modules, tests and docs.
    assert len(scanned) > 100, f"denylist guard scanned only {len(scanned)} text files"
