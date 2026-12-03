"""
Studies page for the ISA-JSON Data Steward GUI.
"""

import json

# Import utilities
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSplitter,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..agent_tools.ids import set_test_id
from ..dialogs.investigation_dialog import InvestigationDialog
from ..dialogs.study_wizard import StudyWizard
from ..widgets.common import ActionButton, DangerButton, PrimaryButton, SectionHeader, set_ui_role
from .base_page import ScrollablePage

sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from utils.config_loader import get_profile  # noqa: E402
from utils.isa_json_exporter import ISAJsonExporter  # noqa: E402
from utils.isa_json_preview_helpers import ISAJsonPreviewHelper  # noqa: E402
from utils.profile_binding import (  # noqa: E402
    binding_matches,
    describe_binding,
    read_binding,
    write_binding,
)

#: QSettings key for the persisted profile filter (U-profile-binding).
PROFILE_FILTER_SETTING = "studies/profile_filter"

#: Filter combo entries (display strings double as the persisted values).
FILTER_ALL = "All"
FILTER_THIS_PROFILE = "This profile"
FILTER_UNBOUND = "Unbound"

#: Binding categories used by the tree/filter/detail code.
CATEGORY_BOUND = "bound"
CATEGORY_UNBOUND = "unbound"
CATEGORY_MISMATCH = "mismatch"

#: Profile-mismatch choices returned by :meth:`StudiesPage.resolve_profile_mismatch`.
MISMATCH_READ_ONLY = "read-only"
MISMATCH_CONTINUE = "continue"
MISMATCH_SWITCH = "switch"


