"""
Tests for the generic ResearchSpace parser in ``utils.batch.eln_parser``.

Hermetic: synthetic XML only, no external profile, no source data.  The
legacy profile-script tests (``tests/test_lab_book_xml_parser.py``) still
exercise the profile shim; this module covers the core implementation and
the :class:`~utils.batch.plugin_api.ElnRecord` contract directly.
"""

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from utils.batch.eln_parser import (
    DATA_EXTENSIONS,
    IMAGE_EXTENSIONS,
    ElnXMLParser,
    LabBookAttachment,
    LabBookEntry,
    LabBookImage,
    LabBookXMLParser,
    classify_file_type,
    strip_html,
)
from utils.batch.plugin_api import ElnAttachment, ElnImage, ElnRecord

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

SAMPLE_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<archivalDocument docId="10001">\n'
    "  <name>Generic example record</name>\n"
    "  <type>NORMAL</type>\n"
    "  <createdBy>author@example.org</createdBy>\n"
    "  <creationDate>2025-01-02T03:04:05Z</creationDate>\n"
    "  <lastModifiedDate>2025-02-03T04:05:06Z</lastModifiedDate>\n"
    "  <folderId>7</folderId>\n"
    "  <folderName>Example folder</folderName>\n"
    "  <listFields>\n"
    '    <field id="100">\n'
    "      <fieldName>Data</fieldName>\n"
    "      <fieldType>TEXT</fieldType>\n"
    "      <fieldData><![CDATA[<p>First paragraph</p>"
    "<p>A4 (1) 10 uM condition A<br>A5 (2) 5 uM condition B</p>]]></fieldData>\n"
    "      <imageList>\n"
    '        <image-Info id="1">\n'
    "          <fileName>image_one.png</fileName>\n"
    "          <name>Example image</name>\n"
    "          <contentType>image/png</contentType>\n"
    "          <extension>png</extension>\n"
    "          <creationDate>2025-01-02T03:04:05Z</creationDate>\n"
    "          <modificationDate>2025-01-02T03:04:05Z</modificationDate>\n"
    "          <createdBy>author@example.org</createdBy>\n"
    "        </image-Info>\n"
    "      </imageList>\n"
    "      <attachList>\n"
    '        <attach-info id="2">\n'
    "          <fileName>data_one.xlsx</fileName>\n"
    "          <name>Example attachment</name>\n"
    "          <contentType>application/vnd.openxmlformats-officedocument"
    ".spreadsheetml.sheet</contentType>\n"
    "          <extension>xlsx</extension>\n"
    "          <creationDate>2025-01-02T03:04:05Z</creationDate>\n"
    "          <modificationDate>2025-01-02T03:04:05Z</modificationDate>\n"
    "          <createdBy>author@example.org</createdBy>\n"
    "        </attach-info>\n"
    "      </attachList>\n"
    "    </field>\n"
    "  </listFields>\n"
    "</archivalDocument>\n"
)

FORM_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<form id="7"><code>doc_example_form</code><type>NORMAL</type></form>\n'
)


