"""
Base class for all pages in the ISA-JSON Data Steward GUI.
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


class BasePage(QWidget):
    """Base class for all content pages."""

    # Signal emitted when page data changes (for auto-save)
    dataChanged = pyqtSignal()

    #: Final ``testId`` segments of the action buttons disabled while the
    #: page is read-only (profile-mismatch flow).  Pages whose editable
    #: surface does not follow this naming can override
    #: :meth:`_editable_widgets`.
    READ_ONLY_BUTTON_SUFFIXES = (
        "saveButton",
        "addButton",
        "deleteButton",
        "validateButton",
    )

    # Whether ``save_data()`` actually persists page data.  Pages with
    # manual-only persistence (SettingsPage, U-02) set this False so the
    # auto-save tick never claims "Auto-saved" for a no-op save (U-07).
    auto_save_persists: bool = True

    def __init__(self, parent=None):
        super().__init__(parent)
        #: Read-only (profile-mismatch) state; see :meth:`set_read_only`.
        self._read_only = False
        #: Enabled state of each editable widget before read-only was applied.
        self._read_only_prior_state: dict[QWidget, bool] = {}
        self.setObjectName("contentPage")
        # U-03: QWidget subclasses do not paint QSS backgrounds without this
        # attribute -- it makes the ``QWidget#contentPage`` background rule
        # real on every page (belt-and-braces alongside the scroll-viewport
        # descendant rules in the theme stylesheets).
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setup_ui()

    def setup_ui(self):
        """Set up the page UI. Override in subclasses."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(16)

    def on_enter(self):
        """Called when the page is shown. Override in subclasses."""
        pass

    def on_exit(self):
        """Called when the page is hidden. Override in subclasses."""
        pass

    def refresh(self):
        """Refresh the page data. Override in subclasses."""
        pass

    def validate_data(self) -> tuple[bool, list[str]]:
        """
        Validate page data.

        Returns:
            Tuple of (is_valid, error_messages)
        """
        return True, []

    def save_data(self):
        """Save page data. Override in subclasses."""
        pass

    @property
    def is_read_only(self) -> bool:
        """Whether the page is currently in read-only mode."""
        return bool(self._read_only)

    def _editable_widgets(self) -> list[QWidget]:
        """Return the widgets disabled while the page is read-only.

        Base implementation walks the page's tagged ``QAbstractButton``
        children and selects those whose final ``testId`` segment is one of
        :attr:`READ_ONLY_BUTTON_SUFFIXES` (``saveButton``/``addButton``/
        ``deleteButton``/``validateButton``).  Pages with a different action
        surface override this to return their own list.
        """
        widgets: list[QWidget] = []
        for widget in self.findChildren(QAbstractButton):
            test_id = widget.property("testId")
            if not test_id:
                continue
            name = str(test_id).rsplit(".", 1)[-1]
            if name in self.READ_ONLY_BUTTON_SUFFIXES:
                widgets.append(widget)
        return widgets

    def set_read_only(self, read_only: bool) -> None:
        """Enter or leave read-only mode (default: disable action buttons).

        Read-only is used by the investigation/profile-mismatch flow: opening
        an investigation bound to a different profile offers a read-only view
        where Save/Add/Delete/Validate are disabled.  The previous enabled
        state of each widget is restored when read-only is turned off, so a
        button that was legitimately disabled stays disabled.
        """
        read_only = bool(read_only)
        self._read_only = read_only
        widgets = self._editable_widgets()
        if read_only:
            self._read_only_prior_state = {}
            for widget in widgets:
                if widget not in self._read_only_prior_state:
                    self._read_only_prior_state[widget] = widget.isEnabled()
                widget.setEnabled(False)
        else:
            for widget in widgets:
                try:
                    widget.setEnabled(self._read_only_prior_state.get(widget, True))
                except RuntimeError:  # deleted between read-only toggles
                    pass
            self._read_only_prior_state = {}

    def set_investigation(self, investigation_id: str):
        """Set the current investigation ID."""
        pass

    def set_study(self, study_id: str):
        """Set the current study ID."""
        pass


class ScrollablePage(BasePage):
    """A base page with scrollable content area."""

    def setup_ui(self):
        """Set up the scrollable page UI."""
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Create scroll area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(self.scroll_area.Shape.NoFrame)

        # Create content widget
        self.content_widget = QWidget()
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(20, 20, 20, 20)
        self.content_layout.setSpacing(16)

        self.scroll_area.setWidget(self.content_widget)
        main_layout.addWidget(self.scroll_area)

        # Fixed footer row BELOW the scroll area (U-07): always-visible home
        # for action buttons that must stay reachable without scrolling
        # (e.g. the Settings page's Save/Reset/Restart buttons).
        self._footer_layout = QHBoxLayout()
        self._footer_layout.setContentsMargins(20, 8, 20, 8)
        self._footer_layout.setSpacing(8)
        main_layout.addLayout(self._footer_layout)

    def add_widget(self, widget):
        """Add a widget to the content layout."""
        self.content_layout.addWidget(widget)

    def add_footer(self, widget):
        """Add a widget to the fixed footer row outside the scroll area (U-07)."""
        self._footer_layout.addWidget(widget)

    def add_layout(self, layout):
        """Add a layout to the content layout."""
        self.content_layout.addLayout(layout)

    def set_expanding(self, widget):
        """
        Set widget to expand in both directions.

        Args:
            widget: The widget to set expanding policy on
        """
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_horizontal_expanding(self, widget):
        """
        Set widget to expand horizontally only.

        Args:
            widget: The widget to set expanding policy on
        """
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
