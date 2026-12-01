"""
Batch pipeline dialog for the ISA-JSON Data Steward GUI.

Provides a modal dialog to configure and launch the shared 7-stage batch
pipeline (see :mod:`gui.batch_runner`), showing live stage progress and
log lines while it runs, and a results view (summary cards, per-experiment
table, errors/warnings, report link) when it completes.

The dialog resolves profile-derived values (investigation id, templates
root) **on the main thread** before starting the worker, and never calls
``get_profile()``/``set_profile()`` from the worker thread (D2).
"""

import re
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSlot
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from utils.input_detection import DEFAULT_EXPERIMENT_PATTERN, detect_input, format_detection

from ..agent_tools.ids import set_test_id
from ..batch_runner import BatchConfig, BatchWorker
from ..widgets.common import ActionButton, InfoCard, PrimaryButton, SectionHeader, set_ui_role

# Matches the per-experiment classification line produced by
# BatchProcessor._classify_experiments() (D4), e.g.
# "  E1: microscopy (0.85 confidence)".
_INFO_EXPERIMENT_PATTERN = re.compile(
    r"^\s*(?P<id>\S+):\s*(?P<type>.+?)\s*\((?P<conf>[\d.]+)\s*confidence\)$"
)

# Core validation layers offered as checkboxes (canonical order, all
# default-checked).  The optional ``ols`` layer is deliberately NOT in this
# list — it has its own, clearly-labeled checkbox (network-dependent).
_LAYER_CHECKS: list[tuple[str, str]] = [
    (
        "schema",
        "ISA-JSON structure, required fields & data types, plus offline "
        "isatools spec validation where available. Errors block export.",
    ),
    (
        "semantic",
        "Ontology term verification via prefix/namespace resolution and "
        "local rdflib lookup of cached ontologies (offline). Warnings only.",
    ),
    ("data_file", "Data-file presence, type & FAIR checks. Errors block export."),
    (
        "template",
        "Generated assay vs the profile assay template: parameter "
        "presence, unit-accession match, required attachments. Warnings only.",
    ),
    (
        "shacl",
        "SHACL shape validation of the profile ontology via pyshacl. "
        "Constraint violations are errors; skipped gracefully when "
        "pyshacl or the shapes file is absent.",
    ),
    (
        "owl",
        "rdflib-only OWL structural consistency checks (circular "
        "subclassOf, conflicting definitions, unsatisfiable-lite). Errors "
        "block export; deep reasoning stays with the HermiT offline/CI gate.",
    ),
]

_OLS_CHECKBOX_TIP = (
    "OPTIONAL, network-dependent layer (default OFF).\n\n"
    "Queries the EBI Ontology Lookup Service (OLS) web service "
    "(https://www.ebi.ac.uk/ols4/api) to cross-check terms that could not be "
    "verified against locally downloaded ontologies. Slower than the local "
    "lookup and requires an internet connection; it degrades gracefully "
    "(skipped with a note) when the network or OLS is unavailable.\n\n"
    "Intended for users who have not downloaded the reference ontologies."
)


