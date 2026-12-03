"""Unit tests for the GUI-independent ELN preparation helper.

Covers the one-step ELN flow's core contract with the committed neutral
fixtures: materialization, sidecars/index, archive immutability, empty-record
filtering, nested archive roots, collision-safe staging and clear errors.
"""

import json
import shutil
from pathlib import Path

import pytest

from gui.eln_import import (
    ElnImportError,
    default_staging_path,
    prepare_eln_archive,
    resolve_eln_plugins,
    staged_folder_names,
)

pytestmark = pytest.mark.unit


def _eln_doc_xml(doc_id, attachments=(), images=(), field_text="<p>text</p>"):
    """Build a minimal ``archivalDocument`` XML record."""
    parts = [
        f'<archivalDocument docId="{doc_id}">',
        f"<name>Doc {doc_id}</name>",
        "<listFields>",
        '<field id="1">',
        "<fieldName>Data</fieldName>",
        "<fieldType>TEXT</fieldType>",
    ]
    if field_text is not None:
        parts.append(f"<fieldData><![CDATA[{field_text}]]></fieldData>")
    if images:
        parts.append("<imageList>")
        for index, name in enumerate(images):
            parts.append(f'<image-Info id="i{index}"><fileName>{name}</fileName></image-Info>')
        parts.append("</imageList>")
    if attachments:
        parts.append("<attachList>")
        for index, name in enumerate(attachments):
            parts.append(f'<attach-info id="a{index}"><fileName>{name}</fileName></attach-info>')
        parts.append("</attachList>")
    parts += ["</field>", "</listFields>", "</archivalDocument>"]
    return "".join(parts)


