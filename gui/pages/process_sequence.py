"""
Process Sequence page for the ISA-JSON Data Steward GUI.
Enhanced version with material linking, default values, and process management.
"""

import json

# Import utilities
import sys
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QDropEvent, QResizeEvent
from PyQt6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..agent_tools.ids import set_test_id
from ..dialogs.material_selection_dialog import MaterialSelectionDialog
from ..widgets.common import ActionButton, DangerButton, PrimaryButton, SectionHeader, set_ui_role
from ..widgets.file_attachment_widget import FileAttachmentWidget
from .base_page import ScrollablePage

sys.path.insert(0, str(Path(__file__).parent.parent.parent))
from utils.isa_json_exporter import ISAJsonExporter  # noqa: E402
from utils.isa_json_preview_helpers import ISAJsonPreviewHelper, format_unit  # noqa: E402
from utils.logging_config import get_logger  # noqa: E402
from utils.material_handover_validator import MaterialHandoverValidator  # noqa: E402
from utils.material_manager import MaterialManager  # noqa: E402
from utils.process_sequence_manager import ProcessSequenceManager  # noqa: E402

logger = get_logger(__name__)


class DraggableTreeWidget(QTreeWidget):
    """Tree widget with drag and drop support for reordering."""

    itemMoved = pyqtSignal(int, int)  # old_index, new_index

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QTreeWidget.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.drag_start_index = None

    def startDrag(self, supportedActions):
        """Handle drag start."""
        item = self.currentItem()
        if item:
            self.drag_start_index = self.indexOfTopLevelItem(item)
        super().startDrag(supportedActions)

    def dropEvent(self, event: Optional[QDropEvent]):
        """Handle drop event for reordering."""
        if event is None:
            return
        if self.drag_start_index is not None:
            # Get drop position (convert QPointF to QPoint for itemAt)
            pos = event.position().toPoint()
            item = self.itemAt(pos)

            if item:
                new_index = self.indexOfTopLevelItem(item)
                self.itemMoved.emit(self.drag_start_index, new_index)

        event.accept()
        super().dropEvent(event)


