"""
Materials page for the ISA-JSON Data Steward GUI.
"""

import json

# Import utilities
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
)

from ..agent_tools.ids import set_test_id
from ..dialogs.material_dialog import MaterialDialog
from ..widgets.common import ActionButton, DangerButton, PrimaryButton, SectionHeader, set_ui_role
from .base_page import ScrollablePage

sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from utils.isa_json_exporter import ISAJsonExporter  # noqa: E402
from utils.isa_json_preview_helpers import ISAJsonPreviewHelper  # noqa: E402
from utils.logging_config import get_logger  # noqa: E402
from utils.material_manager import MaterialManager  # noqa: E402

logger = get_logger(__name__)


class MaterialsPage(ScrollablePage):
    """Materials page for managing material data."""

    def __init__(self, main_window):
        super().__init__(main_window)
        self.main_window = main_window
        self.material_manager = None
        self.materials = []
        self.current_filter = "All"
        self.current_scope = "Current study"
        self.preview_helper = None
        self._visible_rows = []
        self._helpers = {}
        self.setup_materials_ui()

    def setup_materials_ui(self):
        """Set up the materials UI."""
        # Header
        self.add_widget(SectionHeader("Materials"))

        # Filter layout
        filter_layout = QHBoxLayout()

        filter_label = QLabel("Filter by Type:")
        filter_label.setStyleSheet("font-weight: 500;")
        filter_layout.addWidget(filter_label)

        self.type_filter = QComboBox()
        set_test_id(
            self.type_filter,
            "page.materials.typeFilter",
            accessible_name="Material type filter",
        )
        self.type_filter.addItems(["All", "Sources", "Samples", "Other Materials"])
        self.type_filter.currentTextChanged.connect(self._on_filter_changed)
        filter_layout.addWidget(self.type_filter)

        scope_label = QLabel("Scope:")
        scope_label.setStyleSheet("font-weight: 500;")
        filter_layout.addWidget(scope_label)

        self.scope_combo = QComboBox()
        set_test_id(
            self.scope_combo,
            "page.materials.scopeCombo",
            accessible_name="Material scope",
        )
        self.scope_combo.setAccessibleDescription(
            "Show materials of the current study or of the whole investigation"
        )
        self.scope_combo.addItems(["Current study", "All studies in investigation"])
        self.scope_combo.currentTextChanged.connect(self._on_scope_changed)
        filter_layout.addWidget(self.scope_combo)

        search_label = QLabel("Search:")
        search_label.setStyleSheet("font-weight: 500;")
        filter_layout.addWidget(search_label)

        self.search_edit = QLineEdit()
        set_test_id(
            self.search_edit,
            "page.materials.searchField",
            accessible_name="Search materials",
        )
        self.search_edit.setAccessibleDescription(
            "Filter materials by name, study, or factor value (treatment, donor, ...)"
        )
        self.search_edit.setPlaceholderText("Search name, study or factor value...")
        self.search_edit.textChanged.connect(self._on_search_changed)
        filter_layout.addWidget(self.search_edit)

        filter_layout.addStretch()
        self.add_layout(filter_layout)

        # Main splitter: table (left) + details preview (right)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel: Materials table
        left_panel = QFrame()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget()
        set_test_id(self.table, "page.materials.materialsTable", accessible_name="Materials table")
        self.table.setAccessibleDescription("Materials of the current study")
        self.table.setColumnCount(7)
        self.table.setHorizontalHeaderLabels(
            ["Name", "Study", "Type", "ID", "Factor Values", "Characteristics", "Derives From"]
        )
        # U-08: content columns size to their content (full header text or a
        # clean "…" instead of mid-word clipping) and the last column
        # stretches, so the table never forces horizontal scrolling.
        header = self.table.horizontalHeader()
        for col in range(6):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        header.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)

        # Connect selection change to update preview
        self.table.itemSelectionChanged.connect(self._on_selection_changed)

        self.set_expanding(self.table)
        left_layout.addWidget(self.table)

        # Empty-state hint (U-13 pattern from images.py): muted placeholder,
        # mutually exclusive with the table.  Shown whenever the table would
        # render zero rows and explaining why, so an empty study never looks
        # like a display bug.
        self.empty_placeholder = QLabel("")
        set_test_id(
            self.empty_placeholder,
            "page.materials.emptyStateLabel",
            accessible_name="Materials empty state",
        )
        set_ui_role(self.empty_placeholder, "muted")
        self.empty_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_placeholder.setWordWrap(True)
        self.set_expanding(self.empty_placeholder)
        left_layout.addWidget(self.empty_placeholder)

        # Right panel: Material details preview
        right_panel = QFrame()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)

        # Details card
        details_group = QFrame()
        # U-03: theme colors come from the uiRole="panel" QSS rule; only box
        # metrics stay inline.
        set_ui_role(details_group, "panel")
        details_group.setStyleSheet("border-radius: 8px; padding: 12px;")
        details_layout = QVBoxLayout(details_group)

        details_header = QLabel("Material Details")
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
        self.details_browser.setHtml("<span>Select a material to view details</span>")
        details_layout.addWidget(self.details_browser)

        right_layout.addWidget(details_group)

        # Set stretch factors
        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)

        self.set_expanding(splitter)
        self.add_widget(splitter)

        # Buttons
        buttons_layout = QHBoxLayout()

        add_btn = PrimaryButton("Add Material")
        set_test_id(add_btn, "page.materials.addButton", accessible_name="Add material")
        add_btn.clicked.connect(self._on_add_material)
        buttons_layout.addWidget(add_btn)

        edit_btn = ActionButton("Edit Selected")
        set_test_id(edit_btn, "page.materials.editButton", accessible_name="Edit selected material")
        edit_btn.clicked.connect(self._on_edit_material)
        buttons_layout.addWidget(edit_btn)

        # U-14: destructive action -> DangerButton (testId/label unchanged).
        delete_btn = DangerButton("Delete Selected")
        set_test_id(
            delete_btn,
            "page.materials.deleteButton",
            accessible_name="Delete selected material",
        )
        delete_btn.clicked.connect(self._on_delete_material)
        buttons_layout.addWidget(delete_btn)

        refresh_btn = ActionButton("Refresh")
        set_test_id(
            refresh_btn,
            "page.materials.refreshButton",
            accessible_name="Refresh materials table",
        )
        refresh_btn.clicked.connect(self.refresh)
        buttons_layout.addWidget(refresh_btn)

        buttons_layout.addStretch()

        self.add_layout(buttons_layout)

        # U-11: keep references for selection/study gating; Edit/Delete start
        # disabled until a row is selected, Add until a study is loaded.
        self.add_btn = add_btn
        self.edit_btn = edit_btn
        self.delete_btn = delete_btn
        self._update_action_states()
        self._update_empty_state(0)

    def _update_action_states(self):
        """Enable/disable action buttons per selection/study state (U-11).

        Edit/Delete require a selected row; Add requires a loaded study.
        The QMessageBox guards in the handlers stay as defensive fallbacks
        but are unreachable through the normal click path.
        """
        has_selection = bool(self.table.selectionModel().selectedRows())
        self.edit_btn.setEnabled(has_selection)
        self.delete_btn.setEnabled(has_selection)
        self.add_btn.setEnabled(bool(self.main_window.current_study))

    def _update_empty_state(self, visible_count: int):
        """Toggle the U-13-style empty-state hint against the materials table.

        The placeholder is mutually exclusive with the table: it is shown
        whenever the table would render zero rows and explains why (no
        study selected / no materials in the study / the filter matched
        nothing).

        Args:
            visible_count: Number of rows the table is about to show.
        """
        scope_all = self.current_scope == "All studies in investigation"
        if not self.main_window.current_study and not scope_all:
            text = "Select a study to view its materials"
        elif not self.materials:
            text = "No materials in this study" if not scope_all else "No materials found"
        else:
            text = "No materials match the current filter"
        self.empty_placeholder.setText(text)

        empty = visible_count == 0
        self.empty_placeholder.setVisible(empty)
        self.table.setVisible(not empty)

    def refresh(self):
        """Refresh the materials table (respects scope; see ``_repopulate_table``)."""
        self.table.setRowCount(0)
        self.materials = []
        self._visible_rows = []
        self._helpers = {}
        self.preview_helper = None
        self._update_action_states()

        # Reset details panel
        self.details_browser.setHtml("<span>Select a material to view details</span>")
        self._update_empty_state(0)

        scope_all = self.current_scope == "All studies in investigation"
        dm = self.main_window.get_directory_manager()
        inv_id = self.main_window.current_investigation or "inv_1"
        study_id = self.main_window.current_study or "study_1"

        if scope_all:
            # Investigation-wide scope: every study's sources + samples + other
            # materials (converted datasets can hold 1,000+ samples) with their
            # factor values, filterable via the search box.
            if not self.main_window.current_investigation:
                return
            for scope_study_id in dm.list_studies(inv_id):
                study_data = self._load_study_data(inv_id, scope_study_id)
                if not study_data:
                    continue
                try:
                    self._helpers[scope_study_id] = ISAJsonPreviewHelper(study_data)
                except Exception as e:
                    logger.error(f"[MaterialsPage] Error building preview helper: {e}")
                manager = MaterialManager(
                    study_data, dm, investigation_id=inv_id, study_id=scope_study_id
                )
                for material in manager.get_all_materials():
                    material["_study_id"] = scope_study_id
                    self.materials.append(material)
            # Keep a current-study manager around for add/edit/save actions.
            self.material_manager = MaterialManager(
                self.main_window.get_study_data() or {},
                dm,
                investigation_id=inv_id,
                study_id=study_id,
            )
            self.repopulate_table()
            return

        # Check if study is selected
        if not self.main_window.current_study:
            return

        # Load materials from study data
        study_data = self.main_window.get_study_data()

        if not study_data:
            return

        # Build preview helper for ISA-JSON resolution
        try:
            self.preview_helper = ISAJsonPreviewHelper(study_data)
            self._helpers[study_id] = self.preview_helper
        except Exception as e:
            logger.error(f"[MaterialsPage] Error building preview helper: {e}")

        # Always reinitialize material manager to pick up the latest study data
        # (the study_data dict is replaced when a new study is selected)
        self.material_manager = MaterialManager(
            study_data,
            dm,
            investigation_id=inv_id,
            study_id=study_id,
        )

        # Get all materials
        self.materials = self.material_manager.get_all_materials()

        # If study-level materials are empty, try to collect from assay-level references
        if not self.materials:
            self.materials = self._collect_assay_materials(study_data)

        for material in self.materials:
            material["_study_id"] = study_id

        self.repopulate_table()

    def repopulate_table(self):
        """Re-apply the type filter + search and rebuild the rows.

        Kept separate from ``refresh()`` so search keystrokes never reload
        study data (investigation scope can span 150+ studies).
        """
        self.table.setRowCount(0)

        filtered_materials = self._apply_filter(self.materials)
        self._visible_rows = filtered_materials

        for material in filtered_materials:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._add_material_row(row, material)

        self._update_empty_state(len(filtered_materials))
        self._update_action_states()

    def _load_study_data(self, inv_id: str, study_id: str) -> dict:
        """Load one study.json (bare dict or ISA-JSON wrapper) or {}."""
        try:
            study_json = self.main_window.get_directory_manager().get_study_json_path(
                inv_id, study_id
            )
            if not study_json.exists():
                return {}
            with open(study_json, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            return loaded if isinstance(loaded, dict) else {}
        except Exception as e:
            logger.error(f"[MaterialsPage] Error loading {inv_id}/{study_id}: {e}")
            return {}

    def _add_material_row(self, row: int, material: dict):
        """Fill one table row: name, study, type, id, factor values, ..."""
        self.table.setItem(row, 0, QTableWidgetItem(material.get("name", "")))
        self.table.setItem(row, 1, QTableWidgetItem(material.get("_study_id", "")))

        material_type = material.get("materialType", "")
        type_display = material_type
        if material_type == "source":
            type_display = "Source"
        elif material_type == "sample":
            type_display = "Sample"
        elif material_type == "otherMaterial":
            type_display = "Other"
        self.table.setItem(row, 2, QTableWidgetItem(type_display))

        self.table.setItem(row, 3, QTableWidgetItem(material.get("@id", "")))

        # Factor values: compact "treatment=X; concentration=2 micromolar"
        # with the full unit/accession detail in the tooltip.
        helper = self._helpers.get(material.get("_study_id"))
        factor_texts = []
        factor_details = []
        for fv in material.get("factorValues", []):
            label, value, detail = self._factor_display(fv, helper)
            factor_texts.append(f"{label}={value}")
            factor_details.append(f"{label}={detail}")
        factor_item = QTableWidgetItem("; ".join(factor_texts))
        if factor_details:
            factor_item.setToolTip("\n".join(factor_details))
        self.table.setItem(row, 4, factor_item)

        # Characteristics count
        characteristics = material.get("characteristics", [])
        char_count = len(characteristics)
        char_text = f"{char_count} characteristic(s)"
        self.table.setItem(row, 5, QTableWidgetItem(char_text))

        # Derives from -- may be a single reference dict in converted
        # datasets (never slice a dict).
        derives_from = material.get("derivesFrom")
        if derives_from is None:
            derives_from = []
        elif isinstance(derives_from, dict):
            derives_from = [derives_from]
        derives_names = []
        for ref in derives_from[:3]:  # Show first 3
            ref_id = ref.get("@id", "") if isinstance(ref, dict) else str(ref)
            if helper:
                derives_names.append(helper.resolve_material_name(ref_id))
            else:
                derives_names.append(ref_id)
        derives_text = ", ".join(derives_names)
        if len(derives_from) > 3:
            derives_text += f" (+{len(derives_from) - 3} more)"
        self.table.setItem(row, 6, QTableWidgetItem(derives_text))

    @staticmethod
    def _factor_display(factor_value: dict, helper) -> tuple:
        """Return ``(label, compact_value, detail_value)`` for one factor value."""
        cat_ref = factor_value.get("category", {})
        cat_id = cat_ref.get("@id", "") if isinstance(cat_ref, dict) else str(cat_ref)
        value_obj = factor_value.get("value", {})
        if helper:
            label = helper._factor_label(factor_value)
            value = helper._factor_value_display(factor_value, include_accession=False)
            detail = helper._factor_value_display(factor_value, include_accession=True)
            return label, value, detail
        label = cat_id.rstrip("/").split("/")[-1] if "/" in cat_id else cat_id
        if isinstance(value_obj, dict):
            value = str(value_obj.get("annotationValue", value_obj.get("value", "")))
            unit = value_obj.get("unit")
            if isinstance(unit, dict) and unit.get("annotationValue"):
                value = f"{value} {unit['annotationValue']}"
        else:
            value = str(value_obj)
        return label, value, value

    def _collect_assay_materials(self, study_data: dict) -> list:
        """
        Collect materials from assay-level references when study-level materials are empty.
        This handles assays whose samples exist only as @id references.
        """
        materials = []
        seen_ids = set()

        # Get the study
        study = study_data
        if (
            "studies" in study_data
            and isinstance(study_data["studies"], list)
            and len(study_data["studies"]) > 0
        ):
            study = study_data["studies"][0]

        # Collect from assay-level materials section
        for assay in study.get("assays", []):
            assay_materials = assay.get("materials", {})
            for material_type, key in [
                ("sample", "samples"),
                ("source", "sources"),
                ("otherMaterial", "otherMaterials"),
            ]:
                for mat in assay_materials.get(key, []):
                    mat_id = mat.get("@id", "")
                    if mat_id and mat_id not in seen_ids:
                        seen_ids.add(mat_id)
                        # Try to resolve name from preview helper
                        name = mat.get("name", "")
                        if not name and self.preview_helper:
                            name = self.preview_helper.resolve_material_name(mat_id)
                        if name == mat_id:
                            # Extract readable name from @id
                            name = mat_id.split("#")[-1] if "#" in mat_id else mat_id
                            name = (
                                name.replace("sample_", "").replace("source_", "").replace("_", " ")
                            )
                        materials.append(
                            {
                                "@id": mat_id,
                                "name": name,
                                "materialType": material_type,
                                "characteristics": mat.get("characteristics", []),
                                "factorValues": mat.get("factorValues", []),
                                "derivesFrom": mat.get("derivesFrom", []),
                            }
                        )

        # Also collect from processSequence inputs/outputs
        for assay in study.get("assays", []):
            for proc in assay.get("processSequence", []):
                for inp in proc.get("inputs", []):
                    inp_id = inp.get("@id", "") if isinstance(inp, dict) else str(inp)
                    if inp_id and inp_id not in seen_ids:
                        seen_ids.add(inp_id)
                        name = inp_id.split("#")[-1] if "#" in inp_id else inp_id
                        name = name.replace("sample_", "").replace("source_", "").replace("_", " ")
                        materials.append(
                            {
                                "@id": inp_id,
                                "name": name,
                                "materialType": "sample",
                                "characteristics": [],
                                "factorValues": [],
                                "derivesFrom": [],
                            }
                        )

        return materials

    def _apply_filter(self, materials):
        """Apply the current type filter and search text to materials."""
        filtered = materials

        if self.current_filter != "All":
            type_map = {
                "Sources": "source",
                "Samples": "sample",
                "Other Materials": "otherMaterial",
            }
            filter_type = type_map.get(self.current_filter, "")
            filtered = [m for m in filtered if m.get("materialType", "") == filter_type]

        search_text = ""
        if hasattr(self, "search_edit"):
            search_text = self.search_edit.text().strip().lower()
        if search_text:
            filtered = [m for m in filtered if self._matches_search(m, search_text)]

        return filtered

    def _matches_search(self, material: dict, search_text: str) -> bool:
        """Whether a material matches the search text.

        Searches the name, study id and every factor value, so materials can
        be filtered by treatment / concentration / donor / eye / modifier /
        control_type / time point (the factor categories of converted
        datasets such as inv_ukf).
        """
        haystacks = [material.get("name", ""), material.get("_study_id", "")]
        for fv in material.get("factorValues", []):
            _label, value, detail = self._factor_display(
                fv, self._helpers.get(material.get("_study_id"))
            )
            haystacks.append(value)
            haystacks.append(detail)
        return search_text in " ".join(str(h) for h in haystacks).lower()

    def _on_filter_changed(self, filter_type):
        """Handle filter change."""
        self.current_filter = filter_type
        self.repopulate_table()

    def _on_scope_changed(self, scope: str):
        """Handle scope change (current study vs whole investigation)."""
        self.current_scope = scope
        self.refresh()

    def _on_search_changed(self, text: str):
        """Handle search text change (re-filter without reloading data)."""
        self.repopulate_table()

    def _on_selection_changed(self):
        """Handle table selection change - update the details preview."""
        self._update_action_states()
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            self.details_browser.setHtml("<span>Select a material to view details</span>")
            return

        row = selected_rows[0].row()
        filtered_materials = self._visible_rows

        if row < len(filtered_materials):
            material = filtered_materials[row]
            self._update_material_preview(material)
        else:
            self.details_browser.setHtml("<span>Select a material to view details</span>")

    def _update_material_preview(self, material: dict):
        """
        Update the details preview for a material.

        Args:
            material: Material dict from ISA-JSON
        """
        helper = self._helpers.get(material.get("_study_id")) or self.preview_helper
        if helper:
            html = helper.get_material_preview_html(material)
            self.details_browser.setHtml(html)
        else:
            # Fallback: basic display without ISA-JSON resolution
            html_parts = []
            name = material.get("name", "Unknown")
            mat_type = material.get("materialType", "")
            mat_id = material.get("@id", "")
            html_parts.append(
                f'<b style="font-size: 14px;">{ISAJsonPreviewHelper._escape(name)}</b><br>'
            )
            html_parts.append(
                f"<span>Type:</span> {ISAJsonPreviewHelper._escape(mat_type)}<br>"  # noqa: E501
            )
            if mat_id:
                html_parts.append(
                    f"<span>ID:</span> <code>{ISAJsonPreviewHelper._escape(mat_id)}</code>"  # noqa: E501
                )
            self.details_browser.setHtml("\n".join(html_parts))

    def _on_add_material(self):
        """Handle add material button click."""
        # Check if study is selected
        if not self.main_window.current_study:
            QMessageBox.information(
                self, "No Study Selected", "Please select a study first from the Studies page."
            )
            return

        # Get templates
        templates = self.material_manager.get_all_templates()

        # Open dialog
        dialog = MaterialDialog(
            self, dm=self.main_window.get_directory_manager(), material_data={}, templates=templates
        )
        dialog.setWindowTitle("Create Material")

        if dialog.exec():
            material_data = dialog.get_material_data()

            # Add to material manager
            material_type = material_data.get("materialType", "otherMaterial")
            self.material_manager.add_material(material_data, material_type)

            # Save to study file
            self.material_manager.save_to_study_file(
                self.main_window.current_investigation, self.main_window.current_study
            )

            self.main_window.status_bar.show_message(
                f"Material '{material_data['name']}' created successfully!"
            )
            self.refresh()

    def _on_edit_material(self):
        """Handle edit material button click."""
        selected_items = self.table.selectedItems()
        if not selected_items:
            QMessageBox.information(self, "No Selection", "Please select a material to edit.")
            return

        # Get the first selected row
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return
        row = selected_rows[0].row()

        # Get material from the currently visible rows
        filtered_materials = self._visible_rows
        if row < len(filtered_materials):
            material_data = filtered_materials[row]
        else:
            return

        # Get templates
        templates = self.material_manager.get_all_templates()

        # Open dialog with existing data
        dialog = MaterialDialog(
            self,
            dm=self.main_window.get_directory_manager(),
            material_data=material_data,
            templates=templates,
        )
        dialog.setWindowTitle(f"Edit Material: {material_data.get('name', '')}")

        if dialog.exec():
            updated_data = dialog.get_material_data()

            # Update material
            material_id = material_data.get("@id", "")
            self.material_manager.update_material(material_id, updated_data)

            # Save to study file
            self.material_manager.save_to_study_file(
                self.main_window.current_investigation, self.main_window.current_study
            )

            self.main_window.status_bar.show_message(
                f"Material '{updated_data['name']}' updated successfully!"
            )
            self.refresh()

    def _on_delete_material(self):
        """Handle delete material button click."""
        selected_items = self.table.selectedItems()
        if not selected_items:
            QMessageBox.information(self, "No Selection", "Please select a material to delete.")
            return

        # Get the first selected row
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            return
        row = selected_rows[0].row()

        # Get material from the currently visible rows
        filtered_materials = self._visible_rows
        if row < len(filtered_materials):
            material_data = filtered_materials[row]
        else:
            return
        material_name = material_data.get("name", "")
        material_id = material_data.get("@id", "")

        # Confirm deletion
        reply = QMessageBox.question(
            self,
            "Confirm Deletion",
            f"Are you sure you want to delete material '{material_name}'?\n\n"
            "This action cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            # Delete material
            self.material_manager.remove_material(material_id)

            # Save to study file
            self.material_manager.save_to_study_file(
                self.main_window.current_investigation, self.main_window.current_study
            )

            self.main_window.status_bar.show_message(
                f"Material '{material_name}' deleted successfully!"
            )
            self.refresh()

    def on_enter(self):
        """Called when the page is shown."""
        self.refresh()

    def on_exit(self):
        """Called when the page is hidden."""
        pass

    def set_investigation(self, investigation_id: str):
        """Set the current investigation."""
        self.refresh()

    def set_study(self, study_id: str):
        """Set the current study."""
        self.refresh()

    def save_data(self):
        """Save current page data as complete ISA-JSON format."""
        if not self.material_manager or not self.main_window.current_study:
            return

        study_data = self.main_window.get_study_data() or {}
        if not study_data:
            return

        # Export to complete ISA-JSON format
        investigation_id = self.main_window.current_investigation or "inv_1"
        study_id = self.main_window.current_study or "study_1"

        exporter = ISAJsonExporter(study_data, investigation_id, study_id)
        isa_json = exporter.export_complete_isa_json()

        # Save to file
        dm = self.main_window.get_directory_manager()
        study_json_path = dm.get_study_json_path(investigation_id, study_id)

        try:
            with open(study_json_path, "w", encoding="utf-8") as f:
                json.dump(isa_json, f, indent=2)

            # Update main window study data with the simple structure (not complete ISA-JSON)
            self.main_window.study_data = study_data
            self.main_window.status_bar.show_message("Saved as complete ISA-JSON!")
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to save materials:\n{str(e)}")

    def validate_data(self):
        """Validate current page data."""
        return True, []
