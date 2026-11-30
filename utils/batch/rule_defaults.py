"""Neutral (profile-free) implementation of the factor-rule helper hooks.

The generic factor engine (:mod:`utils.batch.factor_rules`) applies rules from
``factor_extraction_rules.json``.  A domain profile can add vocabulary on top
through the :class:`~utils.batch.plugin_api.RuleHelpers` protocol: date-stamp
stripping policies, dual-concentration expansion, protein-label
normalisation, donor gating, and name/file modifiers.

:class:`NeutralRuleHelpers` implements every hook as a neutral no-op:

* :meth:`strip_patterns` - nothing is stripped;
* :meth:`normalize_value` - the extracted value is returned unchanged;
* :meth:`name_modifiers` / :meth:`file_modifiers` - no modifiers are mined;
* :meth:`expand_dual` - a single value is not expanded;
* :meth:`donor_gate` - no donor/sample gate is inferred;
* :meth:`enumerated_proteins` - no enumerated proteins are declared;
* :meth:`leading_concentration` - no leading concentration is declared.

There is **no donor regex, no dual-concentration expansion, no leading-
concentration binding, no enumerated-protein vocabulary and no protein
normalisation** in the core defaults; those are profile vocabulary (plan
section 5.3).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

__all__ = ["NeutralRuleHelpers"]


class NeutralRuleHelpers:
    """No-op :class:`~utils.batch.plugin_api.RuleHelpers` implementation."""

    def strip_patterns(self) -> List[str]:
        """Return no regexes to strip from names."""
        return []

    def normalize_value(self, factor_def: Dict[str, Any], value: str) -> str:
        """Return *value* unchanged (no profile normalisation)."""
        return value

    def name_modifiers(self, name: str) -> List[Tuple[str, str]]:
        """Return no ``(factor, value)`` modifiers for an experiment name."""
        return []

    def expand_dual(self, name: str, factor: str) -> List[str]:
        """Return no extra values for a multi-value factor axis."""
        return []

    def file_modifiers(self, filename: str) -> List[Tuple[str, str]]:
        """Return no ``(factor, value)`` modifiers for a file name."""
        return []

    def donor_gate(self, filename: str) -> Optional[str]:
        """Return ``None`` (no donor/sample gate)."""
        return None

    def enumerated_proteins(self, name: str) -> List[str]:
        """Return no enumerated protein/construct labels."""
        return []

    def leading_concentration(self, name: str) -> str:
        """Return ``""`` (no leading working concentration)."""
        return ""
