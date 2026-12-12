"""Shared dark translucent overlay styling."""

APP_STYLE = """
QWidget { color: #e8edf2; font-family: Segoe UI; }
QDialog, QMainWindow { background: #171b22; }
QFrame#card { background: rgba(31, 37, 47, 238); border: 1px solid #3b4655; border-radius: 8px; }
QLabel#muted { color: #a4afbd; }
QLabel#banner { color: #ffd37a; background: #3a3020; padding: 5px 8px; border-radius: 4px; }
QLabel#question { color: #fff1bd; background: #34301f; padding: 7px; border-radius: 5px; }
QTextBrowser, QTextEdit, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
  background: #202630; border: 1px solid #465262; border-radius: 4px; padding: 4px;
}
QPushButton { background: #354354; border: 1px solid #53667c; border-radius: 4px; padding: 5px 8px; }
QPushButton:hover { background: #43566c; }
QPushButton:disabled { color: #75808c; background: #262c34; }
QProgressBar { background: #252c35; border: 0; border-radius: 3px; height: 7px; }
QProgressBar::chunk { background: #62c79b; border-radius: 3px; }
QSizeGrip { width: 14px; height: 14px; }
"""