def _make_archive_with_empty(root):
    """One content record plus one empty record (manifest marks the archive)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.txt").write_text("archiveSource:ResearchSpace\n", encoding="utf-8")

    content = root / "doc_Content-1001"
    content.mkdir()
    (content / "doc_Content-1001.xml").write_text(
        _eln_doc_xml("1001", attachments=["data.csv"]), encoding="utf-8"
    )
    (content / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    empty = root / "doc_Empty-1002"
    empty.mkdir()
    (empty / "doc_Empty-1002.xml").write_text(
        _eln_doc_xml("1002", field_text=None), encoding="utf-8"
    )
    return root


def _archive_snapshot(root):
    """Size + mtime fingerprint of every entry below *root* (write detector)."""
    return {
        path.relative_to(root).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in root.rglob("*")
    }


class TestPrepareNeutralArchive:
    def test_materializes_folders_sidecars_and_index(
        self, neutral_profile, neutral_archive, tmp_path
    ):
        staging = tmp_path / "staging"

        result = prepare_eln_archive(neutral_archive, staging_path=staging)

        assert result["already_staged"] is False
        assert result["folders"] == [
            "ELN2001_Measurement-run",
            "ELN2002_Documentation-note",
            "ELN2003_Series-run",
        ]
        assert Path(result["staging_root"]) == staging
        assert result["counts"]["total_documents"] == 3
        for folder in result["folders"]:
            assert (staging / folder).is_dir()
            assert (staging / f"{folder}.eln.json").is_file()
        index_path = Path(result["index_path"])
        assert index_path.is_file()
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        assert [doc["docId"] for doc in payload["documents"]] == ["2001", "2002", "2003"]
        assert staged_folder_names(staging) == result["folders"]

    def test_never_writes_inside_the_selected_archive(
        self, neutral_profile, neutral_archive, tmp_path
    ):
        before = _archive_snapshot(neutral_archive)

        prepare_eln_archive(neutral_archive, staging_path=tmp_path / "staging")

        assert _archive_snapshot(neutral_archive) == before

    def test_progress_callback_reaches_the_final_document(
        self, neutral_profile, neutral_archive, tmp_path
    ):
        events = []

        prepare_eln_archive(
            neutral_archive,
            staging_path=tmp_path / "staging",
            progress=lambda done, total: events.append((done, total)),
        )

        assert events
        assert events[-1] == (3, 3)

    def test_existing_non_empty_staging_is_suffixed_not_overwritten(
        self, neutral_profile, neutral_archive, tmp_path
    ):
        target = tmp_path / "staging"
        target.mkdir()
        keep = target / "keep.txt"
        keep.write_text("do not delete", encoding="utf-8")

        result = prepare_eln_archive(neutral_archive, staging_path=target)

        assert Path(result["staging_root"]) != target
        assert Path(result["staging_root"]).name == "staging-2"
        assert keep.read_text(encoding="utf-8") == "do not delete"
        assert any("not overwritten" in note for note in result["staging_notes"])

    def test_staging_inside_archive_is_rejected(self, neutral_profile, neutral_archive):
        before = _archive_snapshot(neutral_archive)

        with pytest.raises(ElnImportError, match="outside the selected archive"):
            prepare_eln_archive(neutral_archive, staging_path=neutral_archive / "staging")

        assert _archive_snapshot(neutral_archive) == before


class TestEmptyRecords:
    def test_empty_records_are_skipped_by_default(self, neutral_profile, tmp_path):
        archive = _make_archive_with_empty(tmp_path / "archive")

        result = prepare_eln_archive(archive, staging_path=tmp_path / "staging")

        assert result["folders"] == ["ELN1001_Content"]
        assert [item["docId"] for item in result["skipped"]] == ["1002"]

    def test_include_empty_materializes_them(self, neutral_profile, tmp_path):
        archive = _make_archive_with_empty(tmp_path / "archive")

        result = prepare_eln_archive(
            archive,
            staging_path=tmp_path / "staging",
            include_empty=True,
        )

        assert sorted(result["folders"]) == ["ELN1001_Content", "ELN1002_Empty"]
        assert result["skipped"] == []


class TestNestedArchiveRoot:
    def test_descends_to_the_single_nested_export(self, neutral_profile, neutral_archive, tmp_path):
        selected = tmp_path / "downloaded"
        nested = selected / "export"
        shutil.copytree(neutral_archive, nested)

        result = prepare_eln_archive(selected, staging_path=tmp_path / "staging")

        assert Path(result["archive_root"]) == nested
        assert Path(result["selected_root"]) == selected
        assert result["folders"]
        assert any("nested one level down" in warning for warning in result["warnings"])

    def test_ambiguous_nesting_is_not_guessed(self, neutral_profile, tmp_path):
        selected = tmp_path / "downloaded"
        selected.mkdir()
        for name in ("export-a", "export-b"):
            root = selected / name
            _make_archive_with_empty(root)

        with pytest.raises(ElnImportError, match="not a ResearchSpace ELN archive"):
            prepare_eln_archive(selected, staging_path=tmp_path / "staging")


class TestAlreadyStagedSelection:
    def test_materialized_staging_is_converted_directly(
        self, neutral_profile, neutral_archive, tmp_path
    ):
        staged = prepare_eln_archive(neutral_archive, staging_path=tmp_path / "staging")

        result = prepare_eln_archive(staged["staging_root"])

        assert result["already_staged"] is True
        assert result["staging_root"] == staged["staging_root"]
        assert result["folders"] == staged["folders"]
        assert result["index_path"] is None


class TestClearErrors:
    def test_archive_without_records_reports_the_root(self, neutral_profile, tmp_path):
        empty = tmp_path / "empty-export"
        empty.mkdir()
        (empty / "manifest.txt").write_text("archiveSource:ResearchSpace\n", encoding="utf-8")

        with pytest.raises(ElnImportError, match="No ELN records were found"):
            prepare_eln_archive(empty, staging_path=tmp_path / "staging")

    def test_missing_selection_reports_the_path(self, tmp_path):
        with pytest.raises(ElnImportError, match="ELN archive not found"):
            prepare_eln_archive(tmp_path / "does-not-exist", staging_path=tmp_path / "staging")

    def test_non_archive_selection_is_rejected(self, neutral_profile, tmp_path):
        selected = tmp_path / "not-an-archive"
        selected.mkdir()
        (selected / "notes.txt").write_text("hello", encoding="utf-8")

        with pytest.raises(ElnImportError, match="not a ResearchSpace ELN archive"):
            prepare_eln_archive(selected, staging_path=tmp_path / "staging")


class TestPluginWarnings:
    def test_missing_profile_plugin_falls_back_with_a_warning(
        self, neutral_profile, tmp_path
    ):
        from utils.config_loader import set_profile

        profile_dir = tmp_path / "profile"
        shutil.copytree(neutral_profile, profile_dir)
        profile_file = profile_dir / "profile.json"
        payload = json.loads(profile_file.read_text(encoding="utf-8"))
        payload.setdefault("plugins", {})["eln_parser"] = "scripts/missing_parser.py"
        profile_file.write_text(json.dumps(payload), encoding="utf-8")
        set_profile(str(profile_dir))

        parser, conditions, warnings = resolve_eln_plugins()

        assert parser is not None
        assert conditions is not None
        assert any(
            "missing_parser" in warning or "does not exist" in warning
            for warning in warnings
        )


class TestStagingDefaults:
    def test_default_staging_path_is_user_writable_and_timestamped(self, tmp_path):
        path = default_staging_path(
            tmp_path / "My Export", parent=tmp_path, timestamp="20260101-120000"
        )

        assert path.name == "My_Export-20260101-120000"
        assert path.parent.name == "staging"
        assert path.parent.parent == tmp_path
