"""GUI integration tests for soft profile binding + ontology provenance.

Covers the GUI half of the profile-separation design:

* the status-bar active-profile label and its setter;
* Studies-tree binding column, profile filter (All / This profile /
  Unbound) with QSettings persistence, mismatch read-only flow, and the
  explicit bind-to-active action;
* dashboard/settings profile labels and the read-only ontologies root;
* ontology source label (found and not found), reload on manager change and
  namespace filtering;
* the batch dialog's opt-in bind-profile checkbox plumbing.

All fixtures are hermetic: investigations are written under ``tmp_path``
(the shared ``_isolate_directory_manager`` fixture points ``DirectoryManager``
there), and no external profile is read.
"""

import json
from pathlib import Path

import pytest

from gui.profile_display import profile_badge

pytestmark = pytest.mark.gui


def _process_events():
    from PyQt6.QtWidgets import QApplication

    QApplication.processEvents()


def _write_investigation(root: Path, inv_id: str, binding: dict | None = None) -> Path:
    """Write a minimal investigation JSON (optionally with a profile block)."""
    inv_dir = root / "investigations" / inv_id
    (inv_dir / "studies").mkdir(parents=True, exist_ok=True)
    data = {"identifier": inv_id, "title": inv_id.replace("_", " ").title(), "studies": []}
    if binding is not None:
        data["profile"] = dict(binding)
    path = inv_dir / f"{inv_id}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def binding_dataset(tmp_path):
    """Legacy-unbound, other-profile (mismatch) and bound-to-active fixtures."""
    from utils.config_loader import get_profile

    identity = get_profile().get_profile_identity()
    _write_investigation(tmp_path, "inv_legacy")
    _write_investigation(
        tmp_path,
        "inv_other",
        {
            "id": "other",
            "name": "Other profile",
            "namespace": "https://example.org/other#",
            "version": "9.9.9",
        },
    )
    _write_investigation(
        tmp_path,
        "inv_current",
        {
            "id": identity.id,
            "name": identity.name,
            "namespace": identity.namespace,
            "version": identity.version,
        },
    )
    return tmp_path


def _tree_items(page):
    return [page.tree.topLevelItem(i).text(0) for i in range(page.tree.topLevelItemCount())]


def _select_investigation(page, inv_id):
    page.tree.clearSelection()
    for i in range(page.tree.topLevelItemCount()):
        item = page.tree.topLevelItem(i)
        if item.text(0) == inv_id:
            item.setSelected(True)
            break
    page._update_action_states()


class TestStatusBarProfile:
    def test_label_populated_at_startup(self, main_window):
        from utils.config_loader import get_profile

        identity = get_profile().get_profile_identity()
        label = main_window.status_bar.profile_label
        assert label.text() == profile_badge(identity)
        assert label.accessibleName() == "Active profile"
        assert "Root:" in label.toolTip()
        assert "Source:" in label.toolTip()

    def test_setter_updates_text_and_tooltip(self, main_window):
        identity = {
            "id": "demo",
            "name": "Demo",
            "namespace": "https://example.org/demo#",
            "version": "2.0",
            "root": "/tmp/demo-profile",
            "source": "profile",
            "fallback_files": ("people.json",),
        }
        main_window.status_bar.set_active_profile(identity)
        label = main_window.status_bar.profile_label
        assert label.text() == "Profile: Demo (demo)"
        assert "/tmp/demo-profile" in label.toolTip()
        assert "people.json" in label.toolTip()
        assert "https://example.org/demo#" in label.toolTip()


class TestStudiesBindingColumn:
    def test_binding_column_classifies_each_state(self, main_window, binding_dataset):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        column = {}
        for i in range(page.tree.topLevelItemCount()):
            item = page.tree.topLevelItem(i)
            column[item.text(0)] = item.text(3)

        assert column["inv_legacy"] == "Unbound (legacy)"
        assert column["inv_current"] == "This profile"
        assert column["inv_other"].startswith("Other profile")

    def test_details_show_binding_and_active_profile(self, main_window, binding_dataset):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        page._show_investigation_details("inv_legacy")
        text = page.details_browser.toPlainText()
        assert "Binding:" in text
        assert "Unbound (legacy)" in text
        assert "Active profile:" in text

    def test_bind_button_visibility_tracks_selection(self, main_window, binding_dataset):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        _select_investigation(page, "inv_legacy")
        assert page.bind_profile_btn.isVisible()

        _select_investigation(page, "inv_current")
        assert not page.bind_profile_btn.isVisible()


class TestStudiesProfileFilter:
    def test_filter_unbound(self, main_window, binding_dataset):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        page.profile_filter_combo.setCurrentText("Unbound")
        _process_events()
        assert _tree_items(page) == ["inv_legacy"]
        assert window.app.settings.value("studies/profile_filter") == "Unbound"

    def test_filter_this_profile(self, main_window, binding_dataset):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        page.profile_filter_combo.setCurrentText("This profile")
        _process_events()
        assert _tree_items(page) == ["inv_current"]

    def test_filter_all_is_default_and_restored_on_refresh(
        self, main_window, binding_dataset
    ):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()
        assert page.profile_filter_combo.currentText() == "All"
        assert set(_tree_items(page)) == {"inv_legacy", "inv_current", "inv_other"}

        # A persisted value is restored by refresh() even after recreation.
        window.app.settings.setValue("studies/profile_filter", "This profile")
        page.refresh()
        assert page.profile_filter_combo.currentText() == "This profile"
        assert _tree_items(page) == ["inv_current"]


