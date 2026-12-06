"""The two approved appearances, applied live without rebuilding the window."""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont, QPainter, QPen, QColor
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from gui.style import btn_css, px_font
from gui.theme import C, THEMES, theme_name
from gui.overlays import _HudOverlay


class ThemePreview(QPushButton):
    """A miniature of the actual layout, also an accessible keyboard button."""

    def __init__(self, name, parent=None):
        super().__init__(parent)
        self.name = name
        self.setCheckable(True)
        self.setMinimumSize(220, 160)
        self.setAccessibleName(f"Use {name.title()} theme")
        self.setToolTip(f"Switch to {name.title()}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        from PyQt6.QtCore import QRectF, QPointF
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        colours = THEMES[self.name]
        box = QRectF(3, 3, self.width() - 6, self.height() - 6)
        p.setBrush(QColor(colours["BG"]))
        p.setPen(QPen(QColor(C.PRI_DIM if self.isChecked() or self.hasFocus() else C.BORDER), 2 if self.isChecked() else 1))
        p.drawRoundedRect(box, 12, 12)
        p.setPen(QPen(QColor(colours["BORDER"]), 1))
        p.drawLine(15, 30, self.width() - 15, 30)
        p.drawLine(52, 40, 52, self.height() - 45)
        p.drawLine(self.width() - 58, 40, self.width() - 58, self.height() - 45)
        p.setPen(QPen(QColor(colours["PRI"]), 1))
        centre = QPointF(self.width() / 2, 77)
        p.drawEllipse(centre, 24, 24)
        p.drawEllipse(centre, 35, 11)
        for y in (49, 62, 75):
            p.drawLine(self.width() - 48, y, self.width() - 17, y)
        p.setFont(px_font(15, QFont.Weight.DemiBold))
        p.setPen(QColor(colours["TEXT"]))
        p.drawText(QRectF(16, self.height() - 42, self.width() - 32, 30), Qt.AlignmentFlag.AlignVCenter, self.name.title())
        if self.isChecked():
            p.setPen(QPen(QColor(colours["TEXT"]), 1.5))
            x, y = self.width() - 28, self.height() - 26
            p.drawLine(x - 5, y, x - 1, y + 4)
            p.drawLine(x - 1, y + 4, x + 7, y - 5)
        p.end()


class AppearanceOverlay(_HudOverlay):
    theme_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AppearanceOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"#AppearanceOverlay {{ background: {C.PANEL}; border: 1px solid {C.BORDER}; border-radius: 14px; }}")
        self.setFixedWidth(536)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(18)
        title = QLabel("Appearance")
        title.setFont(px_font(23, QFont.Weight.DemiBold))
        title.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        layout.addWidget(title)
        note = QLabel("Two finishes. The same JARVIS.")
        note.setFont(px_font(13))
        note.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        layout.addWidget(note)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.choices = {}
        for name in THEMES:
            choice = ThemePreview(name)
            choice.setChecked(name == theme_name())
            choice.clicked.connect(lambda checked=False, n=name: self.theme_selected.emit(n))
            self.choices[name] = choice
            row.addWidget(choice)
        layout.addLayout(row)
        self.note = QLabel("Applies immediately to the whole app and is saved for next time.")
        self.note.setWordWrap(True)
        self.note.setFont(px_font(12))
        self.note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        layout.addWidget(self.note)
        close = QPushButton("Done")
        close.setFixedHeight(38)
        close.setFont(px_font(13, QFont.Weight.Medium))
        close.setStyleSheet(btn_css("primary", "center"))
        close.clicked.connect(self.hide)
        layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)

    def refresh_selection(self):
        for name, choice in self.choices.items():
            choice.setChecked(name == theme_name())
