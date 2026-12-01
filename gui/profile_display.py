"""Small profile-identity formatters shared by GUI widgets.

The helpers accept a :class:`utils.config_loader.ProfileIdentity` (or any
mapping with the same keys) and produce the short badge, multi-line detail
and tooltip strings used by the status bar, dashboard, settings page and
the ontology browser.  They are deliberately dependency-free and contain no
project-specific vocabulary, so the core stays profile-agnostic.
"""

from __future__ import annotations

from typing import Any, Dict

__all__ = [
    "profile_badge",
    "profile_detail",
    "profile_summary",
    "profile_tooltip",
    "ontology_source_label",
]


def _field(identity: Any, name: str) -> str:
    """Return a stripped string field from a dataclass/mapping identity."""
    if identity is None:
        return ""
    if isinstance(identity, dict):
        value = identity.get(name, "")
    else:
        value = getattr(identity, name, "")
    return value.strip() if isinstance(value, str) else ""


def _fallback_files(identity: Any) -> str:
    """Return the identity's fallback files as a comma-separated string."""
    files = (
        identity.get("fallback_files", ())
        if isinstance(identity, dict)
        else getattr(identity, "fallback_files", ())
    )
    try:
        return ", ".join(str(item) for item in files)
    except TypeError:
        return ""


def _labels(identity: Any) -> Dict[str, str]:
    """Collect the identity fields used by every formatter."""
    return {
        "id": _field(identity, "id"),
        "name": _field(identity, "name"),
        "namespace": _field(identity, "namespace"),
        "version": _field(identity, "version"),
        "root": _field(identity, "root"),
        "source": _field(identity, "source"),
        "fallbacks": _fallback_files(identity),
    }


def profile_badge(identity: Any) -> str:
    """Return the short status-bar label, e.g. ``Profile: Demo (demo)``.

    The neutral core profile (``source == "core"``) renders as
    ``Profile: neutral (core)`` so the absence of an external profile is
    explicit rather than looking like a named profile.
    """
    values = _labels(identity)
    profile_id = values["id"] or "neutral"
    name = values["name"]
    if values["source"] == "core":
        return "Profile: neutral (core)"
    if not name:
        return f"Profile: {profile_id}"
    return f"Profile: {name} ({profile_id})"


def profile_summary(identity: Any) -> str:
    """Return ``name (id) — source`` for the dashboard context row."""
    values = _labels(identity)
    profile_id = values["id"] or "neutral"
    name = values["name"] or profile_id
    source = values["source"] or "none"
    return f"{name} ({profile_id}) — {source}"


def profile_detail(identity: Any) -> str:
    """Return the multi-line identity detail shown on the settings page."""
    values = _labels(identity)
    lines = [
        f"id: {values['id'] or 'neutral'}",
        f"name: {values['name'] or '(none)'}",
        f"root: {values['root'] or '(unknown)'}",
        f"source: {values['source'] or 'none'}",
        f"namespace: {values['namespace'] or '(none)'}",
        f"fallback files: {values['fallbacks'] or '(none)'}",
    ]
    return "\n".join(lines)


def profile_tooltip(identity: Any) -> str:
    """Return the status-bar tooltip (root, source, namespace, fallbacks)."""
    values = _labels(identity)
    lines = [
        f"Profile id: {values['id'] or 'neutral'}",
        f"Root: {values['root'] or '(unknown)'}",
        f"Source: {values['source'] or 'none'}",
        f"Namespace: {values['namespace'] or '(none)'}",
        f"Fallback files: {values['fallbacks'] or '(none)'}",
    ]
    if values["version"]:
        lines.insert(1, f"Version: {values['version']}")
    return "\n".join(lines)


def ontology_source_label(source_info: Dict[str, Any]) -> str:
    """Return the ontology-provenance label from ``OntologyManager.source_info()``.

    Found: ``Ontology source: <profile name> — <file>``; not found:
    ``Ontology source: none (no ontology found)``.  Never raises for a
    partial/empty info dict.
    """
    info = source_info or {}
    if not info.get("found"):
        return "Ontology source: none (no ontology found)"
    name = str(info.get("profile_name") or info.get("profile_id") or "profile")
    ontology_file = str(info.get("ontology_file") or "(unknown file)")
    return f"Ontology source: {name} — {ontology_file}"