class TestBindToActiveProfile:
    def test_bind_writes_block_and_refreshes(self, main_window, binding_dataset):
        from utils.config_loader import get_profile
        from utils.profile_binding import read_binding

        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        path = binding_dataset / "investigations" / "inv_legacy" / "inv_legacy.json"
        assert read_binding(path) is None

        assert page.bind_investigation_to_active("inv_legacy", confirm=False) is True

        identity = get_profile().get_profile_identity()
        binding = read_binding(path)
        assert binding is not None
        assert binding.id == identity.id
        assert binding.namespace == identity.namespace

        # refresh() ran: the tree now shows the bound state.
        column = {
            page.tree.topLevelItem(i).text(0): page.tree.topLevelItem(i).text(3)
            for i in range(page.tree.topLevelItemCount())
        }
        assert column["inv_legacy"] == "This profile"

    def test_bind_requires_confirmation(self, main_window, binding_dataset):
        from PyQt6.QtWidgets import QMessageBox

        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        path = binding_dataset / "investigations" / "inv_legacy" / "inv_legacy.json"
        before = path.read_bytes()

        result = page.bind_investigation_to_active(
            "inv_legacy",
            prompt=lambda *a, **k: QMessageBox.StandardButton.No,
        )
        assert result is False
        assert path.read_bytes() == before


class TestProfileMismatchFlow:
    def test_read_only_disables_actions_and_autosave(self, main_window, binding_dataset):
        from gui.agent_tools.ids import find_by_test_id

        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()
        _select_investigation(page, "inv_current")
        assert page.delete_btn.isEnabled()
        assert window.auto_save_timer.isActive()

        choice = page.resolve_profile_mismatch(
            "inv_other", prompt=lambda *a, **k: "read-only"
        )
        assert choice == "read-only"
        assert window.read_only is True
        assert not window.auto_save_timer.isActive()
        assert not page.delete_btn.isEnabled()
        assert not find_by_test_id(window, "page.settings.saveButton").isEnabled()
        assert not find_by_test_id(window, "page.materials.addButton").isEnabled()

    def test_read_only_prevents_auto_save_write(
        self, main_window, binding_dataset, monkeypatch
    ):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        calls = []
        monkeypatch.setattr(page, "save_data", lambda: calls.append(1))
        window.current_study = "study_probe"

        page.resolve_profile_mismatch("inv_other", prompt=lambda *a, **k: "read-only")
        window._auto_save()
        assert calls == []

        page.resolve_profile_mismatch("inv_other", prompt=lambda *a, **k: "continue")
        window._auto_save()
        assert calls == [1]

    def test_continue_re_enables_editing(self, main_window, binding_dataset):
        from gui.agent_tools.ids import find_by_test_id

        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()
        _select_investigation(page, "inv_current")

        page.resolve_profile_mismatch("inv_other", prompt=lambda *a, **k: "read-only")
        assert not page.delete_btn.isEnabled()

        choice = page.resolve_profile_mismatch(
            "inv_other", prompt=lambda *a, **k: "continue"
        )
        assert choice == "continue"
        assert window.read_only is False
        assert window.auto_save_timer.isActive()
        assert page.delete_btn.isEnabled()
        assert find_by_test_id(window, "page.settings.saveButton").isEnabled()

    def test_switching_to_matching_investigation_restores_editing(
        self, main_window, binding_dataset
    ):
        window = main_window
        window._navigate_to_page("studies")
        page = window.pages["studies"]
        page.refresh()

        page.resolve_profile_mismatch("inv_other", prompt=lambda *a, **k: "read-only")
        assert window.read_only is True

        window.set_investigation("inv_current")
        assert window.read_only is False
        assert window.current_investigation_binding is not None


class _StubOntologyManager:
    """Minimal OntologyManager stand-in for provenance-label tests."""

    def __init__(self, profile_id, profile_name, namespace, graph, ontology_file=None):
        self.profile_id = profile_id
        self.profile_name = profile_name
        self.namespace_uri = namespace
        self.base_path = Path("/tmp") / profile_id
        self.graph = graph
        self.loaded_from = Path(ontology_file) if ontology_file else None
        self.search_paths = [Path(ontology_file)] if ontology_file else []

    def load_ontology(self):
        return self.graph

    def source_info(self):
        found = self.loaded_from is not None
        return {
            "profile_id": self.profile_id,
            "profile_name": self.profile_name,
            "namespace": self.namespace_uri,
            "ontology_file": str(self.loaded_from) if found else None,
            "found": found,
            "searched": [str(p) for p in self.search_paths],
        }


