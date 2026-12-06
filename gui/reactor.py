"""gui/reactor.py — the reactor core, drawn in three dimensions.

The flat ring stack it replaces was a picture of a machine; this is a small
model of one. A holographic sphere sits above a projector platform, two
gyroscope rings turn through it on different axes, and an orbit ring carries
three tracers round the equator. Everything is projected from real 3-D points
through a camera tilted down at the scene, so the rings foreshorten into
ellipses, pass behind the sphere and come out in front of it.

Depth is what sells it, and depth is cheap: every line segment knows how far
it is from the camera. Segments behind the sphere are drawn before it and
dimmer; segments in front are drawn after it and brighter. That ordering and
that falloff are the whole trick — no z-buffer, no GPU, no new dependency.

The globe's lines are projected in one array and painted in three brightness
passes per depth side. Orbits precess on independent axes, light traces travel
around them and the metallic heart follows the playback audio. Rotation speed
eases between states rather than jumping when speech starts or stops.

Like the face in core/avatar.py it is software QPainter, it takes its colours
as arguments so the accent picker retints it, and everything that moves means
something: the spin rate is the assistant's state, the sphere's inner light
and the platform's spectrum ticks are the real audio level.
"""
from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
from gui.theme import C, theme_name

from PyQt6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap,
                         QRadialGradient)

_DISPLAY = ["Bahnschrift", "Segoe UI", "SF Pro Display", "Helvetica Neue",
            "Noto Sans", "DejaVu Sans"]

_PITCH = math.radians(17.0)     # the camera looks down at the platform
_CAM_D = 4.2                    # perspective distance, in core radii
_N_RING = 72                    # points on a ring
_N_GLOBE = 44                   # points on a globe line
_FLOOR_Y = -1.02                # the platform, below the sphere's centre
_SPHERE = 0.46                  # sphere radius, in core radii


def _rx(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])


