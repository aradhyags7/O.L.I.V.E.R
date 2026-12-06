"""Source-backed news in the central stage; all widget work stays on Qt."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ipaddress
import socket
import threading
import time
from urllib.parse import urlsplit

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont, QImageReader, QPixmap
from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea

from core.news import articles, web_url
from gui.theme import C
from gui.style import px_font, scroll_css

_IMAGES = ThreadPoolExecutor(max_workers=2, thread_name_prefix="NewsImage")


def _public_image_url(raw):
    url = web_url(raw)
    if not url:
        return ""
    host = urlsplit(url).hostname
    if host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith((".local", ".localhost")):
        return ""
    addresses = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        return ""
    return url


def _fetch_image(url, cancel):
    """No cookies/credentials; bounded public publisher thumbnails only."""
    import requests
    deadline = time.monotonic() + 5.0
    for _ in range(4):
        if cancel.is_set() or time.monotonic() >= deadline:
            return b""
        url = _public_image_url(url)
        if not url:
            return b""
        with requests.get(url, stream=True, timeout=(2, 2), allow_redirects=False,
                          headers={"User-Agent": "JARVIS-News/1.0", "Accept": "image/png,image/jpeg,image/webp"}) as response:
            if response.is_redirect:
                from urllib.parse import urljoin
                url = urljoin(url, response.headers.get("Location", ""))
                continue
            if response.status_code != 200 or response.headers.get("Content-Type", "").split(";")[0].lower() not in ("image/png", "image/jpeg", "image/webp"):
                return b""
            data = bytearray()
            for chunk in response.iter_content(32768):
                if cancel.is_set() or time.monotonic() >= deadline or len(data) + len(chunk) > 2_000_000:
                    return b""
                data.extend(chunk)
            return bytes(data)
    return b""


class NewsStage(QWidget):
    return_requested = pyqtSignal()
    _image_ready = pyqtSignal(int, int, bytes)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._generation = 0
        self._cancel = threading.Event()
        self._images = {}
        self._articles = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 12)
        outer.setSpacing(14)
        header = QHBoxLayout()
        self._heading = QLabel("News briefing")
        self._heading.setWordWrap(True)
        self._heading.setTextFormat(Qt.TextFormat.PlainText)
        self._heading.setFont(px_font(19, QFont.Weight.DemiBold))
        header.addWidget(self._heading, 1)
        back = QPushButton("Return to assistant")
        back.setFont(px_font(11))
        back.setCursor(Qt.CursorShape.PointingHandCursor)
        back.clicked.connect(self.return_requested)
        header.addWidget(back)
        outer.addLayout(header)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._body = QWidget()
        self._rows = QVBoxLayout(self._body)
        self._rows.setContentsMargins(0, 0, 4, 0)
        self._rows.setSpacing(12)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll, 1)
        self._image_ready.connect(self._set_image)
        self.refresh_theme()

    def refresh_theme(self):
        self.setStyleSheet(f"QWidget {{ color: {C.TEXT}; background: {C.BG}; }} QPushButton {{ background: {C.PANEL2}; border: 1px solid {C.BORDER}; padding: 8px 12px; border-radius: 9px; }} QPushButton:hover {{ border-color: {C.BORDER_B}; }} QPushButton:focus {{ border-color: {C.PRI_DIM}; }} QScrollArea {{ border: none; }}" + scroll_css())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for label in self._images.values():
            label.setVisible(self.width() >= 430 and not label.pixmap().isNull())

    def present(self, title, values, text=""):
        self._cancel.set()
        self._cancel = threading.Event()
        self._generation += 1
        generation, cancel = self._generation, self._cancel
        self._articles = articles(values)
        self._images = {}
        self._heading.setText(str(title or "News briefing")[:120])
        self._heading.setToolTip(str(title or ""))
        while self._rows.count():
            item = self._rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for i, article in enumerate(self._articles):
            card = QWidget()
            card.setObjectName("NewsCard")
            card.setStyleSheet(f"#NewsCard {{ background: {C.PANEL}; border: 1px solid {C.BORDER}; border-radius: 12px; }} #NewsCard QLabel {{ background: transparent; border: none; }}")
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 15, 16, 15)
            row.setSpacing(14)
            image = QLabel()
            image.setFixedSize(132, 94)
            image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            image.hide()
            self._images[i] = image
            row.addWidget(image)
            words = QVBoxLayout()
            source = QLabel(" · ".join(v for v in (article["source"], article["published"]) if v))
            source.setTextFormat(Qt.TextFormat.PlainText)
            source.setWordWrap(True)
            source.setFont(px_font(10))
            source.setStyleSheet(f"color: {C.TEXT_DIM};")
            words.addWidget(source)
            headline = QLabel(article["title"])
            headline.setTextFormat(Qt.TextFormat.PlainText)
            headline.setFont(px_font(15, QFont.Weight.DemiBold))
            headline.setWordWrap(True)
            words.addWidget(headline)
            if article["snippet"]:
                summary = QLabel(article["snippet"])
                summary.setTextFormat(Qt.TextFormat.PlainText)
                summary.setWordWrap(True)
                summary.setFont(px_font(12))
                words.addWidget(summary)
            if article["url"]:
                link = QPushButton("Read source ↗")
                link.setFont(px_font(10))
                link.setCursor(Qt.CursorShape.PointingHandCursor)
                link.setToolTip(article["url"])
                link.clicked.connect(lambda checked=False, url=article["url"]: QDesktopServices.openUrl(QUrl(url)))
                words.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
            row.addLayout(words, 1)
            self._rows.addWidget(card)
            if article["image"] and i < 4:
                def load(index=i, url=article["image"]):
                    try:
                        data = _fetch_image(url, cancel)
                        if data and not cancel.is_set():
                            self._image_ready.emit(generation, index, data)
                    except Exception:
                        pass  # the sourced headline stays usable without its image
                _IMAGES.submit(load)
        if not self._articles:
            body = QLabel(str(text or "No news content is available."))
            body.setTextFormat(Qt.TextFormat.PlainText)
            body.setWordWrap(True)
            body.setFont(px_font(13))
            self._rows.addWidget(body)
        self._rows.addStretch()
        self._scroll.verticalScrollBar().setValue(0)

    def _set_image(self, generation, index, data):
        if generation != self._generation or self._cancel.is_set() or index not in self._images:
            return
        buffer = QBuffer()
        buffer.setData(QByteArray(data))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer)
        size = reader.size()
        if size.width() <= 0 or size.height() <= 0 or size.width() * size.height() > 8_000_000:
            return
        image = reader.read()
        if not image.isNull():
            label = self._images[index]
            label.setPixmap(QPixmap.fromImage(image).scaled(label.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            label.setVisible(self.width() >= 430)

    def cancel_images(self):
        self._cancel.set()
