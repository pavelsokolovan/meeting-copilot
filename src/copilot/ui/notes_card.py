"""First-launch session notes card."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from .notes_editor import NotesEditor


class NotesCard(QWidget):
    def __init__(self, context, runtime, parent=None) -> None:
        super().__init__(parent)
        self.editor = NotesEditor(context, runtime)
        title = QLabel("What should Claude know?")
        title.setStyleSheet("font-size: 24px; font-weight: bold;")
        title.setWordWrap(True)
        hint = QLabel(
            "Your CV, product facts, prices or the agenda. "
            "Answers will use them."
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        footnote = QLabel(
            "Optional. Sent to Anthropic with your questions. "
            "Not saved to disk."
        )
        footnote.setObjectName("muted")
        footnote.setWordWrap(True)
        self.action = QPushButton()
        self.action.setAutoDefault(False)
        self.action.setFixedHeight(52)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        root.addWidget(title)
        root.addWidget(hint)
        root.addWidget(self.editor, 1)
        root.addWidget(footnote)
        root.addWidget(self.action)
        self.editor.text.textChanged.connect(self.refresh_action)
        self.editor.changed.connect(self.refresh_action)
        self.refresh_action()

    def refresh_action(self) -> None:
        pending = self.editor.has_pending()
        count = len(self.editor.context.documents())
        if pending:
            self.action.setText("Done")
            self.action.setObjectName("primaryButton")
        elif count:
            suffix = "note" if count == 1 else "notes"
            self.action.setText(f"Done, {count} {suffix} added")
            self.action.setObjectName("primaryButton")
        else:
            self.action.setText("Skip, continue without notes")
            self.action.setObjectName("")
