"""Neutral ELN conditions plugin for the core test fixture.

Built only on :mod:`utils.batch.plugin_api` (plus the standard library): it
does not import any core-private ELN/domain module.  It implements the
generic ``well (index) text`` plate-map convention and neutral naming, so a
test can prove that the core loads and uses a profile-supplied
:class:`~utils.batch.plugin_api.ElnConditions` implementation.
"""

from __future__ import annotations

import re
from typing import Dict, List

from utils.batch.plugin_api import ElnRecord

__all__ = ["ElnConditions", "PLUGIN"]

_WELL = r"[A-Z][ \t]?\d{1,2}"
_FORWARD = re.compile(rf"^\s*(?P<well>{_WELL})\s*\(\s*(?P<index>\d+)\s*\)\s*(?P<text>.+?)\s*$")
_REVERSE = re.compile(rf"^\s*(?P<index>\d+)\s*\(\s*(?P<well>{_WELL})\s*\)\s*(?P<text>.+?)\s*$")


class ElnConditions:
    """Generic plate-map conditions + neutral naming and schema ids."""

    sidecar_schema = "isa-steward-test/eln-document/1"
    index_schema = "isa-steward-test/eln-document-index/1"

    def folder_name(self, doc_id: str, slug: str) -> str:
        """Return the materialized folder name ``ELN<docId>_<slug>``."""
        return f"ELN{doc_id}_{slug}"

    def study_id(self, doc_id: str) -> str:
        """Return the deterministic study id ``study_ELN<docId>``."""
        return f"study_ELN{doc_id}"

    def extract(self, record: ElnRecord) -> List[Dict[str, str]]:
        """Return the generic ``well (index) text`` conditions of *record*."""
        text = record.plain_text or ""
        conditions: List[Dict[str, str]] = []
        seen = set()
        for line in text.splitlines():
            match = _FORWARD.match(line) or _REVERSE.match(line)
            if not match:
                continue
            well = re.sub(r"[ \t]+", "", match.group("well"))
            if well in seen:
                continue
            seen.add(well)
            conditions.append(
                {
                    "label": f"{well} ({match.group('index')})",
                    "text": match.group("text").strip(),
                    "well": well,
                    "index": match.group("index"),
                }
            )
        return conditions


PLUGIN = ElnConditions()