def _ry(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _rz(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def _with_alpha(col: QColor, a: float) -> QColor:
    c = QColor(col)
    c.setAlphaF(max(0.0, min(1.0, a)))
    return c


class Reactor3D:
    """State + renderer. `step()` advances it, `paint()` draws a frame."""

    # Vertical extent in core radii: the highest mote above the centre, and the
    # bottom of the name below it. Measured through the projection, not guessed —
    # the platform's front edge is nearer the camera, so perspective enlarges it.
    TOP = 1.12
    BOTTOM = 1.20

    def __init__(self):
        t = np.linspace(0.0, 2 * math.pi, _N_RING, endpoint=False)
        self._ring = np.vstack([np.cos(t), np.zeros_like(t), np.sin(t)])   # unit circle, XZ plane
        g = np.linspace(0.0, 2 * math.pi, _N_GLOBE, endpoint=False)
        self._glat = []
        for lat in (-58, -30, 0, 30, 58):
            la = math.radians(lat)
            self._glat.append(np.vstack([np.cos(g) * math.cos(la),
                                         np.full_like(g, math.sin(la)),
                                         np.sin(g) * math.cos(la)]))
        self._glon = []
        for k in range(6):
            lo = k * math.pi / 6
            self._glon.append(np.vstack([np.cos(g) * math.cos(lo),
                                         np.sin(g),
                                         np.cos(g) * math.sin(lo)]))
        self._globe = np.stack(self._glat + self._glon, axis=1)
        rng = np.random.default_rng(57)
        self._motes = [(float(rng.uniform(1.18, 1.55)), float(rng.uniform(0, 2 * math.pi)),
                        float(rng.uniform(-0.55, 0.55)), float(rng.uniform(0.25, 0.9)))
                       for _ in range(22)]
        self.spin = 0.0
        self._time = 0.0
        self._speed = 0.48
        self._energy = 0.0
        self._activity = 0.0
        self._wake = 0.0
        self._hover = 0.0
        self._view = _rx(_PITCH)
        self._cache_key = None
        self._under: QPixmap | None = None      # platform + back half of the latitudes
        self._lat_front: QPixmap | None = None  # front half of the latitudes
        self._box = QRectF()

    # ── motion ────────────────────────────────────────────────────────────────
    def step(self, dt: float, speaking: bool, thinking: bool, muted: bool,
             amp: float = 0.0, state: str = "", wake: float = 0.0) -> None:
        dt = min(0.10, max(0.0, dt))
        if not math.isfinite(dt):
            return
        amp = max(0.0, min(1.0, amp)) if math.isfinite(amp) else 0.0
        resting = state.upper() in ("SLEEPING", "STANDBY", "OFFLINE")
        quiet = (muted or resting) and not speaking
        rate = 0.13 if quiet else 0.48 + 0.40 * thinking + 0.24 * speaking
        self._wake = wake
        rate += 1.8 * wake
        self._speed += (rate - self._speed) * (1.0 - math.exp(-dt / 0.55))
        self.spin += dt * self._speed
        self._time += dt
        energy = amp if not quiet else 0.0
        self._energy += (energy - self._energy) * (1.0 - math.exp(-dt / (0.035 if energy > self._energy else 0.16)))
        self._activity += ((0.0 if quiet else 1.0) - self._activity) * (1.0 - math.exp(-dt / 0.5))
        self._hover = 0.025 * math.sin(self._time * 1.35)

    def _orbits(self):
        """Visible precession, independently phased; no state-change jumps."""
        s, t = self.spin, self._time
        return (
            (_ry(s * 0.64) @ _rz(-0.38) @ _rx(0.48 + 0.13 * math.sin(t * 0.63)), 1.13),
            (_rz(0.32 + 0.14 * math.sin(t * 0.51 + 1.0)) @ _ry(-s * 0.52) @ _rx(1.08), 1.04),
        )

    def _tracer(self, p, rotation, radius, phase, cx, cy, r, col, part):
        angles = np.linspace(phase - 0.62, phase, 15)
        points = rotation @ (np.vstack((np.cos(angles), np.zeros_like(angles), np.sin(angles))) * radius)
        X, Y, Z, _ = self._project(points, cx, cy, r)
        for i in range(len(angles) - 1):
            front = (Z[i] + Z[i + 1]) >= 0.0
            if front != (part == "front"):
                continue
            fade = (i + 1) / (len(angles) - 1)
            pen = QPen(_with_alpha(col, (0.15 + 0.70 * fade) * (1.0 if front else 0.38)), 0.7 + fade * 1.25)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(QLineF(float(X[i]), float(Y[i]), float(X[i + 1]), float(Y[i + 1])))
        if (Z[-1] >= 0.0) == (part == "front"):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_with_alpha(col, 0.92 if part == "front" else 0.35))
            p.drawEllipse(QPointF(float(X[-1]), float(Y[-1])), 2.4, 2.4)

    # ── projection ────────────────────────────────────────────────────────────
    def _project(self, pts, cx, cy, r):
        v = self._view @ pts
        s = _CAM_D / (_CAM_D - v[2])
        return cx + v[0] * s * r, cy - v[1] * s * r, v[2], s

    @staticmethod
    def _cued(p, X, Y, Z, col, a_front, a_back, width, part):
        """Draw one side of a closed polyline — the half behind the depth plane
        or the half in front of it — in three brightness buckets."""
        # Arrays may contain many closed paths, one per row. Batch the globe
        # into the same three pen passes instead of redoing depth/alpha work
        # and crossing the Python/Qt boundary for every meridian and latitude.
        zm = ((Z + np.roll(Z, -1, axis=-1)) * 0.5).reshape(-1)
        if part == "back":
            mask = zm < 0
            if not mask.any():
                return
            alpha = a_back * (0.35 + 0.65 * np.maximum(1.0 + zm, 0.0))
        else:
            mask = zm >= 0
            if not mask.any():
                return
            alpha = a_front * (0.55 + 0.45 * np.minimum(zm, 1.0))
        idx = np.flatnonzero(mask)
        av = alpha[idx]
        top = float(av.max())
        levels = np.minimum((av * (2.999 / max(1e-6, top))).astype(np.int8), 2).tolist()
        xs, ys = X.reshape(-1)[idx].tolist(), Y.reshape(-1)[idx].tolist()
        xe, ye = np.roll(X, -1, axis=-1).reshape(-1)[idx].tolist(), np.roll(Y, -1, axis=-1).reshape(-1)[idx].tolist()
        buckets = ([], [], [])
        for i, lv in enumerate(levels):
            buckets[lv].append(QLineF(xs[i], ys[i], xe[i], ye[i]))
        for k, lines in enumerate(buckets):
            if lines:
                pen = QPen(_with_alpha(col, top * (0.45 + 0.275 * k)), width)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawLines(lines)

    # ── the parts that never change shape, drawn once ─────────────────────────
    def _layer(self, dpr: float) -> tuple[QPixmap, QPainter]:
        pm = QPixmap(max(1, int(self._box.width() * dpr)), max(1, int(self._box.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        lp = QPainter(pm)
        lp.setRenderHint(QPainter.RenderHint.Antialiasing)
        lp.translate(-self._box.left(), -self._box.top())
        return pm, lp

    def _build_layers(self, cx, cy, r, main, dpr) -> None:
        self._box = QRectF(cx - r * 2.1, cy - r * 1.3, r * 4.2, r * 3.4)

        pm, p = self._layer(dpr)
        fx, fy, _, _ = self._project(np.array([[0.0], [_FLOOR_Y], [0.0]]), cx, cy, r)
        fx, fy = float(fx[0]), float(fy[0])
        # the lit disc of the platform
        p.save()
        p.translate(fx, fy)
        p.scale(1.0, math.sin(_PITCH) * 1.25)
        glow_r = r * 1.3
        g = QRadialGradient(0, 0, glow_r)
        g.setColorAt(0.0, _with_alpha(main, 0.24))
        g.setColorAt(0.45, _with_alpha(main, 0.08))
        g.setColorAt(1.0, _with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(QPointF(0, 0), glow_r, glow_r)
        p.restore()
        # its rings
        for rr, a, w in ((1.20, 0.55, 1.4), (1.02, 0.32, 1.0), (0.74, 0.40, 1.2), (0.46, 0.22, 1.0)):
            pts = self._ring * rr
            pts[1] += _FLOOR_Y
            X, Y, Z, _ = self._project(pts, cx, cy, r)
            self._cued(p, X, Y, Z, main, a, a * 0.75, w, "back")
            self._cued(p, X, Y, Z, main, a, a * 0.75, w, "front")
        # the far half of the globe's latitudes
        lats = [self._project(pts * _SPHERE, cx, cy, r) for pts in self._glat]
        for X, Y, Z, _ in lats:
            self._cued(p, X, Y, Z, main, 0.5, 0.16, 1.0, "back")
        p.end()
        self._under = pm

        pm, p = self._layer(dpr)
        for X, Y, Z, _ in lats:
            self._cued(p, X, Y, Z, main, 0.46, 0.16, 1.0, "front")
        p.end()
        self._lat_front = pm

    # ── frame ─────────────────────────────────────────────────────────────────
    def paint(self, p: QPainter, cx: float, cy: float, r: float, main: QColor, acc: QColor,
              white: QColor, amp: float, live: bool, name: str = "") -> None:
        """Smoke glass, silver orbits and a voice-reactive satin core.

        Uses the existing projection and state clock. No image assets, GPU or
        expensive animated blur: every visible line is still real geometry.
        """
        amp = max(self._energy, 0.72 * self._wake)
        light = theme_name() == "porcelain"
        silver = QColor(main)
        sr = r * 0.76
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # A projected contact shadow and restrained ellipses anchor the sphere.
        p.save()
        p.translate(cx, cy + r * 0.97)
        p.scale(1.0, 0.13)
        shadow = QRadialGradient(0, 0, r * 0.85)
        shadow.setColorAt(0, QColor(0, 0, 0, 50 if light else 100))
        shadow.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawEllipse(QPointF(0, 0), r * 0.85, r * 0.85)
        p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_with_alpha(silver, 0.10), 0.7))
        for scale in (0.9, 1.14, 1.36):
            p.drawEllipse(QRectF(cx - r * scale, cy + r * 0.97 - r * scale * 0.12, r * scale * 2, r * scale * 0.24))
        # A moving platform arc makes the idle state visibly alive even when a
        # ring is edge-on. Its light remains restrained in both neutral themes.
        p.setPen(QPen(_with_alpha(silver, 0.20 + 0.18 * self._activity + 0.20 * self._wake), 1.1))
        platform = QRectF(cx - r * 1.14, cy + r * 0.97 - r * 0.137, r * 2.28, r * 0.274)
        p.drawArc(platform, int(-math.degrees(self.spin) * 16), 58 * 16)
        cy -= r * self._hover
        orbits = self._orbits()
        rings = [self._project(rotation @ (self._ring * radius), cx, cy, r) for rotation, radius in orbits]
        globe = _rz(0.08 * math.sin(self._time * 0.6)) @ _ry(self.spin * 0.78)
        globe_lines = [axis.reshape(self._globe.shape[1:]) for axis in self._project(globe @ (self._globe.reshape(3, -1) * 0.76), cx, cy, r)[:3]]
        p.setBrush(Qt.BrushStyle.NoBrush)
        for X, Y, Z, _ in rings:
            self._cued(p, X, Y, Z, silver, 0.72, 0.22, 0.9, "back")
        self._cued(p, *globe_lines, silver, 0.36, 0.12, 0.65, "back")
        for i, (rotation, radius) in enumerate(orbits):
            self._tracer(p, rotation, radius, self.spin * (1.8 if i == 0 else -1.45) + i * 2.1, cx, cy, r, silver, "back")
        # A faint translucent shell, using neutral reflections in either theme.
        focal = QPointF(cx + sr * (-0.35 + 0.16 * math.sin(self._time * 0.74)), cy - sr * 0.48)
        shell = QRadialGradient(QPointF(cx, cy), sr, focal)
        shell.setColorAt(0.0, QColor(255, 255, 255, 95 if light else 32))
        shell.setColorAt(0.45, QColor(180, 180, 173, 15 if light else 10))
        shell.setColorAt(0.90, QColor(80, 80, 73, 25 if light else 40))
        shell.setColorAt(1.0, QColor(160, 160, 150, 50))
        p.setBrush(shell)
        p.setPen(QPen(_with_alpha(silver, 0.35), 0.8))
        p.drawEllipse(QPointF(cx, cy), sr, sr)
        p.setBrush(Qt.BrushStyle.NoBrush)
        self._cued(p, *globe_lines, silver, 0.36, 0.12, 0.65, "front")
        # Satin heart: tiny motion comes from the real audio level.
        hr = sr * (0.255 + 0.060 * amp + 0.004 * math.sin(self._time * 1.8))
        bloom = QRadialGradient(QPointF(cx, cy), hr * 2.7)
        bloom.setColorAt(0.0, _with_alpha(silver, 0.08 + 0.16 * amp))
        bloom.setColorAt(1.0, _with_alpha(silver, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bloom)
        p.drawEllipse(QPointF(cx, cy), hr * 2.7, hr * 2.7)
        heart = QRadialGradient(QPointF(cx, cy), hr * 1.2, QPointF(cx - hr * (0.30 + 0.18 * math.sin(self.spin)), cy - hr * 0.48))
        heart.setColorAt(0.0, QColor(C.PANEL if light else C.WHITE))
        heart.setColorAt(0.30, QColor(C.BORDER if light else C.PRI))
        heart.setColorAt(0.70, QColor(C.PRI_DIM))
        heart.setColorAt(1.0, QColor(C.PRI if light else C.BORDER_B))
        p.setPen(QPen(_with_alpha(silver, 0.18), 0.5))
        p.setBrush(heart)
        p.drawEllipse(QPointF(cx, cy), hr, hr)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_with_alpha(acc if live else silver, 0.24 + 0.36 * amp), 0.8 + amp * 0.5))
        heart_ring = QRectF(cx - hr * 1.26, cy - hr * 1.26, hr * 2.52, hr * 2.52)
        for i in range(3):
            p.drawArc(heart_ring, int((math.degrees(self.spin * 1.6) + i * 120) * 16), 62 * 16)
        for X, Y, Z, _ in rings:
            self._cued(p, X, Y, Z, silver, 0.78, 0.22, 1.0, "front")
        for i, (rotation, radius) in enumerate(orbits):
            self._tracer(p, rotation, radius, self.spin * (1.8 if i == 0 else -1.45) + i * 2.1, cx, cy, r, silver, "front")
        p.restore()
