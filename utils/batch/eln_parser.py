"""Generic ResearchSpace archival-document (``doc_*.xml``) parser.

This module is the **core**, domain-agnostic implementation.  It used to live
in the external profile as ``scripts/lab_book_xml_parser.py``; that script is
now a thin shim re-exporting this module so existing imports/tests keep
working (plan section 5.3).

Each ResearchSpace lab-book folder contains:

* ``doc_*.xml``        - the archival document (structured XML with HTML content)
* ``doc_*_form.xml``   - form metadata (skipped by this parser)
* embedded images      - PNG/JPG files referenced in ``<imageList>``
* file attachments     - XLSX/PPTX files referenced in ``<attachList>``

The XML structure (root element ``<archivalDocument docId="...">``)::

    <archivalDocument docId="24105">
      <name>...</name>
      <createdBy>...</createdBy>
      <creationDate>2025-11-05T16:22:42Z</creationDate>
      <lastModifiedDate>2026-01-07T12:32:03.473Z</lastModifiedDate>
      <listFields>
        <field id="1245501">
          <fieldName>Data</fieldName>
          <fieldType>TEXT</fieldType>
          <fieldData><p>...HTML content...</p></fieldData>
          <imageList><image-Info id="...">...</image-Info></imageList>
          <attachList><attach-info id="...">...</attach-info></attachList>
        </field>
      </listFields>
    </archivalDocument>

Public API (kept stable for backward compatibility):

* :class:`ElnXMLParser` - directory-level parser (``list_records``/``parse``
  and the legacy ``list_entries``/``parse_entry``/``parse_all``)
* :class:`LabBookEntry` - legacy-named :class:`~utils.batch.plugin_api.ElnRecord`
  subclass with a keyword-compatible constructor
* :class:`LabBookImage`, :class:`LabBookAttachment` - aliases of the generic
  record classes
* :func:`strip_html` - HTML -> plain text helper
* :func:`classify_file_type` - extension -> image/data/report classifier

CLI::

    python -m utils.batch.eln_parser [lab_book_dir] [-v]
"""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional

from utils.batch.plugin_api import ElnAttachment, ElnImage, ElnRecord

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# File type classification
# ---------------------------------------------------------------------------

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif"}
DATA_EXTENSIONS = {"xlsx", "xls", "csv", "ods"}


def classify_file_type(extension: str) -> str:
    """Classify a file extension into an internal file type category.

    Args:
        extension: File extension (with or without leading dot).

    Returns:
        One of ``"image"``, ``"data"``, ``"report"``.
    """
    ext = (extension or "").lower().lstrip(".")
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in DATA_EXTENSIONS:
        return "data"
    return "report"


# ---------------------------------------------------------------------------
# HTML -> plain text
# ---------------------------------------------------------------------------

_BLOCK_TAG_RE = re.compile(
    r"<\s*/?\s*(?:p|div|ul|ol|li|table|thead|tbody|tr|td|th|h[1-6]|pre|blockquote)[^>]*>",
    re.IGNORECASE,
)
_BR_TAG_RE = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def strip_html(html_text: str) -> str:
    """Strip HTML tags from a string, decode entities, normalize whitespace.

    Block-level tags and ``<br>`` are converted to newlines so that the
    resulting plain text keeps its line structure (useful for line-based
    experiment extraction).

    Args:
        html_text: HTML string (may contain entities such as ``&nbsp;``).

    Returns:
        Plain text with one line per paragraph/cell.
    """
    if not html_text:
        return ""
    text = _BR_TAG_RE.sub("\n", html_text)
    text = _BLOCK_TAG_RE.sub("\n", text)
    text = _ANY_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


# ---------------------------------------------------------------------------
# Compatibility record classes
# ---------------------------------------------------------------------------

#: Image record under its historical archival-parser name.
LabBookImage = ElnImage
#: Attachment record under its historical archival-parser name.
LabBookAttachment = ElnAttachment


