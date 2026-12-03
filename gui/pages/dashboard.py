"""
Dashboard page for the ISA-JSON Data Steward GUI.
"""

from pathlib import Path

from PyQt6.QtWidgets import QGridLayout, QLabel, QWidget

from ..agent_tools.ids import set_test_id
from ..profile_display import profile_summary
from ..widgets.common import (
    ActionButton,
    CardWidget,
    InfoCard,
    PrimaryButton,
    SectionHeader,
    set_ui_role,
)
from .base_page import ScrollablePage


class DashboardPage(ScrollablePage):
    """Dashboard page showing overview and quick actions."""

    def __init__(self, main_window):
        super().__init__(main_window)
        self.main_window = main_window
        self.setup_dashboard_ui()

    def setup_dashboard_ui(self):
        """Set up the dashboard UI."""
        # Welcome section
        welcome_label = QLabel("Dashboard")
        # U-03: no hardcoded color -- the theme QSS label color applies.
        welcome_label.setStyleSheet("""
            QLabel {
                font-size: 24px;
                font-weight: bold;
                padding: 10px 0;
            }
        """)
        self.add_widget(welcome_label)

        # Stats cards
        stats_layout = QGridLayout()
        stats_layout.setSpacing(16)

        self.investigations_card = InfoCard("Investigations", "0")
        self.studies_card = InfoCard("Studies", "0")
        self.assays_card = InfoCard("Assays", "0")
        self.images_card = InfoCard("Images", "0")

        stats_layout.addWidget(self.investigations_card, 0, 0)
        stats_layout.addWidget(self.studies_card, 0, 1)
        stats_layout.addWidget(self.assays_card, 0, 2)
        stats_layout.addWidget(self.images_card, 0, 3)

        stats_widget = QWidget()
        stats_widget.setLayout(stats_layout)
        self.add_widget(stats_widget)

        # Quick actions
        self.add_widget(SectionHeader("Quick Actions"))

        # U-08: a 3-column grid keeps the row's minimum width under the
        # default content viewport (a single row of five buttons forced a
        # horizontal scrollbar at the plan's 938px probe width).
        actions_layout = QGridLayout()
        actions_layout.setSpacing(12)

        create_inv_btn = PrimaryButton("Create New Investigation")
        set_test_id(
            create_inv_btn,
            "page.dashboard.createInvestigationButton",
            accessible_name="Create a new investigation",
        )
        create_inv_btn.clicked.connect(self._on_create_investigation)
        actions_layout.addWidget(create_inv_btn, 0, 0)

        create_study_btn = PrimaryButton("Create New Study")
        set_test_id(
            create_study_btn,
            "page.dashboard.createStudyButton",
            accessible_name="Create a new study",
        )
        create_study_btn.clicked.connect(self._on_create_study)
        actions_layout.addWidget(create_study_btn, 0, 1)

        open_study_btn = ActionButton("Open Recent Study")
        set_test_id(
            open_study_btn,
            "page.dashboard.openRecentStudyButton",
            accessible_name="Open the most recent study",
        )
        open_study_btn.clicked.connect(self._on_open_recent)
        actions_layout.addWidget(open_study_btn, 0, 2)

        batch_btn = PrimaryButton("Run Batch Pipeline")
        set_test_id(
            batch_btn,
            "page.dashboard.runBatchButton",
            accessible_name="Run the batch pipeline",
        )
        batch_btn.clicked.connect(self._on_run_batch_pipeline)
        actions_layout.addWidget(batch_btn, 1, 0)

        browse_ontology_btn = ActionButton("Browse Ontology")
        set_test_id(
            browse_ontology_btn,
            "page.dashboard.browseOntologyButton",
            accessible_name="Browse the ontology",
        )
        browse_ontology_btn.clicked.connect(self._on_browse_ontology)
        actions_layout.addWidget(browse_ontology_btn, 1, 1)

        actions_widget = QWidget()
        actions_widget.setLayout(actions_layout)
        self.add_widget(actions_widget)

        # Current context
        self.add_widget(SectionHeader("Current Context"))

        context_card = CardWidget()
        # N8: reuse the layout CardWidget.setup_ui() already installs -- a
        # second QVBoxLayout() here was refused by Qt ("QLayout: ... already
        # has a layout"), so these labels never rendered.
        context_layout = context_card.layout()

        self.profile_label = QLabel("Profile: unknown")
        set_test_id(
            self.profile_label,
            "page.dashboard.profileValue",
            accessible_name="Active profile",
        )
        self.profile_label.setStyleSheet("padding: 4px;")
        context_layout.addWidget(self.profile_label)

        self.data_source_label = QLabel("Studies location: default investigations root")
        set_test_id(
            self.data_source_label,
            "page.dashboard.dataLocationLabel",
            accessible_name="Studies data location",
        )
        self.data_source_label.setAccessibleDescription(
            "Folder currently searched for investigations and studies"
        )
        set_ui_role(self.data_source_label, "muted")
        self.data_source_label.setStyleSheet("padding: 4px;")
        context_layout.addWidget(self.data_source_label)

        self.investigation_label = QLabel("No investigation selected")
        set_ui_role(self.investigation_label, "muted")
        self.investigation_label.setStyleSheet("padding: 4px;")
        context_layout.addWidget(self.investigation_label)

        self.study_label = QLabel("No study selected")
        set_ui_role(self.study_label, "muted")
        self.study_label.setStyleSheet("padding: 4px;")
        context_layout.addWidget(self.study_label)

        self.add_widget(context_card)

    def refresh(self):
        """Refresh the dashboard data."""
        dm = self.main_window.get_directory_manager()

        # Update investigations
        investigations = dm.list_investigations()
        self.investigations_card.value_label.setText(str(len(investigations)))

        # Update studies
        total_studies = 0
        for inv_id in investigations:
            studies = dm.list_studies(inv_id)
            total_studies += len(studies)

        self.studies_card.value_label.setText(str(total_studies))

        # Update assays
        total_assays = 0
        total_images = 0

        if self.main_window.current_study:
            study_data = self.main_window.get_study_data()
            if study_data:
                # study.json may be a complete ISA-JSON wrapper
                # ({"studies": [study, ...]}) or a bare study dict.
                study = study_data
                if (
                    "studies" in study_data
                    and isinstance(study_data["studies"], list)
                    and study_data["studies"]
                ):
                    study = study_data["studies"][0]

                assays = study.get("assays", [])
                total_assays = len(assays) if isinstance(assays, list) else 0

                # Count images in study directories
                study_path = dm.get_study_path(
                    self.main_window.current_investigation, self.main_window.current_study
                )

                def _count_images(directory: Path) -> int:
                    if not directory.exists():
                        return 0
                    return sum(
                        1 for f in directory.iterdir() if f.is_file() and self._is_image_file(f)
                    )

                # Canonical layout: files/original + files/converted
                # (created by DirectoryManager.create_study_directory)
                total_images += _count_images(study_path / "files" / "original")
                total_images += _count_images(study_path / "files" / "converted")

                # Legacy layouts (kept for backward compatibility)
                total_images += _count_images(study_path / "raw_data" / "images")
                tiff_dir = study_path / "processed_data" / "tiff"
                if tiff_dir.exists():
                    total_images += sum(1 for f in tiff_dir.glob("*.tif") if f.is_file())

                assays_dir = study_path / "assays"
                if assays_dir.exists():
                    for assay_type_dir in assays_dir.iterdir():
                        if assay_type_dir.is_dir():
                            total_images += _count_images(assay_type_dir)
                            for subdir in assay_type_dir.iterdir():
                                if subdir.is_dir():
                                    total_images += _count_images(subdir)

        self.assays_card.value_label.setText(str(total_assays))
        self.images_card.value_label.setText(str(total_images))

        # Active profile (read-only provenance from the profile identity)
        from utils.config_loader import get_profile

        identity = get_profile().get_profile_identity()
        self.profile_label.setText(f"Profile: {profile_summary(identity)}")
        self.profile_label.setToolTip(
            f"Root: {identity.root}\nSource: {identity.source}\nNamespace: {identity.namespace}"
        )

        # Studies location (data-source provenance; default keeps the label
        # machine-independent, custom shows the selected absolute folder).
        get_source = getattr(self.main_window, "get_active_studies_source", None)
        if callable(get_source):
            info = get_source()
            if info.is_default:
                self.data_source_label.setText(
                    "Studies location: default investigations root"
                )
            else:
                self.data_source_label.setText(f"Studies location: {info.path} (custom)")
            self.data_source_label.setToolTip(str(info.path))

        # Update context
        inv_id = self.main_window.current_investigation
        study_id = self.main_window.current_study

        if inv_id:
            self.investigation_label.setText(f"Investigation: {inv_id}")
            set_ui_role(self.investigation_label, None)
            self.investigation_label.setStyleSheet("padding: 4px; font-weight: bold;")
        else:
            self.investigation_label.setText("No investigation selected")
            set_ui_role(self.investigation_label, "muted")
            self.investigation_label.setStyleSheet("padding: 4px;")

        if study_id:
            study_name = study_id
            # Try to get study name from data (complete ISA-JSON wrapper or
            # simple study structure)
            if self.main_window.study_data:
                sd = self.main_window.study_data
                studies = sd.get("studies")
                if isinstance(studies, list) and studies:
                    study_name = studies[0].get("title") or study_name
                else:
                    study_name = sd.get("title") or sd.get("study_name") or study_name

            self.study_label.setText(f"Study: {study_name}")
            set_ui_role(self.study_label, None)
            self.study_label.setStyleSheet("padding: 4px; font-weight: bold;")
        else:
            self.study_label.setText("No study selected")
            set_ui_role(self.study_label, "muted")
            self.study_label.setStyleSheet("padding: 4px;")

    def _is_image_file(self, path: Path) -> bool:
        """Check if a file is an image."""
        image_extensions = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".tif"}
        return path.suffix.lower() in image_extensions

    def _on_create_investigation(self):
        """Handle create investigation button click."""
        self.main_window._navigate_to_page("studies")
        # Trigger investigation creation on the studies page
        studies_page = self.main_window.pages.get("studies")
        if studies_page:
            studies_page._on_create_investigation()

    def _on_create_study(self):
        """Handle create study button click."""
        self.main_window._navigate_to_page("studies")

    def _on_open_recent(self):
        """Handle open recent study button click."""
        self.main_window._navigate_to_page("studies")

    def _on_browse_ontology(self):
        """Handle browse ontology button click."""
        self.main_window._navigate_to_page("ontology")

    def _on_run_batch_pipeline(self):
        """Handle run batch pipeline button click."""
        from ..dialogs.batch_processing import BatchProcessingDialog

        dialog = BatchProcessingDialog(self)
        dialog.exec()

    def on_enter(self):
        """Called when the page is shown."""
        self.refresh()

    def on_exit(self):
        """Called when the page is hidden."""
        pass

    def set_investigation(self, investigation_id: str):
        """Set the current investigation."""
        pass  # Handled by refresh()

    def set_study(self, study_id: str):
        """Set the current study."""
        pass  # Handled by refresh()
