"""gui/theme.py — Palette, typography and the configuration values every part of the HUD reads.

Split out of ui.py in Mark LVII; behaviour unchanged."""
from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}

# Qt's video backend prints the ffmpeg stream banner — codec, bitrate, the
# whole signed googlevideo URL — to the console for every stream it opens. That
# is two screenfuls per video, it looks like an error to anyone reading the log,
# and it puts a URL carrying the viewer's IP address into a terminal people
# paste into bug reports. Silenced here, before Qt initialises its logging.
# An explicit setting from the user is left alone.
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PyQt6.QtCore import (
    QEasingCurve, QLineF, QMimeData, QObject, QParallelAnimationGroup, QPointF,
    QPoint, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer,
    QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QDragEnterEvent, QDropEvent, QFont,
    QFontDatabase, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QRadialGradient, QShortcut,
)
# Video playback for the HUD. Part of PyQt6, so it costs no new dependency —
# but the multimedia plugins are a separate piece of the Qt install and can be
# absent on a stripped-down system, so a failure here disables one feature
# rather than stopping JARVIS from starting.
try:
    from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PyQt6.QtMultimediaWidgets import QGraphicsVideoItem
    HAVE_VIDEO = True
except Exception as _e:            # noqa: BLE001 - reported, never fatal
    QAudioOutput = QMediaPlayer = QGraphicsVideoItem = None
    HAVE_VIDEO = False
    print(f"[Video] playback unavailable ({_e}) — the HUD will not show video.")

from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QPushButton, QScrollArea, QSizePolicy, QSplitter,
    QGraphicsScene, QGraphicsView, QGraphicsPixmapItem,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget, QProgressBar, QSlider,
)

try:
    from core.avatar import HoloAvatar
except Exception:      # pragma: no cover — HUD must never die over cosmetics
    HoloAvatar = None


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"


