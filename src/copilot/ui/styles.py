"""Shared dark overlay styling and color tokens."""

WINDOW = "#181d25"
SURFACE = "#222935"
BUTTON = "#262d38"
TEXT = "#e8edf2"
MUTED = "#aeb9c7"
PRIMARY = "#7cb7ff"
PRIMARY_TEXT = "#0f1723"
OK = "#5fd9a2"
WARNING = "#edc45c"
DANGER = "#ff9b9b"

APP_STYLE = f"""
QWidget {{ color: {TEXT}; font-family: Segoe UI; }}
QDialog, QMainWindow {{ background: {WINDOW}; border-radius: 14px; }}
QScrollArea, QScrollArea > QWidget, QScrollArea#settingsScroll,
QScrollArea#settingsScroll > QWidget, QWidget#settingsBody {{
  background: {WINDOW};
}}
QLabel#status {{ font-size: 16px; font-weight: 600; }}
QLabel#statusDot {{ color: {MUTED}; }}
QLabel#statusDot[dot_status="starting"], QLabel#statusDot[dot_status="paused"],
QLabel#statusDot[dot_status="stopping"], QLabel#statusDot[dot_status="warning"] {{ color: {WARNING}; }}
QLabel#statusDot[dot_status="listening"], QLabel#statusDot[dot_status="answering"] {{ color: {OK}; }}
QLabel#statusDot[dot_status="error"] {{ color: {DANGER}; }}
QFrame#heardPanel, QListWidget#transcriptList {{
  background: {WINDOW}; border: 0;
}}
QListWidget#transcriptList {{ padding: 2px; }}
QListWidget#transcriptList::item {{ border: 0; padding: 0; }}
TurnRowWidget {{ background: transparent; border: 0; border-radius: 8px; }}
TurnRowWidget:hover {{ background: {SURFACE}; }}
TurnRowWidget[row_status="answering"] {{ background: {SURFACE}; border-left: 3px solid {PRIMARY}; }}
TurnRowWidget[speaker="ME"] {{ background: #253247; border-left: 3px solid {PRIMARY}; }}
TurnRowWidget[speaker="ME"] QLabel#turnText {{ color: {PRIMARY}; }}
TurnRowWidget[row_status="aborted"], TurnRowWidget[row_status="superseded"] {{
  color: {MUTED};
}}
QLabel#turnTime {{ color: {MUTED}; font-size: 11px; }}
QLabel#turnText {{ color: {TEXT}; }}
TurnRowWidget[row_status="aborted"] QLabel#turnText,
TurnRowWidget[row_status="superseded"] QLabel#turnText {{ color: {MUTED}; }}
QLabel#turnStatus {{ color: {MUTED}; font-size: 11px; }}
QLabel#turnStatus[answered="true"] {{
  color: {OK}; font-size: 13px; font-weight: bold;
}}
QLabel#muted {{ color: {MUTED}; font-size: 12px; }}
QFrame#banner {{ background: {SURFACE}; border-radius: 8px; }}
QLabel#bannerText {{ color: {WARNING}; padding: 7px 8px; }}
QLabel#liveTranscript {{ color: {MUTED}; font-style: italic; padding: 4px 8px; }}
QFrame#answerCard {{
  background: {SURFACE}; border: 1px solid {BUTTON}; border-radius: 8px;
}}
QLabel#answerQuestion {{ color: {PRIMARY}; font-size: 14px; }}
QFrame#answerDivider {{ background: {BUTTON}; border: 0; max-height: 1px; }}
QTextBrowser#answerBody, QTextBrowser {{
  background: {SURFACE}; border: 0; border-radius: 8px; padding: 6px;
}}
QTextEdit, QPlainTextEdit, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
  background: {SURFACE}; border: 1px solid {BUTTON}; border-radius: 8px; padding: 6px;
}}
QPushButton {{
  background: {BUTTON}; border: 0; border-radius: 8px;
  padding: 6px 10px; min-height: 36px; font-size: 14px;
}}
QPushButton:hover {{ background: {SURFACE}; }}
QPushButton:pressed {{ background: {WINDOW}; }}
QPushButton:disabled {{ color: {MUTED}; background: {WINDOW}; }}
QPushButton#primaryButton, QPushButton#askButton {{
  background: {PRIMARY}; color: {PRIMARY_TEXT}; font-weight: bold;
}}
QPushButton[recording="true"] {{ background: {DANGER}; color: {WINDOW}; font-weight: bold; }}
QPushButton[transcript_error="true"] {{ color: {DANGER}; }}
QFrame#footer QPushButton {{
  min-height: 24px; max-height: 24px; padding-top: 6px; padding-bottom: 6px;
}}
QFrame#footer QPushButton#micButton {{
  background: transparent; border: 0; border-radius: 8px;
  min-height: 36px; max-height: 36px; padding: 0;
}}
QPushButton#micButton:hover, QPushButton#micButton:pressed,
QPushButton#micButton:disabled {{ background: transparent; }}
QPushButton#iconButton {{
  background: transparent; color: {MUTED}; min-width: 28px;
  min-height: 24px; padding: 0;
}}
QPushButton#dangerButton {{ color: {DANGER}; }}
QPushButton#dangerMenuItem {{
  color: {DANGER}; background: transparent; border: 0;
  text-align: left; min-height: 36px;
}}
QPushButton#dangerMenuItem:hover {{ background: {BUTTON}; }}
QPushButton#answerAction {{
  background: transparent; color: {MUTED}; border: 0; min-height: 32px;
}}
QPushButton#answerAction:hover {{ background: {BUTTON}; }}
QComboBox#languageSelector {{
  background: {BUTTON}; min-height: 30px; padding: 2px 6px;
  font-size: 14px; border-radius: 8px;
}}
QPushButton#askButton {{
  min-width: 44px; min-height: 28px; padding: 2px 6px;
}}
QMenu {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BUTTON}; }}
QMenu::item {{ padding: 12px 32px 12px 16px; min-height: 28px; font-size: 14px; }}
QMenu::right-arrow {{ subcontrol-position: right center; right: 4px; width: 8px; height: 12px; }}
QMenu::item:selected {{ background: {BUTTON}; }}
QMenu::separator {{ height: 1px; margin: 4px 8px; background: {BUTTON}; }}
QSplitter::handle:vertical {{ height: 4px; background: {BUTTON}; }}
QProgressBar {{ background: {SURFACE}; border: 0; border-radius: 4px; height: 7px; }}
QProgressBar::chunk {{ background: {OK}; border-radius: 4px; }}
QSizeGrip {{ width: 14px; height: 14px; }}
"""
