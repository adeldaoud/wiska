import sys
import os
import math
from PyQt5.QtCore import (
    Qt, pyqtSignal, pyqtSlot, QTimer, QPropertyAnimation,
    QEasingCurve, QRectF, pyqtProperty,
)
from PyQt5.QtGui import (
    QFont, QPainter, QColor, QBrush, QPen,
    QLinearGradient, QPainterPath, QPainterPathStroker,
)
from PyQt5.QtWidgets import QApplication, QWidget, QGraphicsOpacityEffect

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

WAVE_POINTS = 70
PILL_W, PILL_H = 360, 52
WIDGET_W, WIDGET_H = 420, 180  # large canvas for transparent wave


class StatusPill(QWidget):
    closeSignal = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._glow_intensity = 0.0
        self._status = 'idle'
        self._audio_capture = None
        self._waveform = [0.0] * WAVE_POINTS
        self._phase = 0.0
        self._init_ui()
        self._init_animations()

    def set_audio_capture(self, ac):
        self._audio_capture = ac

    def _init_ui(self):
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(WIDGET_W, WIDGET_H)

    def _init_animations(self):
        self._glow_anim = QPropertyAnimation(self, b"glow_intensity")
        self._glow_anim.setDuration(1200)
        self._glow_anim.setStartValue(0.3)
        self._glow_anim.setEndValue(1.0)
        self._glow_anim.setEasingCurve(QEasingCurve.InOutSine)
        self._glow_anim.setLoopCount(-1)

        self._opacity_effect = QGraphicsOpacityEffect(self)
        self._opacity_effect.setOpacity(1.0)
        self.setGraphicsEffect(self._opacity_effect)

        self._fade_in = QPropertyAnimation(self._opacity_effect, b"opacity")
        self._fade_in.setDuration(150)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)

        self._fade_out = QPropertyAnimation(self._opacity_effect, b"opacity")
        self._fade_out.setDuration(300)
        self._fade_out.setStartValue(1.0)
        self._fade_out.setEndValue(0.0)
        self._fade_out.finished.connect(self._on_fade_out)

        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(33)
        self._wave_timer.timeout.connect(self._update_wave)

    def _on_fade_out(self):
        self.hide()
        self._wave_timer.stop()

    @pyqtProperty(float)
    def glow_intensity(self):
        return self._glow_intensity

    @glow_intensity.setter
    def glow_intensity(self, v):
        self._glow_intensity = v
        self.update()

    def _update_wave(self):
        self._phase += 0.12
        if self._audio_capture and self._status == 'recording':
            levels = self._audio_capture.waveform
            if levels:
                step = max(1, len(levels) / WAVE_POINTS)
                self._waveform = []
                for i in range(WAVE_POINTS):
                    idx = min(int(i * step), len(levels) - 1)
                    self._waveform.append(levels[idx])
                while len(self._waveform) < WAVE_POINTS:
                    self._waveform.append(0.0)
        else:
            for i in range(len(self._waveform)):
                self._waveform[i] *= 0.85
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        cx, cy = WIDGET_W / 2, WIDGET_H / 2

        # --- Compact red pill (centered) ---
        pill_rect = QRectF(cx - PILL_W / 2, cy - PILL_H / 2, PILL_W, PILL_H)

        if self._status == 'recording':
            bg = QColor('#B71C1C')
            glow_c = QColor('#FF5252')
            wave_c = QColor('#FF5252')
            wave_glow = QColor('#FF8A80')
        elif self._status == 'transcribing':
            bg = QColor('#0D47A1')
            glow_c = QColor('#42A5F5')
            wave_c = QColor('#42A5F5')
            wave_glow = QColor('#90CAF9')
        else:
            bg = QColor('#1B5E20')
            glow_c = QColor('#66BB6A')
            wave_c = QColor('#66BB6A')
            wave_glow = QColor('#A5D6A7')

        # Pill glow
        if self._glow_intensity > 0 and self._status == 'recording':
            glow_c.setAlphaF(self._glow_intensity * 0.3)
            painter.setPen(QPen(glow_c, 3))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(pill_rect.adjusted(-3, -3, 3, 3), 28, 28)

        # Pill background
        bg.setAlpha(230)
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill_rect, 26, 26)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(bg))
        painter.drawPath(pill_path)

        # Label
        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Segoe UI", 11, QFont.DemiBold))
        labels = {'recording': 'Recording', 'transcribing': 'Transcribing...', 'processing': 'AI Processing...'}
        painter.drawText(pill_rect.adjusted(20, 0, 0, 0), Qt.AlignVCenter, labels.get(self._status, ''))

        # --- Large transparent waveform (extends beyond pill) ---
        if self._status == 'recording' and self._waveform:
            wave_x_start = cx - PILL_W / 2 + 120
            wave_x_end = cx + PILL_W / 2 - 10
            wave_width = wave_x_end - wave_x_start
            max_amp = 65  # BIG wave, extends well beyond the pill

            # Draw mirrored voice envelope — directly tracks speech amplitude
            for alpha, thickness, direction in [
                (20, 12, 1),     # upper glow
                (20, 12, -1),    # lower glow
                (60, 5, 1),      # upper mid
                (60, 5, -1),     # lower mid
                (200, 2.5, 1),   # upper core
                (200, 2.5, -1),  # lower core
            ]:
                wave_path = QPainterPath()
                for i, level in enumerate(self._waveform):
                    x = wave_x_start + (i / max(1, WAVE_POINTS - 1)) * wave_width
                    amp = level * max_amp + 1  # direct amplitude, tiny base
                    y = cy + direction * amp

                    if i == 0:
                        wave_path.moveTo(x, y)
                    else:
                        prev_x = wave_x_start + ((i - 1) / max(1, WAVE_POINTS - 1)) * wave_width
                        wave_path.quadTo((prev_x + x) / 2, wave_path.currentPosition().y(), x, y)

                c = QColor(wave_c)
                c.setAlpha(alpha)
                painter.setPen(QPen(c, thickness, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(wave_path)

    def show_status(self, status):
        if status in ('idle', 'error', 'cancel'):
            self._glow_anim.stop()
            self._fade_out.start()
            return

        self._status = status

        if status == 'recording':
            self._glow_anim.start()
        else:
            self._glow_anim.stop()
            self._glow_intensity = 0.5

        self._wave_timer.start()

        screen = QApplication.primaryScreen().geometry()
        x = (screen.width() - WIDGET_W) // 2
        y = screen.height() - WIDGET_H - 30
        self.move(x, y)

        self._opacity_effect.setOpacity(0.0)
        self.show()
        self._fade_in.start()

    @pyqtSlot(str)
    def updateStatus(self, status):
        self.show_status(status)

    def closeEvent(self, event):
        self.closeSignal.emit()
        super().closeEvent(event)


StatusWindow = StatusPill


if __name__ == '__main__':
    app = QApplication(sys.argv)
    pill = StatusPill()
    pill.show_status('recording')
    QTimer.singleShot(6000, lambda: pill.show_status('transcribing'))
    QTimer.singleShot(8000, lambda: pill.show_status('idle'))
    sys.exit(app.exec_())
