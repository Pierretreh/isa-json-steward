"""
Plugin and schema loading tests for :class:`utils.config_loader.ProfileLoader`.

Hermetic: temporary profiles with tiny plugin modules only.  Covers the
plan section 5.1 contract: declared ``plugins``/``schemas`` blocks, cached
``get_plugin``, typed getters with neutral fallback, ``strict`` raising, and
the absence of repo-root globbing.
"""

import json
from pathlib import Path

import pytest

from utils.batch.eln_defaults import NeutralElnConditions, NeutralElnSemantics
from utils.batch.rule_defaults import NeutralRuleHelpers
from utils.config_loader import ProfileConfigError, ProfileLoader

PLUGIN_SOURCE = """
class ElnConditions:
    sidecar_schema = "acme/eln-document/9"
    index_schema = "acme/eln-document-index/9"

    def folder_name(self, doc_id, slug):
        return f"ACME{doc_id}_{slug}"

    def study_id(self, doc_id):
        return f"study_ACME{doc_id}"

    def extract(self, record):
        return [{"label": "custom", "text": record.title}]
"""

FACTORY_SOURCE = """
class _Helper:
    def strip_patterns(self):
        return ["_acme_"]

    def normalize_value(self, factor_def, value):
        return value.upper()

    def name_modifiers(self, name):
        return [("modifier", "acme")]

    def expand_dual(self, name, factor):
        return []

    def file_modifiers(self, filename):
        return []

    def donor_gate(self, filename):
        return "D1"


def create_plugin():
    return _Helper()
"""


def _write_profile(
    root: Path,
    plugins: dict | None = None,
    schemas: dict | None = None,
) -> Path:
    """Create ``<root>/profile.json`` (+ optional plugin files) and return it."""
    data = {"name": "plugin-test", "version": "1.0.0", "min_core_version": "1.0.0"}
    if plugins is not None:
        data["plugins"] = plugins
    if schemas is not None:
        data["schemas"] = schemas
    root.mkdir(parents=True, exist_ok=True)
    (root / "profile.json").write_text(json.dumps(data), encoding="utf-8")
    return root


