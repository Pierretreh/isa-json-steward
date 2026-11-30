"""Neutral profile shim re-exporting the generic core ELN XML parser.

The core archive loader resolves a profile's ``lab_book_xml_parser`` module
by path; the neutral fixture profile ships this thin shim (the same pattern
a real profile uses) so the loader runs hermetically without any external
profile directory.  All parsing logic lives in :mod:`utils.batch.eln_parser`.
"""

from utils.batch.eln_parser import (  # noqa: F401
    ElnXMLParser,
    LabBookAttachment,
    LabBookEntry,
    LabBookImage,
    LabBookXMLParser,
    classify_file_type,
    strip_html,
)

__all__ = [
    "ElnXMLParser",
    "LabBookAttachment",
    "LabBookEntry",
    "LabBookImage",
    "LabBookXMLParser",
    "classify_file_type",
    "strip_html",
]
