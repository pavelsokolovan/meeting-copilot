from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class SelectableLabel(QLabel):
    selection_changed = Signal()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.selection_changed.emit()


class TurnRowWidget(QWidget):
    ask_requested = Signal(int)
    selection_changed = Signal(str, int)
    size_hint_changed = Signal()

    def __init__(self, row, parent=None) -> None:
        super().__init__(parent)
        self.row = row
        self.clock_start = None
        self.hovered = False
        self.setObjectName("turnRow")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)

        stamp = self._clock(row)
        self.time_label = QLabel(stamp)
        self.time_label.setObjectName("turnTime")
        self.time_label.setFixedWidth(34)
        layout.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignTop)

        text_layout = QHBoxLayout()
        text_layout.setContentsMargins(0, 0, 0, 0)
        text_layout.setSpacing(4)
        self.text_label = SelectableLabel(
            f"You · {row.text}" if row.speaker == "ME" else row.text
        )
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.text_label.setObjectName("turnText")
        self.text_label.selection_changed.connect(self._on_selection_changed)
        text_layout.addWidget(self.text_label, 1, Qt.AlignmentFlag.AlignTop)
        self.status_label = QLabel(self._status_text(row.status))
        self.status_label.setObjectName("turnStatus")
        self.status_label.setAccessibleName(
            "Answered" if row.status == "answered" else self.status_label.text()
        )
        self.status_label.setToolTip(
            "Answered" if row.status == "answered" else self.status_label.text()
        )
        self.status_label.setVisible(bool(self.status_label.text()))
        text_layout.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(text_layout, 1)

        action_panel = QWidget()
        action_panel.setFixedWidth(58)
        self.action_panel = action_panel
        actions = QVBoxLayout(action_panel)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        self.ask_button = QPushButton("Ask")
        self.ask_button.setObjectName("askButton")
        self.ask_button.setAccessibleName("Ask this line")
        self.ask_button.setToolTip("Ask this line")
        self.ask_button.setFixedSize(56, 38)
        self.ask_button.clicked.connect(lambda: self.ask_requested.emit(row.turn_id))
        self.ask_button.hide()
        actions.addWidget(self.ask_button)
        layout.addWidget(action_panel, 0)
        self.update_status(row)

    @staticmethod
    def _clock(row) -> str:
        return str(row.turn_id)

    def set_clock_start(self, clock_start) -> None:
        self.clock_start = clock_start
        self._update_clock()

    def _update_clock(self) -> None:
        if self.clock_start is None:
            return
        stamp = datetime.fromtimestamp(
            self.clock_start.timestamp() + self.row.t_start,
            self.clock_start.tzinfo,
        )
        self.time_label.setText(stamp.strftime("%H:%M"))

    @staticmethod
    def _status_text(status: str) -> str:
        return {
            "answering": "answering…",
            "answered": "✔",
            "aborted": "stopped",
            "superseded": "replaced",
        }.get(status, "")

    def update_status(self, row) -> None:
        self.row = row
        text = f"You · {row.text}" if row.speaker == "ME" else row.text
        if self.text_label.text() != text:
            self.text_label.setText(text)
        self._update_clock()
        self.status_label.setText(self._status_text(row.status))
        self.status_label.setAccessibleName(
            "Answered" if row.status == "answered" else self.status_label.text()
        )
        self.status_label.setToolTip(
            "Answered" if row.status == "answered" else self.status_label.text()
        )
        self.status_label.setVisible(bool(self.status_label.text()))
        self.status_label.setProperty("answered", row.status == "answered")
        self._update_action_visibility()
        self.setProperty("row_status", row.status)
        self.setProperty("speaker", row.speaker)
        self.style().unpolish(self)
        self.style().polish(self)

    def sizeHintForWidth(self, width: int):
        layout = self.layout()
        margins = layout.contentsMargins()
        spacing = layout.spacing()
        text_width = max(
            1,
            width
            - margins.left()
            - margins.right()
            - self.time_label.width()
            - self.action_panel.width()
            - spacing * 2,
        )
        text_height = self.text_label.heightForWidth(text_width)
        if text_height < 0:
            text_height = self.text_label.sizeHint().height()
        content_height = max(
            text_height,
            self.time_label.sizeHint().height(),
            self.status_label.sizeHint().height()
            if self.status_label.isVisible()
            else 0,
            self.ask_button.height() if self.ask_button.isVisible() else 0,
        )
        return QSize(width, content_height + margins.top() + margins.bottom())

    def _update_action_visibility(self) -> None:
        self.ask_button.setVisible(
            self.hovered or bool(self.selected_text())
        )
        self.action_panel.setVisible(True)

    def selected_text(self) -> str:
        return self.text_label.selectedText().strip()

    def _on_selection_changed(self) -> None:
        self._update_action_visibility()
        self.selection_changed.emit(self.selected_text(), self.row.turn_id)
        self.size_hint_changed.emit()

    def enterEvent(self, event) -> None:
        self.hovered = True
        self._update_action_visibility()
        self.size_hint_changed.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hovered = False
        self._update_action_visibility()
        self.selection_changed.emit(self.selected_text(), self.row.turn_id)
        self.size_hint_changed.emit()
        super().leaveEvent(event)