class LabBookEntry(ElnRecord):
    """Backward-compatible :class:`ElnRecord` with legacy keyword names.

    The generic parser returns this subclass so ``isinstance(entry,
    LabBookEntry)`` stays true (legacy tests relied on it) while every
    consumer can type against :class:`~utils.batch.plugin_api.ElnRecord`.
    Both the historical (``name``/``created_by``/…) and the contract
    (``title``/``author``/…) keywords are accepted.
    """

    def __init__(
        self,
        doc_id: str = "",
        name: str = "",
        created_by: str = "",
        creation_date: str = "",
        last_modified_date: str = "",
        folder_id: str = "",
        folder_name: str = "",
        raw_html: str = "",
        plain_text: str = "",
        images: Optional[List[ElnImage]] = None,
        attachments: Optional[List[ElnAttachment]] = None,
        source_xml_path: Optional[Path] = None,
        source_folder: Optional[Path] = None,
        *,
        title: str = "",
        author: str = "",
        created: str = "",
        modified: str = "",
        folder: str = "",
        record_path: Optional[Path] = None,
        slug: str = "",
        conditions: Optional[List[dict]] = None,
        conditions_dropped: Optional[List[dict]] = None,
    ) -> None:
        super().__init__(
            doc_id=doc_id,
            title=title or name,
            author=author or created_by,
            created=created or creation_date,
            modified=modified or last_modified_date,
            folder=folder or folder_name,
            folder_id=folder_id,
            record_path=record_path if record_path is not None else source_xml_path,
            source_folder=source_folder,
            raw_html=raw_html,
            plain_text=plain_text,
            slug=slug,
            images=list(images or []),
            attachments=list(attachments or []),
            conditions=list(conditions or []),
            conditions_dropped=list(conditions_dropped or []),
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"LabBookEntry(doc_id={self.doc_id!r}, title={self.title!r})"


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def _el_text(parent: ET.Element, tag: str) -> str:
    """Return stripped text of the first child element with ``tag``, or ''."""
    el = parent.find(tag)
    if el is None or el.text is None:
        return ""
    return el.text.strip()


class ElnXMLParser:
    """Parse ``doc_*.xml`` archival documents from a ResearchSpace export."""

    def __init__(self, lab_book_dir: Optional[Path] = None):
        self.lab_book_dir = Path(lab_book_dir) if lab_book_dir is not None else None

    # -- record discovery ------------------------------------------------

    def list_records(self, archive_root: Path) -> List[Path]:
        """Find all ``doc_*.xml`` files under *archive_root*.

        One level of ``doc_*`` folders is scanned; ``*_form.xml`` files are
        excluded.  Returns a sorted list of XML paths (empty when the
        directory is missing or unreadable).
        """
        root = Path(archive_root)
        if not root.exists():
            logger.warning("Archive directory does not exist: %s", root)
            return []

        records: List[Path] = []
        try:
            for folder in sorted(root.iterdir()):
                if not folder.is_dir():
                    continue
                for xml_file in sorted(folder.glob("*.xml")):
                    if xml_file.name.endswith("_form.xml"):
                        continue
                    records.append(xml_file)
        except OSError as exc:
            logger.error("Cannot scan archive directory: %s", exc)
            return []
        return records

    def list_entries(self) -> List[Path]:
        """Legacy alias of :meth:`list_records` bound to the constructor dir."""
        if self.lab_book_dir is None:
            return []
        return self.list_records(self.lab_book_dir)

    # -- parsing ---------------------------------------------------------

    def parse(self, record_path: Path) -> ElnRecord:
        """Parse a single ``doc_*.xml`` file into an :class:`ElnRecord`.

        Raises:
            xml.etree.ElementTree.ParseError: If the XML is malformed.
        """
        xml_path = Path(record_path)
        tree = ET.parse(xml_path)
        root = tree.getroot()

        doc_id = root.get("docId", "") or _el_text(root, "docId")
        name = _el_text(root, "name")
        created_by = _el_text(root, "createdBy")
        creation_date = _el_text(root, "creationDate")
        last_modified_date = _el_text(root, "lastModifiedDate")
        folder_id = _el_text(root, "folderId")
        folder_name = _el_text(root, "folderName")

        html_parts: List[str] = []
        images: List[ElnImage] = []
        attachments: List[ElnAttachment] = []

        for field_el in root.iter("field"):
            field_data_el = field_el.find("fieldData")
            if field_data_el is not None and field_data_el.text:
                html_parts.append(field_data_el.text)

            for img_el in field_el.iter("image-Info"):
                images.append(
                    ElnImage(
                        id=img_el.get("id", ""),
                        file_name=_el_text(img_el, "fileName"),
                        display_name=_el_text(img_el, "name"),
                        content_type=_el_text(img_el, "contentType"),
                        extension=_el_text(img_el, "extension"),
                        creation_date=_el_text(img_el, "creationDate"),
                        modification_date=_el_text(img_el, "modificationDate"),
                        created_by=_el_text(img_el, "createdBy"),
                    )
                )

            for att_el in field_el.iter("attach-info"):
                attachments.append(
                    ElnAttachment(
                        id=att_el.get("id", ""),
                        file_name=_el_text(att_el, "fileName"),
                        display_name=_el_text(att_el, "name"),
                        content_type=_el_text(att_el, "contentType"),
                        extension=_el_text(att_el, "extension"),
                        creation_date=_el_text(att_el, "creationDate"),
                        modification_date=_el_text(att_el, "modificationDate"),
                        created_by=_el_text(att_el, "createdBy"),
                    )
                )

        raw_html = "\n".join(html_parts)
        return LabBookEntry(
            doc_id=doc_id,
            title=name,
            author=created_by,
            created=creation_date,
            modified=last_modified_date,
            folder=folder_name,
            folder_id=folder_id,
            record_path=xml_path,
            source_folder=xml_path.parent,
            raw_html=raw_html,
            plain_text=strip_html(raw_html),
            images=images,
            attachments=attachments,
        )

    def parse_entry(self, xml_path: Path) -> ElnRecord:
        """Legacy alias of :meth:`parse`."""
        return self.parse(xml_path)

    def parse_all(self) -> List[ElnRecord]:
        """Parse every entry under the constructor directory.

        Malformed files are skipped with a WARNING.
        """
        entries: List[ElnRecord] = []
        for xml_path in self.list_entries():
            try:
                entries.append(self.parse(xml_path))
            except (ET.ParseError, OSError) as exc:
                logger.warning("Skipping unparseable record %s: %s", xml_path, exc)
        return entries


#: Historical parser class name.
LabBookXMLParser = ElnXMLParser


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> None:
    """Inspect ResearchSpace ``doc_*.xml`` records from the command line."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Inspect ResearchSpace archival documents (doc_*.xml)."
    )
    parser.add_argument(
        "lab_book_dir",
        nargs="?",
        default=".",
        help="Path to the directory holding the doc_* record folders (default: cwd).",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    xml_parser = ElnXMLParser(Path(args.lab_book_dir))
    entries = xml_parser.parse_all()

    print("=" * 70)
    print(f"ELN records: {len(entries)}  (from {args.lab_book_dir})")
    print("=" * 70)
    for entry in entries:
        print(f"\n  doc {entry.doc_id}: {entry.title}")
        print(f"    Author: {entry.author}")
        print(f"    Created: {entry.created}  Modified: {entry.modified}")
        print(f"    Text: {len(entry.plain_text)} chars")
        for img in entry.images:
            print(f"    Image: {img.file_name} ({img.extension})")
        for att in entry.attachments:
            print(f"    Attachment: {att.file_name} ({att.extension})")


if __name__ == "__main__":
    main()
