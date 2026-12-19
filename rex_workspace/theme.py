"""The application-wide Qt style and helpers for its semantic roles."""

from functools import lru_cache
from math import ceil
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRectF, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFontDatabase, QFontInfo, QIcon, QIconEngine, QKeySequence, QPainter, QPalette, QPixmap, QShortcut, QTextOption
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QBoxLayout, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidgetItem, QTableWidgetItem, QProxyStyle, QPushButton, QScrollArea, QSizePolicy, QStyle, QStyleOptionComboBox, QStylePainter, QTextEdit, QVBoxLayout, QWidget

from . import design_tokens as t
from .app_paths import APP_DIR


ASSETS = Path(__file__).with_name("assets")


def set_ui(widget, *, role=None, tone=None, density=None):
    """Update style properties while keeping the widget's object name."""
    changed = False
    for key, value in (("uiRole", role), ("uiTone", tone), ("uiDensity", density)):
        if value is not None and widget.property(key) != value:
            widget.setProperty(key, value)
            changed = True
    if changed and widget.testAttribute(Qt.WidgetAttribute.WA_WState_Polished):
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.updateGeometry()
        widget.update()
    return widget


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(True)
    return widget


def button(text: str, name: str = "secondaryButton") -> QPushButton:
    widget = QPushButton(text)
    widget.setObjectName(name)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    roles = {
        "primaryButton": "primary", "secondaryButton": "secondary",
        "ghostButton": "ghost", "dangerButton": "destructive",
        "dangerCompactButton": "destructive", "compactButton": "icon",
        "articlesToolButton": "secondary", "articlesInlineButton": "tertiary",
        "thumbnailButton": "icon",
    }
    set_ui(widget, role=roles.get(name, "secondary"))
    if name in ("compactButton", "thumbnailButton", "dangerCompactButton"):
        size = t.ICON_TARGET if name == "compactButton" else t.DENSE_TARGET
        widget.setFixedSize(size, size)
        set_ui(widget, density="dense" if size == t.DENSE_TARGET else "icon")
    return widget


def inset(layout, size=t.PANEL_INSET):
    layout.setContentsMargins(size, size, size, size)


def scroll_content(widget, *, horizontal=True):
    area = QScrollArea()
    area.setWidgetResizable(True)
    if not horizontal:
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setSizeAdjustPolicy(QScrollArea.SizeAdjustPolicy.AdjustIgnored)
    area.setWidget(widget)
    return area


def equip_icon(button, asset, name, *, icon_only=False):
    button.setIcon(icon(asset))
    button.setIconSize(QSize(t.ICON_SIZE, t.ICON_SIZE))
    if icon_only:
        button.setText("")
        button.setToolTip(name)
    button.setAccessibleName(name)
    return button


def add_subpage_header(layout, title, on_back):
    header = QHBoxLayout()
    header.setSpacing(t.ITEM_GAP)
    back = equip_icon(QPushButton("Назад"), "chevron-left", "Назад")
    set_ui(back, role="ghost")
    back.clicked.connect(on_back)
    header.addWidget(back)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    header.addWidget(heading, 1)
    layout.addLayout(header)
    return back


@lru_cache
def _renderer(asset, color):
    data = (ASSETS / f"{asset}.svg").read_bytes()
    return QSvgRenderer(data.replace(b"<svg ", f'<svg fill="{color}" '.encode(), 1))


class SymbolEngine(QIconEngine):
    """Render the same vector at the device scale and current theme color."""

    def __init__(self, asset):
        super().__init__()
        self.asset = asset

    def clone(self):
        return SymbolEngine(self.asset)

    def paint(self, painter, rect, mode, state):
        color = t.DISABLED_TEXT if mode == QIcon.Mode.Disabled else t.TEXT
        _renderer(self.asset, color).render(painter, QRectF(rect))

    def pixmap(self, size, mode, state):
        result = QPixmap(size)
        result.fill(Qt.GlobalColor.transparent)
        with QPainter(result) as painter:
            self.paint(painter, result.rect(), mode, state)
        return result

    def scaledPixmap(self, size, mode, state, scale):
        result = self.pixmap(size, mode, state)
        result.setDevicePixelRatio(scale)
        return result


@lru_cache
def icon(asset):
    return QIcon(SymbolEngine(asset))


class Symbol(QLabel):
    def __init__(self, asset, size, parent=None):
        super().__init__(parent)
        self.asset = asset
        self.logical_size = size
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.refresh()

    def refresh(self):
        size = QSize(self.logical_size, self.logical_size)
        self.setPixmap(icon(self.asset).pixmap(size, self.devicePixelRatioF()))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.DevicePixelRatioChange):
            self.refresh()


class StatusListItem(QListWidgetItem):
    """Look up semantic brushes on demand so existing rows follow theme changes."""

    tone = None

    def data(self, role):
        if role == Qt.ItemDataRole.ForegroundRole and self.tone:
            return QBrush(QColor(getattr(t, self.tone)))
        return super().data(role)


