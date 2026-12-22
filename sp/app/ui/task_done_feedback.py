"""Non-interactive confirmation when a keyboard move completes board cards."""
from PySide6.QtCore import (QEasingCurve, QPoint, QParallelAnimationGroup,
                           QPauseAnimation, QPropertyAnimation, QSequentialAnimationGroup, Qt, Signal)
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QLabel, QVBoxLayout, QWidget


class TaskDoneFeedback(QWidget):
    finished = Signal()

    def __init__(self, parent, *, count, text, pixmap=None, source_position=None):
        super().__init__(parent)
        self.setObjectName("taskDoneFeedback")
        self.setStyleSheet("QWidget#taskDoneFeedback { background: transparent; border: none; }")
        self.setGeometry(parent.rect())
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self._finished = False
        self.animations = QParallelAnimationGroup(self)
        self.notification = QFrame(self)
        self.notification.setObjectName("doneMoveNotification")
        self.notification.setStyleSheet(
            "QFrame#doneMoveNotification { background: #1b5e20; border: 2px solid #66bb6a; border-radius: 8px; }"
            "QLabel { color: #e8f5e9; border: none; background: transparent; }")
        layout = QVBoxLayout(self.notification)
        layout.setContentsMargins(14, 10, 14, 10)
        self.title = QLabel("✓ Moved to Done" if count == 1 else f"✓ {count} tasks moved to Done")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(self.title)
        detail = QLabel()
        detail.setTextFormat(Qt.PlainText)
        width = max(1, min(340, self.width() - 24))
        detail.setText(detail.fontMetrics().elidedText(text, Qt.ElideRight, max(1, width - 32)))
        layout.addWidget(detail)
        self.notification.setFixedWidth(width)
        self.notification.adjustSize()
        destination = QPoint(max(0, self.width() - width - 12), 12)
        self.notification.move(self.width() + 8, destination.y())
        effect = QGraphicsOpacityEffect(self.notification)
        self.notification.setGraphicsEffect(effect)
        effect.setOpacity(1)
        sequence = QSequentialAnimationGroup(self.animations)
        sequence.addAnimation(self._animate(self.notification, b"pos", self.notification.pos(), destination, 180))
        sequence.addAnimation(QPauseAnimation(850))
        sequence.addAnimation(self._animate(effect, b"opacity", 1.0, 0.0, 220))
        self.animations.addAnimation(sequence)
        self.ghost = None
        if pixmap is not None and not pixmap.isNull():
            self.ghost = QLabel(self)
            self.ghost.setPixmap(pixmap)
            self.ghost.adjustSize()
            self.ghost.move(source_position or QPoint(12, 12))
            ghost_effect = QGraphicsOpacityEffect(self.ghost)
            self.ghost.setGraphicsEffect(ghost_effect)
            ghost_effect.setOpacity(1)
            self.animations.addAnimation(self._animate(self.ghost, b"pos", self.ghost.pos(),
                                                      QPoint(self.width() + 8, self.ghost.y()), 320))
            self.animations.addAnimation(self._animate(ghost_effect, b"opacity", 1.0, 0.0, 320))
            self.notification.raise_()
        self.animations.finished.connect(self.finish)

    @staticmethod
    def _animate(target, property_name, start, end, duration):
        animation = QPropertyAnimation(target, property_name)
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setDuration(duration)
        animation.setEasingCurve(QEasingCurve.OutCubic)
        return animation

    def start(self):
        self.show()
        self.raise_()
        self.animations.start()

    def finish(self):
        if self._finished:
            return
        self._finished = True
        self.animations.stop()
        self.hide()
        self.finished.emit()
        self.deleteLater()
