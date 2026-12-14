"""Session-only notes dialog."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from .notes_editor import NotesEditor


class ContextDialog(QDialog):
    def __init__(self, context, runtime, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Session notes")
        self.setMinimumSize(420, 400)
        self.editor = NotesEditor(context, runtime)
        footnote = QLabel(
            "Used from the next answer. Added right away, no Save needed."
        )
        footnote.setObjectName("muted")
        footnote.setWordWrap(True)
        done = QPushButton("Done")
        done.setObjectName("primaryButton")
        done.setAutoDefault(False)
        done.clicked.connect(self._done)
        layout = QVBoxLayout(self)
        layout.addWidget(self.editor)
        layout.addWidget(footnote)
        layout.addWidget(done)

    def _done(self) -> None:
        if self.editor.commit_pending():
            self.accept()

    def reject(self) -> None:
        self.editor.discard_pending()
        super().reject()

    def closeEvent(self, event) -> None:
        self.editor.discard_pending()
        super().closeEvent(event)
