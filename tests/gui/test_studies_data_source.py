"""GUI tests for the user-selectable studies/investigations location.

The feature lets users point the GUI at any folder (including absolute paths
outside the project) and immediately see the investigations/studies it holds.
Covers:

* an external ``investigations root`` (``inv_*/inv_*.json``);
* a single investigation folder containing ``inv_*.json``;
* a direct studies folder (``study_*/study.json``) via an in-memory container;
* invalid / empty folders keep the previous valid location and report inline;
* persistence through QSettings (``data/studies_root``) across recreated
  windows;
* "Use default" restoring the profile's investigations root;
* the settings-page picker commit + reset wiring.

All fixtures live under ``tmp_path`` (outside the repo), so no project data is
touched. ``stub_app`` gives every test an isolated QSettings dict.
"""

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.gui

REPO_ROOT = Path(__file__).resolve().parents[2]
STUDIES_ROOT_SETTING = "data/studies_root"


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _make_investigation(parent: Path, inv_id: str, study_ids=("study_one",)) -> Path:
    inv_dir = parent / inv_id
    _write_json(
        inv_dir / f"{inv_id}.json",
        {"identifier": inv_id, "title": inv_id, "studies": []},
    )
    for study_id in study_ids:
        _write_json(
            inv_dir / "studies" / study_id / "study.json",
            {"studies": [{"title": f"{study_id} title"}]},
        )
    return inv_dir


def _make_investigations_root(base: Path) -> Path:
    """Custom external root, deliberately NOT the isolated test default root.

    ``tests/conftest.py::_isolate_directory_manager`` points the default
    ``DirectoryManager`` at ``tmp_path/investigations``; a custom source must
    live elsewhere so "Use default" is observably different.
    """
    root = base / "external_data" / "investigations"
    _make_investigation(root, "inv_alpha", ("study_one",))
    _make_investigation(root, "inv_beta", ("study_x", "study_y"))
    return root


def _make_window(qtbot, stub_app):
    from gui.main_window import MainWindow

    window = MainWindow(stub_app)
    qtbot.addWidget(window)
    window.show()
    return window


def _top_ids(page):
    return [page.tree.topLevelItem(i).text(0) for i in range(page.tree.topLevelItemCount())]


def _study_ids(page, top_index=0):
    item = page.tree.topLevelItem(top_index)
    return [item.child(j).text(2) for j in range(item.childCount())]


class TestExternalInvestigationsRoot:
    def test_external_absolute_root_lists_studies(self, qtbot, stub_app, tmp_path):
        root = _make_investigations_root(tmp_path)
        # The selected folder genuinely lives outside the project tree.
        assert not str(root.resolve()).lower().startswith(str(REPO_ROOT).lower())

        window = _make_window(qtbot, stub_app)
        page = window.pages["studies"]

        info = page.set_studies_root(str(root))

        assert info.valid
        assert info.kind == "investigations_root"
        assert info.total_studies == 3
        assert "2 investigations" in info.message
        assert "3 studies" in info.message

        assert _top_ids(page) == ["inv_alpha", "inv_beta"]
        assert _study_ids(page, 0) == ["study_one"]
        assert sorted(_study_ids(page, 1)) == ["study_x", "study_y"]

        # Dashboard summary reflects the new source.
        dashboard = window.pages["dashboard"]
        assert dashboard.investigations_card.value_label.text() == "2"
        assert dashboard.studies_card.value_label.text() == "3"

        # Active location is visible (custom source shows the concrete folder).
        assert str(root.resolve()) in page.data_location_label.text()
        assert "custom" in page.data_location_label.text().lower()
        assert "3 studies" in page.data_source_message_label.text()

        # Persisted in QSettings only.
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) == str(root.resolve())

    def test_loading_a_study_from_the_external_source(self, qtbot, stub_app, tmp_path):
        root = _make_investigations_root(tmp_path)
        window = _make_window(qtbot, stub_app)
        window.set_studies_root(str(root))

        window.set_investigation("inv_alpha")
        window.set_study("study_one")

        assert window.current_investigation == "inv_alpha"
        assert window.current_study == "study_one"
        assert window.study_data is not None
        assert window.study_data["studies"][0]["title"] == "study_one title"


