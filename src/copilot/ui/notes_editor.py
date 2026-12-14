"""Shared session-notes editor used by the card, dialog and Settings."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..llm.session_context import SessionContextError


class NotesTextEdit(QPlainTextEdit):
    def __init__(self, editor: "NotesEditor", parent=None) -> None:
        super().__init__(parent)
        self._notes_editor = editor

    def canInsertFromMimeData(self, data) -> bool:
        if data.hasUrls():
            return True
        return super().canInsertFromMimeData(data)

    def insertFromMimeData(self, data) -> None:
        if data.hasUrls():
            self._notes_editor.add_paths(
                [url.toLocalFile() for url in data.urls() if url.isLocalFile()]
            )
            return
        super().insertFromMimeData(data)


class NotesEditor(QWidget):
    changed = Signal()

    def __init__(self, context, runtime, parent=None) -> None:
        super().__init__(parent)
        self.context = context
        self.runtime = runtime
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self._list_area = QScrollArea()
        self._list_area.setWidgetResizable(True)
        self._list_area.setObjectName("notesList")
        self._list_container = QWidget()
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(6)
        self._list_area.setWidget(self._list_container)
        root.addWidget(self._list_area)

        self.text = NotesTextEdit(self)
        self.text.setPlaceholderText(
            "Type or paste here, or drop a .txt / .md file"
        )
        self.text.setMinimumHeight(170)
        self.text.textChanged.connect(self._update_counter)
        root.addWidget(self.text)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        self.add_button = QPushButton("Add note")
        self.paste_button = QPushButton("Paste")
        self.file_button = QPushButton("Add file...")
        for button in (self.add_button, self.paste_button, self.file_button):
            button.setAutoDefault(False)
            button.setFixedHeight(36)
        actions.addWidget(self.add_button)
        actions.addWidget(self.paste_button)
        actions.addWidget(self.file_button)
        root.addLayout(actions)

        self.message = QLabel()
        self.message.setObjectName("muted")
        self.message.setWordWrap(True)
        root.addWidget(self.message)
        self.counter = QLabel()
        self.counter.setObjectName("muted")
        root.addWidget(self.counter)

        self.add_button.clicked.connect(self._add_text)
        self.paste_button.clicked.connect(self._paste)
        self.file_button.clicked.connect(self._choose_files)
        self.refresh()

    def refresh(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        documents = self.context.documents()
        for index, document in enumerate(documents):
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(12, 10, 10, 10)
            label = QLabel(self._display_name(document.name, document.text))
            label.setWordWrap(True)
            size = QLabel(f"{len(document.text):,} characters")
            size.setObjectName("muted")
            remove = QPushButton("×")
            remove.setObjectName("dangerButton")
            remove.setFixedSize(36, 36)
            remove.setAccessibleName("Remove note")
            remove.clicked.connect(lambda _checked=False, i=index: self.remove(i))
            layout.addWidget(label, 2)
            layout.addWidget(size, 1)
            layout.addWidget(remove)
            if document.name == "pasted":
                label.setText(self._display_name(document.name, document.text))
                size.setText(f"Pasted · {len(document.text):,} characters")
            self._list_layout.addWidget(row)
        self._list_area.setVisible(bool(documents))
        self._update_counter()

    @staticmethod
    def _display_name(name: str, text: str) -> str:
        if name != "pasted":
            return name
        first = text.strip().splitlines()[0] if text.strip() else ""
        return first[:30] + ("…" if len(first) > 30 else "")

    def _update_counter(self) -> None:
        pending = len(self.text.toPlainText())
        total = self.context.size_chars + pending
        self.counter.setText(f"{total:,} of 40,000 characters")

    def has_pending(self) -> bool:
        return bool(self.text.toPlainText().strip())

    def commit_pending(self) -> bool:
        if not self.has_pending():
            return True
        try:
            self.context.add_text(self.text.toPlainText())
        except SessionContextError as error:
            self.message.setText(str(error))
            return False
        self.text.clear()
        self.message.clear()
        self._changed()
        return True

    def discard_pending(self) -> None:
        self.text.clear()
        self.message.clear()

    def remove(self, index: int) -> None:
        try:
            self.context.remove(index)
        except IndexError:
            self.message.setText("That note could not be found.")
            return
        self.message.clear()
        self._changed()

    def _add_text(self) -> None:
        if not self.commit_pending():
            return
        if not self.has_pending():
            self.message.clear()

    def _paste(self) -> None:
        clipboard = QGuiApplication.clipboard()
        text = clipboard.text() if clipboard is not None else ""
        if not text.strip():
            self.message.setText("Clipboard has no text.")
            return
        try:
            self.context.add_text(text)
        except SessionContextError as error:
            self.message.setText(str(error))
            return
        self.message.clear()
        self.text.clear()
        self._changed()

    def _choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Add session notes",
            "",
            "Text files (*.txt *.md)",
        )
        self.add_paths(paths)

    def add_paths(self, paths) -> None:
        accepted = False
        rejected_messages = []
        for path in paths:
            file_path = Path(path)
            try:
                self.context.add_file(file_path)
                accepted = True
            except SessionContextError as error:
                detail = str(error)
                rejected_messages.append(detail)
        if rejected_messages:
            self.message.setText(" ".join(rejected_messages))
        else:
            self.message.clear()
        if accepted:
            self._changed()

    def _changed(self) -> None:
        try:
            self.runtime.set_documents(self.context.documents())
        except AttributeError:
            pass
        self.refresh()
        self.changed.emit()
