"""ResearchSpace ELN archive importer (generic mechanism).

Converts a ResearchSpace export into a staging tree the 7-stage batch
pipeline can ingest:

* one payload-only folder per ELN record — ``<staging>/<folder_name>/``
  containing only the *physically present* inline images (never the
  ``doc_*.xml`` record, never the form XML, never attachment records whose
  binaries are absent from the export);
* one **sibling** sidecar — ``<staging>/<folder_name>.eln.json`` — holding
  the record metadata (title, docId, author, dates, folder), the stripped
  prose (``plain_text``), the best-effort condition lines (``conditions[]``),
  every attachment *record* and the list of attachment binaries missing from
  the export.

The sidecar deliberately lives beside the folder, never inside it:
``ISAJsonGenerator._list_folder_contents()`` rglobs the payload folder and
would otherwise treat the sidecar as a data file (plan risk R9).

This module owns only the generic mechanism: archive discovery, payload
materialization, sidecar/index writing and the CLI.  **Domain vocabulary** —
condition mining, folder/study naming and schema ids — is supplied by the
active profile through :class:`~utils.batch.plugin_api.ElnConditions` (loaded
via :class:`utils.config_loader.ProfileLoader`).  With no profile the neutral
implementation from :mod:`utils.batch.eln_defaults` is used.

CLI::

    python -m utils.batch.eln_archive --archive "<export>" --staging <dir> \\
        --index <index.json> [--profile <profile-root>] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from utils.batch.eln_defaults import (
    NEUTRAL_INDEX_SCHEMA,
    NEUTRAL_SIDECAR_SCHEMA,
    neutral_well_conditions,
)

logger = logging.getLogger(__name__)

#: Neutral fallbacks for the sidecar / archive-index schema ids.  A profile
#: plugin overrides them via ``sidecar_schema`` / ``index_schema`` or the
#: profile's ``schemas`` block (see :mod:`utils.batch.plugin_api`).
SIDECAR_SCHEMA = NEUTRAL_SIDECAR_SCHEMA
INDEX_SCHEMA = NEUTRAL_INDEX_SCHEMA

#: ``doc_<slug>-<docId>`` document folder name.
_DOC_FOLDER_RE = re.compile(r"^doc_(?P<slug>.+)-(?P<doc_id>\d+)$")

# Characters that are unsafe in a Windows folder name.
_SLUG_BAD_RE = re.compile(r"[^0-9A-Za-z._-]+")


def slugify(text: str, max_length: int = 70) -> str:
    """Return a filesystem-safe slug for *text*.

    Whitespace and punctuation collapse to ``_``; the result is truncated to
    *max_length* characters (Windows path budget — plan risk R13).
    """
    slug = _SLUG_BAD_RE.sub("_", (text or "").strip())
    slug = re.sub(r"_+", "_", slug).strip("._-")
    return slug[:max_length].rstrip("._-") or "record"


def folder_name_for(doc_id: str, slug: str) -> str:
    """Return the neutral materialized folder name ``<doc_id>_<slug>``."""
    return f"{doc_id}_{slug}"


def study_id_for(doc_id: str) -> str:
    """Return the neutral study id ``study_<doc_id>``."""
    return f"study_{doc_id}"


# ---------------------------------------------------------------------------
# Plugin resolution / adapters
# ---------------------------------------------------------------------------


def _active_profile() -> Any:
    """Return the active :class:`~utils.config_loader.ProfileLoader`."""
    from utils.config_loader import get_profile

    return get_profile()


def _sidecar_schema(eln: Any) -> str:
    """Return the sidecar schema id announced by *eln* (plugin or neutral)."""
    value = getattr(eln, "sidecar_schema", None)
    return str(value) if value else SIDECAR_SCHEMA


def _index_schema(eln: Any) -> str:
    """Return the archive-index schema id announced by *eln*."""
    value = getattr(eln, "index_schema", None)
    return str(value) if value else INDEX_SCHEMA


def _iter_records(parser: Any, root: Path) -> Iterator[Any]:
    """Yield parsed ELN records from *parser* for the archive at *root*.

    Supports both the plugin protocol (``list_records()`` + ``parse()``) and
    the legacy parser shape (``parse_all()`` on a bound parser or a
    ``LabBookXMLParser``/``ElnXMLParser`` class).  Plugins are never required
    to implement ``parse_all``.
    """
    list_records = getattr(parser, "list_records", None)
    parse = getattr(parser, "parse", None)
    if callable(list_records) and callable(parse):
        for record_path in list_records(root):
            try:
                yield parse(record_path)
            except Exception as exc:  # noqa: BLE001 - skip malformed records
                logger.warning("Skipping unparseable record %s: %s", record_path, exc)
        return

    legacy: Any = None
    if callable(getattr(parser, "parse_all", None)):
        legacy = parser
    else:
        factory = getattr(parser, "LabBookXMLParser", None) or getattr(parser, "ElnXMLParser", None)
        if isinstance(factory, type):
            legacy = factory(root)
        elif isinstance(parser, type):
            legacy = parser(root)

    if legacy is None or not callable(getattr(legacy, "parse_all", None)):
        raise ImportError("ELN parser does not implement list_records()/parse() or parse_all()")
    for entry in legacy.parse_all():
        yield entry


def _extract_conditions(eln: Any, record: Any) -> tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Return ``(conditions, dropped)`` mined from *record* by *eln*.

    Prefers the optional ``extract_with_dropped(record)`` hook so a profile's
    dropped-line audit survives; otherwise falls back to ``extract(record)``
    plus the record's own ``conditions_dropped`` list.  A plugin that
    implements neither degrades to the neutral plate-map parser.
    """
    extract_with_dropped = getattr(eln, "extract_with_dropped", None)
    if callable(extract_with_dropped):
        try:
            result = extract_with_dropped(record)
        except Exception as exc:  # noqa: BLE001 - never abort the archive
            logger.warning("ELN condition extraction failed: %s", exc)
        else:
            if isinstance(result, tuple) and len(result) == 2:
                mined, dropped = result
                return list(mined or []), list(dropped or [])

    extract = getattr(eln, "extract", None)
    if callable(extract):
        try:
            mined = extract(record)
        except Exception as exc:  # noqa: BLE001 - never abort the archive
            logger.warning("ELN condition extraction failed: %s", exc)
            mined = []
        dropped = list(getattr(record, "conditions_dropped", None) or [])
        return list(mined or []), dropped

    text = getattr(record, "plain_text", "") or ""
    return neutral_well_conditions(text), []


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ElnDocument:
    """One ELN record (a ``doc_*`` folder) prepared for staging."""

    doc_id: str
    title: str
    slug: str
    author: str
    creation_date: str
    last_modified_date: str
    folder_id: str
    folder_name: str
    plain_text: str
    raw_html: str
    conditions: List[Dict[str, str]] = field(default_factory=list)
    conditions_dropped: List[Dict[str, str]] = field(default_factory=list)
    images: List[Dict[str, Any]] = field(default_factory=list)
    attachment_records: List[Dict[str, Any]] = field(default_factory=list)
    missing_binaries: List[str] = field(default_factory=list)
    source_xml_path: Optional[Path] = None
    source_folder: Optional[Path] = None
    #: The :class:`~utils.batch.plugin_api.ElnConditions` object that mined the
    #: record and owns naming/schema ids (kept out of repr/compare).
    eln: Any = field(default=None, repr=False, compare=False)

    @property
    def study_id(self) -> str:
        """Return the ISA-JSON study id from the active conditions plugin."""
        method = getattr(self.eln, "study_id", None)
        if callable(method):
            return str(method(self.doc_id))
        return study_id_for(self.doc_id)

    @property
    def staging_name(self) -> str:
        """Return the materialized folder name from the conditions plugin."""
        method = getattr(self.eln, "folder_name", None)
        if callable(method):
            return str(method(self.doc_id, self.slug))
        return folder_name_for(self.doc_id, self.slug)

    @property
    def is_empty(self) -> bool:
        """Whether the record carries no narrative, attachments or images."""
        return not (self.plain_text.strip() or self.attachment_records or self.images)

    def sidecar(self) -> Dict[str, Any]:
        """Return the ``.eln.json`` sidecar payload."""
        record_name = self.source_xml_path.name if self.source_xml_path is not None else ""
        return {
            "schema": _sidecar_schema(self.eln),
            "docId": self.doc_id,
            "studyId": self.study_id,
            "title": self.title,
            "slug": self.slug,
            "folder": self.staging_name,
            "author": self.author,
            "creationDate": self.creation_date,
            "lastModifiedDate": self.last_modified_date,
            "folderId": self.folder_id,
            "folderName": self.folder_name,
            "plain_text": self.plain_text,
            "conditions": list(self.conditions),
            "conditions_dropped": list(self.conditions_dropped),
            "images": list(self.images),
            "attachment_records": list(self.attachment_records),
            "missing_binaries": list(self.missing_binaries),
            "record_xml": str(self.source_xml_path) if self.source_xml_path else "",
            "record_name": record_name,
            "status": "empty" if self.is_empty else "ok",
        }


