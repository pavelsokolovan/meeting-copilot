"""Session-only reference material editor."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from ..llm.session_context import SessionContext, SessionContextError


class ContextDialog(QDialog):
    def __init__(self, context: SessionContext, runtime, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Session notes")
        self.setMinimumSize(420, 400)
        self.context = context
        self.runtime = runtime
        self.editor = QTextEdit()
        self.editor.setPlaceholderText("Paste reference text to use in answers…")
        self.items = QListWidget()
        self.counter = QLabel()
        self.message = QLabel(
            "Nothing is saved to disk; notes are cleared when the app closes or "
            "you clear the session."
        )
        self.message.setWordWrap(True)
        self.message.setObjectName("muted")
        self.add_text_button = QPushButton("Add pasted text")
        self.add_file_button = QPushButton("Add file…")
        self.remove_button = QPushButton("Remove selected")
        buttons = QHBoxLayout()
        buttons.addWidget(self.add_text_button)
        buttons.addWidget(self.add_file_button)
        buttons.addWidget(self.remove_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.editor)
        layout.addLayout(buttons)
        layout.addWidget(self.items, 1)
        layout.addWidget(self.counter)
        layout.addWidget(self.message)
        self.add_text_button.clicked.connect(self._add_text)
        self.add_file_button.clicked.connect(self._add_file)
        self.remove_button.clicked.connect(self._remove)
        self._refresh()

    def _add_text(self) -> None:
        try:
            self.context.add_text(self.editor.toPlainText())
        except SessionContextError as error:
            self.message.setText(str(error))
            return
        self.editor.clear()
        self._changed()

    def _add_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Add session reference",
            "",
            "Text files (*.txt *.md)",
        )
        if not path:
            return
        try:
            self.context.add_file(path)
        except SessionContextError as error:
            self.message.setText(str(error))
            return
        self._changed()

    def _remove(self) -> None:
        index = self.items.currentRow()
        try:
            self.context.remove(index)
        except IndexError:
            self.message.setText("Select a note to remove.")
            return
        self._changed()

    def _changed(self) -> None:
        self.runtime.set_documents(self.context.documents())
        self._refresh()

    def _refresh(self) -> None:
        self.items.clear()
        for document in self.context.documents():
            self.items.addItem(f"{document.name} ({len(document.text):,} characters)")
        self.counter.setText(
            f"{self.context.size_chars:,} / 40,000 characters used"
        )
