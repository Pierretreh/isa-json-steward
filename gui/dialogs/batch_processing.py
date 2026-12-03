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

from PyQt6.QtCore import QRect, Qt, QTimer, QUrl, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QGuiApplication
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
    QScrollArea,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from utils.input_detection import DEFAULT_EXPERIMENT_PATTERN, detect_input, format_detection

from ..agent_tools.ids import set_test_id
from ..batch_runner import BatchConfig, BatchWorker, ElnBatchWorker
from ..eln_import import default_staging_parent, default_staging_path, staged_folder_names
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

    #: Smallest scrollable viewport kept even on very small screens, so the
    #: configuration form stays usable while the footer stays on-screen.
    _MIN_SCROLL_HEIGHT = 160

    #: Slack reserved for window decorations / window-manager frames when
    #: capping the dialog to the screen's available geometry.
    _SCREEN_MARGIN = 32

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
        # Auto-fill bookkeeping: a field the user edited keeps its value when
        # the selected archive (and therefore the derived default) changes.
        self._staging_auto = True
        self._investigation_id_auto = True
        self._investigation_title_auto = True
        self._eln_archive_root: str | None = None
        self._staging_root: str | None = None
        self._staging_removed = False
        self._setup_ui()
        # The dialog's content is taller than a 768 px-tall screen, so it must
        # open pre-fitted instead of relying on the window manager to clip it.
        available = self._available_geometry()
        if available is not None:
            self._fit_to_available_geometry(available)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Everything whose height varies (configuration form, ELN panel,
        # validation layers, progress log, results) lives inside a scroll
        # area; the Start/Cancel/Close footer below stays outside it so it is
        # always reachable, however small the screen or long the content.
        self.scroll_area = QScrollArea()
        set_test_id(
            self.scroll_area,
            "dialog.batchProcessing.scrollArea",
            accessible_name="Batch pipeline options",
        )
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QScrollArea.Shape.NoFrame)
        # Horizontal scrolling stays available only as a fallback: the dialog
        # sizes itself to the form's minimum width whenever the screen allows
        # (see _fit_to_available_geometry), so the bar is normally hidden.

        self.content_widget = QWidget()
        layout = QVBoxLayout(self.content_widget)
        layout.setContentsMargins(11, 11, 11, 11)
        layout.setSpacing(6)
        self.scroll_area.setWidget(self.content_widget)
        root.addWidget(self.scroll_area, 1)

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

        # --- ELN archive panel (shown only for a ResearchSpace export) ----
        # Selecting an unzipped archive is enough: pressing Start materializes
        # it into the auto-generated staging folder and converts it in one run.
        self.eln_panel = QWidget()
        set_test_id(
            self.eln_panel,
            "dialog.batchProcessing.elnPanel",
            accessible_name="ELN archive options",
        )
        eln_layout = QVBoxLayout(self.eln_panel)
        eln_layout.setContentsMargins(0, 4, 0, 4)
        eln_layout.setSpacing(4)

        self.eln_explanation = QLabel(
            "ResearchSpace ELN archive detected. Pressing Start materializes it "
            "into a staging folder and runs the batch pipeline automatically — "
            "no terminal or extra command needed."
        )
        self.eln_explanation.setWordWrap(True)
        self.eln_explanation.setTextFormat(Qt.TextFormat.PlainText)
        set_ui_role(self.eln_explanation, "muted")
        eln_layout.addWidget(self.eln_explanation)

        staging_row = QHBoxLayout()
        self.staging_path_edit = QLineEdit()
        set_test_id(
            self.staging_path_edit,
            "dialog.batchProcessing.stagingPathField",
            accessible_name="ELN staging folder",
        )
        self.staging_path_edit.setPlaceholderText(
            "Auto-generated user-writable staging folder (outside the archive)"
        )
        self.staging_path_edit.setAccessibleDescription(
            "Where materialized ELN records are written; kept after the run for diagnosis"
        )
        self.staging_path_edit.textEdited.connect(self._on_staging_path_edited)
        self.browse_staging_btn = QPushButton("Browse...")
        set_test_id(
            self.browse_staging_btn,
            "dialog.batchProcessing.browseStagingButton",
            accessible_name="Browse for the ELN staging folder",
        )
        self.browse_staging_btn.setFixedWidth(80)
        self.browse_staging_btn.clicked.connect(self._browse_staging_path)
        staging_row.addWidget(self.staging_path_edit)
        staging_row.addWidget(self.browse_staging_btn)
        eln_layout.addLayout(staging_row)

        self.include_empty_check = QCheckBox("Include empty records")
        set_test_id(
            self.include_empty_check,
            "dialog.batchProcessing.includeEmptyCheck",
            accessible_name="Include empty ELN records",
        )
        self.include_empty_check.setAccessibleDescription(
            "Materialize records with no narrative, attachments or images"
        )
        self.include_empty_check.setChecked(False)
        self.include_empty_check.setToolTip(
            "Off by default: records with no narrative, attachments or images are "
            "skipped. Enable to keep them as (mostly empty) studies."
        )
        eln_layout.addWidget(self.include_empty_check)

        self.keep_staging_check = QCheckBox("Keep staging tree after a successful run")
        set_test_id(
            self.keep_staging_check,
            "dialog.batchProcessing.keepStagingCheck",
            accessible_name="Keep ELN staging tree",
        )
        self.keep_staging_check.setAccessibleDescription(
            "Keep the materialized records on disk so the run can be inspected"
        )
        self.keep_staging_check.setChecked(True)
        self.keep_staging_check.setToolTip(
            "On by default: the materialized staging tree is kept and its path is "
            "shown in the results. The tree is always kept when a run fails. "
            "Turn this off to remove it after a successful conversion."
        )
        eln_layout.addWidget(self.keep_staging_check)

        self.eln_panel.hide()
        form.addRow(self.eln_panel)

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
        self.investigation_id_edit.textEdited.connect(self._on_investigation_id_edited)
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
        self.investigation_title_edit.textEdited.connect(self._on_investigation_title_edited)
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

        # Detection follows the data-root field and the experiment pattern,
        # debounced so typing never triggers a scan per keystroke; also runs on
        # dialog open.
        self.data_root_edit.textChanged.connect(self._schedule_detection)
        self.experiment_pattern_edit.textChanged.connect(self._schedule_detection)
        self._refresh_detection()

        # --- Fixed action footer (outside the scroll area) --------------
        # Start/Cancel/Close and the validation error stay pinned to the
        # dialog's bottom edge, so Start is reachable without scrolling even
        # when the configuration content is taller than the screen.
        self.footer_widget = QWidget()
        footer_layout = QVBoxLayout(self.footer_widget)
        footer_layout.setContentsMargins(11, 6, 11, 11)
        footer_layout.setSpacing(4)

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
        footer_layout.addLayout(actions)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color: #c0392b; padding: 2px;")
        self.error_label.setWordWrap(True)
        footer_layout.addWidget(self.error_label)

        root.addWidget(self.footer_widget)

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

        # Staging path (ELN runs) — selectable so the user can open/copy it.
        self.staging_result_label = QLabel("")
        set_test_id(
            self.staging_result_label,
            "dialog.batchProcessing.stagingResultLabel",
            accessible_name="ELN staging folder used",
        )
        self.staging_result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.staging_result_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.staging_result_label.setWordWrap(True)
        self.staging_result_label.hide()
        layout.addWidget(self.staging_result_label)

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
    # ELN import helpers
    # ------------------------------------------------------------------

    def _on_staging_path_edited(self, _text: str) -> None:
        """Stop auto-replacing the staging path once the user edits it."""
        self._staging_auto = False

    def _on_investigation_id_edited(self, _text: str) -> None:
        """Keep a user-entered investigation id when the archive changes."""
        self._investigation_id_auto = False

    def _on_investigation_title_edited(self, _text: str) -> None:
        """Keep a user-entered investigation title when the archive changes."""
        self._investigation_title_auto = False

    def _browse_staging_path(self) -> None:
        """Pick the staging folder (or a parent to place it in)."""
        start = self.staging_path_edit.text().strip() or str(default_staging_parent())
        path = QFileDialog.getExistingDirectory(self, "Select ELN Staging Folder", start)
        if path:
            self._staging_auto = False
            self.staging_path_edit.setText(path)

    @staticmethod
    def _sanitize_investigation_id(name: str) -> str:
        """Derive a stable investigation id from an archive folder name."""
        slug = re.sub(r"[^0-9A-Za-z]+", "_", (name or "").strip()).strip("_").lower()
        return f"inv_{slug}" if slug else "inv_eln_archive"

    def _apply_archive_defaults(self, archive_root: str) -> None:
        """Derive editable investigation id/title from the archive name."""
        stem = Path(archive_root).name or "ELN archive"
        if self._investigation_id_auto or not self.investigation_id_edit.text().strip():
            self.investigation_id_edit.setText(self._sanitize_investigation_id(stem))
        if self._investigation_title_auto or not self.investigation_title_edit.text().strip():
            self.investigation_title_edit.setText(stem)

    def _update_eln_panel(self, detection) -> None:
        """Show the ELN panel and auto-fill its defaults for an archive."""
        if detection is not None and detection.kind == "researchspace_eln":
            archive_root = str(detection.counts.get("archive_root") or detection.path)
            self._eln_archive_root = archive_root
            self.eln_panel.show()
            self.eln_explanation.setAccessibleDescription(
                f"ResearchSpace archive: {archive_root}. Start materializes and converts it."
            )
            if self._staging_auto or not self.staging_path_edit.text().strip():
                self.staging_path_edit.setText(str(default_staging_path(archive_root)))
            self._apply_archive_defaults(archive_root)
        else:
            self.eln_panel.hide()
            self._eln_archive_root = None

    def _eln_plugins(self):
        """Resolve the active profile's ELN plugins on this thread (D2).

        Returns ``(parser, conditions, warnings)``.  Plugin-load warnings are
        surfaced in the worker log rather than silently degrading to neutral.
        """
        try:
            from ..eln_import import resolve_eln_plugins

            return resolve_eln_plugins()
        except Exception as exc:  # noqa: BLE001 - neutral defaults always work
            from utils.batch.eln_defaults import NeutralElnConditions, NeutralElnParser

            return (
                NeutralElnParser(),
                NeutralElnConditions(),
                [f"ELN profile plugins unavailable, using neutral defaults: {exc}"],
            )

    @staticmethod
    def _staging_inside_archive(staging: str, archive_root: str) -> bool:
        """Whether *staging* would write inside *archive_root*."""
        try:
            staging_path = Path(staging).expanduser().resolve()
            archive_path = Path(archive_root).expanduser().resolve()
        except OSError:
            return False
        if staging_path == archive_path:
            return True
        try:
            staging_path.relative_to(archive_path)
        except ValueError:
            return False
        return True

    def _batch_config_kwargs(self) -> dict:
        """Collect the shared setup-field snapshot for a worker config."""
        selected_layers = [name for name, check in self._layer_checks.items() if check.isChecked()]
        if self.ols_check.isChecked():
            selected_layers.append("ols")
        return dict(
            data_root=self.data_root_edit.text().strip(),
            output_dir=self.output_dir_edit.text().strip(),
            investigation_id=self.investigation_id_edit.text().strip() or "inv_default",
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
            validation_layers=",".join(selected_layers),
            enable_ols=self.ols_check.isChecked(),
        )

    def _connect_worker_signals(self, worker: BatchWorker) -> None:
        """Connect the shared batch signals used by both worker classes."""
        worker.stageChanged.connect(self._on_stage_changed)
        worker.progressPct.connect(self._on_progress)
        worker.logLine.connect(self._on_log_line)
        worker.failed.connect(self._on_failed)
        worker.succeeded.connect(self._on_succeeded)

    def _detect_current(self):
        """Return the current detection for the data-root field, or ``None``."""
        data_root = self.data_root_edit.text().strip()
        if not data_root:
            return None
        try:
            from utils.config_loader import get_profile

            profile = get_profile()
        except Exception:  # noqa: BLE001 - detection works without a profile
            profile = None
        try:
            return detect_input(
                data_root,
                profile=profile,
                experiment_pattern=self.experiment_pattern_edit.text().strip() or None,
            )
        except Exception:  # noqa: BLE001 - never block Start on detection
            return None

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
            self._update_eln_panel(None)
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
            self._update_eln_panel(None)
            return

        # One-line detection plus the recommended next step (the full details
        # and counts live in the tooltip).  For a ResearchSpace archive the GUI
        # now performs the materialization itself, so point at Start.
        text = detection.message
        if detection.kind == "researchspace_eln":
            text = f"{text} Press Start to prepare and convert it automatically."
        elif detection.recommended_action:
            text = f"{text} {detection.recommended_action}"
        tooltip = format_detection(detection, verbose=True)
        role = self._DETECTION_ROLES.get(detection.kind, "muted")
        self._set_detection_message(text, tooltip, role)
        self._update_eln_panel(detection)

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
            self.staging_path_edit,
            self.browse_staging_btn,
            self.include_empty_check,
            self.keep_staging_check,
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
        self.staging_result_label.hide()
        self._staging_root = None
        self._staging_removed = False
        self.progress_bar.setRange(1, 7)
        self.progress_bar.setValue(1)
        self.log_view.setPlainText("")
        self.error_label.setText("")

        kwargs = self._batch_config_kwargs()
        detection = self._detect_current()
        kind = detection.kind if detection is not None else "experiment_folders"

        worker: BatchWorker
        if kind == "researchspace_eln":
            archive_root = str(
                (detection.counts.get("archive_root") if detection is not None else None)
                or data_root
            )
            staging = self.staging_path_edit.text().strip() or str(
                default_staging_path(archive_root)
            )
            if self._staging_inside_archive(staging, archive_root):
                self.error_label.setText(
                    "The staging folder must be outside the selected archive so "
                    f"the export is never modified.\nArchive: {archive_root}\n"
                    f"Staging: {staging}"
                )
                return
            if self._staging_inside_archive(output_dir, archive_root):
                self.error_label.setText(
                    "The output directory must also be outside the selected "
                    f"archive so the export is never modified.\n"
                    f"Archive: {archive_root}\nOutput: {output_dir}"
                )
                return
            self.staging_path_edit.setText(staging)
            parser, conditions, plugin_warnings = self._eln_plugins()
            cfg = BatchConfig(**kwargs)
            worker = ElnBatchWorker(
                cfg,
                archive_path=archive_root,
                staging_path=staging,
                include_empty=self.include_empty_check.isChecked(),
                keep_staging=self.keep_staging_check.isChecked(),
                parser=parser,
                conditions=conditions,
                plugin_warnings=plugin_warnings,
                parent=self,
            )
            worker.phaseChanged.connect(self._on_phase_changed)
            worker.progress.connect(self._on_prepare_progress)
            worker.stagingReady.connect(self._on_staging_ready)
            self.progress_bar.setRange(0, 0)
            self.progress_bar.setFormat("Preparing ELN archive…")
        elif kind == "eln_staging":
            # Already materialized: skip re-materialization and convert its
            # payload folders directly (explicit names, no pattern guesswork).
            folders = staged_folder_names(data_root) or list(
                (detection.counts.get("folders") if detection is not None else None) or []
            )
            if not folders:
                self.error_label.setText(
                    "Materialized ELN staging was detected but contains no payload "
                    f"folders with sidecars: {data_root}"
                )
                return
            cfg = BatchConfig(**kwargs, folders=folders)
            worker = BatchWorker(cfg, self)
        else:
            cfg = BatchConfig(**kwargs)
            worker = BatchWorker(cfg, self)

        self.worker = worker
        self._connect_worker_signals(worker)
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
        self.progress_bar.setRange(1, 7)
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
    def _on_phase_changed(self, phase: str) -> None:
        """Show the two-phase ELN flow on the progress bar and in the log."""
        if phase.lower().startswith("preparing"):
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(1, 7)
        self.progress_bar.setFormat(phase)
        self.log_view.appendPlainText(phase)

    @pyqtSlot(int, int)
    def _on_prepare_progress(self, done: int, total: int) -> None:
        """Per-document materialization progress for an ELN archive."""
        if total <= 0:
            self.progress_bar.setFormat(f"Preparing ELN archive… {done}")
            return
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(done)
        self.progress_bar.setFormat(f"Preparing ELN archive… {done}/{total}")

    @pyqtSlot(str)
    def _on_staging_ready(self, staging_root: str) -> None:
        """Remember and show the staging tree once materialization finishes."""
        self._staging_root = staging_root
        self.staging_path_edit.setText(staging_root)
        self.log_view.appendPlainText(f"Staging folder: {staging_root}")

    @pyqtSlot(str)
    def _on_failed(self, message: str) -> None:
        text = f"Batch processing failed: {message}"
        if self._staging_root and "staging" not in message.lower():
            text += f"\nStaging kept at: {self._staging_root}"
        self.error_label.setText(text)
        self._worker_finished()

    @pyqtSlot(object, str)
    def _on_succeeded(self, result, report_path: str) -> None:
        self._result = result
        self._report_path = report_path
        if isinstance(self.worker, ElnBatchWorker) and not self.keep_staging_check.isChecked():
            self._staging_removed = True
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

        # Tell the user where the materialized ELN staging tree lives (kept by
        # default; removed only when "Keep staging" was unchecked).
        if self._staging_root and self._staging_removed:
            self.staging_result_label.setText(
                "ELN staging folder removed after the successful run "
                f"(was: {self._staging_root})"
            )
            self.staging_result_label.show()
        elif self._staging_root:
            self.staging_result_label.setText(f"ELN staging folder: {self._staging_root}")
            self.staging_result_label.show()
        else:
            self.staging_result_label.hide()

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

    # ------------------------------------------------------------------
    # Screen fitting (the content is taller than common laptop screens)
    # ------------------------------------------------------------------

    def _available_geometry(self) -> QRect | None:
        """Return the available rect of the screen the dialog lives on."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:  # pragma: no cover - headless without a screen
            return None
        return screen.availableGeometry()

    def _fit_to_available_geometry(self, available: QRect) -> QRect:
        """Cap the dialog and the scrollable viewport to *available*.

        The configuration form's natural height (~945 px) exceeds a
        1366x768 laptop's usable height, which previously pushed the Start
        button below the screen edge with no way to scroll to it.  Capping
        the dialog and giving the scroll area a bounded maximum height keeps
        the fixed footer (Start/Cancel/Close + error label) on-screen while
        the variable-height content scrolls.

        Args:
            available: Usable screen rectangle, e.g.
                ``QGuiApplication.primaryScreen().availableGeometry()``.

        Returns:
            The dialog rectangle chosen, with the footer at its bottom edge.
        """
        max_width = max(480, available.width() - self._SCREEN_MARGIN)
        max_height = max(320, available.height() - self._SCREEN_MARGIN)

        # The footer is fixed; give the rest to the scroll area, but never
        # less than _MIN_SCROLL_HEIGHT so the form stays usable.
        footer_height = self.footer_widget.sizeHint().height()
        self.scroll_area.setMaximumHeight(max(self._MIN_SCROLL_HEIGHT, max_height - footer_height))
        self.setMaximumSize(max_width, max_height)

        # Prefer the form's own minimum width (single-column rows such as the
        # option checkboxes are wide) so nothing is clipped horizontally; the
        # vertical scrollbar's width is added so its appearance does not
        # re-trigger a horizontal bar.  On a narrow screen the scroll area
        # falls back to horizontal scrolling.
        content_min_width = max(0, self.content_widget.minimumSizeHint().width())
        scroll_bar = self.scroll_area.verticalScrollBar()
        scrollbar_width = scroll_bar.sizeHint().width() if scroll_bar is not None else 0
        width = min(max_width, max(self.minimumWidth(), content_min_width + scrollbar_width))

        # Use the available height when the content needs it (the form is
        # ~950 px tall); on a 768 px-tall screen this yields ~736 px and the
        # scroll area takes the difference.
        content_height = max(0, self.content_widget.sizeHint().height())
        height = min(
            max_height,
            max(content_height + footer_height, self._MIN_SCROLL_HEIGHT + footer_height),
        )
        self.resize(width, height)
        return self.geometry()

    def showEvent(self, event) -> None:  # noqa: N802
        """Fit the dialog to the current screen before it is displayed."""
        super().showEvent(event)
        available = self._available_geometry()
        if available is not None:
            self._fit_to_available_geometry(available)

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