@dataclass
class ElnArchive:
    """A loaded ResearchSpace export."""

    root: Path
    documents: List[ElnDocument] = field(default_factory=list)
    #: The conditions plugin used for this archive (naming/schema ids).
    eln: Any = field(default=None, repr=False, compare=False)

    def by_id(self, doc_id: str) -> Optional[ElnDocument]:
        """Return the document with *doc_id*, or ``None``."""
        for doc in self.documents:
            if doc.doc_id == str(doc_id):
                return doc
        return None

    def inventory(self) -> Dict[str, Any]:
        """Return per-document classification counts for a dry run."""
        total = len(self.documents)
        with_conditions = sum(1 for d in self.documents if d.conditions)
        condition_lines = sum(len(d.conditions) for d in self.documents)
        conditions_dropped = sum(len(d.conditions_dropped) for d in self.documents)
        attachments = sum(len(d.attachment_records) for d in self.documents)
        missing = sum(len(d.missing_binaries) for d in self.documents)
        images_present = sum(1 for d in self.documents for img in d.images if img.get("present"))
        empty = [d.doc_id for d in self.documents if d.is_empty]
        return {
            "total_documents": total,
            "with_conditions": with_conditions,
            "condition_lines": condition_lines,
            "conditions_dropped": conditions_dropped,
            "documents_with_attachments": sum(1 for d in self.documents if d.attachment_records),
            "attachment_records": attachments,
            "attachment_binaries_present": sum(
                1 for d in self.documents for rec in d.attachment_records if rec.get("present")
            ),
            "missing_binaries": missing,
            "images_present": images_present,
            "empty_documents": empty,
        }

    def index(self) -> Dict[str, Any]:
        """Return the frozen archive index (document map + counts)."""
        documents: List[Dict[str, Any]] = []
        for doc in sorted(self.documents, key=lambda d: d.doc_id):
            documents.append(
                {
                    "docId": doc.doc_id,
                    "studyId": doc.study_id,
                    "folder": doc.staging_name,
                    "title": doc.title,
                    "creationDate": doc.creation_date,
                    "lastModifiedDate": doc.last_modified_date,
                    "author": doc.author,
                    "conditions": len(doc.conditions),
                    "conditions_dropped": len(doc.conditions_dropped),
                    "attachments": len(doc.attachment_records),
                    "missing_binaries": list(doc.missing_binaries),
                    "images": [img.get("fileName", "") for img in doc.images],
                    "status": "empty" if doc.is_empty else "ok",
                }
            )
        return {
            "schema": _index_schema(self.eln),
            "archive": str(self.root),
            "generated": datetime.now(timezone.utc).isoformat(),
            "counts": self.inventory(),
            "documents": documents,
        }


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _attachment_record(att: Any, source_folder: Optional[Path]) -> Dict[str, Any]:
    """Convert a parser attachment dataclass to a sidecar record dict.

    ``present`` records whether the attachment binary exists in the export.
    The ledger is authoritative either way: documents whose binary is absent
    (the common ResearchSpace export case) list the file name in
    ``missing_binaries``; present binaries are still not imported as payload
    or ``dataFiles`` (the pilot payload contract is inline images only).
    """
    file_name = getattr(att, "file_name", "")
    present = bool(source_folder and file_name and (source_folder / file_name).is_file())
    return {
        "id": getattr(att, "id", ""),
        "fileName": file_name,
        "name": getattr(att, "display_name", ""),
        "contentType": getattr(att, "content_type", ""),
        "extension": getattr(att, "extension", ""),
        "creationDate": getattr(att, "creation_date", ""),
        "modificationDate": getattr(att, "modification_date", ""),
        "createdBy": getattr(att, "created_by", ""),
        "present": present,
        # Ledger flag: the binary is copied into staging (and later into the
        # study's ``eln/attachments/``) only when present in the export.
        "copied": present,
    }


