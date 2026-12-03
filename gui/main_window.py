"""
Main window for the ISA Data Steward GUI.
"""

import json

# Import utilities
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from PyQt6.QtCore import QTimer, pyqtSlot
from PyQt6.QtWidgets import QHBoxLayout, QMainWindow, QMessageBox, QStackedWidget, QWidget

from .agent_tools.events import log_gui_event
from .agent_tools.ids import set_test_id
from .pages.assays import AssaysPage
from .pages.base_page import BasePage
from .pages.dashboard import DashboardPage
from .pages.files import FilesPage
from .pages.images import ImagesPage
from .pages.materials import MaterialsPage
from .pages.ontology_browser import OntologyBrowserPage
from .pages.process_sequence import ProcessSequencePage
from .pages.settings import SettingsPage
from .pages.studies import StudiesPage
from .pages.templates import TemplatesPage
from .widgets.sidebar import Sidebar
from .widgets.status_bar import StatusBar

sys.path.insert(0, str(Path(__file__).parent.parent))
from utils.constants import UIConstants  # noqa: E402
from utils.directory_manager import DirectoryManager  # noqa: E402
from utils.logging_config import get_logger  # noqa: E402
from utils.ontology_manager import OntologyManager  # noqa: E402
from utils.profile_binding import ProfileBinding, binding_matches, read_binding  # noqa: E402
from utils.studies_source import (  # noqa: E402
    STUDIES_ROOT_SETTING,
    StudiesSourceInfo,
    apply_studies_source,
    probe_studies_source,
)
from utils.template_index import generate_template_index, write_template_index  # noqa: E402

logger = get_logger(__name__)