class TestSingleInvestigationFolder:
    def test_single_investigation_folder_is_supported(self, qtbot, stub_app, tmp_path):
        folder = _make_investigation(tmp_path, "inv_solo", ("study_a",))
        assert not str(folder.resolve()).lower().startswith(str(REPO_ROOT).lower())

        window = _make_window(qtbot, stub_app)
        page = window.pages["studies"]

        info = page.set_studies_root(str(folder))

        assert info.valid
        assert info.kind == "single_investigation"
        assert info.investigation_ids == ("inv_solo",)
        assert _top_ids(page) == ["inv_solo"]
        assert _study_ids(page) == ["study_a"]

        dm = window.get_directory_manager()
        assert dm.get_investigation_path("inv_solo") == folder.resolve()
        assert dm.get_study_json_path("inv_solo", "study_a").is_file()
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) == str(folder.resolve())


class TestDirectStudiesFolder:
    def test_studies_folder_is_grouped_in_memory(self, qtbot, stub_app, tmp_path):
        folder = tmp_path / "direct_studies"
        for study_id in ("study_a", "study_b"):
            _write_json(folder / study_id / "study.json", {"studies": [{"title": study_id}]})
        # A non-study sibling must not be listed.
        (folder / "notes").mkdir()
        asserts_before = {p.name for p in tmp_path.iterdir()}

        window = _make_window(qtbot, stub_app)
        page = window.pages["studies"]

        info = page.set_studies_root(str(folder))

        assert info.valid
        assert info.kind == "studies_folder"
        # The folder name is a safe id, so it becomes the synthetic container.
        assert info.investigation_ids == ("direct_studies",)
        assert info.total_studies == 2
        assert "2 studies" in info.message

        assert _top_ids(page) == ["direct_studies"]
        assert sorted(_study_ids(page)) == ["study_a", "study_b"]

        dm = window.get_directory_manager()
        assert dm.get_study_json_path("direct_studies", "study_a").is_file()

        # Synthesis is in-memory only: no new entries on disk.
        assert {p.name for p in tmp_path.iterdir()} == asserts_before

    def test_synthetic_container_cannot_be_deleted(
        self, qtbot, stub_app, tmp_path, monkeypatch
    ):
        from PyQt6.QtWidgets import QMessageBox

        folder = tmp_path / "direct_protected"
        _write_json(folder / "study_a" / "study.json", {"studies": [{"title": "A"}]})

        window = _make_window(qtbot, stub_app)
        page = window.pages["studies"]
        page.set_studies_root(str(folder))

        messages = []
        monkeypatch.setattr(
            QMessageBox,
            "information",
            staticmethod(lambda *args, **kwargs: messages.append(args[2] if len(args) > 2 else "")),
        )

        page.tree.clearSelection()
        page.tree.topLevelItem(0).setSelected(True)
        page._on_delete()

        dm = window.get_directory_manager()
        assert dm.is_synthetic_investigation("direct_protected")
        assert dm.delete_investigation("direct_protected") is False
        assert (folder / "study_a" / "study.json").is_file()
        assert messages, "the synthetic container must be refused with a message"


class TestInvalidLocations:
    def test_missing_folder_keeps_previous_source(self, qtbot, stub_app, tmp_path):
        root = _make_investigations_root(tmp_path)
        window = _make_window(qtbot, stub_app)
        page = window.pages["studies"]

        valid_info = page.set_studies_root(str(root))
        assert valid_info.valid
        persisted_before = stub_app.settings.value(STUDIES_ROOT_SETTING)
        assert persisted_before == str(root.resolve())

        missing = tmp_path / "does_not_exist"
        info = page.set_studies_root(str(missing))

        assert not info.valid
        assert "Folder not found" in info.message
        # Previous valid location retained end-to-end.
        assert window.get_active_studies_source().path == root.resolve()
        assert _top_ids(page) == ["inv_alpha", "inv_beta"]
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) == persisted_before
        # Inline error, previous location still displayed.
        assert "Keeping the previous location." in page.data_source_message_label.text()
        assert page.data_source_message_label.property("uiRole") == "error"
        assert str(root.resolve()) in page.data_location_label.text()

    def test_empty_folder_is_rejected(self, qtbot, stub_app, tmp_path):
        empty = tmp_path / "empty_folder"
        empty.mkdir()

        window = _make_window(qtbot, stub_app)
        page = window.pages["studies"]

        info = page.set_studies_root(str(empty))

        assert not info.valid
        assert "No investigations or studies found" in info.message
        assert window.get_active_studies_source().is_default
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) in (None, "")

    def test_file_path_is_rejected(self, qtbot, stub_app, tmp_path):
        file_path = tmp_path / "not_a_folder.txt"
        file_path.write_text("x", encoding="utf-8")

        window = _make_window(qtbot, stub_app)
        info = window.set_studies_root(str(file_path))

        assert not info.valid
        assert "Not a folder" in info.message


