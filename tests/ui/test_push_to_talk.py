import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from copilot.events import StatusChanged, TurnCommitted
from copilot.ui.footer import HoldButton, OverlayFooter
from copilot.ui.styles import BUTTON, DANGER
from copilot.ui.styles import APP_STYLE
from copilot.ui.transcript import TurnRowWidget
from copilot.ui.viewmodel import OverlayViewModel


class Event:
    def __init__(self, button=Qt.MouseButton.LeftButton) -> None:
        self._button = button

    def button(self):
        return self._button


@pytest.fixture(scope="module", autouse=True)
def app():
    application = QApplication.instance() or QApplication([])
    yield application


def test_hold_button_does_not_end_when_pointer_slides_off():
    button = HoldButton()
    starts = []
    ends = []
    button.hold_started.connect(lambda: starts.append(True))
    button.hold_ended.connect(lambda: ends.append(True))

    button.mousePressEvent(Event())
    button.mouseMoveEvent(Event())

    assert starts == [True]
    assert ends == []
    assert button._holding
    button.mouseReleaseEvent(Event())
    assert ends == [True]
    button.show()
    button.mousePressEvent(Event())
    button.hide()
    assert ends == [True, True]


def test_mic_mode_menu_is_part_of_one_button():
    footer = OverlayFooter()
    footer.set_state(
        SimpleNamespace(
            session_state="listening",
            voice_state="idle",
            llm_enabled=True,
        )
    )

    assert footer.mic_mode_button is footer.mic_button
    assert footer.row.indexOf(footer.mic_button) >= 0
    assert footer.findChildren(HoldButton) == [footer.mic_button]


def test_hold_button_paints_rounded_bottom_idle_and_recording():
    QApplication.instance().setStyleSheet(APP_STYLE)
    footer = OverlayFooter()
    footer.set_state(
        SimpleNamespace(
            session_state="listening",
            voice_state="idle",
            llm_enabled=True,
        )
    )
    button = footer.mic_button
    footer.show()
    QApplication.processEvents()

    idle = button.grab().toImage()
    assert QColor(BUTTON) == idle.pixelColor(10, 18)
    assert idle.pixelColor(0, 35).alpha() < 255

    button.set_voice_state("recording")
    recording = button.grab().toImage()
    assert QColor(DANGER) == recording.pixelColor(10, 18)
    assert recording.pixelColor(0, 35).alpha() < 255
    assert button.height() == 36


def test_footer_reserves_space_below_microphone_button():
    footer = OverlayFooter()
    footer.resize(498, footer.sizeHint().height())
    footer.set_state(
        SimpleNamespace(
            session_state="listening",
            voice_state="idle",
            llm_enabled=True,
        )
    )
    footer.show()
    QApplication.processEvents()

    assert footer.mic_button.height() == footer.pause_button.height()
    assert footer.mic_button.height() == footer.stop_listening_button.height()
    assert footer.mic_button.geometry().bottom() < footer.rect().bottom()


def test_voice_partial_has_priority_and_notice_expires():
    model = OverlayViewModel()
    model.apply(StatusChanged("voice", "recording", ""), now=1.0)
    assert model.state.voice_state == "recording"
    model.apply(StatusChanged("voice", "transcribing", ""), now=2.0)
    assert model.state.voice_state == "transcribing"
    model.apply(StatusChanged("voice", "idle", "Nothing recognised"), now=3.0)
    assert model.state.voice_notice == "Nothing recognised"
    model.tick(now=5.1)
    assert model.state.voice_notice == ""


def test_me_row_shows_ask_action_on_hover():
    model = OverlayViewModel()
    model.apply(TurnCommitted(2, "I agree", "en", 0, 1, "voice", "ME"))
    widget = TurnRowWidget(model.turn_list.rows[0])

    assert widget.text_label.text() == "You · I agree"
    assert widget.ask_button.isHidden()
    assert not widget.action_panel.isHidden()
    widget.enterEvent(None)
    assert not widget.ask_button.isHidden()
    widget.leaveEvent(None)
    assert widget.ask_button.isHidden()


def test_mic_stays_in_first_footer_row_when_compact():
    footer = OverlayFooter()
    footer.set_state(
        SimpleNamespace(
            session_state="listening",
            voice_state="idle",
            llm_enabled=True,
        )
    )
    assert footer.row.indexOf(footer.mic_button) >= 0
    footer.set_compact(True)

    assert footer.row.indexOf(footer.mic_button) >= 0
    assert footer.compact_row.indexOf(footer.mic_button) == -1


def test_always_on_button_toggles_instead_of_holding():
    button = HoldButton()
    toggles = []
    holds = []
    button.toggle_requested.connect(lambda: toggles.append(True))
    button.hold_started.connect(lambda: holds.append(True))
    button.set_mic_mode("always", "on")
    button.mousePressEvent(Event())
    button.mouseReleaseEvent(Event())

    assert toggles == [True]
    assert holds == []
    assert button.text() == ""
    assert button.accessibleName() == "Microphone on — click to mute"