def _image_record(img: Any, source_folder: Optional[Path]) -> Dict[str, Any]:
    """Convert a parser image dataclass to a sidecar record dict."""
    file_name = getattr(img, "file_name", "")
    present = bool(source_folder and file_name and (source_folder / file_name).is_file())
    return {
        "id": getattr(img, "id", ""),
        "fileName": file_name,
        "name": getattr(img, "display_name", ""),
        "contentType": getattr(img, "content_type", ""),
        "extension": getattr(img, "extension", ""),
        "creationDate": getattr(img, "creation_date", ""),
        "createdBy": getattr(img, "created_by", ""),
        "present": present,
    }


def _slug_from_folder(folder: Optional[Path], doc_id: str, title: str) -> str:
    """Derive the slug from the ``doc_<slug>-<docId>`` folder, else the title."""
    if folder is not None:
        match = _DOC_FOLDER_RE.match(folder.name)
        if match and match.group("doc_id") == str(doc_id):
            return match.group("slug")[:70].rstrip("._-") or "record"
    return slugify(title)


def load_archive(
    archive_root: "str | Path",
    *,
    profile: Any = None,
    parser: Any = None,
    conditions: Any = None,
) -> ElnArchive:
    """Load every ``doc_*.xml`` record from *archive_root*.

    Parsing is delegated to the active profile's
    :class:`~utils.batch.plugin_api.ElnParser` (neutral by default), and all
    condition mining / naming / schema ids to its
    :class:`~utils.batch.plugin_api.ElnConditions`.  *profile*, *parser* and
    *conditions* override the active profile (mostly for tests).

    Raises:
        FileNotFoundError: When *archive_root* is not a directory.
        ImportError: When the parser implements neither the plugin protocol
            nor the legacy ``parse_all()`` shape.
    """
    root = Path(archive_root)
    if not root.is_dir():
        raise FileNotFoundError(f"ELN archive not found: {root}")

    # Freshly unzipped exports often nest the real archive one level down
    # (``<selected>/<export>/manifest.txt`` + ``doc_*``).  Descend only to the
    # single unambiguous candidate; ``find_researchspace_archive_root`` returns
    # ``None`` for anything ambiguous so a caller never converts the wrong root.
    from utils.input_detection import find_researchspace_archive_root

    resolved_root = find_researchspace_archive_root(root)
    if resolved_root is not None and resolved_root != root:
        logger.info("ELN archive root is one level down: %s", resolved_root)
        root = resolved_root

    # Resolve the active profile only for the plugins the caller did not pass
    # in.  The GUI resolves both on the main thread (D2) and must not trigger
    # ``get_profile()`` from the worker thread.
    parser_obj = parser
    conditions_obj = conditions
    if parser_obj is None or conditions_obj is None:
        active = profile if profile is not None else _active_profile()
        if parser_obj is None:
            parser_obj = active.get_eln_parser()
        if conditions_obj is None:
            conditions_obj = active.get_eln_conditions()

    documents: List[ElnDocument] = []
    for entry in _iter_records(parser_obj, root):
        folder = Path(entry.source_folder) if entry.source_folder else None
        doc_id = str(entry.doc_id)
        images = [_image_record(img, folder) for img in entry.images]
        attachments = [_attachment_record(att, folder) for att in entry.attachments]
        missing = [
            record["fileName"]
            for record in attachments
            if record["fileName"] and not (folder and (folder / record["fileName"]).is_file())
        ]
        mined, dropped = _extract_conditions(conditions_obj, entry)
        if dropped:
            logger.warning(
                "ELN %s (%s): %d line(s) could not be decoded: %s",
                doc_id,
                entry.title,
                len(dropped),
                "; ".join(f"{item.get('line', '')} ({item.get('reason', '')})" for item in dropped),
            )
        documents.append(
            ElnDocument(
                doc_id=doc_id,
                title=entry.title,
                slug=_slug_from_folder(folder, doc_id, entry.title),
                author=entry.author,
                creation_date=entry.created,
                last_modified_date=entry.modified,
                folder_id=entry.folder_id,
                folder_name=entry.folder,
                plain_text=entry.plain_text,
                raw_html=entry.raw_html,
                conditions=mined,
                conditions_dropped=dropped,
                images=images,
                attachment_records=attachments,
                missing_binaries=missing,
                source_xml_path=Path(entry.record_path) if entry.record_path else None,
                source_folder=folder,
                eln=conditions_obj,
            )
        )
    documents.sort(key=lambda d: d.doc_id)
    return ElnArchive(root=root, documents=documents, eln=conditions_obj)