class StatusCell(QTableWidgetItem):
    tone = None

    def data(self, role):
        if self.tone:
            if role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(QColor(getattr(t, self.tone + "_SURFACE")))
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor(getattr(t, self.tone)))
        return super().data(role)


class SearchField(QLineEdit):
    def __init__(self, prompt, parent=None):
        super().__init__(parent)
        self.setAccessibleName(prompt)
        self.setPlaceholderText(prompt)
        self.setClearButtonEnabled(True)
        self.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        find = QShortcut(QKeySequence.StandardKey.Find, self)
        find.activated.connect(self.setFocus)
        find.activated.connect(self.selectAll)


class EmptyState(QWidget):
    def __init__(self, asset, title, hint, action=None):
        super().__init__()
        layout = QVBoxLayout(self)
        inset(layout, t.PAGE_INSET)
        layout.setSpacing(t.PANEL_INSET)
        layout.addStretch()
        layout.addWidget(Symbol(asset, t.EMPTY_ICON))
        self.title = set_ui(QLabel(title), role="dialogTitle")
        self.hint = QLabel(hint)
        self.hint.setObjectName("muted")
        for text in (self.title, self.hint):
            text.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text.setWordWrap(True)
            layout.addWidget(text)
        if action:
            layout.addWidget(action, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()


def paint_icon(painter, asset, rect):
    box = QRectF(0, 0, t.ICON_SIZE, t.ICON_SIZE)
    box.moveCenter(rect.center())
    _renderer(asset, t.TEXT).render(painter, box)


class ContentHeightDialog(QDialog):
    """Keep the dialog tall enough for content at its current width."""

    def event(self, event):
        handled = super().event(event)
        if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize):
            layout = self.layout()
            if layout and layout.hasHeightForWidth():
                height = layout.totalHeightForWidth(self.width())
                if height >= 0 and height != self.minimumHeight():
                    self.setMinimumHeight(height)
        return handled


class WrappedText(QTextEdit):
    """Selectable text with width-dependent height, including unbroken paths."""

    def __init__(self, text, accessible_name, parent=None):
        super().__init__(parent)
        set_ui(self, role="wrappedText")
        self.setAccessibleName(accessible_name)
        self.setReadOnly(True)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(0)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._fit_text)
        # Text reflows during layout. Apply the resulting height on the next event cycle.
        self.document().documentLayout().documentSizeChanged.connect(lambda _: self._fit_timer.start())
        self.setPlainText(text)

    def _fit_text(self):
        height = ceil(self.document().size().height()) + 2 * t.CONTROL_FRAME
        if self.height() != height:
            self.setFixedHeight(height)


class ElidedComboBox(QComboBox):
    """Shorten only the painted value, preserving the model and popup text."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentTextChanged.connect(self.setToolTip)

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        control = QStyle.ComplexControl.CC_ComboBox
        field = self.style().subControlRect(control, option, QStyle.SubControl.SC_ComboBoxEditField, self)
        space = field.width() - t.LABEL_GAP
        if not option.currentIcon.isNull():
            space -= option.iconSize.width() + t.LABEL_GAP
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.TextElideMode.ElideRight, max(0, space))
        painter = QStylePainter(self)
        painter.drawComplexControl(control, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


class CellComboBox(ElidedComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("resizerCellCombo")
        self.setProperty("resizerMainCell", True)


class ElidedButton(QPushButton):
    """A narrow navigation button that keeps its full accessible name."""

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.setAccessibleName(text)
        self.setToolTip(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        usable = max(0, event.size().width() - 2 * (t.ACTION_PADDING[1] + t.BORDER))
        self.setText(self.fontMetrics().elidedText(
            self.accessibleName(), Qt.TextElideMode.ElideRight, usable
        ))


class ActionBar(QWidget):
    """Keep action groups intact and preserve the widget order when they wrap."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        inset(self._layout, t.TOOLBAR_INSET)
        self._layout.setSpacing(t.ACTION_GAP)
        self.leading = self._add_group()
        self._layout.addStretch()
        self.trailing = self._add_group()
        self.setMinimumHeight(t.TOOLBAR_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    def _add_group(self):
        group = QWidget()
        layout = QHBoxLayout(group)
        inset(layout, t.NONE)
        layout.setSpacing(t.ACTION_GAP)
        self._layout.addWidget(group)
        return layout

    def minimumSizeHint(self):
        widths = [group.minimumSize().width() for group in (self.leading, self.trailing)]
        return QSize(max(widths) + 2 * t.TOOLBAR_INSET, super().minimumSizeHint().height())

    def resizeEvent(self, event):
        total = self.leading.sizeHint().width() + self.trailing.sizeHint().width()
        compact = self.width() < total + 2 * t.TOOLBAR_INSET + t.ACTION_GAP
        direction = QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        if direction != self._layout.direction():
            self._layout.setDirection(direction)
            self.leading.setAlignment(Qt.AlignmentFlag.AlignLeft)
            self.trailing.setAlignment(Qt.AlignmentFlag.AlignRight)
            self._layout.setStretch(1, 0 if compact else 1)
            self.updateGeometry()
        super().resizeEvent(event)


class KeyboardFocusFill(QObject):
    """Mark focus reached via traversal without changing mouse focus styling."""

    def eventFilter(self, widget, event):
        event_type = event.type()
        if event_type == QEvent.Type.MouseButtonPress:
            self._set_fill(QApplication.focusWidget(), False)
        elif event_type == QEvent.Type.FocusOut:
            self._set_fill(widget, False)
        elif event_type == QEvent.Type.FocusIn and event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        ):
            self._set_fill(widget, True)
        return False

    @staticmethod
    def _set_fill(widget, visible):
        if not isinstance(widget, QWidget) or bool(widget.property("keyboardFocus")) == visible:
            return
        widget.setProperty("keyboardFocus", visible)
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()


