"""Spotify 手機通知欄風格桌面迷你懸浮播放器。

特色：
- 無邊框圓角透明懸浮卡片，可按住任意空白處自由拖動並記憶位置
- 滿版專輯封面作為背景，搭配智慧主色漸層遮罩與切歌淡入淡出
- 僅顯示目前播放的音樂（支援過長曲名平滑跑馬燈）
- 中間為開始／暫停主按鈕，左右為上一首／下一首
- 底部為橫向音量拉條（直接控制本機 Spotify 客戶端音量，支援滾輪微調與一鍵靜音）
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsBlurEffect,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QMenu,
    QSystemTrayIcon,
    QWidget,
)

from binding_utils import (
    PLAYER_MUTEX_NAME,
    SingleInstanceMutex,
    disable_spotify_binding,
    enable_spotify_binding,
    is_autostart_enabled,
    is_spotify_running,
    is_watcher_running,
    launch_watcher,
)
from spotify_bridge import SpotifyBridge, TrackState


APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"

CARD_WIDTH = 360
CARD_HEIGHT = 156
SHADOW_MARGIN = 14
CARD_RADIUS = 20


def load_config() -> dict:
    default = {
        "x": None,
        "y": None,
        "always_on_top": True,
        "blur_background": False,
        "spotify_only": True,
        "auto_close_with_spotify": True,
    }
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    return default


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def extract_dominant_color(image: QImage) -> QColor:
    """從專輯封面取樣平均深色主調，作為通知欄風格漸層底色。"""
    if image.isNull():
        return QColor(24, 34, 28)
    small = image.scaled(24, 24, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(
        QImage.Format_ARGB32
    )
    r_sum = g_sum = b_sum = count = 0
    for y in range(small.height()):
        for x in range(small.width()):
            c = small.pixelColor(x, y)
            r_sum += c.red()
            g_sum += c.green()
            b_sum += c.blue()
            count += 1
    if count == 0:
        return QColor(24, 34, 28)
    color = QColor(r_sum // count, g_sum // count, b_sum // count)
    h, s, v, _ = color.getHsv()
    # 壓低明度、保留適度飽和度，避免淺色封面吃掉白字
    v = max(24, min(95, int(v * 0.52)))
    s = max(35, min(210, int(s * 1.15))) if h >= 0 else 0
    out = QColor()
    out.setHsv(h if h >= 0 else 145, s, v)
    return out


def prepare_cover_pixmap(
    img_bytes: Optional[bytes], width: int, height: int, blur: bool = False
) -> tuple[Optional[QPixmap], QColor]:
    """將專輯封面裁切為滿版 cover 比例，並可選擇套用輕微高斯模糊。"""
    if not img_bytes:
        return None, QColor(20, 32, 25)
    img = QImage.fromData(img_bytes)
    if img.isNull():
        return None, QColor(20, 32, 25)

    dominant = extract_dominant_color(img)

    # 等比例填滿並置中裁切（object-fit: cover）
    scaled = img.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x = max(0, (scaled.width() - width) // 2)
    y = max(0, (scaled.height() - height) // 2)
    cropped = scaled.copy(x, y, width, height)
    pix = QPixmap.fromImage(cropped)

    if blur:
        scene = QGraphicsScene()
        item = QGraphicsPixmapItem(pix)
        effect = QGraphicsBlurEffect()
        effect.setBlurRadius(10)
        item.setGraphicsEffect(effect)
        scene.addItem(item)
        out = QPixmap(width, height)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        scene.render(p, QRectF(0, 0, width, height), QRectF(0, 0, width, height))
        p.end()
        pix = out

    return pix, dominant


class MarqueeLabel(QWidget):
    """支援過長文字自動平順捲動並帶左右邊緣淡出的文字標籤。"""

    def __init__(self, font: QFont, color: QColor, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._font = font
        self._color = color
        self._text = ""
        self._offset = 0.0
        self._pause_ticks = 45
        self._text_width = 0
        self._gap = 42

        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._timer = QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._tick)

    def setText(self, text: str) -> None:
        if text == self._text:
            return
        self._text = text
        self._offset = 0.0
        self._pause_ticks = 45
        fm = QFontMetrics(self._font)
        self._text_width = fm.horizontalAdvance(self._text)
        if self._text_width > self.width() and self.width() > 0:
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        fm = QFontMetrics(self._font)
        self._text_width = fm.horizontalAdvance(self._text)
        if self._text_width > self.width():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            self._offset = 0.0

    def _tick(self) -> None:
        if self._text_width <= self.width():
            self._timer.stop()
            self._offset = 0.0
            self.update()
            return
        if self._pause_ticks > 0:
            self._pause_ticks -= 1
            return
        self._offset += 0.9
        cycle = self._text_width + self._gap
        if self._offset >= cycle:
            self._offset = 0.0
            self._pause_ticks = 45
        self.update()

    def paintEvent(self, event) -> None:
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setFont(self._font)

        rect = self.rect()
        fm = QFontMetrics(self._font)
        baseline_y = (rect.height() + fm.ascent() - fm.descent()) // 2

        # 畫極淡陰影提升淺色背景下的閱讀清晰度
        shadow_color = QColor(0, 0, 0, 130)

        if self._text_width <= rect.width():
            p.setPen(shadow_color)
            p.drawText(1, baseline_y + 1, self._text)
            p.setPen(self._color)
            p.drawText(0, baseline_y, self._text)
            return

        # 使用離屏影像做左右邊緣柔化淡出
        img = QImage(rect.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        ip = QPainter(img)
        ip.setRenderHint(QPainter.TextAntialiasing)
        ip.setFont(self._font)

        x1 = -int(self._offset)
        x2 = x1 + self._text_width + self._gap

        ip.setPen(shadow_color)
        ip.drawText(x1 + 1, baseline_y + 1, self._text)
        ip.drawText(x2 + 1, baseline_y + 1, self._text)

        ip.setPen(self._color)
        ip.drawText(x1, baseline_y, self._text)
        ip.drawText(x2, baseline_y, self._text)

        # 右側與左側淡出遮罩
        ip.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        fade = QLinearGradient(0, 0, rect.width(), 0)
        left_fade = 0.04 if self._offset > 1 else 0.0
        if left_fade > 0:
            fade.setColorAt(0.0, QColor(0, 0, 0, 0))
            fade.setColorAt(left_fade, QColor(0, 0, 0, 255))
        else:
            fade.setColorAt(0.0, QColor(0, 0, 0, 255))
        fade.setColorAt(0.90, QColor(0, 0, 0, 255))
        fade.setColorAt(1.0, QColor(0, 0, 0, 0))
        ip.fillRect(rect, fade)
        ip.end()

        p.drawImage(0, 0, img)


class VectorButton(QWidget):
    """自繪抗鋸齒向量控制按鈕，支援懸停圓形高光與按下微縮。"""

    clicked = Signal()

    def __init__(
        self,
        kind: str,
        size: int,
        primary: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._kind = kind  # "prev" | "next" | "play" | "pause" | "pin" | "close" | "speaker"
        self._primary = primary
        self._hovered = False
        self._pressed = False
        self._active = False
        self._volume_level = 0.75
        self._muted = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)

    def setKind(self, kind: str) -> None:
        if self._kind != kind:
            self._kind = kind
            self.update()

    def setActive(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def setSpeakerState(self, volume: float, muted: bool) -> None:
        self._volume_level = volume
        self._muted = muted
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            was_pressed = self._pressed
            self._pressed = False
            self.update()
            if was_pressed and self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        scale = 0.92 if self._pressed else (1.04 if self._hovered and self._primary else 1.0)

        p.translate(cx, cy)
        p.scale(scale, scale)

        if self._primary:
            # 中央播放／暫停白色圓形主按鈕（高度還原手機通知欄）
            r = min(w, h) * 0.44
            # 柔和底影
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 65))
            p.drawEllipse(QPointF(0, 1.5), r, r)
            bg = QColor(255, 255, 255, 248 if self._hovered else 235)
            p.setBrush(bg)
            p.drawEllipse(QPointF(0, 0), r, r)
            fg = QColor(18, 18, 18)
        else:
            # 一般按鈕（上一首／下一首／右上工具鍵／喇叭）
            r = min(w, h) * 0.45
            if self._hovered or self._pressed:
                alpha = 64 if self._pressed else 42
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, alpha))
                p.drawEllipse(QPointF(0, 0), r, r)
            if self._kind == "pin" and self._active:
                fg = QColor(29, 185, 84)  # Spotify 綠表示已釘選置頂
            elif self._kind == "close" and self._hovered:
                fg = QColor(255, 130, 130)
            else:
                fg = QColor(255, 255, 255, 245 if self._hovered else 218)

        self._draw_glyph(p, fg)

    def _draw_glyph(self, p: QPainter, fg: QColor) -> None:
        p.setPen(Qt.NoPen)
        p.setBrush(fg)

        if self._kind == "play":
            # 略微右移視覺置中的播放三角形
            poly = QPolygonF([QPointF(-5.5, -8.0), QPointF(-5.5, 8.0), QPointF(8.0, 0.0)])
            p.drawPolygon(poly)

        elif self._kind == "pause":
            p.drawRoundedRect(QRectF(-6.4, -7.8, 4.4, 15.6), 1.6, 1.6)
            p.drawRoundedRect(QRectF(2.0, -7.8, 4.4, 15.6), 1.6, 1.6)

        elif self._kind == "prev":
            p.drawRoundedRect(QRectF(-8.2, -7.2, 2.5, 14.4), 1.0, 1.0)
            poly = QPolygonF([QPointF(7.2, -7.2), QPointF(7.2, 7.2), QPointF(-4.2, 0.0)])
            p.drawPolygon(poly)

        elif self._kind == "next":
            p.drawRoundedRect(QRectF(5.7, -7.2, 2.5, 14.4), 1.0, 1.0)
            poly = QPolygonF([QPointF(-7.2, -7.2), QPointF(-7.2, 7.2), QPointF(4.2, 0.0)])
            p.drawPolygon(poly)

        elif self._kind == "pin":
            # 極簡圖釘線條圖示
            pen = QPen(fg, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(fg if self._active else Qt.NoBrush)
            p.drawRoundedRect(QRectF(-3.8, -5.8, 7.6, 4.6), 1.4, 1.4)
            p.drawLine(QPointF(-4.8, 0.4), QPointF(4.8, 0.4))
            p.drawLine(QPointF(0.0, 0.4), QPointF(0.0, 6.2))

        elif self._kind == "close":
            pen = QPen(fg, 1.8, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(-4.4, -4.4), QPointF(4.4, 4.4))
            p.drawLine(QPointF(4.4, -4.4), QPointF(-4.4, 4.4))

        elif self._kind == "speaker":
            # 喇叭本體
            body = QPolygonF(
                [
                    QPointF(-7.5, -2.8),
                    QPointF(-4.0, -2.8),
                    QPointF(0.2, -6.2),
                    QPointF(0.2, 6.2),
                    QPointF(-4.0, 2.8),
                    QPointF(-7.5, 2.8),
                ]
            )
            p.drawPolygon(body)
            pen = QPen(fg, 1.5, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            if self._muted or self._volume_level <= 0.005:
                # 靜音叉叉
                p.drawLine(QPointF(2.8, -2.6), QPointF(7.4, 2.6))
                p.drawLine(QPointF(7.4, -2.6), QPointF(2.8, 2.6))
            else:
                # 聲波弧線
                p.drawArc(QRectF(-1.5, -4.2, 6.5, 8.4), -50 * 16, 100 * 16)
                if self._volume_level > 0.45:
                    p.drawArc(QRectF(-1.2, -6.6, 9.6, 13.2), -50 * 16, 100 * 16)


class VolumeSlider(QWidget):
    """自訂橫向音量拉條：點擊即跳轉、拖動流暢、懸停加粗浮現圓點。"""

    value_changed = Signal(float)  # 0.0 ~ 1.0
    drag_started = Signal()
    drag_ended = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._value = 0.75
        self._muted = False
        self._hovered = False
        self._dragging = False
        self.setFixedHeight(22)
        self.setCursor(Qt.PointingHandCursor)

    @property
    def is_dragging(self) -> bool:
        return self._dragging

    def value(self) -> float:
        return self._value

    def setValue(self, val: float) -> None:
        clamped = max(0.0, min(1.0, float(val)))
        if abs(clamped - self._value) > 0.001:
            self._value = clamped
            self.update()

    def setMuted(self, muted: bool) -> None:
        if self._muted != muted:
            self._muted = muted
            self.update()

    def _pos_to_value(self, x: float) -> float:
        pad = 7.0
        usable = max(1.0, self.width() - pad * 2)
        return max(0.0, min(1.0, (x - pad) / usable))

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self.drag_started.emit()
            new_val = self._pos_to_value(event.position().x())
            self._value = new_val
            self.value_changed.emit(new_val)
            self.update()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            new_val = self._pos_to_value(event.position().x())
            if abs(new_val - self._value) > 0.002:
                self._value = new_val
                self.value_changed.emit(new_val)
                self.update()
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self.drag_ended.emit()
            self.update()
            event.accept()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        pad = 7.0
        usable = max(1.0, self.width() - pad * 2)
        cy = self.height() / 2.0
        active_look = self._hovered or self._dragging
        track_h = 5.4 if active_look else 4.0

        # 底軌
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 72))
        p.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, usable, track_h), track_h / 2.0, track_h / 2.0)

        # 填滿條
        eff_val = 0.0 if self._muted else self._value
        fill_w = usable * eff_val
        fill_color = QColor(29, 185, 84) if self._dragging else QColor(255, 255, 255, 240)
        if fill_w > 0.5:
            p.setBrush(fill_color)
            p.drawRoundedRect(
                QRectF(pad, cy - track_h / 2.0, fill_w, track_h), track_h / 2.0, track_h / 2.0
            )

        # 圓形拖曳點（平時小巧精緻，懸停/拖曳時浮現加亮）
        knob_x = pad + fill_w
        knob_r = 6.2 if self._dragging else (5.4 if self._hovered else 4.2)
        p.setBrush(QColor(0, 0, 0, 80))
        p.drawEllipse(QPointF(knob_x, cy + 0.8), knob_r, knob_r)
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QPointF(knob_x, cy), knob_r, knob_r)


class SpotifyMiniPlayer(QWidget):
    """手機通知欄風格的桌面懸浮 Spotify 迷你播放器。"""

    def __init__(self, demo_mode: bool = False) -> None:
        super().__init__()
        self._cfg = load_config()
        self._demo_mode = demo_mode

        self._always_on_top: bool = bool(self._cfg.get("always_on_top", True))
        self._blur_background: bool = bool(self._cfg.get("blur_background", False))
        self._spotify_only: bool = bool(self._cfg.get("spotify_only", True))
        self._auto_close_with_spotify: bool = bool(self._cfg.get("auto_close_with_spotify", True))
        self._seen_spotify_alive: bool = is_spotify_running()

        self._state = TrackState()
        self._card_hovered = False
        self._drag_origin: Optional[QPoint] = None

        # 專輯封面淡入淡出相關狀態
        self._current_cover: Optional[QPixmap] = None
        self._prev_cover: Optional[QPixmap] = None
        self._dominant_color = QColor(20, 34, 26)
        self._cover_fade = 1.0
        self._last_cover_key: str = ""
        self._last_thumb_bytes: Optional[bytes] = None

        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setDuration(320)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._fade_anim.valueChanged.connect(self._on_fade_step)

        # 拖曳音量防抖計時器（避免放開滑桿瞬間被舊輪詢值拉回）
        self._volume_lock = False
        self._volume_unlock_timer = QTimer(self)
        self._volume_unlock_timer.setSingleShot(True)
        self._volume_unlock_timer.setInterval(450)
        self._volume_unlock_timer.timeout.connect(self._unlock_volume)

        self._init_window()
        self._init_controls()
        self._init_tray()
        self._restore_position()

        # 連接本機 Spotify 橋接服務
        self._bridge = SpotifyBridge(spotify_only=self._spotify_only, parent=self)
        self._bridge.state_changed.connect(self._on_state_changed)
        if not self._demo_mode:
            self._bridge.start()

        # 若已啟用「跟隨 Spotify 自動啟動」但背景監聽尚未執行，順手啟動
        if not self._demo_mode and is_autostart_enabled() and not is_watcher_running():
            launch_watcher()

        # 偵測本機 Spotify 生命週期（Spotify 關閉時自動退出／重開時從系統匣喚醒）
        self._lifecycle_timer = QTimer(self)
        self._lifecycle_timer.setInterval(2500)
        self._lifecycle_timer.timeout.connect(self._check_spotify_lifecycle)
        if not self._demo_mode:
            self._lifecycle_timer.start()

    # --- 視窗初始化 ---

    def _init_window(self) -> None:
        self.setWindowTitle("Spotify 迷你播放器")
        self.setFixedSize(CARD_WIDTH + SHADOW_MARGIN * 2, CARD_HEIGHT + SHADOW_MARGIN * 2)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self._apply_window_flags(show_after=False)

    def _apply_window_flags(self, show_after: bool = True) -> None:
        flags = Qt.FramelessWindowHint | Qt.Tool
        if self._always_on_top:
            flags |= Qt.WindowStaysOnTopHint
        pos = self.pos()
        self.setWindowFlags(flags)
        if show_after:
            self.move(pos)
            self.show()

    def _init_controls(self) -> None:
        x0 = SHADOW_MARGIN
        y0 = SHADOW_MARGIN

        # 曲名與歌手（上方區）
        title_font = QFont("Microsoft JhengHei UI", 11)
        title_font.setWeight(QFont.Bold)
        self._title_label = MarqueeLabel(title_font, QColor(255, 255, 255, 250), self)
        self._title_label.setGeometry(x0 + 30, y0 + 15, CARD_WIDTH - 96, 23)
        self._title_label.setText("等待 Spotify 播放...")

        artist_font = QFont("Microsoft JhengHei UI", 9)
        artist_font.setWeight(QFont.Medium)
        self._artist_label = MarqueeLabel(artist_font, QColor(255, 255, 255, 200), self)
        self._artist_label.setGeometry(x0 + 30, y0 + 38, CARD_WIDTH - 96, 19)
        self._artist_label.setText("請開啟本機 Spotify 客戶端")

        # 右上角微型工具按鈕（置頂／關閉，平時隱藏、移入卡片才顯現）
        self._btn_pin = VectorButton("pin", 26, primary=False, parent=self)
        self._btn_pin.move(x0 + CARD_WIDTH - 62, y0 + 12)
        self._btn_pin.setActive(self._always_on_top)
        self._btn_pin.setToolTip("永遠置頂（釘選）")
        self._btn_pin.clicked.connect(self._toggle_always_on_top)
        self._btn_pin.setVisible(False)

        self._btn_close = VectorButton("close", 26, primary=False, parent=self)
        self._btn_close.move(x0 + CARD_WIDTH - 34, y0 + 12)
        self._btn_close.setToolTip("關閉播放器（右鍵可收至系統匣）")
        self._btn_close.clicked.connect(self._quit_app)
        self._btn_close.setVisible(False)

        # 中央播放控制列（左：上一首、中：開始／暫停、右：下一首）
        center_x = x0 + CARD_WIDTH // 2
        ctrl_y = y0 + 88

        self._btn_play = VectorButton("play", 46, primary=True, parent=self)
        self._btn_play.move(center_x - 23, ctrl_y - 23)
        self._btn_play.setToolTip("播放 / 暫停")
        self._btn_play.clicked.connect(self._on_play_pause_clicked)

        self._btn_prev = VectorButton("prev", 38, primary=False, parent=self)
        self._btn_prev.move(center_x - 23 - 56, ctrl_y - 19)
        self._btn_prev.setToolTip("上一首")
        self._btn_prev.clicked.connect(self._on_prev_clicked)

        self._btn_next = VectorButton("next", 38, primary=False, parent=self)
        self._btn_next.move(center_x + 23 + 18, ctrl_y - 19)
        self._btn_next.setToolTip("下一首")
        self._btn_next.clicked.connect(self._on_next_clicked)

        # 底部橫向音量控制列（喇叭 + 橫向拉條）
        vol_y = y0 + CARD_HEIGHT - 33
        self._btn_speaker = VectorButton("speaker", 26, primary=False, parent=self)
        self._btn_speaker.move(x0 + 16, vol_y - 2)
        self._btn_speaker.setToolTip("點擊靜音 / 取消靜音")
        self._btn_speaker.clicked.connect(self._on_mute_clicked)

        self._volume_slider = VolumeSlider(self)
        self._volume_slider.setGeometry(x0 + 46, vol_y, CARD_WIDTH - 102, 22)
        self._volume_slider.setToolTip("拖曳或滾動滾輪調整 Spotify 音量")
        self._volume_slider.drag_started.connect(self._on_volume_drag_started)
        self._volume_slider.drag_ended.connect(self._on_volume_drag_ended)
        self._volume_slider.value_changed.connect(self._on_volume_changed)

    def _init_tray(self) -> None:
        # 繪製一個簡潔的 Spotify 綠圓點圖示作為系統匣圖示
        pix = QPixmap(32, 32)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(29, 185, 84))
        p.drawEllipse(2, 2, 28, 28)
        p.setBrush(QColor(18, 18, 18))
        poly = QPolygonF([QPointF(12.5, 9.5), QPointF(12.5, 22.5), QPointF(23.0, 16.0)])
        p.drawPolygon(poly)
        p.end()

        self._tray = QSystemTrayIcon(QIcon(pix), self)
        self._tray.setToolTip("Spotify 迷你播放器")
        self._tray.activated.connect(self._on_tray_activated)

        menu = QMenu()
        act_show = QAction("顯示 / 隱藏播放器", menu)
        act_show.triggered.connect(self._toggle_visibility)
        menu.addAction(act_show)

        act_reset = QAction("重設視窗位置", menu)
        act_reset.triggered.connect(self._reset_position)
        menu.addAction(act_reset)

        menu.addSeparator()
        act_quit = QAction("結束程式", menu)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_quit)

        self._tray.setContextMenu(menu)
        self._tray.show()

    def _restore_position(self) -> None:
        x = self._cfg.get("x")
        y = self._cfg.get("y")
        screen = QApplication.primaryScreen()
        geo = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        if isinstance(x, int) and isinstance(y, int):
            # 確認仍在可視範圍內，避免多螢幕拔除後跑到畫面外
            if geo.left() - 100 <= x <= geo.right() - 60 and geo.top() - 40 <= y <= geo.bottom() - 60:
                self.move(x, y)
                return
        # 預設放在右下角靠近系統通知欄的位置
        self.move(geo.right() - self.width() - 16, geo.bottom() - self.height() - 16)

    def _save_current_config(self) -> None:
        self._cfg["x"] = self.x()
        self._cfg["y"] = self.y()
        self._cfg["always_on_top"] = self._always_on_top
        self._cfg["blur_background"] = self._blur_background
        self._cfg["spotify_only"] = self._spotify_only
        self._cfg["auto_close_with_spotify"] = self._auto_close_with_spotify
        save_config(self._cfg)

    # --- 狀態更新 ---

    def _on_fade_step(self, val) -> None:
        self._cover_fade = float(val)
        self.update()

    def _on_state_changed(self, state: TrackState) -> None:
        self._state = state

        if state.connected:
            self._title_label.setText(state.title or "未命名曲目")
            self._artist_label.setText(state.artist or state.source_name)
        else:
            self._title_label.setText("等待 Spotify 播放...")
            self._artist_label.setText("請開啟本機 Spotify 客戶端")

        self._btn_play.setKind("pause" if state.is_playing else "play")

        # 音量同步（使用者正在拉動時不回寫，避免滑桿跳動）
        if not self._volume_lock and not self._volume_slider.is_dragging:
            self._volume_slider.setValue(state.volume)
            self._volume_slider.setMuted(state.muted)
            self._btn_speaker.setSpeakerState(state.volume, state.muted)

        target_label = "Spotify 獨立音量" if state.volume_target == "spotify" else "系統音量（等待 Spotify 出聲）"
        self._volume_slider.setToolTip(f"{target_label}：{int(round(state.volume * 100))}%（支援滾輪微調）")

        # 檢查專輯封面是否更新
        cover_sig = f"{state.track_key}|{len(state.thumbnail_bytes) if state.thumbnail_bytes else 0}|{self._blur_background}"
        if cover_sig != self._last_cover_key:
            self._last_cover_key = cover_sig
            self._last_thumb_bytes = state.thumbnail_bytes
            self._rebuild_cover(state.thumbnail_bytes, animate=True)

        self.update()

    def _rebuild_cover(self, thumb_bytes: Optional[bytes], animate: bool = True) -> None:
        new_pix, dominant = prepare_cover_pixmap(
            thumb_bytes, CARD_WIDTH, CARD_HEIGHT, blur=self._blur_background
        )
        self._prev_cover = self._current_cover
        self._current_cover = new_pix
        self._dominant_color = dominant
        if animate and (self._prev_cover is not None or self._current_cover is not None):
            self._fade_anim.stop()
            self._cover_fade = 0.0
            self._fade_anim.start()
        else:
            self._cover_fade = 1.0
            self.update()

    # --- 使用者控制互動 ---

    def _on_play_pause_clicked(self) -> None:
        # 樂觀切換圖示讓點擊體感零延遲
        if self._state.connected:
            self._btn_play.setKind("play" if self._state.is_playing else "pause")
        self._bridge.toggle_play_pause()

    def _on_prev_clicked(self) -> None:
        self._bridge.prev_track()

    def _on_next_clicked(self) -> None:
        self._bridge.next_track()

    def _on_mute_clicked(self) -> None:
        self._volume_lock = True
        self._volume_unlock_timer.start()
        next_muted = not self._state.muted
        self._volume_slider.setMuted(next_muted)
        self._btn_speaker.setSpeakerState(self._volume_slider.value(), next_muted)
        self._bridge.toggle_mute()
        self.update()

    def _on_volume_drag_started(self) -> None:
        self._volume_lock = True
        self._volume_unlock_timer.stop()

    def _on_volume_drag_ended(self) -> None:
        self._volume_unlock_timer.start()

    def _on_volume_changed(self, val: float) -> None:
        self._volume_lock = True
        if not self._volume_slider.is_dragging:
            self._volume_unlock_timer.start()
        self._volume_slider.setMuted(False)
        self._btn_speaker.setSpeakerState(val, False)
        self._bridge.set_volume(val)
        self.update()

    def _unlock_volume(self) -> None:
        self._volume_lock = False

    def _toggle_always_on_top(self) -> None:
        self._always_on_top = not self._always_on_top
        self._btn_pin.setActive(self._always_on_top)
        self._apply_window_flags(show_after=True)
        self._save_current_config()

    def _toggle_blur_background(self) -> None:
        self._blur_background = not self._blur_background
        self._last_cover_key = ""
        self._rebuild_cover(self._last_thumb_bytes, animate=False)
        self._save_current_config()

    def _toggle_spotify_only(self) -> None:
        self._spotify_only = not self._spotify_only
        self._bridge.set_spotify_only(self._spotify_only)
        self._save_current_config()

    def _toggle_spotify_binding(self) -> None:
        if is_autostart_enabled():
            disable_spotify_binding()
        else:
            enable_spotify_binding()

    def _toggle_auto_close_with_spotify(self) -> None:
        self._auto_close_with_spotify = not self._auto_close_with_spotify
        self._save_current_config()

    def _check_spotify_lifecycle(self) -> None:
        alive = is_spotify_running()
        if alive and not self._seen_spotify_alive:
            self._seen_spotify_alive = True
            if not self.isVisible():
                self.show()
                self.raise_()
        elif not alive and self._seen_spotify_alive:
            self._seen_spotify_alive = False
            if self._auto_close_with_spotify:
                self._quit_app()

    def _toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()

    def _reset_position(self) -> None:
        self._cfg["x"] = None
        self._cfg["y"] = None
        self._restore_position()
        self._save_current_config()
        self.show()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._toggle_visibility()

    def _quit_app(self) -> None:
        self._save_current_config()
        self._bridge.stop()
        self._tray.hide()
        QApplication.quit()

    # --- 滑鼠事件（拖動卡片、滾輪調音量、右鍵選單、移入顯示小工具鍵） ---

    def enterEvent(self, event) -> None:
        self._card_hovered = True
        self._btn_pin.setVisible(True)
        self._btn_close.setVisible(True)
        self.update()

    def leaveEvent(self, event) -> None:
        self._card_hovered = False
        self._btn_pin.setVisible(False)
        self._btn_close.setVisible(False)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_origin is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._drag_origin is not None:
            self._drag_origin = None
            self._save_current_config()
            event.accept()

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta != 0:
            step = 0.05 if delta > 0 else -0.05
            new_val = max(0.0, min(1.0, self._volume_slider.value() + step))
            self._volume_slider.setValue(new_val)
            self._on_volume_changed(new_val)
            event.accept()

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(
            """
            QMenu {
                background-color: #1e1e1e;
                color: #f2f2f2;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 8px;
                padding: 4px;
                font-family: "Microsoft JhengHei UI";
                font-size: 12px;
            }
            QMenu::item {
                padding: 6px 18px 6px 12px;
                border-radius: 5px;
            }
            QMenu::item:selected {
                background-color: rgba(29, 185, 84, 0.28);
            }
            QMenu::separator {
                height: 1px;
                background: rgba(255, 255, 255, 0.1);
                margin: 4px 8px;
            }
            """
        )

        act_top = QAction("永遠置頂", menu, checkable=True, checked=self._always_on_top)
        act_top.triggered.connect(self._toggle_always_on_top)
        menu.addAction(act_top)

        act_blur = QAction("專輯背景柔焦微霧", menu, checkable=True, checked=self._blur_background)
        act_blur.triggered.connect(self._toggle_blur_background)
        menu.addAction(act_blur)

        act_sp_only = QAction("僅鎖定本機 Spotify 客戶端", menu, checkable=True, checked=self._spotify_only)
        act_sp_only.triggered.connect(self._toggle_spotify_only)
        menu.addAction(act_sp_only)

        menu.addSeparator()

        act_bind = QAction(
            "跟隨 Spotify 自動啟動（開機生效）", menu, checkable=True, checked=is_autostart_enabled()
        )
        act_bind.triggered.connect(self._toggle_spotify_binding)
        menu.addAction(act_bind)

        act_auto_close = QAction(
            "Spotify 關閉時自動關閉播放器", menu, checkable=True, checked=self._auto_close_with_spotify
        )
        act_auto_close.triggered.connect(self._toggle_auto_close_with_spotify)
        menu.addAction(act_auto_close)

        menu.addSeparator()

        act_hide = QAction("收至系統匣", menu)
        act_hide.triggered.connect(self.hide)
        menu.addAction(act_hide)

        act_reset = QAction("重設預設位置", menu)
        act_reset.triggered.connect(self._reset_position)
        menu.addAction(act_reset)

        menu.addSeparator()

        act_quit = QAction("結束程式", menu)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_quit)

        menu.exec(event.globalPos())

    # --- 卡片視覺繪製（圓角陰影、專輯封面背景、智慧漸層遮罩、狀態點、音量百分比） ---

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        card_rect = QRectF(SHADOW_MARGIN, SHADOW_MARGIN, CARD_WIDTH, CARD_HEIGHT)

        # 1. 多層柔邊外陰影（無邊框視窗懸浮立體感）
        for i in range(6, 0, -1):
            spread = i * 2.0
            alpha = int(26 / (i * 0.72))
            shadow_rect = card_rect.adjusted(-spread * 0.55, -spread * 0.3 + 2.5, spread * 0.55, spread * 0.8 + 2.5)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, alpha))
            p.drawRoundedRect(shadow_rect, CARD_RADIUS + spread * 0.35, CARD_RADIUS + spread * 0.35)

        # 2. 裁切為圓角卡片區域
        clip = QPainterPath()
        clip.addRoundedRect(card_rect, CARD_RADIUS, CARD_RADIUS)
        p.save()
        p.setClipPath(clip)

        # 3. 基底深色背景（無封面或載入過渡時顯示）
        base_grad = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
        base_grad.setColorAt(0.0, self._dominant_color.lighter(115))
        base_grad.setColorAt(1.0, QColor(14, 16, 15))
        p.fillRect(card_rect, base_grad)

        # 4. 繪製滿版專輯封面（帶切歌平滑淡入淡出）
        if self._prev_cover is not None and self._cover_fade < 1.0:
            p.setOpacity(1.0 - self._cover_fade)
            p.drawPixmap(card_rect.topLeft(), self._prev_cover)
        if self._current_cover is not None:
            p.setOpacity(self._cover_fade)
            p.drawPixmap(card_rect.topLeft(), self._current_cover)
        p.setOpacity(1.0)

        # 5. 手機通知欄風格多層漸層遮罩（保留專輯畫面視覺，同時確保白字與按鈕超高可讀性）
        scrim = QLinearGradient(card_rect.topLeft(), card_rect.bottomLeft())
        dom = self._dominant_color
        scrim.setColorAt(0.00, QColor(dom.red(), dom.green(), dom.blue(), 118))
        scrim.setColorAt(0.36, QColor(12, 12, 14, 76))
        scrim.setColorAt(0.70, QColor(dom.red(), dom.green(), dom.blue(), 162))
        scrim.setColorAt(1.00, QColor(8, 10, 10, 214))
        p.fillRect(card_rect, scrim)

        # 左側微微加強暗角，讓曲名與歌手更凸顯
        side_scrim = QLinearGradient(card_rect.topLeft(), card_rect.topRight())
        side_scrim.setColorAt(0.0, QColor(0, 0, 0, 62))
        side_scrim.setColorAt(0.65, QColor(0, 0, 0, 8))
        side_scrim.setColorAt(1.0, QColor(0, 0, 0, 38))
        p.fillRect(card_rect, side_scrim)

        # 6. 左上角 Spotify 連線／播放狀態光點
        dot_x = card_rect.left() + 18.0
        dot_y = card_rect.top() + 27.0
        if self._state.connected and self._state.is_playing:
            glow = QRadialGradient(QPointF(dot_x, dot_y), 7.5)
            glow.setColorAt(0.0, QColor(29, 185, 84, 145))
            glow.setColorAt(1.0, QColor(29, 185, 84, 0))
            p.setBrush(glow)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(dot_x, dot_y), 7.5, 7.5)
            p.setBrush(QColor(29, 185, 84))
            p.drawEllipse(QPointF(dot_x, dot_y), 3.6, 3.6)
        elif self._state.connected:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 165))
            p.drawEllipse(QPointF(dot_x, dot_y), 3.4, 3.4)
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 85))
            p.drawEllipse(QPointF(dot_x, dot_y), 3.2, 3.2)

        # 7. 右下角音量百分比文字
        vol_pct = 0 if self._state.muted and not self._volume_slider.is_dragging else int(
            round(self._volume_slider.value() * 100)
        )
        vol_font = QFont("Segoe UI", 8)
        vol_font.setWeight(QFont.DemiBold)
        p.setFont(vol_font)
        p.setPen(QColor(255, 255, 255, 200 if (self._card_hovered or self._volume_slider.is_dragging) else 155))
        pct_rect = QRectF(card_rect.right() - 52, card_rect.bottom() - 32, 36, 20)
        p.drawText(pct_rect, Qt.AlignRight | Qt.AlignVCenter, f"{vol_pct}%")

        p.restore()

        # 8. 卡片玻璃高光細邊框
        border_pen = QPen(QColor(255, 255, 255, 58 if self._card_hovered else 38), 1.0)
        p.setPen(border_pen)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(card_rect.adjusted(0.5, 0.5, -0.5, -0.5), CARD_RADIUS, CARD_RADIUS)


def main() -> int:
    mutex = SingleInstanceMutex(PLAYER_MUTEX_NAME)
    if not mutex.acquire():
        # 已經有一個迷你播放器正在執行，不重複開啟
        return 0
    try:
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        player = SpotifyMiniPlayer()
        player.show()
        return app.exec()
    finally:
        mutex.release()


if __name__ == "__main__":
    raise SystemExit(main())