class TranscriptList(QListWidget):
    selection_released = Signal(str, tuple)
    contextMenuRequested = Signal(object)
    hover_changed = Signal(bool)
    ask_requested = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("transcriptList")
        self.setUniformItemSizes(False)
        self.setSpacing(4)
        self.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda point: self.contextMenuRequested.emit(point)
        )
        self._widgets: dict[int, tuple[QListWidgetItem, TurnRowWidget]] = {}
        self._updating_item_size_hints = False
        self.clock_start = None
        self.verticalScrollBar().rangeChanged.connect(
            lambda *_args: self._update_item_size_hints()
        )

    def set_clock_start(self, clock_start) -> None:
        self.clock_start = clock_start
        for _, widget in self._widgets.values():
            widget.set_clock_start(clock_start)

    def update_rows(self, rows) -> None:
        existing_ids = set(self._widgets)
        wanted_ids = {row.turn_id for row in rows}
        for removed_id in existing_ids - wanted_ids:
            item, _ = self._widgets.pop(removed_id)
            row_number = self.row(item)
            if row_number >= 0:
                self.takeItem(row_number)

        for index, row in enumerate(rows):
            pair = self._widgets.get(row.turn_id)
            if pair is None:
                item = QListWidgetItem()
                widget = TurnRowWidget(row)
                widget.set_clock_start(self.clock_start)
                item.setSizeHint(widget.sizeHintForWidth(self.viewport().width()))
                self.insertItem(index, item)
                self.setItemWidget(item, widget)
                widget.ask_requested.connect(self.ask_requested)
                widget.selection_changed.connect(self._selection_changed)
                widget.size_hint_changed.connect(self._update_item_size_hints)
                self._widgets[row.turn_id] = (item, widget)
            else:
                item, widget = pair
                widget.update_status(row)
                current = self.row(item)
                if current != index:
                    taken = self.takeItem(current)
                    if taken is not None:
                        self.insertItem(index, taken)
                        self.setItemWidget(taken, widget)
        self._update_item_size_hints()

    def _update_item_size_hints(self) -> None:
        width = self.viewport().width()
        if width <= 0:
            return
        if self._updating_item_size_hints:
            return

        self._updating_item_size_hints = True
        try:
            for item, widget in self._widgets.values():
                item.setSizeHint(widget.sizeHintForWidth(width))
        finally:
            self._updating_item_size_hints = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_item_size_hints()

    def _selection_changed(self, text: str, turn_id: int) -> None:
        self.selection_released.emit(text, (turn_id,))

    def enterEvent(self, event) -> None:
        self.hover_changed.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hover_changed.emit(False)
        super().leaveEvent(event)