def _read_full_config() -> dict:
    """Read api_keys.json config dict. Returns {} on any error."""
    try:
        return json.loads(API_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# Single source of truth for the release name — the window title, the header
# badge and the readme must never disagree again.
APP_VERSION  = "MARK LVII"
APP_PROTOCOL = APP_VERSION.split()[-1]

_DEFAULT_W, _DEFAULT_H = 1440, 900
_MIN_W,     _MIN_H     = 820, 580
_LEFT_W  = 148
_RIGHT_W = 340

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


THEMES = {
    "titanium": dict(
        BG="#191918", PANEL="#20201e", PANEL2="#292927",
        BORDER="#363632", BORDER_B="#62625a", BORDER_A="#45453f",
        PRI="#deddd6", PRI_DIM="#aaa99f", PRI_GHO="#32322e",
        ACC="#b7a489", ACC2="#b9b2a0", GREEN="#929e87", GREEN_D="#65705c",
        RED="#d09b90", MUTED_C="#bc9288", TEXT="#e8e7e1",
        TEXT_DIM="#a1a198", TEXT_MED="#c0bfb5", WHITE="#f2f1eb",
        DARK="#242422", BAR_BG="#3e3e38", BUTTON="#eeede7", BUTTON_TEXT="#20211f",
    ),
    "porcelain": dict(
        BG="#f5f4f0", PANEL="#fdfcfa", PANEL2="#eeede8",
        BORDER="#deddd6", BORDER_B="#99998e", BORDER_A="#c7c6bd",
        PRI="#393a35", PRI_DIM="#64655c", PRI_GHO="#e5e4dd",
        ACC="#806c50", ACC2="#776d58", GREEN="#596d50", GREEN_D="#75876b",
        RED="#9b5148", MUTED_C="#996b60", TEXT="#292a26",
        TEXT_DIM="#71736a", TEXT_MED="#585a52", WHITE="#20211e",
        DARK="#f8f7f3", BAR_BG="#d6d5cd", BUTTON="#292a27", BUTTON_TEXT="#faf9f5",
    ),
}


class C:
    """Semantic colours, read at paint time by every native surface."""


_theme_name = "titanium"
for _key, _value in THEMES[_theme_name].items():
    setattr(C, _key, _value)


# Keys tied to the accent colour — status colours (ACC, GREEN, RED…) stay fixed
_HUE_LINKED = tuple(THEMES["titanium"])
_PALETTE_DEFAULTS: dict[str, str] = {k: getattr(C, k) for k in _HUE_LINKED}

DEFAULT_UI_COLOR = "#a5a59b"


def theme_name() -> str:
    return _theme_name


def apply_theme(name: str) -> bool:
    """Select a complete semantic palette; persistence belongs to config_manager."""
    global _theme_name
    if name not in THEMES:
        return False
    _theme_name = name
    for key, value in THEMES[name].items():
        setattr(C, key, value)
    return True


def apply_ui_accent(accent_hex: str) -> bool:
    """
    Optional custom accent. Neutral surfaces and readable text keep their
    contrast in both themes; resetting restores the selected theme's accent.
    """
    accent_hex = (accent_hex or "").strip().lower()
    if not (accent_hex.startswith("#") and len(accent_hex) == 7):
        return False
    try:
        int(accent_hex[1:], 16)
    except ValueError:
        return False

    if accent_hex == DEFAULT_UI_COLOR:
        C.PRI = THEMES[_theme_name]["PRI"]
    else:
        c = QColor(accent_hex)
        # Keep the optional colour distinct from all semantic role values so
        # switching themes can remap rich text and styles without ambiguity.
        C.PRI = c.name()
    return True


def current_palette() -> dict[str, str]:
    """A snapshot of the accent-linked colours currently on class C."""
    return {k: getattr(C, k) for k in _HUE_LINKED}


def retheme_all_widgets(old: dict[str, str], new: dict[str, str]) -> None:
    """
    LIVE full theme change. Replaces the old palette colours with the new ones
    in EVERY widget's stylesheet across the app and repaints them. This way the
    colour change applies INSTANTLY across the whole interface — panels, buttons,
    borders included — not just the painted elements. No restart needed.
    """
    mapping = {old[k].lower(): new[k].lower()
               for k in old if old[k].lower() != new.get(k, old[k]).lower()}
    app = QApplication.instance()
    if app is None:
        return
    import re
    from PyQt6.QtGui import QTextCursor
    pattern = re.compile("|".join(re.escape(k) for k in mapping), re.I) if mapping else None

    def replace(value):
        return pattern.sub(lambda m: mapping[m.group().lower()], value) if pattern else value

    apply_application_theme()
    for w in app.allWidgets():
        try:
            ss = w.styleSheet()
            if ss:
                s2 = replace(ss)
                if s2 != ss:
                    w.setStyleSheet(s2)
            # Forms cache styles for fields built after the theme changes.
            for key in ("_fs", "_BTN_PRI", "_BTN_DIM"):
                cached = getattr(w, key, None)
                if isinstance(cached, str):
                    setattr(w, key, replace(cached))
            if isinstance(w, QLabel) and "<" in w.text():
                # Memory rows use rich labels. Recolour their markup only;
                # a literal hex value in the user's words must stay intact.
                markup = re.sub(r"<[^>]+>", lambda match: replace(match.group()), w.text())
                if markup != w.text():
                    w.setText(markup)
            if isinstance(w, QTextEdit):
                doc = w.document()
                doc.setDefaultStyleSheet(replace(doc.defaultStyleSheet()))
                block = doc.begin()
                edits = []
                while block.isValid():
                    it = block.begin()
                    while not it.atEnd():
                        f = it.fragment()
                        if f.isValid():
                            fmt = f.charFormat()
                            colour = fmt.foreground().color().name().lower()
                            if colour in mapping:
                                edits.append((f.position(), f.length(), mapping[colour]))
                        it += 1
                    block = block.next()
                cursor = QTextCursor(doc)
                cursor.beginEditBlock()
                for position, length, colour in edits:
                    cursor.setPosition(position)
                    cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
                    fmt = cursor.charFormat()
                    fmt.setForeground(QColor(colour))
                    cursor.setCharFormat(fmt)
                cursor.endEditBlock()
                if hasattr(w, "_fmt"):
                    colour = w._fmt.foreground().color().name().lower()
                    if colour in mapping:
                        w._fmt.setForeground(QColor(mapping[colour]))
            w.update()
        except RuntimeError:
            continue  # a deleteLater widget may disappear during a switch


def apply_application_theme() -> None:
    """Palette also covers native menus, selections, tooltips and empty views."""
    from PyQt6.QtGui import QPalette
    from gui.style import DISPLAY_CSS, scroll_css
    app = QApplication.instance()
    if app is None:
        return
    pal = QPalette()
    for role, colour in ((QPalette.ColorRole.Window, C.BG),
                         (QPalette.ColorRole.WindowText, C.TEXT),
                         (QPalette.ColorRole.Base, C.PANEL),
                         (QPalette.ColorRole.AlternateBase, C.PANEL2),
                         (QPalette.ColorRole.Text, C.TEXT),
                         (QPalette.ColorRole.Button, C.PANEL2),
                         (QPalette.ColorRole.ButtonText, C.TEXT),
                         (QPalette.ColorRole.ToolTipBase, C.PANEL),
                         (QPalette.ColorRole.ToolTipText, C.TEXT),
                         (QPalette.ColorRole.Highlight, C.BUTTON),
                         (QPalette.ColorRole.HighlightedText, C.BUTTON_TEXT),
                         (QPalette.ColorRole.PlaceholderText, C.TEXT_DIM),
                         (QPalette.ColorRole.Link, C.PRI)):
        pal.setColor(role, QColor(colour))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(C.TEXT_DIM))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(C.TEXT_DIM))
    app.setPalette(pal)
    app.setStyleSheet(f"""
        QWidget {{ font-family: {DISPLAY_CSS}; color: {C.TEXT}; }}
        QToolTip {{ background: {C.PANEL}; color: {C.TEXT}; border: 1px solid {C.BORDER};
                   padding: 7px 10px; border-radius: 6px; }}
        QMenu {{ background: {C.PANEL}; color: {C.TEXT}; border: 1px solid {C.BORDER};
                 padding: 6px; border-radius: 8px; }}
        QMenu::item {{ padding: 9px 16px; border-radius: 5px; }}
        QMenu::item:selected {{ background: {C.PRI_GHO}; }}
        QPushButton:focus {{ border: 1px solid {C.PRI_DIM}; }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ selection-background-color: {C.BUTTON};
            selection-color: {C.BUTTON_TEXT}; }}
        QComboBox QAbstractItemView {{ background: {C.PANEL}; color: {C.TEXT};
            selection-background-color: {C.PRI_GHO}; selection-color: {C.TEXT}; }}
        QScrollArea, QStackedWidget {{ background: transparent; }}
    """ + scroll_css())


def qcol(h: str, a: int = 255) -> QColor:
    c = QColor(h); c.setAlpha(a); return c