class WorkspaceStyle(QProxyStyle):
    """Qt defaults for layouts and standard dialog actions."""

    def pixelMetric(self, metric, option=None, widget=None):
        if metric == QStyle.PixelMetric.PM_HeaderDefaultSectionSizeVertical:
            return t.ROW_HEIGHT
        if metric in (QStyle.PixelMetric.PM_LayoutHorizontalSpacing, QStyle.PixelMetric.PM_LayoutVerticalSpacing):
            return t.ITEM_GAP
        if metric in (
            QStyle.PixelMetric.PM_LayoutLeftMargin, QStyle.PixelMetric.PM_LayoutTopMargin,
            QStyle.PixelMetric.PM_LayoutRightMargin, QStyle.PixelMetric.PM_LayoutBottomMargin,
        ):
            return t.DIALOG_INSET if widget and widget.isWindow() else t.PANEL_INSET
        return super().pixelMetric(metric, option, widget)

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_DialogButtonLayout:
            return QDialogButtonBox.ButtonLayout.MacLayout.value
        return super().styleHint(hint, option, widget, returnData)


def dialog_actions(box):
    labels = {
        QDialogButtonBox.StandardButton.Save: "Сохранить",
        QDialogButtonBox.StandardButton.Ok: "Готово",
        QDialogButtonBox.StandardButton.Cancel: "Отмена",
        QDialogButtonBox.StandardButton.Close: "Закрыть",
    }
    for standard, caption in labels.items():
        button = box.button(standard)
        if button is not None:
            button.setText(caption)
            role = "primary" if standard in (QDialogButtonBox.StandardButton.Ok, QDialogButtonBox.StandardButton.Save) else "ghost"
            set_ui(button, role=role)
    return box


def reduced_motion():
    if sys.platform == "darwin":
        settings = QSettings("com.apple.universalaccess", "")
        return settings.value("reduceMotion", False, type=bool)
    if sys.platform == "win32":
        import ctypes
        enabled = ctypes.c_int()
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return not enabled.value
    return False


def appearance_settings():
    return QSettings(str(APP_DIR / "appearance.ini"), QSettings.Format.IniFormat)


def choose_theme(mode):
    appearance_settings().setValue("theme", mode)
    apply_theme(QApplication.instance())


def apply_theme(app):
    if not app.property("workspaceStyle"):
        base_style = app.style().objectName()
        app.setStyle(WorkspaceStyle(base_style))
        app.setProperty("workspaceStyle", True)
        app.installEventFilter(KeyboardFocusFill(app))
        app.styleHints().colorSchemeChanged.connect(lambda _: apply_theme(app))
    mode = appearance_settings().value("theme", "system")
    dark = mode == "dark" or (mode == "system" and app.styleHints().colorScheme() != Qt.ColorScheme.Light)
    if app.property("darkTheme") == dark:
        return
    app.setProperty("darkTheme", dark)
    t.use_palette(dark)
    palette = app.palette()
    for role, color in {
        "Window": t.WINDOW, "Base": t.INSET_SURFACE, "AlternateBase": t.SURFACE,
        "Button": t.SURFACE_ALT, "WindowText": t.TEXT, "Text": t.TEXT,
        "ButtonText": t.TEXT, "Highlight": t.SELECTED, "HighlightedText": t.TEXT,
        "PlaceholderText": t.MUTED, "ToolTipBase": t.SURFACE_ALT,
        "ToolTipText": t.TEXT, "Link": t.ACCENT, "BrightText": t.DANGER,
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(t.DISABLED_TEXT))
    app.setPalette(palette)
    app.styleHints().setTabFocusBehavior(Qt.TabFocusBehavior.TabFocusAllControls)
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
    font.setPixelSize(max(t.TYPE_BODY[0], QFontInfo(font).pixelSize()))
    app.setFont(font)
    app.setStyleSheet(_stylesheet())


