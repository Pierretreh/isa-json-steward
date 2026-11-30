"""Unit tests for the investigation profile-binding helpers."""

import json

import pytest

from utils.config_loader import ProfileIdentity
from utils.profile_binding import (
    BINDING_KEY,
    ProfileBinding,
    binding_matches,
    describe_binding,
    read_binding,
    write_binding,
)

IDENTITY = ProfileIdentity(
    id="alpha",
    name="Alpha",
    namespace="https://example.org/alpha#",
    version="1.0.0",
    root="profile-root",
    source="profile",
)


def _investigation(**extra):
    data = {"identifier": "inv_1", "title": "Test", "studies": []}
    data.update(extra)
    return data


@pytest.mark.unit
class TestReadBinding:
    """``read_binding`` accepts dicts and JSON files, never raises."""

    def test_reads_top_level_block(self):
        binding = read_binding(
            _investigation(**{BINDING_KEY: {"id": "alpha", "name": "Alpha", "version": "1"}})
        )
        assert binding == ProfileBinding(id="alpha", name="Alpha", version="1")

    def test_reads_from_json_file(self, tmp_path):
        path = tmp_path / "inv_1.json"
        path.write_text(
            json.dumps(_investigation(**{BINDING_KEY: {"id": "alpha"}})),
            encoding="utf-8",
        )
        binding = read_binding(path)
        assert binding is not None
        assert binding.id == "alpha"

    def test_reads_nested_investigation_block(self):
        data = {"investigation": {BINDING_KEY: {"namespace": "https://example.org/x#"}}}
        binding = read_binding(data)
        assert binding is not None
        assert binding.namespace == "https://example.org/x#"

    def test_missing_block_returns_none(self):
        assert read_binding(_investigation()) is None

    def test_blank_block_returns_none(self):
        assert read_binding(_investigation(**{BINDING_KEY: {"id": "  ", "name": ""}})) is None

    def test_malformed_source_returns_none(self, tmp_path):
        bad = tmp_path / "broken.json"
        bad.write_text("{not json", encoding="utf-8")
        assert read_binding(bad) is None
        assert read_binding(tmp_path / "does-not-exist.json") is None
        assert read_binding(None) is None  # type: ignore[arg-type]


@pytest.mark.unit
class TestBindingMatches:
    """Bindings match by id, then name, then namespace; absent = unbound."""

    def test_unbound_matches_anything(self):
        assert binding_matches(None, IDENTITY) is True
        assert binding_matches(None, None) is True

    def test_id_match(self):
        assert binding_matches(ProfileBinding(id="alpha"), IDENTITY) is True

    def test_id_mismatch(self):
        assert binding_matches(ProfileBinding(id="beta"), IDENTITY) is False

    def test_id_takes_precedence_over_name(self):
        # A stale name must not override an id mismatch.
        assert binding_matches(ProfileBinding(id="beta", name="Alpha"), IDENTITY) is False

    def test_name_fallback_when_id_missing(self):
        assert binding_matches(ProfileBinding(name="Alpha"), IDENTITY) is True
        assert binding_matches(ProfileBinding(name="Wrong"), IDENTITY) is False

    def test_namespace_fallback_when_id_and_name_missing(self):
        binding = ProfileBinding(namespace="https://example.org/alpha#")
        assert binding_matches(binding, IDENTITY) is True
        assert binding_matches(ProfileBinding(namespace="https://other#"), IDENTITY) is False

    def test_accepts_mapping_identity(self):
        mapping = {"id": "alpha", "name": "Alpha", "namespace": "https://example.org/alpha#"}
        assert binding_matches(ProfileBinding(id="alpha"), mapping) is True


@pytest.mark.unit
class TestDescribeBinding:
    """Human-readable descriptions, including the mismatch hint."""

    def test_unbound(self):
        assert describe_binding(None) == "Unbound (legacy)"

    def test_bound_without_identity(self):
        assert describe_binding(ProfileBinding(id="alpha", name="Alpha")) == "Bound to Alpha"

    def test_bound_matching_identity(self):
        assert (
            describe_binding(ProfileBinding(id="alpha", name="Alpha"), IDENTITY)
            == "Bound to Alpha"
        )

    def test_bound_mismatched_identity(self):
        description = describe_binding(ProfileBinding(id="beta", name="Beta"), IDENTITY)
        assert description == "Bound to Beta — active profile differs"


@pytest.mark.unit
class TestWriteBinding:
    """``write_binding`` writes the identity block in place."""

    def test_writes_all_identity_fields(self):
        data = _investigation()
        write_binding(data, IDENTITY)
        assert data[BINDING_KEY] == {
            "id": "alpha",
            "name": "Alpha",
            "namespace": "https://example.org/alpha#",
            "version": "1.0.0",
        }

    def test_roundtrips_through_read(self):
        data = _investigation()
        write_binding(data, IDENTITY)
        binding = read_binding(data)
        assert binding is not None
        assert binding_matches(binding, IDENTITY) is True
        assert describe_binding(binding, IDENTITY) == "Bound to Alpha"

    def test_non_dict_target_is_ignored(self):
        write_binding(None, IDENTITY)  # must not raise
        write_binding(["not", "a", "dict"], IDENTITY)  # must not raise
