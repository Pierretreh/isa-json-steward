"""Neutral (no-op) ELN semantics plugin for the core test fixture.

Built only on :mod:`utils.batch.plugin_api` (plus the core neutral defaults so
the fixture keeps the generic behaviour): domain logic is a no-op, but the
generic hooks pass conditions through, emit the generic provenance and return
the default description.  A domain profile replaces these hooks with real
post-processing.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from utils.batch.eln_defaults import generic_eln_provenance_comments

__all__ = ["ElnSemantics", "PLUGIN"]


class ElnSemantics:
    """No-op semantics hooks (profile-neutral)."""

    def prepare(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """No-op."""
        return None

    def enrich_metadata(self, exp_meta: Dict[str, Any], eln: Dict[str, Any]) -> None:
        """No-op."""
        return None

    def post_process(
        self,
        exp_meta: Dict[str, Any],
        eln: Dict[str, Any],
        condition_values: Dict[str, Any],
        condition_combos: List[Dict[str, Any]],
        text_values: Dict[str, Any],
        text_combos: List[Dict[str, Any]],
    ) -> None:
        """Pass the extracted conditions through unchanged."""
        exp_meta["factor_combinations"] = [dict(combo) for combo in condition_combos]

    def apply_combo(
        self,
        combo: Dict[str, Any],
        text: str,
        doc_text: str,
        control_formulations: List[Dict[str, Any]],
        arm_excipients: Optional[List[str]] = None,
    ) -> None:
        """No-op."""
        return None

    def provenance_comments(self, eln: Dict[str, Any]) -> List[Dict[str, str]]:
        """Return the generic ELN provenance comments."""
        return generic_eln_provenance_comments(eln)

    def study_description(
        self,
        eln: Dict[str, Any],
        default: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Return *default* unchanged."""
        return default


PLUGIN = ElnSemantics()