@pytest.fixture
def archive_dir(tmp_path: Path) -> Path:
    """Create a minimal archive with one record folder."""
    entry_dir = tmp_path / "doc_Generic-example-record-10001"
    entry_dir.mkdir()
    (entry_dir / "doc_Generic-example-record-10001.xml").write_text(SAMPLE_XML, encoding="utf-8")
    (entry_dir / "doc_Generic-example-record-10001_form.xml").write_text(FORM_XML, encoding="utf-8")
    (entry_dir / "image_one.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (entry_dir / "data_one.xlsx").write_bytes(b"PK\x03\x04")
    return tmp_path


# ---------------------------------------------------------------------------
# classify_file_type / strip_html
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestClassifyFileType:
    def test_image_extensions(self):
        for ext in (".png", "jpg", "TIFF", "gif"):
            assert classify_file_type(ext) == "image"

    def test_data_extensions(self):
        for ext in (".xlsx", "xls", "csv", "ods"):
            assert classify_file_type(ext) == "data"

    def test_other_is_report(self):
        for ext in ("", ".pptx", ".docx", ".unknown"):
            assert classify_file_type(ext) == "report"

    def test_extension_sets_are_exposed(self):
        assert "png" in IMAGE_EXTENSIONS
        assert "xlsx" in DATA_EXTENSIONS


@pytest.mark.unit
class TestStripHtml:
    def test_none_and_empty(self):
        assert strip_html(None) == ""
        assert strip_html("") == ""

    def test_br_and_block_tags_become_newlines(self):
        text = strip_html("<p>one</p><p>two<br>three</p>")
        assert text.splitlines() == ["one", "two", "three"]

    def test_entities_and_nbsp_decoded(self):
        text = strip_html("a&nbsp;b & c")
        assert text == "a b & c"

    def test_nested_tags_removed(self):
        text = strip_html("<p><strong>bold</strong> text</p>")
        assert "<" not in text
        assert "bold" in text and "text" in text

    def test_plain_text_passthrough(self):
        assert strip_html("plain words") == "plain words"


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestElnXMLParser:
    def test_list_records_excludes_form_xml(self, archive_dir: Path):
        parser = ElnXMLParser(archive_dir)
        records = parser.list_records(archive_dir)
        assert len(records) == 1
        assert records[0].name.endswith(".xml")
        assert not records[0].name.endswith("_form.xml")

    def test_list_records_missing_dir(self, tmp_path: Path):
        parser = ElnXMLParser()
        assert parser.list_records(tmp_path / "missing") == []

    def test_parse_metadata(self, archive_dir: Path):
        parser = ElnXMLParser(archive_dir)
        record = parser.parse(parser.list_records(archive_dir)[0])
        assert isinstance(record, ElnRecord)
        assert isinstance(record, LabBookEntry)
        assert record.doc_id == "10001"
        assert record.title == "Generic example record"
        assert record.author == "author@example.org"
        assert record.created == "2025-01-02T03:04:05Z"
        assert record.modified == "2025-02-03T04:05:06Z"
        assert record.folder_id == "7"
        assert record.folder == "Example folder"

    def test_parse_html_and_plain_text(self, archive_dir: Path):
        parser = ElnXMLParser(archive_dir)
        record = parser.parse(parser.list_records(archive_dir)[0])
        assert "First paragraph" in record.raw_html
        assert "<p>" not in record.plain_text
        assert "A4 (1) 10 uM condition A" in record.plain_text
        assert "A5 (2) 5 uM condition B" in record.plain_text

    def test_parse_images_and_attachments(self, archive_dir: Path):
        parser = ElnXMLParser(archive_dir)
        record = parser.parse(parser.list_records(archive_dir)[0])
        assert len(record.images) == 1
        image = record.images[0]
        assert isinstance(image, ElnImage)
        assert isinstance(image, LabBookImage)
        assert image.file_name == "image_one.png"
        assert image.display_name == "Example image"
        assert image.extension == "png"

        assert len(record.attachments) == 1
        attachment = record.attachments[0]
        assert isinstance(attachment, ElnAttachment)
        assert isinstance(attachment, LabBookAttachment)
        assert attachment.file_name == "data_one.xlsx"
        assert attachment.display_name == "Example attachment"

    def test_parse_source_paths(self, archive_dir: Path):
        parser = ElnXMLParser(archive_dir)
        record = parser.parse(parser.list_records(archive_dir)[0])
        assert record.record_path is not None and record.record_path.exists()
        assert record.source_folder is not None and record.source_folder.exists()
        assert record.source_xml_path == record.record_path

    def test_parse_all_and_malformed_skip(self, archive_dir: Path):
        bad_dir = archive_dir / "doc_Bad-record-99999"
        bad_dir.mkdir()
        (bad_dir / "doc_Bad-record-99999.xml").write_text("not xml", encoding="utf-8")

        parser = LabBookXMLParser(archive_dir)
        entries = parser.parse_all()
        assert len(entries) == 1
        assert entries[0].doc_id == "10001"

    def test_malformed_xml_raises_from_parse(self, archive_dir: Path):
        bad = archive_dir / "bad.xml"
        bad.write_text("<archivalDocument", encoding="utf-8")
        parser = ElnXMLParser(archive_dir)
        with pytest.raises(ET.ParseError):
            parser.parse(bad)


# ---------------------------------------------------------------------------
# Record contract / backward compatibility
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestElnRecordContract:
    def test_contract_field_names(self):
        record = ElnRecord(doc_id="1", title="T", author="A", created="c", modified="m")
        assert record.title == "T"
        assert record.author == "A"
        assert record.created == "c"
        assert record.modified == "m"

    def test_legacy_aliases_round_trip(self):
        record = ElnRecord(doc_id="1")
        record.name = "Title via legacy"
        record.created_by = "author"
        record.creation_date = "2025-01-01"
        record.last_modified_date = "2025-02-01"
        record.folder_name = "Folder"
        record.source_xml_path = Path("x.xml")

        assert record.title == "Title via legacy"
        assert record.author == "author"
        assert record.created == "2025-01-01"
        assert record.modified == "2025-02-01"
        assert record.folder == "Folder"
        assert record.record_path == Path("x.xml")

    def test_legacy_constructor_keywords(self):
        entry = LabBookEntry(
            doc_id="123",
            name="Legacy title",
            created_by="legacy author",
            creation_date="2025-01-01",
            last_modified_date="2025-01-02",
            folder_id="9",
            folder_name="Legacy folder",
            raw_html="<p>x</p>",
            plain_text="x",
        )
        assert entry.title == "Legacy title"
        assert entry.author == "legacy author"
        assert entry.folder == "Legacy folder"
        assert entry.images == []
        assert entry.attachments == []
        assert entry.record_path is None

    def test_is_empty(self):
        assert ElnRecord().is_empty is True
        assert ElnRecord(plain_text="text").is_empty is False
        assert ElnRecord(images=[ElnImage(file_name="a.png")]).is_empty is False