class StudiesPage(ScrollablePage):
    """Studies page for managing investigations and studies."""

    def __init__(self, main_window):
        super().__init__(main_window)
        self.main_window = main_window
        self.preview_helper = None
        self._study_data_cache = {}  # Cache study data by (inv_id, study_id)
        #: Binding block per investigation id (``None`` = unbound/legacy).
        self._binding_by_investigation: dict = {}
        self.setup_studies_ui()

    def setup_studies_ui(self):
        """Set up the studies UI."""
        # Header
        self.add_widget(SectionHeader("Investigations and Studies"))

        # Data source row: active location + quick folder switch.  The
        # location itself is persisted/applied by MainWindow.set_studies_root
        # (QSettings ``data/studies_root``), never by config/settings.json.
        self._setup_location_row()

        # Profile filter (bound to the active profile / unbound legacy data)
        filter_layout = QHBoxLayout()
        filter_label = QLabel("Profile filter:")
        filter_label.setStyleSheet("font-weight: 500;")
        filter_layout.addWidget(filter_label)

        self.profile_filter_combo = QComboBox()
        set_test_id(
            self.profile_filter_combo,
            "page.studies.profileFilterCombo",
            accessible_name="Profile filter",
        )
        self.profile_filter_combo.setAccessibleDescription(
            "Filter investigations by their profile binding"
        )
        self.profile_filter_combo.addItems([FILTER_ALL, FILTER_THIS_PROFILE, FILTER_UNBOUND])
        self.profile_filter_combo.setToolTip(
            "All: every investigation; This profile: bound to the active profile; "
            "Unbound: legacy investigations without a profile binding"
        )
        self.profile_filter_combo.currentTextChanged.connect(self._on_profile_filter_changed)
        filter_layout.addWidget(self.profile_filter_combo)
        filter_layout.addStretch()
        self.add_layout(filter_layout)

        # Main splitter: tree (left) + details (right)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel: Tree widget for investigations/studies
        left_panel = QFrame()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.tree = QTreeWidget()
        set_test_id(self.tree, "page.studies.studiesTree", accessible_name="Studies tree")
        self.tree.setAccessibleDescription("Investigations and their studies")
        self.tree.setHeaderLabels(["Name", "Type", "ID", "Profile"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setMinimumHeight(400)

        # Enable selection
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.SingleSelection)

        # Connect double-click to open and single click to preview
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.itemClicked.connect(self._on_item_clicked)

        self.set_expanding(self.tree)

        # N3 (revises U-08): ResizeToContents grew columns past the viewport,
        # clipping item text mid-glyph and forcing an internal horizontal
        # scrollbar.  Interactive columns with generous pinned widths let the
        # view-level elide engage ("Name" -> clean "…") and the last column
        # stretches, so content genuinely fits and the scrollbar is off (U-08
        # rule: never hide a scrollbar over content that still needs it).
        # Header-level elide (header sections) is kept from U-08.
        # NOTE: setStretchLastSection(False) explicitly -- QTreeView headers
        # default it to True, and Qt documents it as an *alternative* to the
        # per-section Stretch mode.  Left at the default, the last section
        # only GROWS to the remaining space and never shrinks back, so an
        # over-grown section forces the internal scrollbar right back
        # (probe-verified).  Stretch mode alone re-fits the last column to
        # "viewport - fixed columns" on every layout pass.
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        header.resizeSection(0, 220)  # Name
        header.resizeSection(1, 110)  # Type
        header.resizeSection(2, 120)  # ID
        header.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        left_layout.addWidget(self.tree)

        # Right panel: Details preview
        right_panel = QFrame()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)

        details_group = QFrame()
        # U-03: theme colors come from the uiRole="panel" QSS rule; only box
        # metrics stay inline.
        set_ui_role(details_group, "panel")
        details_group.setStyleSheet("border-radius: 8px; padding: 12px;")
        details_layout = QVBoxLayout(details_group)

        details_header = QLabel("Details")
        details_header.setStyleSheet("font-weight: bold; font-size: 14px;")
        details_layout.addWidget(details_header)

        self.details_browser = QTextBrowser()
        self.details_browser.setOpenExternalLinks(False)
        self.details_browser.setStyleSheet("""
            QTextBrowser {
                background-color: transparent;
                border: none;
                font-size: 12px;
            }
        """)
        self.details_browser.setHtml(
            "<span>Select an investigation or study to view details</span>"
        )
        details_layout.addWidget(self.details_browser)

        # Bind action: shown only for unbound (legacy) or mismatched
        # investigations.  Never auto-rewrites -- the click asks first.
        self.bind_profile_btn = PrimaryButton("Bind to active profile")
        set_test_id(
            self.bind_profile_btn,
            "page.studies.bindProfileButton",
            accessible_name="Bind to active profile",
        )
        self.bind_profile_btn.setAccessibleDescription(
            "Write the active profile identity into this investigation's JSON"
        )
        self.bind_profile_btn.setToolTip(
            "Record the active profile as this investigation's owner. "
            "Only an explicit click writes the binding."
        )
        self.bind_profile_btn.clicked.connect(self._on_bind_profile)
        self.bind_profile_btn.hide()
        details_layout.addWidget(self.bind_profile_btn)

        right_layout.addWidget(details_group)

        # Set stretch factors
        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)

        self.set_expanding(splitter)
        self.add_widget(splitter)

        # Buttons
        # U-08: a 2-column grid keeps the row's minimum width under the
        # content viewport (a single row of four buttons forced a
        # horizontal scrollbar with the theme QSS applied).
        buttons_layout = QGridLayout()
        buttons_layout.setSpacing(12)

        refresh_btn = ActionButton("Refresh")
        set_test_id(
            refresh_btn,
            "page.studies.refreshButton",
            accessible_name="Refresh studies tree",
        )
        refresh_btn.clicked.connect(self.refresh)
        buttons_layout.addWidget(refresh_btn, 1, 0)

        create_inv_btn = PrimaryButton("Create New Investigation")
        set_test_id(
            create_inv_btn,
            "page.studies.createInvestigationButton",
            accessible_name="Create a new investigation",
        )
        create_inv_btn.clicked.connect(self._on_create_investigation)
        buttons_layout.addWidget(create_inv_btn, 0, 0)

        create_btn = PrimaryButton("Create New Study")
        set_test_id(
            create_btn,
            "page.studies.createStudyButton",
            accessible_name="Create a new study",
        )
        create_btn.clicked.connect(self._on_create_study)
        buttons_layout.addWidget(create_btn, 0, 1)

        # U-14: destructive action -> DangerButton (testId/label unchanged).
        delete_btn = DangerButton("Delete Selected")
        set_test_id(
            delete_btn,
            "page.studies.deleteButton",
            accessible_name="Delete selected study",
        )
        delete_btn.clicked.connect(self._on_delete)
        buttons_layout.addWidget(delete_btn, 1, 1)

        self.add_layout(buttons_layout)

        # U-11: Delete starts disabled until a tree item is selected.
        self.delete_btn = delete_btn
        self.tree.itemSelectionChanged.connect(self._update_action_states)
        self._update_action_states()

        # Load data
        self.refresh()

    # ------------------------------------------------------------------
    # Studies data source (location row)
    # ------------------------------------------------------------------
    def _setup_location_row(self):
        """Build the active-location label and the quick folder switch."""
        location_row = QHBoxLayout()
        location_row.setSpacing(8)

        self.data_location_label = QLabel("Studies location: unknown")
        set_test_id(
            self.data_location_label,
            "page.studies.dataLocationLabel",
            accessible_name="Studies data location",
        )
        self.data_location_label.setAccessibleDescription(
            "Folder currently searched for investigations and studies"
        )
        set_ui_role(self.data_location_label, "muted")
        self.data_location_label.setWordWrap(True)
        location_row.addWidget(self.data_location_label, 1)

        self.choose_folder_btn = ActionButton(
            "Choose folder…",
            test_id="page.studies.chooseFolderButton",
            accessible_name="Choose studies folder",
        )
        self.choose_folder_btn.setAccessibleDescription(
            "Select a folder whose investigations or studies this page should show"
        )
        self.choose_folder_btn.clicked.connect(self._on_choose_studies_folder)
        location_row.addWidget(self.choose_folder_btn)

        self.add_layout(location_row)

        self.data_source_message_label = QLabel("")
        set_test_id(
            self.data_source_message_label,
            "page.studies.dataSourceMessageLabel",
            accessible_name="Studies location status",
        )
        self.data_source_message_label.setAccessibleDescription(
            "Outcome of the last studies-location selection"
        )
        self.data_source_message_label.setWordWrap(True)
        set_ui_role(self.data_source_message_label, "muted")
        self.add_widget(self.data_source_message_label)

        self._update_location_display()
        self._refresh_source_message()

    def _update_location_display(self):
        """Show the active location + provenance (never an absolute path for
        the default root, which keeps visual baselines machine-independent)."""
        info = self.main_window.get_active_studies_source()
        if info.is_default:
            self.data_location_label.setText("Studies location: default investigations root")
        else:
            self.data_location_label.setText(f"Studies location: {info.path} (custom)")
        self.data_location_label.setToolTip(str(info.path))
        self.choose_folder_btn.setToolTip(
            f"Current location: {info.path}\nChoose a different folder…"
        )

    def _refresh_source_message(self):
        """Reset the inline status line to the active source's summary."""
        info = self.main_window.get_active_studies_source()
        if info.is_default:
            self.data_source_message_label.setText(
                "Using the default investigations root. Choose a folder to load "
                "studies from elsewhere."
            )
            set_ui_role(self.data_source_message_label, "muted")
        else:
            self.data_source_message_label.setText(info.message)
            set_ui_role(self.data_source_message_label, "success")

    def _show_source_result(self, info):
        """Render a selection outcome inline (success summary or error)."""
        if info.valid:
            self.data_source_message_label.setText(info.message)
            set_ui_role(self.data_source_message_label, "success")
        else:
            self.data_source_message_label.setText(
                f"{info.message} Keeping the previous location."
            )
            set_ui_role(self.data_source_message_label, "error")
        self._update_location_display()

    def _on_choose_studies_folder(self):
        """Open a directory chooser and apply the picked folder immediately."""
        start = str(self.main_window.get_active_studies_source().path)
        folder = QFileDialog.getExistingDirectory(self, "Select studies folder", start)
        if folder:
            self.set_studies_root(folder)

    def set_studies_root(self, path):
        """Apply *path* through the main window and refresh this page.

        Public, dialog-free entry point used by tests and programmatic callers.
        Returns the :class:`~utils.studies_source.StudiesSourceInfo` probe.
        """
        info = self.main_window.set_studies_root(path)
        self._show_source_result(info)
        return info

    def reset_studies_root(self):
        """Restore the profile default and refresh this page."""
        info = self.main_window.reset_studies_root()
        self._show_source_result(info)
        return info

    # ------------------------------------------------------------------
    # Profile binding helpers
    # ------------------------------------------------------------------

    def _active_identity(self):
        """Return the active profile identity (main thread)."""
        return get_profile().get_profile_identity()

    def _classify_binding(self, binding, identity=None) -> str:
        """Classify *binding* as bound/unbound/mismatch against the identity."""
        identity = identity if identity is not None else self._active_identity()
        if binding is None:
            return CATEGORY_UNBOUND
        if binding_matches(binding, identity):
            return CATEGORY_BOUND
        return CATEGORY_MISMATCH

    def _binding_column_text(self, binding, identity=None) -> str:
        """Return the tree Profile-column text for *binding*."""
        category = self._classify_binding(binding, identity)
        if category == CATEGORY_BOUND:
            return "This profile"
        if category == CATEGORY_UNBOUND:
            return "Unbound (legacy)"
        label = getattr(binding, "name", "") or getattr(binding, "id", "") or "other"
        return f"Other profile: {label}"

    def _read_binding_for(self, inv_id: str):
        """Read the binding block of *inv_id*'s JSON (``None`` if unbound)."""
        try:
            inv_path = self.main_window.get_directory_manager().get_investigation_path(inv_id)
        except Exception:  # invalid id -> treat as unbound
            return None
        return read_binding(inv_path / f"{inv_id}.json")

    # ------------------------------------------------------------------
    # Profile filter
    # ------------------------------------------------------------------

    def _saved_filter(self) -> str:
        """Return the persisted filter value (validated, defaults to ``All``)."""
        settings = getattr(getattr(self.main_window, "app", None), "settings", None)
        if settings is None:
            return FILTER_ALL
        value = settings.value(PROFILE_FILTER_SETTING, FILTER_ALL, str)
        value = str(value) if value is not None else FILTER_ALL
        if value not in (FILTER_ALL, FILTER_THIS_PROFILE, FILTER_UNBOUND):
            return FILTER_ALL
        return value

    def _restore_filter_combo(self) -> None:
        """Restore the filter combo from QSettings without re-triggering refresh."""
        saved = self._saved_filter()
        self.profile_filter_combo.blockSignals(True)
        try:
            self.profile_filter_combo.setCurrentText(saved)
        finally:
            self.profile_filter_combo.blockSignals(False)

    def _on_profile_filter_changed(self, text: str) -> None:
        """Persist the chosen filter and rebuild the tree."""
        settings = getattr(getattr(self.main_window, "app", None), "settings", None)
        if settings is not None:
            settings.setValue(PROFILE_FILTER_SETTING, text)
        self.refresh()

    def _filter_allows(self, category: str) -> bool:
        """Whether an investigation of *category* passes the current filter."""
        current = self.profile_filter_combo.currentText()
        if current == FILTER_THIS_PROFILE:
            return category == CATEGORY_BOUND
        if current == FILTER_UNBOUND:
            return category == CATEGORY_UNBOUND
        return True

    def _update_action_states(self):
        """Enable/disable action buttons per current selection (U-11).

        The QMessageBox guard in ``_on_delete`` stays as a defensive
        fallback but is unreachable through the normal click path.  Delete
        stays disabled in read-only mode regardless of selection.
        """
        self.delete_btn.setEnabled(bool(self.tree.selectedItems()) and not self.is_read_only)
        self._update_bind_button_visibility()

    def _selected_investigation_id(self):
        """Return the investigation id owning the current tree selection."""
        selected = self.tree.selectedItems()
        if not selected:
            return None
        item = selected[0]
        if item.text(1) == "Investigation":
            return item.text(0)
        parent = item.parent()
        return parent.text(0) if parent is not None else None

    def _update_bind_button_visibility(self) -> None:
        """Show the bind action only for unbound/mismatched investigations."""
        inv_id = self._selected_investigation_id()
        category = None
        if inv_id is not None:
            category = self._classify_binding(self._binding_by_investigation.get(inv_id))
        self.bind_profile_btn.setVisible(
            not self.is_read_only and category in (CATEGORY_UNBOUND, CATEGORY_MISMATCH)
        )

    def refresh(self):
        """Refresh the investigations and studies list.

        The profile filter is restored from QSettings on every refresh and
        the binding block is read per investigation (never inferred from the
        live profile), so bound/unbound/mismatch state stays honest.
        """
        self._update_location_display()
        # Keep the inline summary in sync with the active source (a change
        # made from Settings applies through MainWindow and lands here).
        self._refresh_source_message()

        # Save current selection
        selected_items = self.tree.selectedItems()
        selected_data = None
        if selected_items:
            item = selected_items[0]
            selected_data = (item.text(0), item.text(1), item.text(2))

        self._restore_filter_combo()
        identity = self._active_identity()

        self.tree.clear()
        self._binding_by_investigation = {}

        dm = self.main_window.get_directory_manager()
        investigations = dm.list_investigations()

        for inv_id in investigations:
            binding = self._read_binding_for(inv_id)
            category = self._classify_binding(binding, identity)
            self._binding_by_investigation[inv_id] = binding
            if not self._filter_allows(category):
                continue

            inv_item = QTreeWidgetItem(self.tree)
            inv_item.setText(0, inv_id)
            inv_item.setText(1, "Investigation")
            inv_item.setText(2, inv_id)
            inv_item.setText(3, self._binding_column_text(binding, identity))

            studies = dm.list_studies(inv_id)
            for study_id in studies:
                study_item = QTreeWidgetItem(inv_item)
                study_item.setText(0, study_id)
                study_item.setText(1, "Study")
                study_item.setText(2, study_id)

                # Load study metadata if available
                try:
                    study_json = dm.get_study_json_path(inv_id, study_id)
                    if study_json.exists():
                        with open(study_json, "r", encoding="utf-8") as f:
                            study_data = json.load(f)
                            # Handle both simple study structure and complete ISA-JSON structure
                            if (
                                "studies" in study_data
                                and isinstance(study_data["studies"], list)
                                and len(study_data["studies"]) > 0
                            ):
                                # Complete ISA-JSON structure: study name is in studies[0].title
                                study_name = study_data["studies"][0].get("title", "")
                            else:
                                # Bare study dict (converted datasets)
                                # carries the title directly; older simple
                                # structures used "study_name".
                                study_name = study_data.get("study_name") or study_data.get(
                                    "title", ""
                                )
                            if study_name:
                                study_item.setText(0, f"{study_id} - {study_name}")
                except Exception as e:  # noqa: F841
                    pass  # Skip if can't load metadata

        self.tree.expandAll()

        # Restore selection
        if selected_data:
            for i in range(self.tree.topLevelItemCount()):
                inv_item = self.tree.topLevelItem(i)
                if inv_item.text(0) == selected_data[0]:
                    inv_item.setSelected(True)
                    break
                for j in range(inv_item.childCount()):
                    study_item = inv_item.child(j)
                    if study_item.text(2) == selected_data[2]:
                        study_item.setSelected(True)
                        break

        self._update_action_states()

    def _on_create_investigation(self):
        """Handle create investigation button click."""
        dm = self.main_window.get_directory_manager()

        dialog = InvestigationDialog(self, dm=dm)
        if dialog.exec():
            inv_data = dialog.get_investigation_data()

            try:
                inv_id = inv_data["investigation_id"]
                inv_path = dm.create_investigation_directory(inv_id)

                if inv_path is None:
                    QMessageBox.critical(
                        self, "Error", f"Failed to create investigation directory for '{inv_id}'."
                    )
                    return

                # Save investigation metadata JSON.  New investigations are
                # bound to the active profile identity; existing files are
                # never touched (read-only detection lives in
                # utils.profile_binding).
                investigation_json = {
                    "identifier": inv_id,
                    "title": inv_data["title"],
                    "description": inv_data["description"],
                    "created_at": inv_data["created_at"],
                    "studies": [],
                }
                write_binding(investigation_json, get_profile().get_profile_identity())

                inv_json_path = inv_path / f"{inv_id}.json"
                with open(inv_json_path, "w", encoding="utf-8") as f:
                    json.dump(investigation_json, f, indent=2)

                # Auto-select the new investigation
                self.main_window.set_investigation(inv_id)

                self.main_window.status_bar.show_message(
                    f"Investigation '{inv_data['title']}' created successfully!"
                )
                self.refresh()

            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to create investigation:\n{str(e)}")

    def _on_create_study(self):
        """Handle create study button click."""
        dm = self.main_window.get_directory_manager()

        wizard = StudyWizard(self, dm=dm)
        if wizard.exec():
            study_data = wizard.get_study_data()

            try:
                # Create study directory
                dm.create_study_directory(study_data["investigation_id"], study_data["study_id"])

                # Copy sequence file if provided
                sequence_file_path = study_data.get("sequence_file_path")
                copied_sequence_path = None
                if sequence_file_path and Path(sequence_file_path).exists():
                    copied_sequence_path = dm.copy_sequence_file_to_study(
                        Path(sequence_file_path),
                        study_data["investigation_id"],
                        study_data["study_id"],
                    )

                # Update study_data with copied path for ISA-JSON export
                if copied_sequence_path:
                    # Store relative path from study directory
                    study_path = dm.get_study_path(
                        study_data["investigation_id"], study_data["study_id"]
                    )
                    relative_path = copied_sequence_path.relative_to(study_path)
                    study_data["copied_sequence_path"] = str(relative_path)

                # Export to complete ISA-JSON format
                investigation_id = study_data.get("investigation_id", "inv_1")
                study_id = study_data.get("study_id", "study_1")

                exporter = ISAJsonExporter(study_data, investigation_id, study_id)
                isa_json = exporter.export_complete_isa_json()

                # Save study JSON
                study_json_path = dm.get_study_json_path(investigation_id, study_id)

                with open(study_json_path, "w", encoding="utf-8") as f:
                    json.dump(isa_json, f, indent=2)

                self.main_window.status_bar.show_message(
                    f"Study '{study_data['study_name']}' created successfully!"
                )
                self.refresh()

            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to create study:\n{str(e)}")

    def _on_delete(self):
        """Handle delete button click."""
        selected = self.tree.selectedItems()
        if not selected:
            QMessageBox.information(
                self, "No Selection", "Please select an investigation or study to delete."
            )
            return

        item = selected[0]
        item_type = item.text(1)
        item_name = item.text(0)

        dm = self.main_window.get_directory_manager()
        # A direct studies folder is surfaced under a synthetic investigation
        # id; deleting that "investigation" would remove the user's folder.
        if item_type == "Investigation" and dm.is_synthetic_investigation(item.text(2)):
            QMessageBox.information(
                self,
                "Studies Folder",
                "This entry groups the selected studies folder and has no "
                "investigation data of its own. Delete individual studies or "
                "choose a different studies location instead.",
            )
            return

        # Confirm deletion
        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Are you sure you want to delete the {item_type.lower()} '{item_name}'?\n\n"
            "This action cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.No:
            return

        dm = self.main_window.get_directory_manager()

        try:
            if item_type == "Study":
                # Delete study
                inv_id = item.parent().text(0)
                study_id = item.text(2)
                dm.delete_study(inv_id, study_id)

                # Clear current study if it was deleted
                if self.main_window.current_study == study_id:
                    self.main_window.set_study(None)

            elif item_type == "Investigation":
                # Delete investigation (and all studies)
                inv_id = item.text(0)
                dm.delete_investigation(inv_id)

                # Clear current context if it was deleted
                if self.main_window.current_investigation == inv_id:
                    self.main_window.set_investigation(None)
                    self.main_window.set_study(None)

            self.main_window.status_bar.show_message(f"{item_type} deleted successfully!")
            self.refresh()

        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to delete {item_type.lower()}:\n{str(e)}")

    # ------------------------------------------------------------------
    # Bind-to-active + profile-mismatch flow
    # ------------------------------------------------------------------

    def _on_bind_profile(self):
        """Bind the selected investigation to the active profile."""
        inv_id = self._selected_investigation_id()
        if inv_id:
            self.bind_investigation_to_active(inv_id)

    def bind_investigation_to_active(
        self, inv_id: str, *, confirm: bool = True, prompt=None
    ) -> bool:
        """Write the active identity into *inv_id*'s investigation JSON.

        Only an explicit call writes: ``confirm`` asks the user first (tests
        pass ``confirm=False`` or inject ``prompt``).  Returns ``True`` when
        the block was written.
        """
        dm = self.main_window.get_directory_manager()
        try:
            inv_json_path = dm.get_investigation_path(inv_id) / f"{inv_id}.json"
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Invalid investigation id: {e}")
            return False
        if not inv_json_path.exists():
            QMessageBox.warning(
                self,
                "No Investigation File",
                f"No investigation JSON found for '{inv_id}'.",
            )
            return False

        identity = self._active_identity()
        if confirm:
            ask = prompt if prompt is not None else QMessageBox.question
            reply = ask(
                self,
                "Bind to active profile",
                f"Bind investigation '{inv_id}' to the active profile "
                f"'{identity.name or identity.id}'?\n\n"
                "This writes the profile block into the investigation JSON.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        try:
            with open(inv_json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("investigation JSON is not an object")
            write_binding(data, identity)
            with open(inv_json_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to bind investigation:\n{str(e)}")
            return False

        self.main_window.status_bar.show_message(
            f"Investigation '{inv_id}' bound to profile '{identity.name or identity.id}'"
        )
        self.refresh()
        return True

    def can_switch_profile(self) -> bool:
        """Whether "Switch profile & restart" is possible in this session.

        Only an explicit profile directory gives a known root to restart
        with; a neutral (built-in) session cannot switch.
        """
        identity = self._active_identity()
        root = identity.root
        return bool(identity.source == "profile" and root and Path(root).is_dir())

    def resolve_profile_mismatch(self, inv_id: str, binding=None, prompt=None) -> str:
        """Ask how to open a mismatched investigation and apply the choice.

        ``prompt`` is injectable (``prompt(inv_id, binding) -> choice``) so
        GUI tests never touch a modal.  Returns one of
        :data:`MISMATCH_READ_ONLY`, :data:`MISMATCH_CONTINUE`,
        :data:`MISMATCH_SWITCH`.
        """
        if binding is None:
            binding = self._read_binding_for(inv_id)
        ask = prompt if prompt is not None else self._prompt_profile_mismatch
        choice = ask(inv_id, binding)
        if choice not in (MISMATCH_READ_ONLY, MISMATCH_CONTINUE, MISMATCH_SWITCH):
            choice = MISMATCH_READ_ONLY
        self._apply_profile_choice(choice)
        return choice

    def _apply_profile_choice(self, choice: str) -> None:
        """Apply a mismatch choice to the window's read-only state."""
        if choice == MISMATCH_CONTINUE:
            self.main_window.set_read_only(False)
            self.main_window.status_bar.show_message(
                "Continuing with the mismatched profile — editing enabled"
            )
        elif choice == MISMATCH_SWITCH:
            self._switch_active_profile()
        else:
            self.main_window.set_read_only(True)
            self.main_window.status_bar.show_message(
                "Read-only: investigation is bound to a different profile"
            )

    def _switch_active_profile(self) -> None:
        """Explain how to restart with the owning profile (no mutation)."""
        identity = self._active_identity()
        QMessageBox.information(
            self,
            "Restart required",
            f"Restart the application with --profile {identity.root} to load "
            "the owning profile.\n\nNothing was written.",
        )

    def _prompt_profile_mismatch(self, inv_id: str, binding) -> str:
        """Modal mismatch dialog (default prompt implementation)."""
        box = QMessageBox(self)
        set_test_id(box, "dialog.profileMismatch", accessible_name="Profile mismatch")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Profile mismatch")
        box.setText(f"'{inv_id}' is {describe_binding(binding)}.")
        box.setInformativeText(
            "The active profile differs from the profile this investigation is "
            "bound to. Read-only disables Save, Delete, Add and auto-save so the "
            "data cannot be written under the wrong profile."
        )
        readonly_btn = box.addButton("Read-only", QMessageBox.ButtonRole.AcceptRole)
        if readonly_btn is not None:
            set_test_id(
                readonly_btn,
                "dialog.profileMismatch.readOnlyButton",
                accessible_name="Read-only",
            )
        continue_btn = box.addButton("Continue anyway", QMessageBox.ButtonRole.DestructiveRole)
        if continue_btn is not None:
            set_test_id(
                continue_btn,
                "dialog.profileMismatch.continueButton",
                accessible_name="Continue anyway",
            )
        switch_btn = None
        if self.can_switch_profile():
            switch_btn = box.addButton(
                "Switch profile & restart", QMessageBox.ButtonRole.ActionRole
            )
            if switch_btn is not None:
                set_test_id(
                    switch_btn,
                    "dialog.profileMismatch.switchButton",
                    accessible_name="Switch profile and restart",
                )
        else:
            box.setDetailedText(
                "Switch profile & restart is unavailable: no explicit profile "
                "root is active (running on the built-in neutral defaults)."
            )
        box.setDefaultButton(readonly_btn)
        box.exec()

        clicked = box.clickedButton()
        if clicked is continue_btn:
            return MISMATCH_CONTINUE
        if switch_btn is not None and clicked is switch_btn:
            return MISMATCH_SWITCH
        return MISMATCH_READ_ONLY

    def _maybe_handle_profile_mismatch(self, inv_id: str):
        """Prompt only when *inv_id* carries a non-matching binding."""
        binding = self._binding_by_investigation.get(inv_id)
        if binding is None and inv_id not in self._binding_by_investigation:
            binding = self._read_binding_for(inv_id)
        if self._classify_binding(binding) == CATEGORY_MISMATCH:
            return self.resolve_profile_mismatch(inv_id, binding)
        return None

    def _on_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        """Handle double-click on tree item."""
        item_type = item.text(1)

        if item_type == "Investigation":
            inv_id = item.text(0)
            self.main_window.set_investigation(inv_id)
            self._maybe_handle_profile_mismatch(inv_id)
            self.main_window.status_bar.show_message(f"Selected investigation: {inv_id}")

        elif item_type == "Study":
            parent = item.parent()
            if parent is None:
                return
            inv_id = parent.text(0)
            study_id = item.text(2)
            self.main_window.set_investigation(inv_id)
            self.main_window.set_study(study_id)
            self._maybe_handle_profile_mismatch(inv_id)
            self.main_window.status_bar.show_message(f"Selected study: {study_id}")

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int):
        """Handle single click on tree item - show details preview."""
        item_type = item.text(1)

        if item_type == "Investigation":
            inv_id = item.text(0)
            self._show_investigation_details(inv_id)
        elif item_type == "Study":
            parent = item.parent()
            if parent is None:
                return
            inv_id = parent.text(0)
            study_id = item.text(2)
            self._show_study_details(inv_id, study_id)

    def _show_investigation_details(self, inv_id: str):
        """Show investigation details in the preview panel."""
        dm = self.main_window.get_directory_manager()

        html_parts = []
        html_parts.append(
            f'<b style="font-size: 14px;">{ISAJsonPreviewHelper._escape(inv_id)}</b><br>'
        )
        html_parts.append("<span>Type:</span> Investigation<br>")

        # Load investigation metadata if available
        try:
            inv_path = dm.get_investigation_path(inv_id)
            inv_json_path = inv_path / f"{inv_id}.json"
            if inv_json_path.exists():
                with open(inv_json_path, "r", encoding="utf-8") as f:
                    inv_meta = json.load(f)
                title = inv_meta.get("title", "")
                description = inv_meta.get("description", "")
                if title:
                    html_parts.append(
                        f"<span>Title:</span> " f"{ISAJsonPreviewHelper._escape(title)}<br>"
                    )
                if description:
                    html_parts.append(
                        f"<span>Description:</span> "
                        f"{ISAJsonPreviewHelper._escape(description)}<br>"
                    )
        except Exception:
            pass

        # Binding provenance: read the JSON block, never infer from the
        # live profile.  A mismatched/unbound investigation gets the
        # Bind-to-active action (explicit click only).
        binding = self._binding_by_investigation.get(inv_id)
        if binding is None and inv_id not in self._binding_by_investigation:
            binding = self._read_binding_for(inv_id)
        identity = self._active_identity()
        active_name = identity.name or identity.id or "neutral"
        active_label = f"{active_name} ({identity.id or 'neutral'})"
        html_parts.append(
            f"<span>Binding:</span> "
            f"{ISAJsonPreviewHelper._escape(describe_binding(binding, identity))}<br>"
        )
        html_parts.append(
            f"<span>Active profile:</span> {ISAJsonPreviewHelper._escape(active_label)}<br>"
        )

        html_parts.append("<br>")

        # List studies
        try:
            studies = dm.list_studies(inv_id)
            if studies:
                html_parts.append(f"<b>Studies ({len(studies)}):</b><br>")
                html_parts.append('<ul style="margin-top: 2px;">')
                for study_id in studies:
                    # Try to load study title
                    study_title = ""
                    try:
                        study_json = dm.get_study_json_path(inv_id, study_id)
                        if study_json.exists():
                            with open(study_json, "r", encoding="utf-8") as f:
                                study_data = json.load(f)
                            if (
                                "studies" in study_data
                                and isinstance(study_data["studies"], list)
                                and len(study_data["studies"]) > 0
                            ):
                                study_title = study_data["studies"][0].get("title", "")
                            else:
                                study_title = study_data.get("title", "")
                    except Exception:
                        pass

                    display = ISAJsonPreviewHelper._escape(study_id)
                    if study_title:
                        display += f" - {ISAJsonPreviewHelper._escape(study_title)}"
                    html_parts.append(f"<li>{display}</li>")
                html_parts.append("</ul>")
            else:
                html_parts.append("<span>No studies found</span>")
        except Exception as e:
            html_parts.append(
                f'<span style="color: #dc3545;">Error: {ISAJsonPreviewHelper._escape(str(e))}</span>'  # noqa: E501
            )

        self.details_browser.setHtml("\n".join(html_parts))

    def _show_study_details(self, inv_id: str, study_id: str):
        """Show study details in the preview panel using ISA-JSON data."""
        dm = self.main_window.get_directory_manager()

        try:
            study_json_path = dm.get_study_json_path(inv_id, study_id)
            if not study_json_path.exists():
                self.details_browser.setHtml(
                    f"<span>Study file not found: {ISAJsonPreviewHelper._escape(study_id)}</span>"  # noqa: E501
                )
                return

            with open(study_json_path, "r", encoding="utf-8") as f:
                study_data = json.load(f)

            preview_helper = ISAJsonPreviewHelper(study_data)
            html = preview_helper.get_study_preview_html()
            html += self._files_on_disk_html(dm, inv_id, study_id)
            self.details_browser.setHtml(html)

        except Exception as e:
            self.details_browser.setHtml(
                f'<span style="color: #dc3545;">Error loading study: {ISAJsonPreviewHelper._escape(str(e))}</span>'  # noqa: E501
            )

    def _files_on_disk_html(self, dm, inv_id: str, study_id: str) -> str:
        """Summarize the study's on-disk file sets (original vs converted).

        Converted datasets (e.g. inv_example) keep the two sets under
        ``files/original/`` and ``files/converted/``; the ISA-JSON dataFiles
        only reference the originals, so the counts here are the only place
        the converted set is visible from the studies page.
        """
        try:
            study_path = dm.get_study_path(inv_id, study_id)
        except Exception:
            return ""

        parts = []
        for label, subdir in (("Original files", "original"), ("Converted files", "converted")):
            target = study_path / "files" / subdir
            if target.is_dir():
                count = sum(1 for p in target.iterdir() if p.is_file())
            else:
                count = 0
            parts.append(f"{label}: {count}")

        if not any(study_path.glob("files/*")):
            return ""

        return "<br><b>Files on disk:</b> " f"{ISAJsonPreviewHelper._escape(' | '.join(parts))}<br>"

    def on_enter(self):
        """Called when the page is shown."""
        self.refresh()

    def on_exit(self):
        """Called when the page is hidden."""
        pass

    def set_investigation(self, investigation_id: str):
        """Set the current investigation."""
        pass

    def set_study(self, study_id: str):
        """Set the current study."""
        pass