class ProcessSequencePage(ScrollablePage):
    """Process Sequence page for entering experimental parameters and managing process flow."""

    def __init__(self, main_window):
        super().__init__(main_window)
        self.main_window = main_window
        self.current_process = None
        self.protocols = {}
        self.process_manager: Optional[ProcessSequenceManager] = None
        self.material_manager = None
        # Indexed resolver for the current study (materials / data files /
        # protocols).  Rebuilt once per study load so row rendering is O(1)
        # per reference instead of scanning the material lists.
        self.preview_helper: Optional[ISAJsonPreviewHelper] = None
        self.process_tree_items = {}  # Map process_id to tree item
        self._param_field_seq = 0  # Monotonic counter for dynamic parameter field IDs
        self.setup_process_ui()

    def setup_process_ui(self):
        """Set up the process sequence UI."""
        # Header
        self.add_widget(SectionHeader("Process Sequence"))

        # Main splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left panel: Process sequence tree
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)

        # Process sequence buttons
        buttons_layout = QHBoxLayout()

        add_btn = PrimaryButton(
            "Add Process",
            test_id="page.process_sequence.addProcessButton",
            accessible_name="Add process",
        )
        add_btn.clicked.connect(self._on_add_process)
        buttons_layout.addWidget(add_btn)

        # U-14: destructive action -> DangerButton (testId/label unchanged).
        remove_btn = DangerButton(
            "Remove",
            test_id="page.process_sequence.removeProcessButton",
            accessible_name="Remove selected process",
        )
        remove_btn.clicked.connect(self._on_remove_process)
        buttons_layout.addWidget(remove_btn)

        buttons_layout.addStretch()
        left_layout.addLayout(buttons_layout)

        # Process tree with drag-drop reordering
        self.tree = DraggableTreeWidget()
        set_test_id(
            self.tree,
            "page.process_sequence.processTree",
            accessible_name="Process sequence tree",
        )
        self.tree.setAccessibleDescription("Processes of the study; drag rows to reorder")
        self.tree.setHeaderLabels(["Process", "Protocol", "Materials"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setMinimumHeight(400)
        self.tree.itemSelectionChanged.connect(self._on_process_selected)
        self.tree.itemMoved.connect(self._on_process_moved)

        # N3 (revises U-08): ResizeToContents grew columns past the viewport,
        # clipping item text mid-glyph and forcing an internal horizontal
        # scrollbar.  Interactive columns with pinned widths let the
        # view-level elide engage ("Process" -> clean "…") and the last column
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
        # Widths: the details panel beside this tree enforces a ~650px
        # minimum, leaving the tree only ~289px of viewport.  The N3 contract
        # keeps columns 0/1 Interactive (so long text elides with a clean
        # suffix) and the last column Stretch (it refits to the remaining
        # space and can never force the internal horizontal scrollbar).
        # Column 1 is wider than the old fixed 70px status slot so the
        # protocol name has room; full text also lives in the tooltip and
        # the details panel.
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(False)
        header.resizeSection(0, 135)  # Process (human name + sample context)
        header.resizeSection(1, 95)  # Protocol
        header.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        left_layout.addWidget(self.tree)

        # Empty-state hint (U-13 pattern from images.py): muted placeholder,
        # mutually exclusive with the process tree.  Shown when a study is
        # loaded but its (merged study + assay) process sequence is empty,
        # so an empty sequence never looks like a display bug.
        self.empty_placeholder = QLabel("No processes in this study")
        set_test_id(
            self.empty_placeholder,
            "page.process_sequence.emptyStateLabel",
            accessible_name="Process list empty state",
        )
        set_ui_role(self.empty_placeholder, "muted")
        self.empty_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_placeholder.setWordWrap(True)
        left_layout.addWidget(self.empty_placeholder)
        self.empty_placeholder.setVisible(False)

        splitter.addWidget(left_panel)

        # Right panel: Process details
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)

        # Process info group
        info_group = QGroupBox("Process Information")
        info_layout = QFormLayout()

        self.process_name_label = QLabel("No process selected")
        self.process_name_label.setStyleSheet("font-weight: bold; font-size: 14px;")
        info_layout.addRow("Process:", self.process_name_label)

        self.protocol_label = QLabel("-")
        info_layout.addRow("Protocol:", self.protocol_label)

        # Honest, data-derived summary (ISA-JSON carries no execution
        # status, so this replaces the misleading "Pending" status column):
        # parameter / material / linked-file counts plus performer + date.
        self.details_label = QLabel("-")
        set_test_id(
            self.details_label,
            "page.process_sequence.detailsLabel",
            accessible_name="Process details",
        )
        self.details_label.setWordWrap(True)
        info_layout.addRow("Details:", self.details_label)

        info_group.setLayout(info_layout)
        right_layout.addWidget(info_group)

        # Parameters group
        params_group = QGroupBox("Parameters")
        params_layout = QVBoxLayout()

        self.params_scroll = QScrollArea()
        self.params_scroll.setWidgetResizable(True)
        self.params_scroll.setMinimumHeight(300)  # Initial minimum height
        self.params_widget = QWidget()
        self.params_layout = QFormLayout(self.params_widget)

        # Placeholder for parameters
        self.param_entries = {}

        self.params_scroll.setWidget(self.params_widget)
        params_layout.addWidget(self.params_scroll)
        params_group.setLayout(params_layout)
        right_layout.addWidget(params_group)

        # Materials group
        materials_group = QGroupBox("Materials")
        materials_layout = QVBoxLayout()

        # Inputs
        inputs_layout = QVBoxLayout()
        inputs_label = QLabel("<b>Inputs:</b>")
        inputs_layout.addWidget(inputs_label)

        self.inputs_list = QListWidget()
        set_test_id(
            self.inputs_list,
            "page.process_sequence.inputsList",
            accessible_name="Selected inputs list",
        )
        self.inputs_list.setAccessibleDescription("Input materials of the selected process")
        self.inputs_list.setMaximumHeight(100)
        inputs_layout.addWidget(self.inputs_list)

        select_inputs_btn = ActionButton(
            "Select Inputs...",
            test_id="page.process_sequence.selectInputsButton",
            accessible_name="Select process inputs",
        )
        select_inputs_btn.clicked.connect(self._on_select_inputs)
        inputs_layout.addWidget(select_inputs_btn)

        materials_layout.addLayout(inputs_layout)

        # Outputs
        outputs_layout = QVBoxLayout()
        outputs_label = QLabel("<b>Outputs:</b>")
        outputs_layout.addWidget(outputs_label)

        self.outputs_list = QListWidget()
        set_test_id(
            self.outputs_list,
            "page.process_sequence.outputsList",
            accessible_name="Selected outputs list",
        )
        self.outputs_list.setAccessibleDescription("Output materials of the selected process")
        self.outputs_list.setMaximumHeight(100)
        outputs_layout.addWidget(self.outputs_list)

        select_outputs_btn = ActionButton(
            "Select Outputs...",
            test_id="page.process_sequence.selectOutputsButton",
            accessible_name="Select process outputs",
        )
        select_outputs_btn.clicked.connect(self._on_select_outputs)
        outputs_layout.addWidget(select_outputs_btn)

        materials_layout.addLayout(outputs_layout)
        materials_group.setLayout(materials_layout)
        right_layout.addWidget(materials_group)

        # Files group
        files_group = QGroupBox("File Attachments")
        files_layout = QVBoxLayout()

        # Create file attachment widget
        self.file_attachment_widget = FileAttachmentWidget(parent=files_group)
        set_test_id(
            self.file_attachment_widget,
            "page.process_sequence.fileAttachments",
            accessible_name="File attachments",
        )
        self.file_attachment_widget.setAccessibleDescription(
            "Files attached to the selected process"
        )
        files_layout.addWidget(self.file_attachment_widget)

        files_group.setLayout(files_layout)
        right_layout.addWidget(files_group)

        # Validation status
        self.validation_label = QLabel("")
        self.validation_label.setWordWrap(True)
        self.validation_label.setStyleSheet("color: orange; padding: 5px;")
        right_layout.addWidget(self.validation_label)

        splitter.addWidget(right_panel)

        # Set stretch factors
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)

        self.set_expanding(splitter)
        self.add_widget(splitter)

        # Bottom buttons
        bottom_layout = QHBoxLayout()

        save_btn = PrimaryButton(
            "Save Process",
            test_id="page.process_sequence.saveButton",
            accessible_name="Save process",
        )
        save_btn.clicked.connect(self._on_save)
        bottom_layout.addWidget(save_btn)

        validate_btn = ActionButton(
            "Validate Handover",
            test_id="page.process_sequence.validateButton",
            accessible_name="Validate handover",
        )
        validate_btn.setAccessibleDescription("Check the input/output handover for consistency")
        validate_btn.clicked.connect(self._on_validate_handover)
        bottom_layout.addWidget(validate_btn)

        bottom_layout.addStretch()

        self.add_layout(bottom_layout)

        # U-11: keep references for selection/study gating; Remove/Save/
        # Validate start disabled until a process is selected, Add until a
        # study is loaded (ProcessSequenceManager exists).
        self.add_btn = add_btn
        self.remove_btn = remove_btn
        self.save_btn = save_btn
        self.validate_btn = validate_btn
        self._update_action_states()

    def _load_protocols(self):
        """Load protocol templates from templates directory."""
        self.tree.clear()
        self.process_tree_items = {}
        self.protocols = {}

        protocol_dir = self.main_window.get_templates_root() / "protocol_templates"

        if not protocol_dir.exists():
            self.main_window.status_bar.show_message("Protocol templates directory not found")
            # Still load the study's own process sequence -- a missing
            # profile must not wipe the processes of the selected study.
            self._load_process_sequence()
            if not self.process_manager:
                self._load_sample_protocols()
            self._update_empty_state()
            return

        # Group protocols by section (built dynamically from loaded data)
        sections: dict[str, list] = {}

        # Load protocol files
        for json_file in sorted(protocol_dir.glob("*.json")):
            try:
                with open(json_file, "r", encoding="utf-8") as f:
                    protocol_data = json.load(f)

                name = protocol_data.get("name", json_file.stem)
                section = self._get_protocol_section(name, protocol_data)

                if section not in sections:
                    sections[section] = []
                sections[section].append(
                    {"name": name, "filename": json_file.name, "data": protocol_data}
                )
                self.protocols[name] = protocol_data
            except Exception as e:
                logger.warning(f"Error loading protocol {json_file}: {e}")

        # Build tree from process sequence if available
        self._load_process_sequence()

        # If no process sequence, build from templates
        if not self.process_manager and sections:
            for section_name, protocols in sections.items():
                section_item = QTreeWidgetItem(self.tree)
                section_item.setText(0, section_name)
                section_item.setText(1, "")
                section_item.setExpanded(True)

                for protocol in protocols:
                    protocol_item = QTreeWidgetItem(section_item)
                    protocol_item.setText(0, protocol["name"])
                    protocol_item.setText(1, "Template")
                    protocol_item.setData(
                        0, Qt.ItemDataRole.UserRole, {"type": "template", "data": protocol["data"]}
                    )

        self._update_empty_state()
        self.main_window.status_bar.show_message(f"Loaded {len(self.protocols)} protocol templates")

    def _update_empty_state(self):
        """Toggle the U-13-style empty-state hint against the process tree.

        The placeholder is mutually exclusive with the tree: it is shown
        when a study is loaded but its merged process sequence (study-level
        + assay-level) is empty.  When no study is loaded the tree keeps
        showing the protocol templates instead.
        """
        study_loaded = self.process_manager is not None and bool(self.main_window.current_study)
        empty = study_loaded and self.tree.topLevelItemCount() == 0
        self.empty_placeholder.setVisible(empty)
        self.tree.setVisible(not empty)

    def _load_process_sequence(self):
        """Load existing process sequence from study data."""
        study_data = self.main_window.get_study_data()
        self.preview_helper = None
        if not study_data:
            # Drop stale per-study state so the template fallback can build
            # (a previously loaded study must never leak into "no study").
            self.process_manager = None
            self.material_manager = None
            self._update_empty_state()
            return

        # Extract process_sequence from studies[0]['processSequence']
        # The exported JSON has processSequence inside the studies array, not at top level
        process_sequence_data = {}

        # First, check if process_sequence exists at top level (for backward
        # compatibility).  A normalized dict is used as-is; a plain list is
        # merged with the assay-level sequence.
        if (
            isinstance(study_data.get("process_sequence"), dict)
            and study_data["process_sequence"].get("processes") is not None
        ):
            process_sequence_data = study_data["process_sequence"]
        elif isinstance(study_data.get("process_sequence"), list):
            process_sequence_data = {
                "processes": self._merge_assay_processes(
                    study_data, list(study_data["process_sequence"])
                )
            }
        # Check if processSequence is directly in study_data (bare study dict
        # written by the inv_ukf converter, or an already-extracted study).
        elif "processSequence" in study_data:
            isa_process_sequence = list(study_data["processSequence"])
            process_sequence_data = {
                "processes": self._merge_assay_processes(study_data, isa_process_sequence)
            }
        # Otherwise, look for processSequence in studies[0] (ISA-JSON format)
        elif (
            "studies" in study_data
            and study_data["studies"]
            and "processSequence" in study_data["studies"][0]
        ):
            # Convert camelCase to snake_case for internal use
            isa_process_sequence = list(study_data["studies"][0]["processSequence"])

            # Build a name-based index of study-level processes for deduplication
            study_by_name = {}
            for p in isa_process_sequence:
                pname = p.get("name", "")
                if pname:
                    study_by_name[pname] = p

            # Collect assay-level processes, merging with study-level to
            # avoid duplicates.  When the same process exists at both levels
            # (matching by *name*), keep the version with more information
            # (more parameterValues / inputs / outputs / performer).
            for assay in study_data["studies"][0].get("assays", []):
                assay_name = (
                    assay.get("@id", "").split("#")[-1]
                    if "#" in assay.get("@id", "")
                    else assay.get("name", "assay")
                )
                for assay_proc in assay.get("processSequence", []):
                    if "assayContext" not in assay_proc:
                        assay_proc["assayContext"] = assay_name

                    proc_name = assay_proc.get("name", "")
                    if proc_name and proc_name in study_by_name:
                        # Duplicate: pick the richer version
                        existing = study_by_name[proc_name]
                        if self._process_info_count(assay_proc) > self._process_info_count(
                            existing
                        ):
                            idx = isa_process_sequence.index(existing)
                            isa_process_sequence[idx] = assay_proc
                            study_by_name[proc_name] = assay_proc
                        else:
                            # Existing study-level process is richer or equal;
                            # ensure it carries the assayContext tag
                            if "assayContext" not in existing:
                                existing["assayContext"] = assay_name
                    else:
                        # Assay-only process – add to the merged list
                        isa_process_sequence.append(assay_proc)
                        if proc_name:
                            study_by_name[proc_name] = assay_proc

            process_sequence_data = {"processes": isa_process_sequence}

        # Restore preserved data (status and material names) from ISA-JSON format
        # Note: _inputNames and _outputNames are no longer stored in ISA-JSON for compliance
        # The GUI now handles both string (material ID) and dict formats for inputs/outputs
        for process in process_sequence_data.get("processes", []):
            # Convert @id to id for internal consistency
            if "@id" in process and "id" not in process:
                process["id"] = process["@id"]

            # Restore status from comments array if available
            comments = process.get("comments", [])
            for comment in comments:
                if comment.get("name") == "status":
                    process["status"] = comment.get("value", "")

            # Resolve the protocol reference.  Converted datasets such as
            # inv_ukf store {"@id": "<protocol name>"} without a "name" key,
            # so fall back to the @id (never silently blank the protocol).
            process["protocol_ref"] = self._resolve_protocol_ref(
                process.get("executesProtocol"), study_data
            )
            if not process["protocol_ref"]:
                process["protocol_ref"] = process.get("protocol_ref", "")

            # Convert ISA-JSON parameterValues to internal parameters format
            # ISA-JSON format: category: {"@id": "#parameter/param_name"}, value: string/number/dict
            # Internal format: parameters[].name, parameters[].value
            if "parameterValues" in process and "parameters" not in process:
                parameters = []
                for pv in process["parameterValues"]:
                    category = pv.get("category", {})
                    param_name = ""
                    if isinstance(category, dict):
                        # Newer ISA-JSON carries a human parameter name under
                        # "parameterName"; fall back to the @id fragment.
                        pname_ann = category.get("parameterName")
                        if isinstance(pname_ann, dict):
                            param_name = str(pname_ann.get("annotationValue", "") or "")
                        elif isinstance(pname_ann, str):
                            param_name = pname_ann
                        if not param_name:
                            param_id = category.get("@id", "")
                            param_name = param_id.replace("#parameter/", "").replace("_", " ")
                    elif isinstance(category, str):
                        param_name = category.replace("#parameter/", "").replace("_", " ")

                    value_data = pv.get("value", {})

                    # Handle various value formats: string, dict, or primitive (int, float, bool,
                    # None)
                    if isinstance(value_data, str):
                        value = value_data
                        unit = None
                    elif isinstance(value_data, dict):
                        # Check for nested value structure
                        if "value" in value_data:
                            value = value_data.get("value", "")
                            unit = value_data.get("unit", None)
                        else:
                            # Ontology annotation: keep any unit annotation
                            # (factor/parameter values may carry one).
                            value = value_data.get("annotationValue", "")
                            unit = value_data.get("unit", None)
                    else:
                        # value_data is a primitive (int, float, bool, None) - use directly
                        value = value_data if value_data is not None else ""
                        unit = None

                    # Only add if we have a valid param name
                    if param_name:
                        parameters.append({"name": param_name, "value": value, "unit": unit})
                process["parameters"] = parameters
            elif "parameters" in process:
                pass

            # Note: _inputNames and _outputNames are no longer restored from ISA-JSON
            # The _load_materials() method handles both string and dict formats
            pass

        # Update study_data with the extracted process_sequence for the process manager
        study_data["process_sequence"] = process_sequence_data

        # Build the indexed resolver once per study load (O(1) name lookups
        # for materials, assay data files and protocols).
        self.preview_helper = ISAJsonPreviewHelper(study_data)

        # Initialize material manager with investigation and study IDs for proper ID generation
        dm = self.main_window.get_directory_manager()
        self.material_manager = MaterialManager(
            study_data,
            dm,
            investigation_id=self.main_window.current_investigation,
            study_id=self.main_window.current_study,
        )

        # Initialize process manager with material manager and protocols
        self.process_manager = ProcessSequenceManager(
            study_data, self.material_manager, list(self.protocols.values())
        )

        # Build the tree from the (merged) process sequence.
        self._populate_process_tree(self.process_manager.get_processes())

    @staticmethod
    def _process_info_count(process: dict) -> int:
        """Return a heuristic count of information richness in *process*.

        Used during deduplication to decide which copy of a process to keep
        when the same process name appears at both study-level and
        assay-level ``processSequence``.  The version with the higher score
        wins.
        """
        count = 0
        count += len(process.get("parameterValues", []))
        count += len(process.get("parameters", []))
        count += len(process.get("inputs", []))
        count += len(process.get("outputs", []))
        if process.get("performer"):
            count += 1
        if process.get("date"):
            count += 1
        if process.get("comments"):
            count += len(process["comments"])
        return count

    # ------------------------------------------------------------------
    # Process-sequence normalization / display helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _process_key(process: dict) -> str:
        """Stable identity for deduplication (``@id`` first, then name)."""
        if not isinstance(process, dict):
            return ""
        return str(process.get("@id") or process.get("id") or process.get("name") or "")

    def _merge_assay_processes(self, study_data: dict, isa_processes: list) -> list:
        """Merge assay-level processes into *isa_processes* (in place).

        Converted datasets may list a process at both study and assay level.
        Deduplicate by ``@id`` (falling back to name), keep the richer copy,
        and tag every assay process with its human assay name under
        ``assayContext`` so the details panel can show provenance.
        """
        study = study_data
        studies = study_data.get("studies") if isinstance(study_data, dict) else None
        if isinstance(studies, list) and studies:
            study = studies[0]
        if not isinstance(study, dict):
            return isa_processes

        by_key: dict = {}
        for process in isa_processes:
            key = self._process_key(process)
            if key:
                by_key[key] = process

        for assay in study.get("assays", []) or []:
            assay_label = str(
                assay.get("name") or assay.get("@id", "").split("#")[-1] or "assay"
            )
            for assay_proc in assay.get("processSequence", []) or []:
                assay_proc.setdefault("assayContext", assay_label)
                key = self._process_key(assay_proc)
                existing = by_key.get(key)
                if existing is not None:
                    if self._process_info_count(assay_proc) > self._process_info_count(
                        existing
                    ):
                        isa_processes[isa_processes.index(existing)] = assay_proc
                        by_key[key] = assay_proc
                    else:
                        existing.setdefault("assayContext", assay_label)
                else:
                    isa_processes.append(assay_proc)
                    if key:
                        by_key[key] = assay_proc
        return isa_processes

    @staticmethod
    def _study_protocols(study_data: dict) -> list:
        """Return the study's protocol definitions from either data shape."""
        if not isinstance(study_data, dict):
            return []
        protocols = study_data.get("protocols")
        if isinstance(protocols, list):
            return protocols
        studies = study_data.get("studies")
        if isinstance(studies, list) and studies:
            study = studies[0]
            if isinstance(study, dict) and isinstance(study.get("protocols"), list):
                return study["protocols"]
        return []

    @staticmethod
    def _protocol_name_from_executes(executes_protocol) -> str:
        """Extract a human protocol name from ``executesProtocol``.

        Handles a dict with ``name`` and/or ``@id`` (converted datasets store
        only ``{"@id": "sample collection"}``), a full ``...#prot_<name>``
        URL, or a plain string.
        """
        if isinstance(executes_protocol, dict):
            name = str(executes_protocol.get("name") or "").strip()
            if name:
                return name
            ident = str(executes_protocol.get("@id", "") or "").strip()
        elif executes_protocol:
            ident = str(executes_protocol).strip()
        else:
            return ""
        if not ident:
            return ""
        if "#prot_" in ident:
            return ident.split("#prot_")[-1].replace("_", " ")
        if ident.startswith("#protocol/"):
            return ident.split("#protocol/")[-1]
        return ident

    def _resolve_protocol_ref(self, executes_protocol, study_data: dict) -> str:
        """Resolve ``executesProtocol`` to the study's human protocol name."""
        protocol_name = self._protocol_name_from_executes(executes_protocol)
        if not protocol_name:
            return ""
        wanted = protocol_name.lower()
        for protocol in self._study_protocols(study_data):
            candidates = {
                str(protocol.get("name", "")).lower(),
                str(protocol.get("@id", "")).lower(),
                str(protocol.get("@id", "")).split("#")[-1].lower(),
            }
            if wanted in candidates:
                return str(protocol.get("name") or protocol_name)
        return protocol_name

    def _protocol_info(self, process: dict) -> dict:
        """Return ``{name, type, accession, description}`` for a process."""
        name = str(process.get("protocol_ref") or "").strip()
        info = {"name": name, "type": "", "accession": "", "description": ""}
        if not name:
            return info
        protocol = None
        if self.preview_helper is not None:
            protocol = self.preview_helper.get_protocol(name)
        if protocol is None and self.process_manager is not None:
            for candidate in getattr(self.process_manager, "protocols", []) or []:
                if str(candidate.get("name", "")).lower() == name.lower():
                    protocol = candidate
                    break
        if protocol:
            info["name"] = str(protocol.get("name") or name)
            ptype = protocol.get("protocolType") or {}
            if isinstance(ptype, dict):
                info["type"] = str(ptype.get("annotationValue", "") or "")
                accession = str(ptype.get("termAccession", "") or "")
                if "/" in accession:
                    accession = accession.rstrip("/").split("/")[-1]
                info["accession"] = accession
            info["description"] = str(protocol.get("description", "") or "")
        return info

    def _protocol_column_text(self, process: dict) -> str:
        name = self._protocol_info(process)["name"]
        return name or "—"

    def _protocol_tooltip(self, process: dict) -> str:
        info = self._protocol_info(process)
        if not info["name"]:
            return "No protocol reference in the study data"
        type_bits = [bit for bit in (info["type"], info["accession"]) if bit]
        text = info["name"]
        if type_bits:
            text += " — " + " / ".join(type_bits)
        if info["description"]:
            text += "\n" + info["description"]
        return text

    @staticmethod
    def _reference_id(reference) -> str:
        if isinstance(reference, dict):
            return str(reference.get("@id") or reference.get("material_id") or "")
        return str(reference or "")

    _ACRONYMS = {
        "facs": "FACS",
        "dapi": "DAPI",
        "elisa": "ELISA",
        "pcr": "PCR",
        "dna": "DNA",
        "rna": "RNA",
        "fcs": "FCS",
        "mri": "MRI",
    }

    @classmethod
    def _humanize_token(cls, raw: str) -> str:
        """Turn ``facs_#sample/2`` style tokens into readable words."""
        raw = str(raw or "").strip(" _-")
        if not raw:
            return ""
        words = []
        for token in raw.replace("-", " ").split():
            for part in token.split("_"):
                if not part:
                    continue
                acronym = cls._ACRONYMS.get(part.lower())
                words.append(acronym or (part[:1].upper() + part[1:]))
        return " ".join(words)

    @classmethod
    def _humanize_reference(cls, reference_id: str) -> str:
        """Humanize an ``@id`` fragment when it cannot be resolved."""
        reference_id = str(reference_id or "").strip()
        if not reference_id:
            return ""
        if "#" in reference_id:
            reference_id = reference_id.rsplit("#", 1)[-1]
        if "/" in reference_id:
            reference_id = reference_id.rsplit("/", 1)[-1]
        return cls._humanize_token(reference_id)

    def _resolve_reference(self, reference_id: str):
        """Resolve an ISA-JSON ``@id`` to ``(display_name, kind)``.

        Uses the per-study indexed resolver (O(1)) and falls back to the
        process manager; unknown references return a humanized fragment
        (never a raw ``@id`` and never ``"Unknown"``).
        """
        if not reference_id:
            return ("", "")
        if self.preview_helper is not None:
            name, kind = self.preview_helper.resolve_reference(reference_id)
            if name:
                return (name, kind)
        if self.process_manager is not None:
            material = self.process_manager.get_material_by_id(reference_id)
            if material:
                return (
                    str(material.get("name", "")),
                    str(material.get("materialType", "material")),
                )
        return (self._humanize_reference(reference_id), "")

    def _linked_data_file_refs(self, process: dict) -> list:
        """Return ``[(ref_id, display_name), ...]`` for data-file outputs."""
        linked = []
        for reference in process.get("outputs", []) or []:
            reference_id = self._reference_id(reference)
            if not reference_id:
                continue
            name, kind = self._resolve_reference(reference_id)
            if kind == "data file" or reference_id.startswith("#data/"):
                linked.append(
                    (reference_id, name or self._humanize_reference(reference_id))
                )
        return linked

    def _display_process_name(self, process: dict) -> str:
        """Human process name, resolving ``facs_#sample/2`` sample context."""
        raw = str(process.get("name") or "").strip()
        context = ""
        if "#" in raw:
            base, fragment = raw.split("#", 1)
            raw = base
            fragment = fragment.strip()
            if fragment:
                reference_id = fragment if fragment.startswith("#") else "#" + fragment
                name, _kind = self._resolve_reference(reference_id)
                context = name
        display = self._humanize_token(raw)
        if not display:
            display = self._protocol_info(process)["name"] or "Process"
        if context and context.lower() not in display.lower():
            display = f"{display} ({context})"
        return display

    def _materials_column_text(self, process: dict) -> str:
        inputs = process.get("inputs", []) or []
        outputs = process.get("outputs", []) or []
        text = f"{len(inputs)}→{len(outputs)}"
        file_count = len(self._linked_data_file_refs(process))
        if file_count:
            text += f" · {file_count}f"
        return text

    def _materials_tooltip(self, process: dict) -> str:
        inputs = len(process.get("inputs", []) or [])
        outputs = len(process.get("outputs", []) or [])
        parts = [f"{inputs} input(s)", f"{outputs} output(s)"]
        file_count = len(self._linked_data_file_refs(process))
        if file_count:
            parts.append(f"{file_count} linked data file(s)")
        return " · ".join(parts)

    def _process_details_text(self, process: dict) -> str:
        """Honest, data-derived summary replacing an invented status."""
        params = process.get("parameters")
        if params is None:
            params = process.get("parameterValues") or []
        inputs = process.get("inputs", []) or []
        outputs = process.get("outputs", []) or []
        file_count = len(self._linked_data_file_refs(process))
        defined = bool(
            process.get("name")
            or process.get("protocol_ref")
            or params
            or inputs
            or outputs
        )
        parts = ["Defined" if defined else "Not defined"]
        parts.append(f"{len(params)} parameter(s)")
        parts.append(f"{len(inputs)} input(s) → {len(outputs)} output(s)")
        if file_count:
            parts.append(f"{file_count} linked data file(s)")
        performer = str(process.get("performer") or "").strip()
        if performer:
            parts.append(f"Performer: {performer}")
        date = str(process.get("date") or "").strip()
        if date:
            parts.append(f"Date: {date}")
        assay_context = str(process.get("assayContext") or "").strip()
        if assay_context:
            parts.append(f"Assay: {assay_context}")
        status = str(process.get("status") or "").strip()
        if status:
            parts.append(f"Status: {status}")
        return " · ".join(parts)

    def _get_process_id(self, process: dict) -> str:
        if self.process_manager is not None:
            return self.process_manager._get_process_id(process)
        return str(process.get("id", process.get("@id", "")))

    def _populate_process_tree(self, processes: list):
        """Rebuild the process tree from normalized process dicts."""
        self.tree.clear()
        self.process_tree_items = {}
        for process in processes:
            item = QTreeWidgetItem(self.tree)
            display_name = self._display_process_name(process)
            item.setText(0, display_name)
            item.setToolTip(0, display_name)
            item.setText(1, self._protocol_column_text(process))
            item.setToolTip(1, self._protocol_tooltip(process))
            item.setText(2, self._materials_column_text(process))
            item.setToolTip(2, self._materials_tooltip(process))
            item.setData(0, Qt.ItemDataRole.UserRole, {"type": "process", "data": process})
            self.process_tree_items[self._get_process_id(process)] = item
        self._update_empty_state()

    def _load_sample_protocols(self):
        """Show empty state when no profile/templates are loaded."""
        empty_item = QTreeWidgetItem(self.tree)
        empty_item.setText(
            0, "No profile loaded. Please configure a profile to see available processes."
        )
        empty_item.setText(1, "")
        empty_item.setFlags(empty_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)

    def _get_protocol_section(self, protocol_name: str, protocol_data: dict | None = None) -> str:
        """Determine which section a protocol belongs to.

        If the protocol data contains a ``section`` key, that value is used.
        Otherwise, falls back to a generic ``"Protocols"`` category so that
        no profile-specific keywords leak into the core codebase.
        """
        if protocol_data and isinstance(protocol_data.get("section"), str):
            return str(protocol_data["section"])
        return "Protocols"

    def _update_action_states(self):
        """Enable/disable action buttons per selection/study state (U-11).

        Remove/Save/Validate require a selected process; Add requires a
        loaded study (a ``ProcessSequenceManager``).  The QMessageBox
        guards in the handlers stay as defensive fallbacks but are
        unreachable through the normal click path.
        """
        has_process = self.current_process is not None
        self.remove_btn.setEnabled(has_process)
        self.save_btn.setEnabled(has_process)
        self.validate_btn.setEnabled(has_process)
        self.add_btn.setEnabled(self.process_manager is not None)

    def _on_process_selected(self):
        """Handle process selection change."""
        selected = self.tree.selectedItems()

        if not selected:
            self._clear_process_details()
            self.current_process = None
            self._update_action_states()
            return

        item = selected[0]
        item_data = item.data(0, Qt.ItemDataRole.UserRole) or {}

        if not item_data:
            # Non-process rows (template section headers / hints).
            self._clear_process_details()
            self.current_process = None
            self._update_action_states()
            return

        if item_data.get("type") == "template":
            # Template selected - prompt to add as process
            self._on_add_process_from_template(item_data["data"])
            self._update_action_states()
            return

        # Process selected
        process = item_data["data"]
        self.current_process = process
        self._load_process_details(process)
        self._update_action_states()

    def _load_process_details(self, process: dict):
        """Load process details into the right panel."""
        # Human process name (resolved sample context instead of raw @id).
        self.process_name_label.setText(self._display_process_name(process))

        protocol_name = process.get("protocol_ref", "")
        protocol_data = self.protocols.get(protocol_name, {})

        info = self._protocol_info(process)
        if info["name"]:
            type_bits = [bit for bit in (info["type"], info["accession"]) if bit]
            text = info["name"]
            if type_bits:
                text += " (" + " / ".join(type_bits) + ")"
            self.protocol_label.setText(text)
            self.protocol_label.setToolTip(info["description"])
        else:
            self.protocol_label.setText("—")
            self.protocol_label.setToolTip("No protocol reference in the study data")

        # Honest, data-derived summary (counts / performer / date).
        self.details_label.setText(self._process_details_text(process))

        # Load parameters with default values
        self._load_parameters(process, protocol_data)

        # Load materials
        self._load_materials(process)

        # Load files
        self._load_files(process, protocol_data)

    def _load_parameters(self, process: dict, protocol_data: dict):
        """Load parameters into the form with default values.

        Handles multiple parameter value sources in order of priority:
        1. Process parameter values (user-set values)
        2. Protocol template defaultValue (template-defined defaults)
        3. Protocol parameters from ISA-JSON (parameterName.annotationValue)
        4. Empty string (no default available)
        """
        self._clear_parameters()

        # Get parameters from process or protocol
        process_params = process.get("parameters", [])
        protocol_params = protocol_data.get("parameters", [])

        # Build a set of parameter names already handled via protocol template
        handled_names: set = set()

        # Merge: use process values if set, otherwise use protocol defaults
        for param_def in protocol_params:
            # Handle both template format ("name") and ISA-JSON format ("parameterName")
            param_name = param_def.get("name", "")
            if not param_name:
                pn = param_def.get("parameterName", {})
                if isinstance(pn, dict):
                    param_name = pn.get("annotationValue", "")
                elif isinstance(pn, str):
                    param_name = pn

            if not param_name:
                continue
            handled_names.add(param_name.lower())

            default_value = param_def.get("defaultValue", "")
            unit = param_def.get("unit", {})
            unit_name = format_unit(unit)

            # Find process parameter value if exists
            process_param = next(
                (p for p in process_params if p.get("name", "").lower() == param_name.lower()), None
            )

            # Determine the value to display:
            # 1. If process has a value set, use it
            # 2. Otherwise, use the default from template (may be empty string)
            if process_param:
                value = process_param.get("value", default_value)
            else:
                value = default_value

            self._add_parameter_entry(
                param_name, value, unit_name, param_def.get("description", ""), unit, default_value
            )

        # Also display process parameters that are NOT in the protocol template
        # (e.g., instrument values from ISA-JSON assay processes)
        for process_param in process_params:
            pname = process_param.get("name", "")
            if pname.lower() not in handled_names:
                value = process_param.get("value", "")
                unit = process_param.get("unit", None)
                self._add_parameter_entry(pname, value, format_unit(unit), "", unit, "")

    def _add_parameter_entry(
        self, param_name: str, value, unit_name: str, description: str, unit, default_value: str
    ):
        """Add a single parameter entry to the form."""
        entry = QLineEdit()
        set_test_id(
            entry,
            f"page.process_sequence.parameterValueField_{self._param_field_seq}",
            accessible_name=f"{param_name} value",
        )
        entry.setAccessibleDescription(description or f"Value for the {param_name} parameter")
        self._param_field_seq += 1

        if description:
            entry.setPlaceholderText(description)
        else:
            entry.setPlaceholderText("Enter value...")

        if value is not None and value != "":
            entry.setText(str(value))

        label_text = f"{param_name}:"
        display_unit = format_unit(unit) or unit_name
        if display_unit:
            label_text += f" [{display_unit}]"

        self.params_layout.addRow(label_text, entry)
        self.param_entries[param_name] = {
            "entry": entry,
            "unit": unit,
            "default": default_value,
            "description": description,
        }

    def _load_materials(self, process: dict):
        """Load input/output materials, resolving every reference to a name.

        Never renders a raw ``@id`` fragment or the literal ``"Unknown"``:
        indexed resolution covers samples / sources / other materials and
        assay data files, and an unresolved reference degrades to a
        humanized fragment.
        """
        self.inputs_list.clear()
        self.outputs_list.clear()

        for list_widget, references, role in (
            (self.inputs_list, process.get("inputs", []) or [], "input"),
            (self.outputs_list, process.get("outputs", []) or [], "output"),
        ):
            for reference in references:
                is_locked = False
                if isinstance(reference, dict) and (
                    "material_id" in reference or "name" in reference
                ):
                    # Internal / user-assigned format.
                    material_id = self._reference_id(reference)
                    material_name = str(reference.get("name") or "")
                    material_type = str(reference.get("materialType") or "")
                    is_locked = bool(reference.get("locked", False))
                    if not material_name:
                        name, kind = self._resolve_reference(material_id)
                        material_name = name
                        material_type = material_type or kind
                else:
                    # ISA-JSON reference (dict with @id, or a raw string).
                    material_id = self._reference_id(reference)
                    name, kind = self._resolve_reference(material_id)
                    material_name = name
                    material_type = kind

                material_name = (
                    material_name
                    or self._humanize_reference(material_id)
                    or "Unresolved reference"
                )

                # Add lock icon if manually assigned
                display_name = f"🔒 {material_name}" if is_locked else material_name

                list_item = QListWidgetItem(display_name)
                item_dict = {
                    "material_id": material_id,
                    "name": material_name,
                    "materialType": material_type,
                    "locked": is_locked,
                }
                list_item.setData(Qt.ItemDataRole.UserRole, item_dict)
                tooltip = role.capitalize()
                if material_type:
                    tooltip += f" · {material_type}"
                list_item.setToolTip(tooltip)
                list_widget.addItem(list_item)

    def _get_material_by_id(self, material_id: str) -> dict:
        """
        Get a material or data file by ID from the study data.

        Uses the per-study indexed resolver first (covers bare converted
        studies whose data files live in the top-level ``assays``), then the
        process manager.  Data-file references resolve to their human name
        instead of the old ``"Unknown"`` placeholder.

        Args:
            material_id: The material or data-file ID to look up

        Returns:
            Material dictionary or empty dict if not found
        """
        if not material_id:
            return {}

        if self.preview_helper is not None:
            material = self.preview_helper.get_material(material_id)
            if material:
                return material
            datafile = self.preview_helper.get_datafile(material_id)
            if datafile:
                resolved = dict(datafile)
                resolved.setdefault("@type", "DataFile")
                resolved.setdefault("materialType", "data file")
                return resolved

        if self.process_manager is not None:
            material = self.process_manager.get_material_by_id(material_id)
            if material:
                return material
        return {}

    def _load_files(self, process: dict, protocol_data: dict):
        """Load file attachments (incl. ISA-JSON data-file outputs)."""
        expected_attachments = list(protocol_data.get("expectedAttachments", []) or [])
        attached_files = list(process.get("files", []) or [])

        # Processes in converted datasets reference their produced files via
        # ``outputs`` (``#data/...``) rather than a ``files`` list.  Surface
        # them read-only so a process with outputs never claims "No files".
        linked_files = [
            {
                "original_filename": name,
                "file_type": "data",
                "attachment_type": "Linked data files",
                "file_path": reference_id,
                "read_only": True,
            }
            for reference_id, name in self._linked_data_file_refs(process)
        ]
        if linked_files and not expected_attachments:
            expected_attachments = [
                {
                    "name": "Linked data files",
                    "description": "Data files produced by this process (ISA-JSON outputs)",
                    "fileType": "data",
                    "multiple": True,
                    "readOnly": True,
                }
            ]

        # Update the file attachment widget (re-create with new data)
        self.file_attachment_widget.expected_attachments = expected_attachments
        self.file_attachment_widget.attached_files = attached_files + linked_files
        self.file_attachment_widget.setup_ui()

    def _clear_parameters(self):
        """Clear all parameter entries."""
        while self.params_layout.count() > 0:
            self.params_layout.removeRow(0)
        self.param_entries = {}

    def _clear_process_details(self):
        """Clear process details panel."""
        self.process_name_label.setText("No process selected")
        self.protocol_label.setText("-")
        self.protocol_label.setToolTip("")
        self.details_label.setText("-")
        self._clear_parameters()
        self.inputs_list.clear()
        self.outputs_list.clear()
        self.validation_label.setText("")

        # Clear file attachment widget
        self.file_attachment_widget.expected_attachments = []
        self.file_attachment_widget.attached_files = []
        self.file_attachment_widget.setup_ui()
        self._update_action_states()

    def _on_add_process(self):
        """Handle add process button click."""
        if not self.process_manager:
            QMessageBox.information(
                self, "No Study Selected", "Please select a study first from the Studies page."
            )
            return

        # Show menu to select protocol template
        menu = QMenu(self)
        menu.setTitle("Select Protocol Template")

        for protocol_name, protocol_data in self.protocols.items():
            action = menu.addAction(protocol_name)
            action.triggered.connect(
                lambda checked, data=protocol_data: self._on_add_process_from_template(data)
            )

        menu.exec(self.mapToGlobal(self.pos()))

    def _on_add_process_from_template(self, protocol_data: dict):
        """Add a process from a template with auto-linked materials."""
        if not self.process_manager:
            QMessageBox.information(
                self, "No Study Selected", "Please select a study first from the Studies page."
            )
            return

        # Get base process name from protocol
        base_process_name = protocol_data.get("name", "New Process")

        # Get counter for this process name
        process_counter = self.process_manager._get_next_process_counter(base_process_name)

        # Create unique process name
        process_name = f"{base_process_name} #{process_counter}"

        # Create new process from template
        process_id = f"p_{len(self.process_manager.get_processes())}"
        process = {
            "id": process_id,
            "name": process_name,  # Use unique process name
            "protocol_ref": protocol_data.get("name", ""),
            "order": len(self.process_manager.get_processes()),
            "inputs": [],
            "outputs": [],
            "parameters": [],
            "status": "Pending",
        }

        # Auto-link materials (will use the same counter)
        process = self.process_manager.auto_link_materials_for_process(
            process, len(self.process_manager.get_processes())
        )

        # Add to process sequence
        self.process_manager.add_process(process)
        self._refresh_process_tree()

        # Select the newly added process to show its materials
        if self.process_manager._get_process_id(process) in self.process_tree_items:
            item = self.process_tree_items[self.process_manager._get_process_id(process)]
            self.tree.setCurrentItem(item)
            self._on_process_selected()

        self.main_window.status_bar.show_message(
            f"Added process: {process['name']} with auto-linked materials"
        )

    def _on_remove_process(self):
        """Handle remove process button click."""
        if not self.current_process:
            QMessageBox.information(self, "No Selection", "Please select a process to remove.")
            return

        process_id = self.process_manager._get_process_id(self.current_process)
        process_name = self.current_process.get("name", "")

        reply = QMessageBox.question(
            self,
            "Confirm Removal",
            f"Are you sure you want to remove process '{process_name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if reply == QMessageBox.StandardButton.Yes:
            self.process_manager.remove_process(process_id)
            self._refresh_process_tree()
            self._clear_process_details()
            self.current_process = None

            self.main_window.status_bar.show_message(f"Removed process: {process_name}")

    def _on_process_moved(self, old_index: int, new_index: int):
        """Handle process move/reorder with material link updates."""
        if not self.process_manager:
            return

        processes = self.process_manager.get_processes()
        if 0 <= old_index < len(processes) and 0 <= new_index < len(processes):
            process = processes[old_index]
            process_id = self.process_manager._get_process_id(process)

            # Reorder process
            self.process_manager.reorder_process(process_id, new_index)

            # Update material links (preserving locked materials)
            self.process_manager.update_material_links_after_reorder(old_index, new_index)

            self._refresh_process_tree()

            self.main_window.status_bar.show_message("Moved process and updated material links")

    def _on_select_inputs(self):
        """Handle select inputs button click."""
        if not self.current_process:
            return

        # Get available materials
        materials = self.process_manager.get_all_materials()

        # Open material selection dialog
        dialog = MaterialSelectionDialog(
            self, materials=materials, title="Select Input Materials", multi_select=True
        )

        # Pre-select current inputs
        inputs = self.current_process.get("inputs", [])
        current_input_ids = []
        for i in inputs:
            if isinstance(i, str):
                # ISA-JSON format: i is a material ID string (URI)
                current_input_ids.append(i)
            elif isinstance(i, dict):
                # Dict format: extract material_id
                current_input_ids.append(i.get("material_id", ""))

        dialog.set_preselected_materials(current_input_ids)

        if dialog.exec():
            selected_materials = dialog.get_selected_materials()

            # Update process inputs and mark as locked
            self.current_process["inputs"] = [
                {
                    "material_id": m.get("@id", ""),
                    "name": m.get("name", ""),
                    "materialType": m.get("materialType", ""),
                    "locked": True,  # Mark as manually assigned
                }
                for m in selected_materials
            ]

            self._load_materials(self.current_process)
            self.main_window.status_bar.show_message(
                f"Updated inputs for {self.current_process['name']} (manual assignment)"
            )

    def _on_select_outputs(self):
        """Handle select outputs button click."""
        if not self.current_process:
            return

        # Get available materials (samples for outputs)
        materials = self.process_manager.get_materials_by_type("sample")

        # Open material selection dialog
        dialog = MaterialSelectionDialog(
            self, materials=materials, title="Select Output Materials", multi_select=True
        )

        # Pre-select current outputs
        outputs = self.current_process.get("outputs", [])
        current_output_ids = []
        for o in outputs:
            if isinstance(o, str):
                # ISA-JSON format: o is a material ID string (URI)
                current_output_ids.append(o)
            elif isinstance(o, dict):
                # Dict format: extract material_id
                current_output_ids.append(o.get("material_id", ""))

        dialog.set_preselected_materials(current_output_ids)

        if dialog.exec():
            selected_materials = dialog.get_selected_materials()

            # Update process outputs and mark as locked
            self.current_process["outputs"] = [
                {
                    "material_id": m.get("@id", ""),
                    "name": m.get("name", ""),
                    "materialType": m.get("materialType", ""),
                    "locked": True,  # Mark as manually assigned
                }
                for m in selected_materials
            ]

            self._load_materials(self.current_process)
            self.main_window.status_bar.show_message(
                f"Updated outputs for {self.current_process['name']} (manual assignment)"
            )

    def _on_save(self):
        """Handle save button click."""
        if not self.current_process:
            QMessageBox.information(self, "No Selection", "Please select a process to save.")
            return

        if not self.process_manager:
            QMessageBox.information(
                self, "No Study Selected", "Please select a study first from the Studies page."
            )
            return

        # Collect parameter values
        parameters = []
        for param_name, param_data in self.param_entries.items():
            entry = param_data["entry"]
            value = entry.text().strip()

            if value or value == param_data["default"]:
                param_obj = {"name": param_name, "value": value, "unit": param_data["unit"]}
                parameters.append(param_obj)

        # Update process - include inputs, outputs, and files
        process_id = self.process_manager._get_process_id(self.current_process)
        self.process_manager.update_process(
            process_id,
            {
                "parameters": parameters,
                "status": "Completed",
                "inputs": self.current_process.get("inputs", []),
                "outputs": self.current_process.get("outputs", []),
                "files": self.file_attachment_widget.attached_files,
            },
        )

        # Refresh the visible protocol / material summary for the saved row.
        # (Column 1 is the protocol, not an invented execution status.)
        if process_id in self.process_tree_items:
            item = self.process_tree_items[process_id]
            item.setText(1, self._protocol_column_text(self.current_process))
            item.setText(2, self._materials_column_text(self.current_process))
            item.setToolTip(2, self._materials_tooltip(self.current_process))

        # Save study JSON with ISA-JSON export
        self._save_study_with_isa_export()

        self.main_window.status_bar.show_message(f"Saved process '{self.current_process['name']}'!")

    def _save_study_with_isa_export(self):
        """
        Save study data as complete ISA-JSON format.
        """
        if not self.process_manager:
            return

        study_data = self.main_window.get_study_data() or {}
        if not study_data:
            return

        # Sync process manager's process_sequence to study_data before export
        # The process manager maintains its own state, but study_data needs to be updated
        # for the ISA-JSON exporter to include the processes
        study_data["process_sequence"] = self.process_manager.process_sequence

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
            QMessageBox.critical(self, "Error", f"Failed to save study:\n{str(e)}")
            raise

    def _on_validate_handover(self):
        """Validate material handover between processes."""
        if not self.process_manager:
            QMessageBox.information(
                self, "No Study Selected", "Please select a study first from the Studies page."
            )
            return

        # Get materials and processes
        materials = self.process_manager.get_all_materials()
        processes = self.process_manager.get_processes()

        # Validate
        validator = MaterialHandoverValidator(materials, processes)
        result = validator.validate()

        # Display results
        if result["valid"]:
            self.validation_label.setText("✓ Material handover is valid!")
            self.validation_label.setStyleSheet("color: green; padding: 5px;")
            QMessageBox.information(self, "Validation Successful", result["summary"])
        else:
            # Show warnings and errors
            messages = []
            for error in result["errors"]:
                messages.append(f"ERROR: {error['message']}")
            for warning in result["warnings"]:
                messages.append(f"WARNING: {warning['message']}")

            self.validation_label.setText(result["summary"])
            self.validation_label.setStyleSheet("color: orange; padding: 5px;")

            QMessageBox.warning(self, "Validation Results", "\n".join(messages))

    def _refresh_process_tree(self):
        """Refresh the process tree to reflect current state."""
        processes = self.process_manager.get_processes() if self.process_manager else []
        self._populate_process_tree(processes)
        self._update_action_states()

    def on_enter(self):
        """Called when the page is shown."""
        self._load_protocols()
        self._update_action_states()

    def on_exit(self):
        """Called when the page is hidden."""
        pass

    def set_investigation(self, investigation_id: str):
        """Set the current investigation."""
        self._load_protocols()

    def set_study(self, study_id: str):
        """Set the current study."""
        self._load_process_sequence()

        # If process manager was initialized, ensure it has the latest data
        if self.process_manager:
            # Refresh process tree to reflect any changes
            self._refresh_process_tree()
        self._update_action_states()

    def resizeEvent(self, event: Optional[QResizeEvent]):
        """Handle window resize to adjust parameters scroll area height."""
        if event is None:
            return
        super().resizeEvent(event)

        # Get the window height
        window_height = self.height()

        # Calculate a reasonable height for the parameters scroll area
        # Use 45% of window height, with minimum of 250 and maximum of 600
        params_height = int(window_height * 0.45)
        params_height = max(250, min(params_height, 600))

        # Set the minimum height for the parameters scroll area
        self.params_scroll.setMinimumHeight(params_height)
