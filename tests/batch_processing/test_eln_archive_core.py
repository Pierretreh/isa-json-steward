"""Core (neutral) tests for the ResearchSpace ELN archive importer.

Generic load / materialize / sidecar / index / naming behaviour against the
committed synthetic neutral archive fixture and the neutral fixture profile.
No external profile directory and no real dataset is read.
"""

import json

import pytest

from utils.batch.eln_archive import load_archive, materialize, slugify, write_index
from utils.config_loader import get_profile

pytestmark = pytest.mark.unit


@pytest.fixture
def archive(neutral_profile, neutral_archive):
    """The loaded neutral archive fixture."""
    return load_archive(neutral_archive)


class TestLoadArchive:
    def test_all_records_are_loaded(self, archive):
        assert [doc.doc_id for doc in archive.documents] == ["2001", "2002", "2003"]

    def test_record_metadata(self, archive):
        doc = archive.by_id("2001")
        assert doc is not None
        assert doc.title == "Measurement run"
        assert doc.author == "analyst@example.org"
        assert doc.creation_date == "2026-02-01T09:00:00Z"
        assert doc.folder_name == "Neutral ELN notebook"

    def test_plate_map_conditions_are_extracted(self, archive):
        doc = archive.by_id("2001")
        assert [condition["label"] for condition in doc.conditions] == ["A1 (1)", "B1 (2)"]
        assert doc.conditions[0]["well"] == "A1"
        assert "CompoundA 10 uM" in doc.conditions[0]["text"]

    def test_attachment_presence_and_missing_binaries(self, archive):
        doc = archive.by_id("2001")
        by_name = {record["fileName"]: record for record in doc.attachment_records}
        assert by_name["analysis.xlsx"]["present"] is True
        assert by_name["missing.pptx"]["present"] is False
        assert doc.missing_binaries == ["missing.pptx"]

    def test_inventory_counts(self, archive):
        inventory = archive.inventory()
        assert inventory["total_documents"] == 3
        assert inventory["condition_lines"] == 4
        assert inventory["attachment_records"] == 3
        assert inventory["images_present"] == 1


class TestMaterialize:
    def test_folders_and_sidecars_are_written(self, archive, tmp_path):
        staging = tmp_path / "staging"
        summary = materialize(archive, staging)
        assert summary["selected"] == 3
        for doc in archive.documents:
            assert (staging / doc.staging_name).is_dir()
            assert (staging / f"{doc.staging_name}.eln.json").is_file()

    def test_payload_binaries_are_copied_and_missing_recorded(self, archive, tmp_path):
        staging = tmp_path / "staging"
        materialize(archive, staging)
        doc = archive.by_id("2001")
        folder = staging / doc.staging_name
        assert (folder / "PastedImage_1.png").is_file()
        assert (folder / "attachments" / "analysis.xlsx").is_file()
        assert not (folder / "attachments" / "missing.pptx").exists()

        sidecar = json.loads((staging / f"{doc.staging_name}.eln.json").read_text(encoding="utf-8"))
        assert sidecar["docId"] == "2001"
        assert sidecar["title"] == "Measurement run"
        assert sidecar["missing_binaries"] == ["missing.pptx"]
        assert len(sidecar["conditions"]) == 2
        assert sidecar["schema"]

    def test_dry_run_does_not_touch_the_filesystem(self, archive, tmp_path):
        staging = tmp_path / "dry"
        summary = materialize(archive, staging, dry_run=True)
        assert summary["dry_run"] is True
        assert not staging.exists()

    def test_only_selection_filters_documents(self, archive, tmp_path):
        staging = tmp_path / "partial"
        summary = materialize(archive, staging, only=["2003"])
        assert summary["selected"] == 1
        assert [item["docId"] for item in summary["written"]] == ["2003"]


class TestIndex:
    def test_index_is_written_with_all_documents(self, archive, tmp_path):
        index_path = write_index(archive, tmp_path / "index.json")
        assert index_path.is_file()
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        assert payload["schema"]
        assert payload["counts"]["total_documents"] == 3
        assert [document["docId"] for document in payload["documents"]] == [
            "2001",
            "2002",
            "2003",
        ]
        assert payload["documents"][0]["conditions"] == 2


class TestNamingHooks:
    def test_neutral_plugin_supplies_naming_and_schemas(self, neutral_profile):
        conditions = get_profile().get_eln_conditions()
        assert conditions.folder_name("2001", "Measurement-run") == ("ELN2001_Measurement-run")
        assert conditions.study_id("2001") == "study_ELN2001"
        assert conditions.sidecar_schema == "isa-steward-test/eln-document/1"
        assert conditions.index_schema == "isa-steward-test/eln-document-index/1"

    def test_profile_schema_ids_are_available(self, neutral_profile):
        assert get_profile().get_schema("eln_document") == ("isa-steward-test/eln-document/1")
        assert get_profile().get_schema("eln_attachment_ledger") == (
            "isa-steward-test/eln-attachment-ledger/1"
        )


class TestSlugify:
    def test_slugify_replaces_unsafe_chars(self):
        assert slugify("Measurement run + layout (test)!") == ("Measurement_run_layout_test")

    def test_slugify_never_empty(self):
        assert slugify("***") == "record"