# ---------------------------------------------------------------------------
# Materialization
# ---------------------------------------------------------------------------


def materialize(
    archive: ElnArchive,
    staging_dir: "str | Path",
    only: Optional[Sequence[str]] = None,
    include_empty: bool = False,
    dry_run: bool = False,
    progress: Optional[Callable[[int, int], None]] = None,
) -> Dict[str, Any]:
    """Materialize payload folders and sidecars under *staging_dir*.

    Args:
        archive: Loaded archive (see :func:`load_archive`).
        staging_dir: Staging root (created when missing).
        only: Optional doc-id selection; ``None`` = all non-empty documents.
        include_empty: Also materialize documents with no narrative,
            attachments or images.
        dry_run: Compute the plan without touching the filesystem.
        progress: Optional ``progress(done, total)`` callback invoked once per
            selected document (used by the GUI to show
            ``Preparing ELN archive… 12/55``).  Exceptions from the callback
            are swallowed so a UI hiccup can never abort a conversion.

    Returns:
        A JSON-friendly summary: ``counts``, ``folders`` (materialized folder
        names), ``written`` (folder + sidecar paths), ``skipped`` (doc ids with
        the reason) and ``inventory``.
    """
    staging = Path(staging_dir)
    selected: List[ElnDocument] = []
    skipped: List[Dict[str, str]] = []
    wanted = {str(doc_id) for doc_id in (only or [])}

    for doc in archive.documents:
        if wanted and doc.doc_id not in wanted:
            continue
        if doc.is_empty and not include_empty:
            skipped.append({"docId": doc.doc_id, "reason": "empty document"})
            continue
        selected.append(doc)

    if not dry_run:
        staging.mkdir(parents=True, exist_ok=True)

    written: List[Dict[str, Any]] = []
    total = len(selected)
    for index, doc in enumerate(selected, start=1):
        target = staging / doc.staging_name
        payload: List[str] = []
        if not dry_run:
            target.mkdir(parents=True, exist_ok=True)
            for img in doc.images:
                if not img.get("present"):
                    continue
                source = (doc.source_folder or Path(".")) / img["fileName"]
                dest = target / img["fileName"]
                shutil.copy2(source, dest)
                payload.append(img["fileName"])
            # Attachment binaries that ARE present in the export are imported
            # into an ``attachments/`` subfolder of the payload (never the
            # ``doc_*.xml`` record, never the form XML).  The generator then
            # records them as data files and routes them by extension/MIME
            # (xlsx -> fluorescence measurement, pptx -> microscopy gallery,
            # docx -> protocol/documentation).  The 151/151 present binaries in
            # the pilot export are thus no longer discarded.
            att_dir = target / "attachments"
            for record in doc.attachment_records:
                if not record.get("present"):
                    continue
                file_name = record.get("fileName") or ""
                if not file_name:
                    continue
                source = (doc.source_folder or Path(".")) / file_name
                att_dir.mkdir(parents=True, exist_ok=True)
                dest = att_dir / file_name
                shutil.copy2(source, dest)
                payload.append(f"attachments/{file_name}")
            # Authoritative presence (Group-4 defect S1): the ledger is
            # recomputed from the filesystem — archive folder first, then the
            # materialized staging copy — so a stale ``present`` flag can
            # never survive into the sidecar or the study's dataFiles.
            still_missing: List[str] = []
            for record in doc.attachment_records:
                file_name = record.get("fileName") or ""
                if not file_name:
                    continue
                on_archive = bool(doc.source_folder and (doc.source_folder / file_name).is_file())
                in_staging = att_dir.is_dir() and (att_dir / file_name).is_file()
                record["present"] = on_archive or in_staging
                record["copied"] = in_staging
                if not record["present"]:
                    still_missing.append(file_name)
            if still_missing != doc.missing_binaries:
                logger.info(
                    "ELN %s: attachment presence recomputed — %d present, %d missing",
                    doc.doc_id,
                    sum(1 for r in doc.attachment_records if r.get("present")),
                    len(still_missing),
                )
            doc.missing_binaries = still_missing
            sidecar_path = staging / f"{doc.staging_name}.eln.json"
            sidecar_path.write_text(
                json.dumps(doc.sidecar(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        else:
            payload = [img["fileName"] for img in doc.images if img.get("present")]
            payload.extend(
                f"attachments/{record['fileName']}"
                for record in doc.attachment_records
                if record.get("present") and record.get("fileName")
            )
            sidecar_path = staging / f"{doc.staging_name}.eln.json"
        written.append(
            {
                "docId": doc.doc_id,
                "studyId": doc.study_id,
                "folder": str(target),
                "sidecar": str(sidecar_path),
                "payload": payload,
                "conditions": len(doc.conditions),
                "conditions_dropped": len(doc.conditions_dropped),
                "attachments": len(doc.attachment_records),
                "missing_binaries": len(doc.missing_binaries),
            }
        )
        if progress is not None:
            try:
                progress(index, total)
            except Exception:  # noqa: BLE001 - a UI callback must never abort materialization
                pass

    return {
        "schema": _sidecar_schema(archive.eln),
        "staging": str(staging),
        "dry_run": bool(dry_run),
        "counts": archive.inventory(),
        "selected": len(selected),
        "folders": [doc.staging_name for doc in selected],
        "written": written,
        "skipped": skipped,
    }


def write_index(archive: ElnArchive, index_path: "str | Path") -> Path:
    """Write the frozen archive index to *index_path* and return its path."""
    path = Path(index_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(archive.index(), indent=2, ensure_ascii=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for the ELN archive importer."""
    parser = argparse.ArgumentParser(
        prog="python -m utils.batch.eln_archive",
        description=(
            "Materialize a ResearchSpace ELN export into staging payload folders "
            "plus .eln.json sidecars for the 7-stage batch pipeline."
        ),
    )
    parser.add_argument("--archive", required=True, help="ResearchSpace export root")
    parser.add_argument("--staging", required=True, help="Staging output directory")
    parser.add_argument(
        "--index",
        default=None,
        help="Optional path for the frozen ELN document index JSON",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help=(
            "Profile root supplying ELN plugins/schemas (default: the active "
            "profile, or ISA_STEWARD_PROFILE when set; neutral otherwise)."
        ),
    )
    parser.add_argument(
        "--only",
        nargs="+",
        default=None,
        metavar="DOCID",
        help="Materialize only these RSpace docIds",
    )
    parser.add_argument(
        "--include-empty",
        action="store_true",
        help="Also materialize records with no narrative/attachments/images",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report the plan and write the index only; do not copy/write sidecars",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the ELN archive importer CLI.

    Returns:
        Process exit code: 0 on success, 1 on failure.
    """
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    profile_path = args.profile or os.environ.get("ISA_STEWARD_PROFILE")
    if profile_path:
        try:
            from utils.config_loader import set_profile

            set_profile(profile_path)
        except Exception as exc:  # noqa: BLE001 - surface as a CLI error
            print(
                json.dumps({"ok": False, "error": f"cannot load profile: {exc}"}),
                file=sys.stderr,
            )
            return 1

    # Input detection summary at CLI start (and therefore in --dry-run).
    # Written to stderr so the JSON result on stdout stays machine-parseable.
    try:
        from utils.input_detection import detect_input, format_detection

        detection = detect_input(args.archive)
        print(format_detection(detection), file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - detection must never block import
        logger.warning("Input detection failed: %s", exc)

    try:
        archive = load_archive(args.archive)
    except (FileNotFoundError, ImportError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1

    result = materialize(
        archive,
        args.staging,
        only=args.only,
        include_empty=args.include_empty,
        dry_run=args.dry_run,
    )
    if args.index:
        write_index(archive, args.index)
    result["ok"] = True
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    sys.exit(main())