class TestPersistence:
    def test_recreated_window_restores_saved_location(self, qtbot, stub_app, tmp_path):
        root = _make_investigations_root(tmp_path)

        first = _make_window(qtbot, stub_app)
        info = first.set_studies_root(str(root))
        assert info.valid
        first.hide()

        # A fresh window reads the persisted QSettings key at construction.
        second = _make_window(qtbot, stub_app)
        restored = second.get_active_studies_source()
        assert restored.valid
        assert not restored.is_default
        assert restored.path == root.resolve()

        page = second.pages["studies"]
        assert _top_ids(page) == ["inv_alpha", "inv_beta"]
        assert sorted(_study_ids(page, 1)) == ["study_x", "study_y"]

    def test_unavailable_saved_location_falls_back_to_default(
        self, qtbot, stub_app, tmp_path
    ):
        from utils.directory_manager import DirectoryManager

        stub_app.settings.setValue(STUDIES_ROOT_SETTING, str(tmp_path / "gone"))

        window = _make_window(qtbot, stub_app)
        active = window.get_active_studies_source()
        assert active.is_default
        assert active.path == DirectoryManager().get_default_investigations_root()


class TestUseDefault:
    def test_reset_restores_profile_default(self, qtbot, stub_app, tmp_path):
        from utils.directory_manager import DirectoryManager

        root = _make_investigations_root(tmp_path)

        window = _make_window(qtbot, stub_app)
        dm = window.get_directory_manager()
        default_ids = sorted(dm.list_investigations())
        page = window.pages["studies"]
        page.set_studies_root(str(root))
        assert _top_ids(page) == ["inv_alpha", "inv_beta"]

        info = page.reset_studies_root()

        assert info.valid
        assert info.is_default
        assert window.get_active_studies_source().is_default
        assert window.get_directory_manager().get_investigations_root() == (
            DirectoryManager().get_default_investigations_root()
        )
        assert _top_ids(page) == default_ids
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) in (None, "")
        assert "default investigations root" in page.data_location_label.text()


class TestSettingsPageWiring:
    def test_picker_commit_applies_immediately(self, qtbot, stub_app, tmp_path):
        root = _make_investigations_root(tmp_path)

        window = _make_window(qtbot, stub_app)
        window._navigate_to_page("settings")
        settings = window.pages["settings"]

        settings.studies_root_picker.set_path(str(root))
        settings.studies_root_picker.commit_path()

        assert window.get_active_studies_source().path == root.resolve()
        assert "3 studies" in settings.studies_root_hint.text()
        assert "Custom location" in settings.studies_root_hint.text()
        assert settings.studies_root_picker.path() == str(root.resolve())
        # Studies page reflects the change without a restart.
        assert _top_ids(window.pages["studies"]) == ["inv_alpha", "inv_beta"]

    def test_use_default_button_restores_default(self, qtbot, stub_app, tmp_path):
        from gui.agent_tools.ids import find_by_test_id

        root = _make_investigations_root(tmp_path)
        window = _make_window(qtbot, stub_app)
        window.set_studies_root(str(root))
        window._navigate_to_page("settings")
        settings = window.pages["settings"]

        button = find_by_test_id(window, "page.settings.useDefaultStudiesRootButton")
        assert button is not None
        button.click()

        assert window.get_active_studies_source().is_default
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) in (None, "")
        assert settings.studies_root_picker.path() == ""
        assert "default investigations root" in settings.studies_root_hint.text()

    def test_settings_save_never_writes_studies_root_to_config(
        self, qtbot, stub_app, tmp_path, monkeypatch
    ):
        """The location lives in QSettings only -- Save leaves settings.json alone."""
        from gui.agent_tools.ids import find_by_test_id

        config_path = tmp_path / "settings.json"
        repo_config = REPO_ROOT / "config" / "settings.json"
        config_path.write_text(repo_config.read_text(encoding="utf-8"), encoding="utf-8")
        monkeypatch.setenv("ISA_STEWARD_CONFIG_PATH", str(config_path))

        root = _make_investigations_root(tmp_path)
        window = _make_window(qtbot, stub_app)
        window._navigate_to_page("settings")
        settings = window.pages["settings"]
        settings.apply_studies_root(str(root))
        before = config_path.read_bytes()

        save_btn = find_by_test_id(window, "page.settings.saveButton")
        save_btn.click()

        assert config_path.read_bytes() != b""
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        assert "data/studies_root" not in json.dumps(saved)
        assert stub_app.settings.value(STUDIES_ROOT_SETTING) == str(root.resolve())
        # The studies source never leaks into the config file.
        assert "studies_root" not in saved.get("directories", {})
        assert before  # captured for clarity; Save is allowed to rewrite other fields