def _stylesheet():
    # Qt's min-height is a content-box dimension. Padding and borders add to it.
    b, f = t.BORDER, t.CONTROL_FRAME
    x, y = t.ACTION_PADDING[1], t.ACTION_PADDING[0]
    control, panel, small = t.RADIUS_CONTROL, t.RADIUS_PANEL, t.RADIUS_SMALL
    action_content = t.ACTION_HEIGHT - 2 * (y + b)
    field_padding = t.LABEL_GAP
    field_content = t.FIELD_HEIGHT - 2 * field_padding - b - f
    standard = f"""
    QWidget {{ outline: none; }}
    QMainWindow, QWidget#appRoot, QDialog {{ background: {t.WINDOW}; }}
    QFrame#sidebar, QWidget#settingsSidebar {{ background: {t.SURFACE}; }}
    QFrame#navDivider {{ background: {t.DIVIDER}; border: 0; }}
    QPushButton#brandMark {{ padding: 0; min-width: 0; min-height: {t.NAV_TARGET}px; border: 0; background: {t.ACCENT}; color: {t.ON_ACCENT}; border-radius: {panel}px;
        font-size: {t.TYPE_DIALOG[0]}px; font-weight: {t.WEIGHT_STRONG}; }}
    QLabel#pageTitle {{ font-size: {t.TYPE_PAGE[0]}px; min-height: {t.TYPE_PAGE[1]}px; font-weight: {t.WEIGHT_STRONG}; }}
    QLabel#dialogTitle, QLabel#detailTitle, QLabel#settingsTitle, QLabel[uiRole="dialogTitle"] {{
        font-size: {t.TYPE_DIALOG[0]}px; min-height: {t.TYPE_DIALOG[1]}px; font-weight: {t.WEIGHT_STRONG}; }}
    QLabel#sectionTitle, QLabel#settingsSidebarTitle, QLabel[uiRole="sectionTitle"] {{
        font-size: {t.TYPE_SECTION[0]}px; min-height: {t.TYPE_SECTION[1]}px; font-weight: {t.WEIGHT_STRONG}; }}
    QLabel[uiRole="emphasis"] {{ font-weight: {t.WEIGHT_STRONG}; }}
    QLabel#muted, QLabel#eyebrow, QLabel#detailMeta, QLabel#cardMeta, QLabel#settingsSubtitle,
    QLabel#settingsSidebarHint, QLabel[uiRole="caption"] {{ color: {t.MUTED}; font-size: {t.TYPE_CAPTION[0]}px; }}
    QLabel#tag, QLabel#statusChip, QLabel#warningChip, QLabel#connectedChip, QLabel[uiRole="badge"] {{
        background: {t.SURFACE_ALT}; color: {t.TEXT}; border-radius: {small}px;
        padding: {t.LABEL_GAP}px {t.ITEM_GAP}px; font-size: {t.TYPE_CAPTION[0]}px;
    }}
    QLabel#warningChip, QLabel#statusChip, QLabel#warningText {{
        background: {t.WARNING_SURFACE}; color: {t.WARNING}; border-radius: {control}px;
        padding: {t.LABEL_GAP}px {t.ITEM_GAP}px;
    }}
    QLabel#connectedChip {{ background: {t.SUCCESS_SURFACE}; color: {t.SUCCESS}; }}
    QFrame#panel, QFrame#softPanel, QWidget#articlesToolbar, QWidget#mainToolbar, QFrame#routeFolderBlock,
    QFrame#routeStageBlock, QFrame#workingPathUsage, QFrame#databasePreviewPanel {{
        background: {t.SURFACE}; border: 0; border-radius: {panel}px;
    }}
    QFrame#routeStageBlock, QFrame#softPanel {{ background: {t.SURFACE_ALT}; }}
    QScrollArea#directionBoard {{ background: {t.INSET_SURFACE}; border-radius: {panel}px; }}
    QFrame#directionLine, QFrame#processingStage {{
        background: {t.SURFACE}; border: {b}px solid {t.DIVIDER}; border-radius: {panel}px;
    }}
    QFrame#directionEditor {{
        background: {t.INSET_SURFACE}; border: {b}px solid {t.DIVIDER};
        border-left: {t.NAV_INDICATOR}px solid {t.ACCENT}; border-radius: {control}px;
    }}
    QFrame#directionEditor QFrame#panel {{ background: transparent; }}
    QLabel#stepCaption {{ color: {t.ACCENT}; font-size: {t.TYPE_CAPTION[0]}px; font-weight: {t.WEIGHT_STRONG}; }}
    QPushButton#lineStep {{
        background: {t.SURFACE_ALT}; border: {b}px solid {t.CONTROL_MARK}; border-radius: {control}px; padding: 0;
    }}
    QPushButton#lineStep:hover {{ background: {t.HOVER}; border-color: {t.ACCENT}; }}
    QPushButton#lineStep:checked {{
        background: {t.SELECTED}; border: {f}px solid {t.ACCENT};
    }}
    QGroupBox {{
        background: {t.SURFACE}; border: {b}px solid transparent; border-radius: {panel}px;
        margin-top: {t.PANEL_INSET}px; padding-top: {t.ITEM_GAP}px; font-weight: {t.WEIGHT_STRONG};
    }}
    QGroupBox::title {{ subcontrol-origin: margin; left: {t.PANEL_INSET}px; padding: 0 {t.LABEL_GAP}px; }}
    QPushButton, QToolButton {{
        color: {t.TEXT}; background: {t.SURFACE_ALT}; border: {b}px solid {t.DIVIDER};
        border-radius: {control}px; padding: {y}px {x}px;
        min-height: {action_content}px; font-weight: {t.WEIGHT_STRONG};
    }}
    QPushButton, QToolButton {{ min-width: {t.ACTION_MIN_WIDTH - 2 * (x + b)}px; }}
    QPushButton[sidebarItem="true"] {{ text-align: left; }}
    QPushButton[sidebarItem="true"][selected="true"] {{ background: {t.SELECTED}; }}
    QPushButton:hover, QToolButton:hover {{ background: {t.HOVER}; }}
    QPushButton:pressed, QToolButton:pressed {{ background: {t.PRESSED}; }}
    QPushButton:checked, QToolButton:checked {{ background: {t.SELECTED}; }}
    QAbstractButton[uiRole="primary"] {{ background: {t.ACCENT}; color: {t.ON_ACCENT}; border-color: transparent; }}
    QAbstractButton[uiRole="primary"]:hover {{ background: {t.ACCENT_HOVER}; }}
    QAbstractButton[uiRole="primary"]:pressed {{ background: {t.ACCENT_ACTIVE}; }}
    QAbstractButton[uiRole="tertiary"], QAbstractButton[uiRole="ghost"],
    QPushButton#navButton, QPushButton[uiRole="icon"] {{ background: transparent; border-color: transparent; }}
    QAbstractButton[uiRole="tertiary"] {{ color: {t.ACCENT}; }}
    QAbstractButton[uiRole="tertiary"]:hover, QAbstractButton[uiRole="ghost"]:hover,
    QPushButton#navButton:hover, QPushButton[uiRole="icon"]:hover {{ background: {t.HOVER}; }}
    QAbstractButton[uiRole="tertiary"]:pressed, QAbstractButton[uiRole="ghost"]:pressed,
    QPushButton#navButton:pressed, QPushButton[uiRole="icon"]:pressed {{ background: {t.PRESSED}; }}
    QAbstractButton[uiRole="destructive"] {{ background: {t.DANGER_SURFACE}; color: {t.DANGER}; }}
    QAbstractButton[uiRole="destructive"]:hover {{ background: {t.HOVER}; color: {t.DANGER}; }}
    QAbstractButton[uiRole="destructive"]:pressed {{ background: {t.PRESSED}; color: {t.DANGER}; }}
    QPushButton#navButton {{
        min-width: {t.NAV_TARGET - 2 * b}px; min-height: {t.NAV_TARGET - 2 * b}px; padding: 0;
    }}
    QPushButton[uiRole="icon"] {{
        min-width: {t.ICON_TARGET - 2 * b}px; min-height: {t.ICON_TARGET - 2 * b}px; padding: 0;
    }}
    QPushButton[uiDensity="dense"] {{
        min-width: {t.DENSE_TARGET - 2 * b}px; min-height: {t.DENSE_TARGET - 2 * b}px; padding: 0;
    }}
    QPushButton[uiRole="icon"]:checked {{ background: {t.SELECTED}; }}
    QPushButton#navButton:checked, QPushButton#deliveryQueueRow:checked {{
        background: {t.SELECTED}; border-left: {t.NAV_INDICATOR}px solid {t.ACCENT};
    }}
    QPushButton#deliveryQueueRow {{ border-color: transparent; background: transparent; }}
    QPushButton#deliveryQueueRow:hover:!checked {{ background: {t.HOVER}; }}
    QLabel[uiRole="message"] {{ padding: {t.ITEM_GAP}px; border-radius: {control}px; }}
    QCheckBox:hover, QRadioButton:hover {{ background: {t.HOVER}; }}
    QCheckBox:pressed, QRadioButton:pressed {{ background: {t.PRESSED}; }}
    QLineEdit:hover:!focus, QComboBox:hover:!focus {{ border-bottom-color: {t.TEXT}; }}
    QPushButton#deliveryQueueRow, QPushButton#supplyCard, QPushButton#subtypeHeader, QPushButton#storeHeader {{
        min-width: 0; text-align: left;
    }}
    QPushButton#deliveryQueueRow, QPushButton#supplyCard {{ padding: 0; min-height: 0; }}
    QPushButton:disabled, QToolButton:disabled, QAbstractButton[uiRole]:disabled {{
        color: {t.DISABLED_TEXT}; background: {t.SURFACE}; border-color: transparent;
    }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QTextEdit, QPlainTextEdit {{
        background: {t.SURFACE_ALT}; color: {t.TEXT}; border: {b}px solid {t.DIVIDER};
        border-bottom: {f}px solid {t.CONTROL_MARK};
        border-radius: {control}px; padding: {field_padding}px {t.ITEM_GAP}px;
        min-height: {field_content}px; selection-background-color: {t.SELECTED}; selection-color: {t.TEXT};
    }}
    QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus {{
        border-bottom-color: {t.ACCENT};
    }}
    QLineEdit[uiTone="danger"], QComboBox[uiTone="danger"] {{ border-bottom-color: {t.DANGER}; }}
    QLineEdit QToolButton {{ min-width: 0; min-height: 0; padding: 0; border: 0; background: transparent; }}
    QComboBox QLineEdit, QAbstractSpinBox QLineEdit {{ border: 0; padding: 0; min-height: 0; background: transparent; }}
    QTextEdit[uiRole="wrappedText"] {{ padding: 0; min-height: 0; background: transparent; border-color: transparent; }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
    QDateTimeEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled {{ color: {t.DISABLED_TEXT}; background: {t.SURFACE}; }}
    QComboBox {{ padding-right: {t.LABEL_GAP}px; }}
    QDoubleSpinBox, QDateEdit {{ padding-right: {t.LARGE_GAP}px; }}
    QComboBox::drop-down, QDateEdit::drop-down {{ border: 0; width: {t.LARGE_GAP}px; }}
    QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
        subcontrol-origin: padding; width: {t.LARGE_GAP}px; border: 0; background: transparent;
    }}
    QDoubleSpinBox::up-button {{ subcontrol-position: top right; }}
    QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; }}
    QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{ background: {t.HOVER}; }}
    QDoubleSpinBox::up-button:pressed, QDoubleSpinBox::down-button:pressed {{ background: {t.PRESSED}; }}
    QDoubleSpinBox::up-arrow {{ image: url("{ASSETS / 'tree-chevron-up.svg'}"); width: {t.ICON_SIZE}px; height: {t.ICON_SIZE}px; }}
    QPushButton::menu-indicator {{ image: url("{ASSETS / 'tree-chevron-down.svg'}");
        width: {t.ICON_SIZE}px; height: {t.ICON_SIZE}px; subcontrol-position: center right; }}
    QComboBox::down-arrow, QDateEdit::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{ASSETS / 'tree-chevron-down.svg'}"); width: {t.ICON_SIZE}px; height: {t.ICON_SIZE}px; }}
    QCheckBox, QRadioButton {{
        spacing: {t.ITEM_GAP}px; min-height: {t.DENSE_TARGET - 2 * f}px;
        border: {f}px solid transparent; border-radius: {small}px;
    }}
    QCheckBox::indicator, QRadioButton::indicator, QAbstractItemView::indicator {{
        width: {t.ICON_SIZE}px; height: {t.ICON_SIZE}px;
    }}
    QCheckBox::indicator:unchecked, QAbstractItemView::indicator:unchecked {{
        image: url("{ASSETS / 'indicator-unchecked.svg'}");
    }}
    QCheckBox::indicator:checked, QAbstractItemView::indicator:checked {{
        image: url("{ASSETS / 'indicator-checked.svg'}");
    }}
    QCheckBox::indicator:indeterminate, QAbstractItemView::indicator:indeterminate {{
        image: url("{ASSETS / 'indicator-indeterminate.svg'}");
    }}
    QRadioButton::indicator:unchecked {{ image: url("{ASSETS / 'indicator-radio-off.svg'}"); }}
    QRadioButton::indicator:checked {{ image: url("{ASSETS / 'indicator-radio-on.svg'}"); }}

    QCheckBox:disabled, QRadioButton:disabled {{ color: {t.DISABLED_TEXT}; }}
    QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: 0; }}
    QScrollArea#routeDestinationBlocks {{
        background: {t.INSET_SURFACE}; border: {b}px solid transparent; border-radius: {control}px;
    }}
    QAbstractItemView {{
        background: {t.INSET_SURFACE}; alternate-background-color: {t.SURFACE}; color: {t.TEXT};
        border: {f}px solid transparent; border-radius: {control}px;
        selection-background-color: {t.SELECTED}; selection-color: {t.TEXT};
    }}
    QTableView {{ qproperty-showGrid: false; qproperty-alternatingRowColors: true; }}
    QAbstractItemView::item {{ padding: {t.LABEL_GAP}px {t.ITEM_GAP}px; min-height: {t.ROW_HEIGHT - 2 * t.LABEL_GAP}px; }}
    QAbstractItemView::item:selected {{ background: {t.SELECTED}; color: {t.TEXT}; }}
    QAbstractItemView::item:hover:!selected {{ background: {t.HOVER}; }}
    QSplitter::handle {{ background: transparent; }}
    QSplitter::handle:hover {{ background: {t.DIVIDER}; }}
    QTableView > QWidget > QLineEdit {{ min-height: 0; padding: 0 {t.LABEL_GAP}px; }}
    QTableCornerButton::section {{ background: {t.SURFACE_ALT}; border: 0; border-bottom: {b}px solid {t.DIVIDER}; }}
    QHeaderView {{ background: {t.WINDOW}; }}
    QTableWidget#resizerTable QHeaderView::section, QTableWidget#supplyPicker QHeaderView::section {{ padding-left: {t.LABEL_GAP}px; padding-right: {t.LABEL_GAP}px; }}
    QHeaderView::section {{
        background: {t.SURFACE_ALT}; color: {t.MUTED}; border: 0;
        border-bottom: {b}px solid {t.DIVIDER}; padding: {t.LABEL_GAP}px {t.ITEM_GAP}px;
        font-weight: {t.WEIGHT_STRONG}; min-height: {t.ROW_HEIGHT - 2 * t.LABEL_GAP}px;
    }}
    QTabBar {{ background: {t.WINDOW}; }}
    QTabWidget::tab-bar {{ alignment: left; }}
    QTabWidget::pane {{ border: {b}px solid transparent; border-radius: {panel}px; background: {t.SURFACE}; }}
    QTabBar::tab {{
        background: {t.WINDOW}; color: {t.MUTED}; border: {f}px solid transparent;
        border-radius: {control}px; padding: {y}px {x}px; margin-right: {t.LABEL_GAP}px;
        min-height: {t.ACTION_HEIGHT - 2 * (y + f)}px;
    }}
    QTabBar::tab:selected {{ color: {t.TEXT}; border-bottom-color: {t.ACCENT};
        border-radius: 0; font-weight: {t.WEIGHT_STRONG}; }}
    QTabBar::tab:hover:!selected {{ background: {t.HOVER}; color: {t.TEXT}; }}
    QTabBar::tab:disabled {{ color: {t.DISABLED_TEXT}; }}
    QMenu, QToolTip {{ background: {t.SURFACE_ALT}; color: {t.TEXT}; border: {b}px solid {t.DIVIDER}; padding: {t.LABEL_GAP}px; }}
    QMenu::item {{ padding: {t.LABEL_GAP}px {t.PANEL_INSET}px; min-height: {t.ROW_HEIGHT - 2 * t.LABEL_GAP}px; }}
    QMenu::item:selected {{ background: {t.SELECTED}; color: {t.TEXT}; }}
    QMenu::item:disabled {{ color: {t.DISABLED_TEXT}; }}
    QMenu::separator {{ background: {t.DIVIDER}; height: {b}px; margin: {t.LABEL_GAP}px; }}
    QProgressBar {{
        background: {t.SURFACE_ALT}; color: {t.TEXT}; border: {b}px solid transparent;
        border-radius: {small}px; min-height: {t.PROGRESS_HEIGHT}px; text-align: center;
    }}
    QProgressBar::chunk {{ background: {t.SELECTED}; border-radius: {small}px; border-bottom: {f}px solid {t.ACCENT}; }}
    QProgressBar[uiDensity="track"]::chunk {{ background: {t.ACCENT}; border: 0; }}
    QProgressBar[uiDensity="track"] {{ min-height: {t.PROGRESS_TRACK}px; max-height: {t.PROGRESS_TRACK}px; border: 0; }}
    QSlider {{ border: {f}px solid transparent; }}
    QScrollBar:vertical {{ width: {t.PANEL_INSET}px; }}
    QScrollBar:horizontal {{ height: {t.PANEL_INSET}px; }}
    QScrollBar {{ background: {t.WINDOW}; }}
    QScrollBar::handle {{ background: {t.CONTROL_MARK}; border-radius: {control}px; min-width: {t.ROW_HEIGHT}px; min-height: {t.ROW_HEIGHT}px; }}
    QScrollBar::handle:hover {{ background: {t.MUTED}; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

    QToolBar {{ border: 0; spacing: {t.ACTION_GAP}px; background: {t.WINDOW}; }}
    QLabel#imagePreview, QLabel#mugLayoutPreview, QLabel#mugLayoutTile,
    QWidget#mugLayoutTiles, QLabel#printDatabasePreview, QLabel#mugLayoutHoverPreview {{
        background: {t.INSET_SURFACE}; color: {t.MUTED}; border: {b}px solid transparent; border-radius: {panel}px;
    }}
    QLabel#mugLayoutTile:hover {{ background: {t.HOVER}; }}
    QLabel#mugLayoutTile[active="true"] {{ background: {t.SELECTED}; }}
    QLabel#mugLayoutHoverPreview {{ padding: {t.ITEM_GAP}px; }}
    """
    dense = f"""
    QTableWidget#resizerTable QPushButton[uiDensity="dense"] {{ margin: {t.LABEL_GAP}px 0; }}
    QTableWidget#printSizesTable QPushButton[uiDensity="dense"] {{ margin: {t.LABEL_GAP}px; }}
    QTableWidget#resizerTable::item {{ padding-left: 0; padding-right: 0; }}
    QTableWidget#printSizesTable::item, QTableWidget#resizerPresetTable::item {{ padding: 0; }}
    QSplitter#resizerBodySplitter::handle {{ width: {t.RESIZER_SPLITTER_HANDLE}px; background: transparent; }}
    QSplitter#resizerBodySplitter::handle:hover {{ background: {t.DIVIDER}; border-radius: {small}px; }}
    QComboBox#resizerCellCombo, QComboBox#resizerPresetTarget, QLineEdit#resizerCellInput {{
        background: {t.SURFACE_ALT}; border: {b}px solid {t.DIVIDER}; border-radius: {control}px;
        min-height: {t.DENSE_TARGET - 2 * b}px; max-height: {t.DENSE_TARGET - 2 * b}px; padding: 0 {t.ITEM_GAP}px;
    }}
    QComboBox#resizerCellCombo, QComboBox#resizerPresetTarget {{ padding-right: {t.LABEL_GAP}px; }}
    QComboBox#resizerCellCombo::drop-down, QComboBox#resizerPresetTarget::drop-down {{ width: {t.PAGE_INSET}px; }}
    QComboBox#resizerCellCombo::down-arrow, QComboBox#resizerPresetTarget::down-arrow {{
        width: {t.DENSE_ARROW_SIZE}px; height: {t.DENSE_ARROW_SIZE}px;
    }}
    QComboBox#resizerCellCombo[resizerMainCell="true"], QLineEdit#resizerCellInput[resizerMainCell="true"] {{
        margin: {(t.FIELD_HEIGHT - t.DENSE_TARGET) // 2}px {t.RESIZER_EDITOR_INSET}px; padding-left: {t.LABEL_GAP}px;
    }}
    QLineEdit#resizerCellInput[resizerMainCell="true"] {{ padding-left: 0; padding-right: 0; }}
    """
    tones = "".join(
        f'QLabel[uiTone="{name}"], QLabel#tag[uiTone="{name}"], '
        f'QFrame[uiTone="{name}"], QFrame#softPanel[uiTone="{name}"] {{ background: {bg}; color: {fg}; }}\n'
        for name, fg, bg in (
            ("success", t.SUCCESS, t.SUCCESS_SURFACE), ("warning", t.WARNING, t.WARNING_SURFACE),
            ("danger", t.DANGER, t.DANGER_SURFACE), ("info", t.INFO, t.INFO_SURFACE),
        )
    )
    keyboard = f"""
    QLineEdit[keyboardFocus="true"], QTextEdit[keyboardFocus="true"], QPlainTextEdit[keyboardFocus="true"],
    QTextEdit[uiRole="wrappedText"][keyboardFocus="true"], QComboBox[keyboardFocus="true"],
    QComboBox#resizerCellCombo[keyboardFocus="true"], QComboBox#resizerPresetTarget[keyboardFocus="true"],
    QLineEdit#resizerCellInput[keyboardFocus="true"], QAbstractSpinBox[keyboardFocus="true"],
    QCheckBox[keyboardFocus="true"], QRadioButton[keyboardFocus="true"],
    QPushButton[keyboardFocus="true"], QToolButton[keyboardFocus="true"],
    QAbstractButton[uiRole][keyboardFocus="true"], QPushButton[uiRole="icon"][keyboardFocus="true"],
    QPushButton[sidebarItem="true"][selected="true"][keyboardFocus="true"],
    QPushButton#navButton[keyboardFocus="true"], QPushButton#navButton[keyboardFocus="true"]:checked,
    QTabBar[keyboardFocus="true"]::tab:selected {{
        border-color: {t.FOCUS_RING};
    }}
    QAbstractButton[uiRole="primary"][keyboardFocus="true"] {{ border-color: {t.TEXT}; }}
    QAbstractItemView[keyboardFocus="true"] {{ border-color: {t.FOCUS_RING}; }}
    QAbstractItemView[keyboardFocus="true"]::item:focus {{ background: {t.KEYBOARD_FOCUS}; }}
    """
    return standard + dense + tones + keyboard