def _ontology_graph(namespace: str):
    from rdflib import Graph, Literal, Namespace, OWL
    from rdflib.namespace import RDF, RDFS

    graph = Graph()
    ns = Namespace(namespace)
    graph.add((ns.Sample, RDF.type, OWL.Class))
    graph.add((ns.Sample, RDFS.label, Literal("Sample")))
    graph.add((ns.Sample, RDFS.comment, Literal("A sample class")))
    return graph


class TestOntologySourceLabel:
    def test_found_branch(self, main_window):
        window = main_window
        window._navigate_to_page("ontology")
        page = window.pages["ontology"]

        namespace = "https://example.org/onto#"
        window.om = _StubOntologyManager(
            "demo",
            "Demo Profile",
            namespace,
            _ontology_graph(namespace),
            ontology_file="/tmp/onto.ttl",
        )
        page._load_ontology()
        expected_file = str(Path("/tmp/onto.ttl"))
        assert page.source_label.text() == f"Ontology source: Demo Profile — {expected_file}"
        assert page.ontology_data  # namespace filtering kept the term

    def test_missing_branch(self, main_window):
        from rdflib import Graph

        window = main_window
        window._navigate_to_page("ontology")
        page = window.pages["ontology"]

        window.om = _StubOntologyManager("missing", "Missing", "", Graph())
        page._load_ontology()
        assert page.source_label.text() == "Ontology source: none (no ontology found)"

    def test_reloads_when_manager_identity_changes_and_clears_data(self, main_window):
        from rdflib import Graph

        window = main_window
        window.om = _StubOntologyManager(
            "first", "First", "https://example.org/onto#",
            _ontology_graph("https://example.org/onto#"),
        )
        page = window.pages["ontology"]
        window._navigate_to_page("ontology")
        assert page.ontology_data

        # Same page, different manager identity -> on_enter reloads even
        # though the tree is non-empty, and the term set is cleared.
        window.om = _StubOntologyManager("second", "Second", "", Graph())
        page.on_enter()
        assert page.ontology_data == {}
        assert page.source_label.text() == "Ontology source: none (no ontology found)"


class TestDashboardAndSettingsProfile:
    def test_dashboard_shows_active_profile(self, main_window):
        from utils.config_loader import get_profile

        window = main_window
        window._navigate_to_page("dashboard")
        label = window.pages["dashboard"].profile_label
        identity = get_profile().get_profile_identity()
        assert label.property("testId") == "page.dashboard.profileValue"
        assert identity.id in label.text()
        assert label.text().startswith("Profile: ")

    def test_settings_shows_identity_and_effective_ontologies_root(self, main_window):
        from utils.config_loader import get_profile

        window = main_window
        window._navigate_to_page("settings")
        page = window.pages["settings"]
        identity = get_profile().get_profile_identity()

        text = page.profile_value_label.text()
        assert identity.id in text
        assert identity.root in text
        assert f"source: {identity.source}" in text

        assert page.property("testId") == "page.settings"
        assert page.ontologies_root_edit.isReadOnly()
        assert page.ontologies_root_edit.text() == str(get_profile().get_ontologies_root())


class TestBatchDialogBindProfile:
    def _fake_worker(self, monkeypatch):
        captured = {}

        class _Signal:
            def connect(self, _slot):
                pass

        class _FakeWorker:
            def __init__(self, cfg, parent=None):
                captured["cfg"] = cfg
                self.stageChanged = _Signal()
                self.progressPct = _Signal()
                self.logLine = _Signal()
                self.failed = _Signal()
                self.succeeded = _Signal()

            def start(self):
                pass

            def isRunning(self):  # noqa: N802 - mirrors QThread API
                return False

        monkeypatch.setattr(
            "gui.dialogs.batch_processing.BatchWorker", _FakeWorker
        )
        return captured

    def _dialog(self, qapp, data_root):
        from gui.dialogs.batch_processing import BatchProcessingDialog

        dialog = BatchProcessingDialog()
        dialog.data_root_edit.setText(str(data_root))
        dialog.output_dir_edit.setText(str(data_root / "out"))
        return dialog

    def test_checkbox_defaults_off(self, qapp, tmp_path):
        dialog = self._dialog(qapp, tmp_path)
        try:
            check = dialog.bind_profile_check
            assert check.property("testId") == "dialog.batchProcessing.bindProfileCheck"
            assert check.accessibleName() == "Bind investigation to active profile"
            assert check.isChecked() is False
            assert "provenance" in check.toolTip().lower()
        finally:
            dialog.deleteLater()

    def test_checkbox_plumbs_to_batch_config(self, qapp, tmp_path, monkeypatch):
        captured = self._fake_worker(monkeypatch)
        dialog = self._dialog(qapp, tmp_path)
        try:
            dialog._on_start()  # default off
            assert captured["cfg"].bind_profile is False

            dialog.bind_profile_check.setChecked(True)
            dialog._on_start()
            assert captured["cfg"].bind_profile is True
        finally:
            dialog.deleteLater()
