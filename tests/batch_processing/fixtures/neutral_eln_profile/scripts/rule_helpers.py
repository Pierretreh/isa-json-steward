"""Neutral (no-op) factor-rule helpers plugin for the core test fixture.

Built only on :mod:`utils.batch.plugin_api` (plus the standard library).
Every hook is the identity/no-modifier behaviour, matching the core neutral
defaults but loaded through the profile's ``plugins`` block.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

__all__ = ["RuleHelpers", "PLUGIN"]


class RuleHelpers:
    """No-op :class:`~utils.batch.plugin_api.RuleHelpers` implementation."""

    def strip_patterns(self) -> List[str]:
        """Return no regexes to strip from names."""
        return []

    def normalize_value(self, factor_def: Dict[str, Any], value: str) -> str:
        """Return *value* unchanged."""
        return value

    def name_modifiers(self, name: str) -> List[Tuple[str, str]]:
        """Return no name-derived modifiers."""
        return []

    def expand_dual(self, name: str, factor: str) -> List[str]:
        """Return no dual-value expansion."""
        return []

    def file_modifiers(self, filename: str) -> List[Tuple[str, str]]:
        """Return no file-name-derived modifiers."""
        return []

    def donor_gate(self, filename: str) -> Optional[str]:
        """Return no donor/sample gate."""
        return None

    def enumerated_proteins(self, name: str) -> List[str]:
        """Return no enumerated protein/construct labels."""
        return []

    def leading_concentration(self, name: str) -> str:
        """Return no leading working concentration."""
        return ""


PLUGIN = RuleHelpers()