@pytest.fixture
def plugin_profile(tmp_path: Path) -> Path:
    """A profile declaring an ``eln_conditions`` plugin."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "eln_conditions.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    return _write_profile(
        tmp_path,
        plugins={"eln_conditions": "scripts/eln_conditions.py"},
        schemas={"eln_document": "acme/eln-document/9"},
    )


@pytest.mark.unit
class TestGetPlugin:
    def test_loads_declared_module(self, plugin_profile: Path):
        loader = ProfileLoader(str(plugin_profile))
        module = loader.get_plugin("eln_conditions")
        assert module is not None
        assert module.__name__ == "isa_steward_profile_plugin_eln_conditions"

    def test_caches_module_identity(self, plugin_profile: Path):
        loader = ProfileLoader(str(plugin_profile))
        assert loader.get_plugin("eln_conditions") is loader.get_plugin("eln_conditions")

    def test_explicit_module_path_overrides_declaration(self, plugin_profile: Path):
        other = plugin_profile / "scripts" / "other.py"
        other.write_text(PLUGIN_SOURCE, encoding="utf-8")
        loader = ProfileLoader(str(plugin_profile))
        module = loader.get_plugin("eln_conditions", module_path="scripts/other.py")
        assert module is not None

    def test_undeclared_plugin_returns_none(self, tmp_path: Path):
        profile = _write_profile(tmp_path, plugins={})
        loader = ProfileLoader(str(profile))
        assert loader.get_plugin("eln_conditions") is None

    def test_no_globbing_for_undeclared_scripts(self, tmp_path: Path):
        """A module present on disk but not declared is never loaded."""
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "eln_conditions.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
        profile = _write_profile(tmp_path)  # no ``plugins`` block at all
        loader = ProfileLoader(str(profile))
        assert loader.get_plugin("eln_conditions") is None

    def test_declared_but_missing_file_falls_back(self, tmp_path: Path):
        profile = _write_profile(tmp_path, plugins={"eln_conditions": "scripts/absent.py"})
        loader = ProfileLoader(str(profile))
        assert loader.get_plugin("eln_conditions") is None
        assert isinstance(loader.get_eln_conditions(), NeutralElnConditions)

    def test_malformed_module_falls_back(self, tmp_path: Path):
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "broken.py").write_text("this is not valid python !!!", encoding="utf-8")
        profile = _write_profile(tmp_path, plugins={"eln_conditions": "scripts/broken.py"})
        loader = ProfileLoader(str(profile))
        assert loader.get_plugin("eln_conditions") is None
        assert isinstance(loader.get_eln_conditions(), NeutralElnConditions)

    def test_strict_missing_file_raises(self, tmp_path: Path):
        profile = _write_profile(tmp_path, plugins={"eln_conditions": "scripts/absent.py"})
        loader = ProfileLoader(str(profile), strict=True)
        with pytest.raises(ProfileConfigError):
            loader.get_plugin("eln_conditions")

    def test_strict_undeclared_raises(self, tmp_path: Path):
        profile = _write_profile(tmp_path, plugins={})
        loader = ProfileLoader(str(profile), strict=True)
        with pytest.raises(ProfileConfigError):
            loader.get_plugin("rule_helpers")

    def test_strict_malformed_raises(self, tmp_path: Path):
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "broken.py").write_text("def (:", encoding="utf-8")
        profile = _write_profile(tmp_path, plugins={"eln_conditions": "scripts/broken.py"})
        loader = ProfileLoader(str(profile), strict=True)
        with pytest.raises(ProfileConfigError):
            loader.get_plugin("eln_conditions")


@pytest.mark.unit
class TestTypedPluginGetters:
    def test_conditions_plugin_object(self, plugin_profile: Path):
        loader = ProfileLoader(str(plugin_profile))
        conditions = loader.get_eln_conditions()
        assert type(conditions).__name__ == "ElnConditions"
        assert conditions.sidecar_schema == "acme/eln-document/9"
        assert conditions.folder_name("42", "slug") == "ACME42_slug"
        assert conditions.study_id("42") == "study_ACME42"

    def test_factory_resolution(self, tmp_path: Path):
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "rule_helpers.py").write_text(FACTORY_SOURCE, encoding="utf-8")
        profile = _write_profile(tmp_path, plugins={"rule_helpers": "scripts/rule_helpers.py"})
        loader = ProfileLoader(str(profile))
        helpers = loader.get_rule_helpers()
        assert helpers.normalize_value({}, "abc") == "ABC"
        assert helpers.donor_gate("file.txt") == "D1"

    def test_neutral_defaults_without_plugins(self):
        loader = ProfileLoader()  # core config/profile.json (plugins: {})
        assert type(loader.get_eln_parser()).__name__ == "NeutralElnParser"
        assert isinstance(loader.get_eln_conditions(), NeutralElnConditions)
        assert isinstance(loader.get_eln_semantics(), NeutralElnSemantics)
        assert isinstance(loader.get_rule_helpers(), NeutralRuleHelpers)

    def test_plugin_failure_falls_back_to_neutral(self, tmp_path: Path):
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        (scripts / "bad_init.py").write_text(
            "class ElnSemantics:\n"
            "    def __init__(self):\n"
            "        raise RuntimeError('boom')\n",
            encoding="utf-8",
        )
        profile = _write_profile(tmp_path, plugins={"eln_semantics": "scripts/bad_init.py"})
        loader = ProfileLoader(str(profile))
        assert isinstance(loader.get_eln_semantics(), NeutralElnSemantics)


@pytest.mark.unit
class TestGetSchema:
    def test_declared_schema(self, plugin_profile: Path):
        loader = ProfileLoader(str(plugin_profile))
        assert loader.get_schema("eln_document") == "acme/eln-document/9"

    def test_missing_key_returns_default(self, plugin_profile: Path):
        loader = ProfileLoader(str(plugin_profile))
        assert loader.get_schema("eln_document_index", "fallback") == "fallback"

    def test_missing_block_returns_default(self, tmp_path: Path):
        profile = _write_profile(tmp_path)
        loader = ProfileLoader(str(profile))
        assert loader.get_schema("eln_document", "neutral") == "neutral"

    def test_core_profile_has_neutral_schemas(self):
        loader = ProfileLoader()
        assert loader.get_schema("eln_document") == "isa-steward/eln-document/1"
        assert loader.get_schema("eln_attachment_ledger") == "isa-steward/eln-attachment-ledger/1"


@pytest.mark.unit
class TestOrganismHints:
    """The generic organism-hint mechanism (keywords are profile vocabulary)."""

    @staticmethod
    def _profile_with_hints(tmp_path: Path, hints: list) -> Path:
        data = {
            "name": "hint-test",
            "version": "1.0.0",
            "min_core_version": "1.0.0",
            "organism_hints": hints,
        }
        root = tmp_path / "hint-profile"
        root.mkdir(parents=True, exist_ok=True)
        (root / "profile.json").write_text(json.dumps(data), encoding="utf-8")
        return root

    def test_core_default_is_empty(self):
        assert ProfileLoader().get_organism_hints() == []

    def test_undeclared_block_is_empty(self, tmp_path: Path):
        loader = ProfileLoader(str(_write_profile(tmp_path)))
        assert loader.get_organism_hints() == []

    def test_ordered_rules_are_returned_and_cleaned(self, tmp_path: Path):
        root = self._profile_with_hints(
            tmp_path,
            [
                {"organism": "rat", "keywords": ["rat", ""]},
                {"organism": "", "keywords": ["ignored"]},
                {"organism": "human", "keywords": "not-a-list"},
                {"organism": "human", "keywords": ["hela"]},
            ],
        )
        hints = ProfileLoader(str(root)).get_organism_hints()
        assert hints == [
            {"organism": "rat", "keywords": ["rat"]},
            {"organism": "human", "keywords": ["hela"]},
        ]

    def test_first_matching_rule_wins(self):
        from utils.config_loader import match_organism_hint

        hints = [
            {"organism": "rat", "keywords": ["tissue"]},
            {"organism": "human", "keywords": ["tissue", "hela"]},
        ]
        assert match_organism_hint("Tissue_HELA_sample", hints) == "rat"
        assert match_organism_hint("HELA only", hints) == "human"
        assert match_organism_hint("nothing relevant", hints) is None
        assert match_organism_hint("", hints) is None
