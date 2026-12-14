from __future__ import annotations

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)


class AnswerCard(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("answerCard")
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        header = QHBoxLayout()
        self.asked_question = QLabel()
        self.asked_question.setObjectName("answerQuestion")
        self.asked_question.setWordWrap(True)
        header.addWidget(self.asked_question, 1)
        root.addLayout(header)

        self.answer = QTextBrowser()
        self.answer.setObjectName("answerBody")
        self.answer.setOpenExternalLinks(False)
        self.answer.setMinimumHeight(60)
        root.addWidget(self.answer, 1)

        divider = QFrame()
        divider.setObjectName("answerDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(divider)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        self.shorter_button = QPushButton("Shorter")
        self.longer_button = QPushButton("Longer")
        self.retry_button = QPushButton("Retry")
        self.stop_answer_button = QPushButton("■ Stop answer")
        self.stop_answer_button.setObjectName("dangerButton")
        self.copy_button = QPushButton("Copy")
        for button in (
            self.shorter_button,
            self.longer_button,
            self.retry_button,
            self.copy_button,
        ):
            button.setObjectName("answerAction")
        actions.addWidget(self.shorter_button)
        actions.addWidget(self.longer_button)
        actions.addWidget(self.retry_button)
        actions.addWidget(self.stop_answer_button)
        actions.addStretch(1)
        actions.addWidget(self.copy_button)
        root.addLayout(actions)

    def set_state(self, state) -> None:
        asked = f'"{state.question}"' if state.question else ""
        self.asked_question.setText(asked)
        self.asked_question.setToolTip(
            f"{state.question}\nReason: {state.question_reason}"
            if state.question
            else ""
        )
        text = state.answer
        if not text:
            text = "Answers appear here. Point at a line and press Ask."
            self.answer.setPlaceholderText(text)
            self.answer.clear()
        elif self.answer.toPlainText() != text:
            self.answer.setPlainText(text)
            self.answer.moveCursor(QTextCursor.MoveOperation.End)
            self.answer.ensureCursorVisible()
        active = state.answer_active
        self.stop_answer_button.setVisible(active)
        self.retry_button.setVisible(not active)
        self.shorter_button.setEnabled(not active and state.llm_enabled)
        self.longer_button.setEnabled(not active and state.llm_enabled)
        self.retry_button.setEnabled(not active and state.llm_enabled and state.selected_question_id is not None)
        self.copy_button.setEnabled(bool(state.answer))
        self.setToolTip(state.timing_text)