class MainWindow(QMainWindow):
    """Main application window with sidebar navigation."""

    def __init__(self, app) -> None:
        super().__init__()
        self.app = app
        self.dm: DirectoryManager = DirectoryManager()
        self.om: OntologyManager = OntologyManager()

        # Active studies source (default investigations root unless the user
        # saved a custom folder in QSettings).  Resolved BEFORE pages are
        # created so their initial refresh() sees the selected location.
        self._studies_source: StudiesSourceInfo = self._build_default_studies_source()
        self._restore_studies_source()

        # Current context
        self.current_investigation: Optional[str] = None
        self.current_study: Optional[str] = None
        self.study_data: Optional[Dict[str, Any]] = None
        #: Binding block read from the open investigation JSON (``None`` =
        #: unbound/legacy).  Tracked so switching investigation can restore
        #: editable mode after a profile-mismatch read-only session.
        self.current_investigation_binding: Optional[ProfileBinding] = None
        #: Read-only (profile-mismatch) mode; see :meth:`set_read_only`.
        self.read_only: bool = False

        # Page mapping
        self.pages: Dict[str, BasePage] = {}

        # Auto-save timer
        self.auto_save_timer = QTimer()
        self.auto_save_timer.timeout.connect(self._auto_save)

        # Regenerate template index before pages load
        self._regenerate_template_index()

        self.setup_ui()
        self.load_settings()
        self.initialize_pages()
        self.setup_auto_save()

    def setup_ui(self):
        """Set up the main window UI."""
        from utils.config_loader import get_profile

        self.setWindowTitle(get_profile().profile.get("app_name", "ISA-JSON Data Steward"))

        # Load from settings or use defaults
        min_width = self.app.settings.value("gui/min_width", UIConstants.MIN_WINDOW_WIDTH, int)
        min_height = self.app.settings.value("gui/min_height", UIConstants.MIN_WINDOW_HEIGHT, int)
        self.setMinimumSize(min_width, min_height)

        width = self.app.settings.value("gui/width", UIConstants.DEFAULT_WINDOW_WIDTH, int)
        height = self.app.settings.value("gui/height", UIConstants.DEFAULT_WINDOW_HEIGHT, int)
        self.resize(width, height)

        # Central widget
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        # Main layout
        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Sidebar
        self.sidebar = Sidebar()
        self.sidebar.setFixedWidth(UIConstants.SIDEBAR_WIDTH)
        self.sidebar.navigationRequested.connect(self._navigate_to_page)
        main_layout.addWidget(self.sidebar)

        # Content area
        self.content_stack = QStackedWidget()
        self.content_stack.setObjectName("contentArea")
        set_test_id(self.content_stack, "window.main.contentStack", accessible_name="Page content")
        self.content_stack.setAccessibleDescription(
            "Stack of application pages; one page is visible at a time"
        )
        main_layout.addWidget(self.content_stack)

        # Status bar
        self.status_bar = StatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.set_active_profile(get_profile().get_profile_identity())

        set_test_id(self, "window.main", accessible_name="ISA-JSON Data Steward")

    def initialize_pages(self):
        """Initialize all pages."""
        # Create pages
        self.pages["dashboard"] = DashboardPage(self)
        self.pages["studies"] = StudiesPage(self)
        self.pages["process_sequence"] = ProcessSequencePage(self)
        self.pages["materials"] = MaterialsPage(self)
        self.pages["assays"] = AssaysPage(self)
        self.pages["files"] = FilesPage(self)
        self.pages["images"] = ImagesPage(self)
        self.pages["ontology"] = OntologyBrowserPage(self)
        self.pages["templates"] = TemplatesPage(self)
        self.pages["settings"] = SettingsPage(self)

        # Add to stack
        for page_id, page in self.pages.items():
            set_test_id(
                page,
                f"page.{page_id}",
                accessible_name=f"{page_id.replace('_', ' ').capitalize()} page",
            )
            self.content_stack.addWidget(page)
            page.dataChanged.connect(self._on_page_data_changed)

        # Navigate to dashboard
        self._navigate_to_page("dashboard")

    def setup_auto_save(self):
        """Set up auto-save functionality."""
        interval = self.app.settings.value("gui/auto_save_interval", 300, int)
        if interval > 0:
            self.auto_save_timer.start(interval * 1000)  # Convert to milliseconds

    def _regenerate_template_index(self):
        """Build the template index on GUI startup (N6: in-memory by default).

        Booting must not write into the profile's templates directory (the
        profile may be read-only or VCS-tracked), so the scan runs entirely
        in memory and only logs the counts.  File output
        (``template_index.json`` + ``template_list.txt``) is opt-in via
        ``ISA_STEWARD_TEMPLATE_INDEX_WRITE=1``; the tracked CLI script
        ``scripts/generate_template_index.py`` is the explicit write path
        and is unaffected by the env var.
        """
        try:
            templates_root = self.get_templates_root()
            if os.environ.get("ISA_STEWARD_TEMPLATE_INDEX_WRITE") == "1":
                write_template_index(templates_root)
                logger.info("Template index regenerated successfully at %s", templates_root)
            else:
                index = generate_template_index(templates_root)
                counts = index.get("counts", {})
                logger.info(
                    "Template index (in-memory) for %s: %d assay, %d protocol,"
                    " %d material files, %d device files",
                    templates_root,
                    counts.get("assay", 0),
                    counts.get("protocol", 0),
                    counts.get("material_files", 0),
                    counts.get("device_files", 0),
                )
        except Exception as e:
            logger.warning("Failed to regenerate template index: %s", e)

    def get_templates_root(self) -> Path:
        """Return the resolved templates root directory.

        Uses the active profile's templates directory when available,
        falling back to ``dm.base_path / "templates"`` otherwise.
        """
        from utils.config_loader import get_profile

        profile = get_profile()
        templates_root = profile.get_templates_root()
        if templates_root.is_dir():
            return templates_root
        # Fallback to core repo templates
        return self.dm.base_path / "templates"

    def _auto_save(self):
        """Auto-save current page data (never while read-only)."""
        if self.read_only:
            return
        current_page = self.content_stack.currentWidget()
        if current_page and self.current_study:
            try:
                current_page.save_data()
                if getattr(current_page, "auto_save_persists", True):
                    self.status_bar.show_message(
                        "Auto-saved", timeout=UIConstants.AUTO_SAVE_TIMEOUT
                    )
                else:
                    # U-07: never claim "Auto-saved" when the page's save_data()
                    # is a no-op (SettingsPage persists manually only, U-02).
                    self.status_bar.show_message(
                        "Auto-save skipped (this page saves manually)",
                        timeout=UIConstants.AUTO_SAVE_TIMEOUT,
                    )
            except Exception as e:
                logger.error(f"Auto-save error: {e}", exc_info=True)

    @pyqtSlot(str)
    def _navigate_to_page(self, page_id: str):
        """Navigate to the specified page."""
        if page_id not in self.pages:
            return

        # Call on_exit for current page
        current_page = self.content_stack.currentWidget()
        if current_page:
            current_page.on_exit()
            log_gui_event("page_exit", widget=current_page)

        # Switch to new page
        new_page = self.pages[page_id]
        self.content_stack.setCurrentWidget(new_page)
        self.sidebar.set_current_page(page_id)
        log_gui_event("navigate", detail={"page": page_id})

        # Update status bar first: the page's own on_enter() status
        # messages (e.g. the honest ontology load result) must win over
        # the generic "View: ..." line instead of being overwritten.
        self.status_bar.show_message(f"View: {page_id.replace('_', ' ').title()}")

        # Call on_enter for new page
        new_page.on_enter()
        log_gui_event("page_enter", widget=new_page)

    @pyqtSlot()
    def _on_page_data_changed(self):
        """Handle page data changes."""
        self.status_bar.show_message("Data changed - Auto-save pending...")
        sender = self.sender()
        widget = sender if isinstance(sender, QWidget) else self.content_stack.currentWidget()
        log_gui_event("data_changed", widget=widget)

    def load_settings(self):
        """Load application settings."""
        geometry = self.app.get_window_geometry()
        if geometry:
            self.restoreGeometry(geometry)

        state = self.app.get_window_state()
        if state:
            self.restoreState(state)

    def closeEvent(self, event):
        """Handle window close event."""
        # Stop auto-save timer
        self.auto_save_timer.stop()

        # Save current page data.  A read-only session (profile mismatch)
        # must never write: skip both validation and save_data() so closing
        # cannot rewrite data the user was only allowed to view.
        current_page = self.content_stack.currentWidget()
        if current_page and not self.read_only:
            is_valid, errors = current_page.validate_data()
            if not is_valid:
                reply = QMessageBox.question(
                    self,
                    "Unsaved Changes",
                    f"There are validation errors:\n\n{chr(10).join(errors)}\n\n"
                    "Do you want to close anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.No:
                    event.ignore()
                    return
            else:
                # Save data before closing
                try:
                    current_page.save_data()
                except Exception as e:
                    logger.error(f"Error saving on close: {e}", exc_info=True)

        # Save window state
        self.app.set_window_geometry(self.saveGeometry())
        self.app.set_window_state(self.saveState())

        event.accept()

    def set_read_only(self, read_only: bool) -> None:
        """Apply read-only mode to every page and the auto-save timer.

        Used by the investigation profile-mismatch flow: choosing
        "Read-only" disables Save/Add/Delete/Validate on all pages and stops
        the auto-save timer; "Continue anyway" (or opening a matching/
        unbound investigation) restores editing and restarts auto-save.
        """
        read_only = bool(read_only)
        self.read_only = read_only
        for page in self.pages.values():
            page.set_read_only(read_only)
        if read_only:
            self.auto_save_timer.stop()
            self.status_bar.show_message("Read-only mode: Save/Delete/Add disabled")
        else:
            self.setup_auto_save()
            self.status_bar.show_message("Editing enabled")

    def _read_investigation_binding(
        self, investigation_id: Optional[str]
    ) -> Optional[ProfileBinding]:
        """Return the binding of *investigation_id*'s JSON (``None`` if unbound)."""
        if not investigation_id:
            return None
        try:
            inv_path = self.dm.get_investigation_path(investigation_id)
        except Exception:  # invalid id -> treat as unbound
            return None
        return read_binding(inv_path / f"{investigation_id}.json")

    def set_investigation(self, investigation_id: str):
        """Set the current investigation."""
        self.current_investigation = investigation_id
        self.app.set_current_investigation(investigation_id)
        self.status_bar.set_investigation(investigation_id)

        # Track the binding so switching back to a matching/unbound
        # investigation restores editable mode.  A mismatched binding keeps
        # the current mode: the Studies page's mismatch helper decides
        # read-only vs "Continue anyway".
        from utils.config_loader import get_profile

        self.current_investigation_binding = self._read_investigation_binding(investigation_id)
        identity = get_profile().get_profile_identity()
        if self.current_investigation_binding is None or binding_matches(
            self.current_investigation_binding, identity
        ):
            self.set_read_only(False)

        # Update all pages
        for page in self.pages.values():
            page.set_investigation(investigation_id)

    def set_study(self, study_id: str):
        """Set the current study."""
        self.current_study = study_id
        self.app.set_current_study(study_id)
        self.status_bar.set_study(study_id)

        # Load study data
        if self.current_investigation and study_id:
            try:
                study_file = self.dm.get_study_json_path(self.current_investigation, study_id)
                with open(study_file, "r", encoding="utf-8") as f:
                    loaded_data = json.load(f)

                # Log loaded data structure
                logger.debug("set_study: loaded_data keys: %s", list(loaded_data.keys()))
                logger.debug("set_study: has 'studies' key: %s", "studies" in loaded_data)
                logger.debug("set_study: has 'assays' key: %s", "assays" in loaded_data)

                # Preserve the full ISA-JSON structure for proper assay loading
                # The AssaysPage expects the complete structure with "studies" key
                self.study_data = loaded_data
                logger.debug(
                    "set_study: preserved full structure, has 'studies' key: %s",
                    "studies" in self.study_data,
                )
            except Exception as e:
                logger.error("set_study: error loading study: %s", e)
                self.status_bar.show_message(f"Error loading study: {e}")
                self.study_data = None
        else:
            self.study_data = None

        # Update all pages
        for page in self.pages.values():
            page.set_study(study_id)

    # ------------------------------------------------------------------
    # Studies location (user-selected data source)
    # ------------------------------------------------------------------
    def _build_default_studies_source(self) -> StudiesSourceInfo:
        """Return the probe description of the profile's default root."""
        return probe_studies_source(
            None, default_root=self.dm.get_default_investigations_root()
        )

    def _read_studies_root_setting(self) -> Optional[str]:
        """Return the persisted custom studies root (``None`` when unset)."""
        settings = getattr(self.app, "settings", None)
        if settings is None:
            return None
        value = settings.value(STUDIES_ROOT_SETTING, "", str)
        text = str(value).strip() if value is not None else ""
        return text or None

    def _write_studies_root_setting(self, value: Optional[str]) -> None:
        """Persist/clear the custom studies root in QSettings.

        Only this QSettings key changes -- ``config/settings.json`` is never
        touched (U-02).
        """
        settings = getattr(self.app, "settings", None)
        if settings is None:
            return
        if value:
            settings.setValue(STUDIES_ROOT_SETTING, str(value))
            return
        remove = getattr(settings, "remove", None)
        if callable(remove):
            remove(STUDIES_ROOT_SETTING)
        else:  # minimal stubs (tests) only implement setValue
            settings.setValue(STUDIES_ROOT_SETTING, "")

    def _restore_studies_source(self) -> None:
        """Apply the persisted custom source at startup (graceful fallback)."""
        saved = self._read_studies_root_setting()
        if saved is None:
            self._studies_source = self._build_default_studies_source()
            return
        info = probe_studies_source(
            saved, default_root=self.dm.get_default_investigations_root()
        )
        if info.valid:
            apply_studies_source(self.dm, info)
            self._studies_source = info
            return
        logger.warning(
            "Saved studies location is unavailable (%s); using the default root",
            info.message,
        )
        self._studies_source = self._build_default_studies_source()

    def get_active_studies_source(self) -> StudiesSourceInfo:
        """Return the currently active studies source description."""
        return self._studies_source

    def get_studies_root(self) -> Path:
        """Return the folder the studies pages currently read from."""
        return self._studies_source.path

    def set_studies_root(self, path) -> StudiesSourceInfo:
        """Select a studies/investigations folder and apply it immediately.

        The folder may be any absolute path outside the project.  An invalid
        selection returns a non-valid probe, keeps the previous source and
        reports the reason; a valid one is applied to the shared
        ``DirectoryManager``, persisted in QSettings and reflected in the
        Studies/Dashboard pages without a restart.
        """
        if path is None or not str(path).strip():
            return self.reset_studies_root()

        info = probe_studies_source(
            path, default_root=self.dm.get_default_investigations_root()
        )
        if not info.valid:
            if hasattr(self, "status_bar"):
                self.status_bar.show_message(
                    f"Studies location not changed: {info.message}", 8000
                )
            logger.warning("Rejected studies location %s: %s", path, info.message)
            return info

        previous = self._studies_source
        apply_studies_source(self.dm, info)
        self._studies_source = info
        self._write_studies_root_setting(str(info.path))
        self._after_studies_source_change(previous, info)
        if hasattr(self, "status_bar"):
            self.status_bar.show_message(f"Studies location: {info.message}", 6000)
        return info

    def reset_studies_root(self) -> StudiesSourceInfo:
        """Restore the profile's default investigations root."""
        previous = self._studies_source
        self.dm.clear_studies_source()
        info = self._build_default_studies_source()
        self._studies_source = info
        self._write_studies_root_setting(None)
        self._after_studies_source_change(previous, info)
        if hasattr(self, "status_bar"):
            self.status_bar.show_message("Studies location reset to the default", 4000)
        return info

    def _after_studies_source_change(
        self, previous: StudiesSourceInfo, current: StudiesSourceInfo
    ) -> None:
        """Reset stale context and refresh the pages that show the source."""
        if previous.path != current.path and self.pages:
            # The previously opened investigation/study may not exist in the
            # new source; clear it rather than leave pages pointing at data
            # the studies tree no longer lists.
            try:
                self.set_study(None)
                self.set_investigation(None)
            except Exception:  # pragma: no cover - defensive
                logger.error("Could not clear context after source change", exc_info=True)
        for page_id in ("studies", "dashboard"):
            page = self.pages.get(page_id) if self.pages else None
            if page is None:
                continue
            try:
                page.refresh()
            except Exception:  # pragma: no cover - defensive
                logger.error("Failed to refresh %s after source change", page_id, exc_info=True)

    def get_directory_manager(self) -> DirectoryManager:
        """Get the directory manager instance."""
        return self.dm

    def get_ontology_manager(self) -> OntologyManager:
        """Get the ontology manager instance."""
        return self.om

    def get_study_data(self) -> dict:
        """Get the current study data."""
        return self.study_data or {}