class BatchProcessingDialog(QDialog):
    """Modal dialog to run the 7-stage batch pipeline."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        set_test_id(self, "dialog.batchProcessing", accessible_name="Batch pipeline dialog")
        self.setWindowTitle("Run Batch Pipeline")
        self.setMinimumWidth(640)
        self.worker: BatchWorker | None = None
        self._result = None
        self._report_path: str | None = None
        # Monotonic token used to drop stale debounced detection callbacks.
        self._detection_token = 0
        self._setup_ui()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        # --- Setup section -------------------------------------------
        layout.addWidget(SectionHeader("Pipeline Setup"))

        form = QFormLayout()

        self.data_root_edit = QLineEdit()
        set_test_id(
            self.data_root_edit,
            "dialog.batchProcessing.dataRootField",
            accessible_name="Data root directory",
        )
        self.data_root_edit.setPlaceholderText(
            "Root directory containing experiment folders (e.g. E1_, E2_ - pattern "
            "configurable in the profile)"
        )
        browse_data_btn = QPushButton("Browse...")
        set_test_id(
            browse_data_btn,
            "dialog.batchProcessing.browseDataButton",
            accessible_name="Browse for the data root",
        )
        browse_data_btn.setFixedWidth(80)
        browse_data_btn.clicked.connect(self._browse_data_root)
        data_root_row = QHBoxLayout()
        data_root_row.addWidget(self.data_root_edit)
        data_root_row.addWidget(browse_data_btn)
        form.addRow("Data root", data_root_row)

        # Experiment-folder pattern (prefilled from the profile).  Materialized
        # ELN folders need an override such as ``^([A-Za-z]*\d+)``; a blank
        # value keeps the profile/default pattern.
        self.experiment_pattern_edit = QLineEdit()
        set_test_id(
            self.experiment_pattern_edit,
            "dialog.batchProcessing.experimentPatternField",
            accessible_name="Experiment folder pattern",
        )
        self.experiment_pattern_edit.setPlaceholderText(
            r"Regular expression matched against top-level folder names, e.g. "
            r"^(EXP\d+); leave the default for profile-driven folders."
        )
        self.experiment_pattern_edit.setAccessibleDescription(
            "Regular expression identifying experiment folders; blank uses the "
            "profile/default pattern"
        )
        self.experiment_pattern_edit.setToolTip(
            "Regex matched against top-level folder names to identify experiment "
            "folders.\n\n"
            "Prefilled from the active profile's experiment_folder.pattern "
            f"(neutral default: {DEFAULT_EXPERIMENT_PATTERN}). Materialized ELN "
            "staging folders start with a document id, so a broader pattern such "
            "as ^([A-Za-z]*\\d+) is often needed."
        )
        form.addRow("Experiment pattern", self.experiment_pattern_edit)

        # Automatic "what kind of folder is this?" feedback (bounded, read-only
        # detection; see utils.input_detection).  Placed beside the picker and
        # never blocks: unknown/invalid paths get a neutral message.
        self.detection_label = QLabel(
            "Select a data root folder to see what kind of input it contains."
        )
        set_test_id(
            self.detection_label,
            "dialog.batchProcessing.detectionLabel",
            accessible_name="Detected input kind",
        )
        self.detection_label.setWordWrap(True)
        # The summary can be long: let the label span the whole form width and
        # grow vertically instead of being clipped horizontally.
        self.detection_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.detection_label.setMinimumHeight(self.detection_label.fontMetrics().lineSpacing())
        # Plain text: detection text can contain angle brackets (e.g. <dir>).
        self.detection_label.setTextFormat(Qt.TextFormat.PlainText)
        self.detection_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        set_ui_role(self.detection_label, "muted")
        self.detection_label.setStyleSheet("padding: 2px;")
        form.addRow(self.detection_label)

        self.output_dir_edit = QLineEdit()
        set_test_id(
            self.output_dir_edit,
            "dialog.batchProcessing.outputDirField",
            accessible_name="Output directory",
        )
        self.output_dir_edit.setPlaceholderText("Output directory for the processed investigation")
        browse_out_btn = QPushButton("Browse...")
        set_test_id(
            browse_out_btn,
            "dialog.batchProcessing.browseOutputButton",
            accessible_name="Browse for the output directory",
        )
        browse_out_btn.setFixedWidth(80)
        browse_out_btn.clicked.connect(self._browse_output_dir)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output_dir_edit)
        output_row.addWidget(browse_out_btn)
        form.addRow("Output directory", output_row)

        self.investigation_id_edit = QLineEdit()
        set_test_id(
            self.investigation_id_edit,
            "dialog.batchProcessing.investigationIdField",
            accessible_name="Investigation ID",
        )
        self.investigation_id_edit.setPlaceholderText("e.g. inv_default")
        form.addRow("Investigation ID", self.investigation_id_edit)

        # Optional investigation metadata (CLI parity: --investigation-title,
        # --investigation-description, --partner).  Blank keeps the core
        # defaults, which is exactly what the CLI does when those flags are
        # omitted — so an untouched dialog produces identical output.
        self.investigation_title_edit = QLineEdit()
        set_test_id(
            self.investigation_title_edit,
            "dialog.batchProcessing.investigationTitleField",
            accessible_name="Investigation title",
        )
        self.investigation_title_edit.setPlaceholderText(
            "Optional; blank uses '<investigation id> Investigation'"
        )
        self.investigation_title_edit.setAccessibleDescription(
            "Investigation title override; blank keeps the core default"
        )
        form.addRow("Investigation title", self.investigation_title_edit)

        self.investigation_description_edit = QLineEdit()
        set_test_id(
            self.investigation_description_edit,
            "dialog.batchProcessing.investigationDescriptionField",
            accessible_name="Investigation description",
        )
        self.investigation_description_edit.setPlaceholderText(
            "Optional; blank uses 'Investigation for <investigation id>'"
        )
        self.investigation_description_edit.setAccessibleDescription(
            "Investigation description override; blank keeps the core default"
        )
        form.addRow("Investigation description", self.investigation_description_edit)

        self.partner_edit = QLineEdit()
        set_test_id(
            self.partner_edit,
            "dialog.batchProcessing.partnerField",
            accessible_name="Partner label",
        )
        self.partner_edit.setPlaceholderText(
            "Optional partner label (written as the 'Partner' investigation comment)"
        )
        self.partner_edit.setAccessibleDescription(
            "Optional partner label written into the investigation comments"
        )
        form.addRow("Partner", self.partner_edit)

        self.reference_investigation_edit = QLineEdit()
        set_test_id(
            self.reference_investigation_edit,
            "dialog.batchProcessing.referenceInvestigationField",
            accessible_name="Reference investigation",
        )
        self.reference_investigation_edit.setPlaceholderText(
            "Optional: investigation JSON path or "
            "<dir>/<investigation_id>/<investigation_id>.json"
        )
        form.addRow("Reference investigation", self.reference_investigation_edit)

        self.skip_conversion_check = QCheckBox("Skip file format conversion (stage 4)")
        set_test_id(
            self.skip_conversion_check,
            "dialog.batchProcessing.skipConversionCheck",
            accessible_name="Skip file format conversion",
        )
        self.skip_conversion_check.setChecked(True)
        form.addRow("Options", self.skip_conversion_check)

        self.skip_validation_check = QCheckBox("Skip validation (stage 7)")
        set_test_id(
            self.skip_validation_check,
            "dialog.batchProcessing.skipValidationCheck",
            accessible_name="Skip validation",
        )
        self.skip_validation_check.setChecked(True)
        self.skip_validation_check.toggled.connect(self._on_skip_validation_toggled)
        form.addRow("Options", self.skip_validation_check)

        self.bind_profile_check = QCheckBox("Bind investigation to active profile")
        set_test_id(
            self.bind_profile_check,
            "dialog.batchProcessing.bindProfileCheck",
            accessible_name="Bind investigation to active profile",
        )
        self.bind_profile_check.setAccessibleDescription(
            "Record the active profile identity in the investigation JSON (provenance only)"
        )
        self.bind_profile_check.setChecked(False)
        self.bind_profile_check.setToolTip(
            "Provenance, not enforcement: writes the active profile id/name/"
            "namespace/version into the generated investigation JSON so a later "
            "session can tell which profile produced it.\n\n"
            "Off by default. It never changes study output and does not restrict "
            "which profile may open the data. Re-runs without it stay "
            "byte-identical to previous conversions."
        )
        form.addRow("Options", self.bind_profile_check)

        self.no_link_output_check = QCheckBox("Do not register output in investigations")
        set_test_id(
            self.no_link_output_check,
            "dialog.batchProcessing.noLinkOutputCheck",
            accessible_name="Do not register output in investigations",
        )
        self.no_link_output_check.setAccessibleDescription(
            "Skip the junction/symlink that exposes the batch output in "
            "investigations/ (scratch or demo output)"
        )
        self.no_link_output_check.setChecked(False)
        self.no_link_output_check.setToolTip(
            "Off by default.\n\n"
            "When on, the batch output is still written to the output directory "
            "(including its manifests and processing report) but is NOT "
            "registered/junction-linked into investigations/. Use it for "
            "scratch or demo output that should not appear in the "
            "investigation list. Same as the CLI --no-link-output flag."
        )
        form.addRow("Options", self.no_link_output_check)

        layout.addLayout(form)

        # --- Validation layers section -----------------------------------
        layout.addWidget(SectionHeader("Validation Layers (stage 7)"))

        self._layer_checks: dict[str, QCheckBox] = {}
        layers_widget = QWidget()
        layers_layout = QVBoxLayout(layers_widget)
        layers_layout.setContentsMargins(0, 0, 0, 0)
        for name, tooltip in _LAYER_CHECKS:
            check = QCheckBox(name)
            camel = "".join(part.title() for part in name.split("_"))
            set_test_id(
                check,
                f"dialog.batchProcessing.{camel[0].lower() + camel[1:]}LayerCheck",
                accessible_name=f"{name.replace('_', ' ')} validation layer",
            )
            check.setChecked(True)
            check.setToolTip(tooltip)
            check.setAccessibleDescription(tooltip)  # tooltips seed descriptions (P2-3)
            layers_layout.addWidget(check)
            self._layer_checks[name] = check

        self.ols_check = QCheckBox("OLS lookup (network, slow) — optional")
        set_test_id(
            self.ols_check,
            "dialog.batchProcessing.olsLayerCheck",
            accessible_name="OLS lookup layer",
        )
        self.ols_check.setAccessibleDescription("Look up ontology terms online (network, slow)")
        self.ols_check.setChecked(False)
        self.ols_check.setToolTip(_OLS_CHECKBOX_TIP)
        layers_layout.addWidget(self.ols_check)

        skip_validation_hint = QLabel(
            "Note: checking “Skip validation (stage 7)” above disables all layers."
        )
        skip_validation_hint.setStyleSheet("color: #888; font-size: 11px;")
        skip_validation_hint.setWordWrap(True)
        layers_layout.addWidget(skip_validation_hint)
        layout.addWidget(layers_widget)
        self._sync_layer_check_states()

        # Prefill the investigation id from the active profile (main thread).
        self._prefill_from_profile()

        # --- Progress section ------------------------------------------
        layout.addWidget(SectionHeader("Progress"))

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(1, 7)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        self.log_view = QPlainTextEdit()
        set_test_id(self.log_view, "dialog.batchProcessing.logView", accessible_name="Pipeline log")
        self.log_view.setAccessibleDescription("Live log of the running batch pipeline")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(180)
        self.log_view.setPlaceholderText("Pipeline log output...")
        layout.addWidget(self.log_view)

        # --- Results section (hidden until success) ---------------------
        self.results_widget = QWidget()
        self.results_widget.hide()
        self._setup_results_ui()
        layout.addWidget(self.results_widget)

        # --- Action buttons --------------------------------------------
        actions = QHBoxLayout()
        self.start_btn = PrimaryButton(
            "Start",
            test_id="dialog.batchProcessing.startButton",
            accessible_name="Start batch pipeline",
        )
        self.start_btn.clicked.connect(self._on_start)
        actions.addWidget(self.start_btn)

        self.cancel_btn = ActionButton(
            "Cancel",
            test_id="dialog.batchProcessing.cancelButton",
            accessible_name="Cancel",
        )
        self.cancel_btn.clicked.connect(self._on_cancel)
        actions.addWidget(self.cancel_btn)

        self.close_btn = ActionButton(
            "Close",
            test_id="dialog.batchProcessing.closeButton",
            accessible_name="Close",
        )
        self.close_btn.clicked.connect(self.close)
        actions.addWidget(self.close_btn)

        actions.addStretch()
        layout.addLayout(actions)

        # Detection follows the data-root field and the experiment pattern,
        # debounced so typing never triggers a scan per keystroke; also runs on
        # dialog open.
        self.data_root_edit.textChanged.connect(self._schedule_detection)
        self.experiment_pattern_edit.textChanged.connect(self._schedule_detection)
        self._refresh_detection()

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #c0392b; padding: 2px;")
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)

    def _setup_results_ui(self) -> None:
        layout = QVBoxLayout(self.results_widget)
        layout.setContentsMargins(0, 8, 0, 0)

        layout.addWidget(SectionHeader("Results"))

        # Summary cards
        cards = QGridLayout()
        cards.setSpacing(12)
        self.card_experiments = InfoCard("Experiments", "—")
        self.card_files = InfoCard("Files", "—")
        self.card_validation = InfoCard("Validation", "—")
        self.card_duration = InfoCard("Duration", "—")
        cards.addWidget(self.card_experiments, 0, 0)
        cards.addWidget(self.card_files, 0, 1)
        cards.addWidget(self.card_validation, 0, 2)
        cards.addWidget(self.card_duration, 0, 3)
        layout.addLayout(cards)

        # Per-layer status chips (passed / failed / skipped)
        self.layer_chip_row = QHBoxLayout()
        self.layer_chip_row.setSpacing(6)
        self._layer_chips: dict[str, QLabel] = {}
        for name, _tooltip in _LAYER_CHECKS + [("ols", "optional OLS lookup")]:
            chip = QLabel(f"{name}: —")
            chip.setStyleSheet("padding: 2px 6px; border-radius: 4px; background: #e8e8e8;")
            self.layer_chip_row.addWidget(chip)
            self._layer_chips[name] = chip
        self.layer_chip_row.addStretch()
        layout.addLayout(self.layer_chip_row)

        # Per-experiment table
        self.experiment_tree = QTreeWidget()
        set_test_id(
            self.experiment_tree,
            "dialog.batchProcessing.experimentTree",
            accessible_name="Classified experiments tree",
        )
        self.experiment_tree.setAccessibleDescription("Experiments classified by the pipeline")
        self.experiment_tree.setHeaderLabels(["Experiment", "Type", "Confidence"])
        self.experiment_tree.setColumnWidth(0, 140)
        self.experiment_tree.setColumnWidth(1, 220)
        self.experiment_tree.setMaximumHeight(180)
        # N3 consistency: view-level elide keeps long item text at a clean "…"
        self.experiment_tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        layout.addWidget(self.experiment_tree)

        # Errors / warnings
        self.messages_view = QPlainTextEdit()
        set_test_id(
            self.messages_view,
            "dialog.batchProcessing.messagesView",
            accessible_name="Validation messages",
        )
        self.messages_view.setAccessibleDescription("Validation messages of the batch run")
        self.messages_view.setReadOnly(True)
        self.messages_view.setMaximumHeight(140)
        layout.addWidget(self.messages_view)

        # Report link
        report_row = QHBoxLayout()
        self.report_label = QLabel("Report: —")
        self.report_label.setOpenExternalLinks(True)
        report_row.addWidget(self.report_label)
        self.open_folder_btn = ActionButton(
            "Open Folder",
            test_id="dialog.batchProcessing.openFolderButton",
            accessible_name="Open the output folder",
        )
        self.open_folder_btn.clicked.connect(self._open_report_folder)
        report_row.addWidget(self.open_folder_btn)
        report_row.addStretch()
        layout.addLayout(report_row)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _prefill_from_profile(self) -> None:
        """Prefill the investigation id and experiment pattern (main thread).

        The experiment-pattern field is *not* persisted in QSettings: this
        dialog keeps no settings of its own, so the consistent behaviour is to
        prefill from the active profile (or the neutral default) on every open.
        """
        try:
            from utils.config_loader import get_profile

            profile = get_profile()
            inv_id = profile.get_investigation_defaults().get("investigation_id", "")
            if inv_id:
                self.investigation_id_edit.setText(str(inv_id))
            self.experiment_pattern_edit.setText(self._profile_pattern_text(profile))
        except Exception:
            # Profile unavailable — fall back to the CLI defaults.
            self.investigation_id_edit.setText("inv_default")
            self.experiment_pattern_edit.setText(DEFAULT_EXPERIMENT_PATTERN)

    @staticmethod
    def _profile_pattern_text(profile) -> str:
        """Return the profile's experiment-folder pattern text (neutral default)."""
        getter = getattr(profile, "get_experiment_folder_pattern", None)
        if not callable(getter):
            return DEFAULT_EXPERIMENT_PATTERN
        try:
            compiled, _group = getter()
        except Exception:  # noqa: BLE001 - a broken profile must not block the dialog
            return DEFAULT_EXPERIMENT_PATTERN
        return getattr(compiled, "pattern", "") or DEFAULT_EXPERIMENT_PATTERN

    def _templates_root(self) -> str:
        """Resolve the active profile's assay-templates directory (main thread)."""
        try:
            from utils.config_loader import get_profile

            profile = get_profile()
            return str(Path(profile.get_templates_root()) / "assay_templates")
        except Exception:
            return "templates/assay_templates"

    def _attachment_ledger_schema(self) -> str:
        """Resolve the active profile's ELN attachment-ledger schema id."""
        try:
            from utils.config_loader import get_profile

            return (
                get_profile().get_schema(
                    "eln_attachment_ledger",
                    "isa-steward/eln-attachment-ledger/1",
                )
                or "isa-steward/eln-attachment-ledger/1"
            )
        except Exception:
            return "isa-steward/eln-attachment-ledger/1"

    def _browse_data_root(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Select Data Root", self.data_root_edit.text() or "."
        )
        if path:
            self.data_root_edit.setText(path)

    def _browse_output_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Select Output Directory", self.output_dir_edit.text() or "."
        )
        if path:
            self.output_dir_edit.setText(path)

    # ------------------------------------------------------------------
    # Input detection (automatic feedback for the data-root picker)
    # ------------------------------------------------------------------

    #: QSS ``uiRole`` used per detected kind (theme-aware, no new objectNames).
    _DETECTION_ROLES = {
        "experiment_folders": "success",
        "eln_staging": "success",
        "investigation": "success",
        "researchspace_eln": "warning",
        "mixed": "warning",
        "unknown": "warning",
        "not_found": "warning",
        "profile": "muted",
        "empty": "muted",
    }

    def _schedule_detection(self, _text: str = "") -> None:
        """Debounce detection so a path is not scanned on every keystroke."""
        self._detection_token += 1
        token = self._detection_token
        QTimer.singleShot(250, lambda: self._refresh_detection(token))

    def _refresh_detection(self, token: int | None = None) -> None:
        """Run the bounded input detector and render its result.

        Args:
            token: Debounce token; a callback whose token is stale (a newer
                keystroke arrived) is dropped.
        """
        if token is not None and token != self._detection_token:
            return
        try:
            from PyQt6 import sip

            if sip.isdeleted(self) or sip.isdeleted(self.data_root_edit):
                return
        except ImportError:  # pragma: no cover - PyQt6 always ships sip
            pass

        text = self.data_root_edit.text().strip()
        if not text:
            self._set_detection_message(
                "Select a data root folder to see what kind of input it contains.",
                "",
                "muted",
            )
            return

        profile = None
        try:
            from utils.config_loader import get_profile

            profile = get_profile()
        except Exception:  # noqa: BLE001 - detection must work without a profile
            profile = None

        try:
            detection = detect_input(
                text,
                profile=profile,
                experiment_pattern=self.experiment_pattern_edit.text().strip() or None,
            )
        except Exception as exc:  # noqa: BLE001 - never crash the dialog
            self._set_detection_message(
                f"Could not inspect this folder: {exc}",
                "",
                "warning",
            )
            return

        # One-line detection plus the recommended next step (the full details
        # and counts live in the tooltip).
        text = detection.message
        if detection.recommended_action:
            text = f"{text} {detection.recommended_action}"
        tooltip = format_detection(detection, verbose=True)
        role = self._DETECTION_ROLES.get(detection.kind, "muted")
        self._set_detection_message(text, tooltip, role)

    def _set_detection_message(self, text: str, tooltip: str, role: str) -> None:
        """Apply *text*/*tooltip* to the detection label with a theme-aware role.

        The word-wrapped label spans the form width; QFormLayout does not
        re-query ``heightForWidth`` after a text change, so the wrapped height
        is claimed explicitly — otherwise long summaries are clipped.
        """
        self.detection_label.setText(text)
        self.detection_label.setToolTip(tooltip)
        self.detection_label.setAccessibleDescription(tooltip or text)
        set_ui_role(self.detection_label, role)
        width = self.detection_label.width()
        if width <= 0:
            width = max(self.width() - 48, 320)
        height = self.detection_label.heightForWidth(width)
        if height > 0:
            self.detection_label.setMinimumHeight(height)
        self.detection_label.updateGeometry()

    def _sync_layer_check_states(self) -> None:
        """Enable/disable the layer checkboxes based on the skip-validation state."""
        enabled = not self.skip_validation_check.isChecked()
        for check in self._layer_checks.values():
            check.setEnabled(enabled)
        self.ols_check.setEnabled(enabled)

    @pyqtSlot(bool)
    def _on_skip_validation_toggled(self, checked: bool) -> None:
        """Toggle layer-checkbox availability when validation is skipped."""
        self._sync_layer_check_states()

    def _set_inputs_enabled(self, enabled: bool) -> None:
        """Enable/disable the setup inputs and Start button."""
        for widget in (
            self.data_root_edit,
            self.experiment_pattern_edit,
            self.output_dir_edit,
            self.investigation_id_edit,
            self.investigation_title_edit,
            self.investigation_description_edit,
            self.partner_edit,
            self.reference_investigation_edit,
            self.skip_conversion_check,
            self.skip_validation_check,
            self.bind_profile_check,
            self.no_link_output_check,
            self.ols_check,
            self.start_btn,
        ):
            widget.setEnabled(enabled)
        for check in self._layer_checks.values():
            check.setEnabled(enabled)

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _on_start(self) -> None:
        """Validate inputs and start the worker thread."""
        if self._worker_running():
            return

        data_root = self.data_root_edit.text().strip()
        output_dir = self.output_dir_edit.text().strip()
        investigation_id = self.investigation_id_edit.text().strip() or "inv_default"

        errors = []
        if not data_root:
            errors.append("Data root is required.")
        elif not Path(data_root).is_dir():
            errors.append(f"Data root does not exist or is not a directory: {data_root}")
        if not output_dir:
            errors.append("Output directory is required.")

        if errors:
            self.error_label.setText("\n".join(errors))
            return
        self.error_label.setText("")

        self.results_widget.hide()
        self.progress_bar.setValue(1)
        self.log_view.setPlainText("")

        selected = [name for name, check in self._layer_checks.items() if check.isChecked()]
        if self.ols_check.isChecked():
            selected.append("ols")

        cfg = BatchConfig(
            data_root=data_root,
            output_dir=output_dir,
            investigation_id=investigation_id,
            investigation_title=self.investigation_title_edit.text().strip(),
            investigation_description=self.investigation_description_edit.text().strip(),
            investigation_partner=self.partner_edit.text().strip(),
            templates_root=self._templates_root(),
            reference_investigation=self.reference_investigation_edit.text().strip(),
            attachment_ledger_schema=self._attachment_ledger_schema(),
            experiment_pattern=self.experiment_pattern_edit.text().strip(),
            skip_conversion=self.skip_conversion_check.isChecked(),
            skip_validation=self.skip_validation_check.isChecked(),
            bind_profile=self.bind_profile_check.isChecked(),
            no_link_output=self.no_link_output_check.isChecked(),
            validation_layers=",".join(selected),
            enable_ols=self.ols_check.isChecked(),
        )

        self.worker = BatchWorker(cfg, self)
        self.worker.stageChanged.connect(self._on_stage_changed)
        self.worker.progressPct.connect(self._on_progress)
        self.worker.logLine.connect(self._on_log_line)
        self.worker.failed.connect(self._on_failed)
        self.worker.succeeded.connect(self._on_succeeded)

        self._set_inputs_enabled(False)
        self.cancel_btn.setEnabled(True)
        self.worker.start()

    def _on_cancel(self) -> None:
        """Request cancellation of the running pipeline (D5)."""
        if self.worker is not None and self.worker.isRunning():
            self.worker.request_cancel()
            self.log_view.appendPlainText("Cancellation requested...")

    @pyqtSlot(int, str)
    def _on_stage_changed(self, stage: int, title: str) -> None:
        self.progress_bar.setValue(stage)
        self.progress_bar.setFormat(f"Stage {stage}/7: {title}")

    @pyqtSlot(int)
    def _on_progress(self, pct: int) -> None:
        # Coarse percentage is informational; the bar stays in stage range (1..7).
        self.progress_bar.setFormat(f"Stage {max(1, int(pct / 100 * 7))}/7 (~{pct}%)")

    @pyqtSlot(str)
    def _on_log_line(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    @pyqtSlot(str)
    def _on_failed(self, message: str) -> None:
        self.error_label.setText(f"Batch processing failed: {message}")
        self._worker_finished()

    @pyqtSlot(object, str)
    def _on_succeeded(self, result, report_path: str) -> None:
        self._result = result
        self._report_path = report_path
        self.progress_bar.setValue(7)
        self.progress_bar.setFormat("Complete")
        self._show_results()
        self._worker_finished()

    def _worker_finished(self) -> None:
        """Common cleanup when the worker has stopped."""
        self._set_inputs_enabled(True)
        self.cancel_btn.setEnabled(True)

    # ------------------------------------------------------------------
    # Results view (D4)
    # ------------------------------------------------------------------

    def _show_results(self) -> None:
        result = self._result
        if result is None:
            return

        self.card_experiments.value_label.setText(
            f"{result.total_experiments} total · {result.successful_experiments} ok · "
            f"{result.failed_experiments} failed"
        )
        self.card_files.value_label.setText(
            f"{result.total_files} total · {result.converted_files} converted · "
            f"{result.failed_conversions} failed"
        )
        validation_text = "✓ PASSED" if result.validation_passed else "✗ FAILED"
        self.card_validation.value_label.setText(validation_text)
        self.card_duration.value_label.setText(f"{result.processing_time_seconds:.1f}s")
        self._update_layer_chips(result)

        # Per-experiment table: prefer structured classifications (D5), fall back
        # to parsing the human-readable info lines (D4) so no data is lost.
        self.experiment_tree.clear()
        rows = self._parse_experiment_rows(result)
        for exp_id, exp_type, confidence in rows:
            item = QTreeWidgetItem([exp_id, exp_type, confidence])
            self.experiment_tree.addTopLevelItem(item)
        if not rows:
            self.experiment_tree.addTopLevelItem(
                QTreeWidgetItem(["(no per-experiment classifications)"])
            )
        self.experiment_tree.expandAll()

        # Errors / warnings (verbatim, never truncated)
        msg_lines = []
        if result.errors:
            msg_lines.append(f"ERRORS ({len(result.errors)}):")
            msg_lines.extend(f"  - {e}" for e in result.errors)
        if result.warnings:
            msg_lines.append(f"WARNINGS ({len(result.warnings)}):")
            msg_lines.extend(f"  - {w}" for w in result.warnings)
        if result.info:
            msg_lines.append("INFO:")
            msg_lines.extend(f"  {line}" for line in result.info)
        self.messages_view.setPlainText("\n".join(msg_lines) if msg_lines else "(no messages)")

        # Report link + Open Folder
        if self._report_path:
            self.report_label.setText(f"Report: {self._report_path}")
            self.open_folder_btn.setEnabled(True)
        else:
            self.report_label.setText("Report: —")
            self.open_folder_btn.setEnabled(False)

        self.results_widget.show()

    @staticmethod
    def _parse_experiment_rows(result) -> list[tuple[str, str, str]]:
        """Build (id, type, confidence) rows for the results table.

        Prefers the structured ``result.classifications`` (D5) and falls back
        to regex-parsing the human-readable ``result.info`` lines (D4).
        """
        rows: list[tuple[str, str, str]] = []
        classifications = getattr(result, "classifications", None)
        if classifications:
            for exp_id, info in classifications.items():
                confidence = info.get("confidence", "")
                rows.append(
                    (
                        str(exp_id),
                        str(info.get("type", "")),
                        f"{confidence}" if confidence is not None else "",
                    )
                )
            return rows

        for line in getattr(result, "info", []) or []:
            match = _INFO_EXPERIMENT_PATTERN.match(line)
            if match:
                rows.append((match.group("id"), match.group("type"), match.group("conf")))
        return rows

    def _update_layer_chips(self, result) -> None:
        """Fill the per-layer status chips from ``result.validation_report``.

        Chips not present in the report (validation skipped, or a layer not
        run) stay neutral; OLS is shown as "n/a" when it was not enabled.
        """
        chip_styles = {
            "passed": "background: #d4edda; color: #155724; border: 1px solid #a3d9b1;",
            "failed": "background: #f8d7da; color: #721c24; border: 1px solid #f1aeb5;",
            "skipped": "background: #fff3cd; color: #856404; border: 1px solid #ffe69c;",
        }
        report = getattr(result, "validation_report", None) or {}
        layers = report.get("layers") or []
        for name, chip in self._layer_chips.items():
            match = next((layer for layer in layers if layer.get("layer") == name), None)
            if match is None:
                chip.setText(f"{name}: not run")
                chip.setStyleSheet("padding: 2px 6px; border-radius: 4px; background: #e8e8e8;")
                continue
            status = str(match.get("status", "unknown"))
            chip.setText(f"{name}: {status}")
            chip.setStyleSheet(
                f"padding: 2px 6px; border-radius: 4px; "
                f"{chip_styles.get(status, chip_styles['skipped'])}"
            )

    def _open_report_folder(self) -> None:
        if not self._report_path:
            return
        folder = str(Path(self._report_path).parent)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _worker_running(self) -> bool:
        return self.worker is not None and self.worker.isRunning()

    def closeEvent(self, event) -> None:  # noqa: N802
        """Confirm and wait for a running worker before closing."""
        if self._worker_running():
            reply = QMessageBox.question(
                self,
                "Batch pipeline still running",
                "The batch pipeline is still running. Close and let it finish, or cancel?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.No:
                event.ignore()
                return
            if self.worker is not None:
                self.worker.wait(2000)
        event.accept()
