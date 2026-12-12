from pathlib import Path

import pytest

from copilot.llm.session_context import (
    MAX_CONTEXT_CHARS,
    SessionContext,
    SessionContextError,
)


def test_add_file_supports_utf8_bom_and_text(tmp_path: Path):
    path = tmp_path / "brief.MD"
    path.write_text("\ufeffPlan details", encoding="utf-8")
    context = SessionContext()

    context.add_file(path)
    context.add_text("A pasted note")

    assert [(item.name, item.text) for item in context.documents()] == [
        ("brief.MD", "Plan details"),
        ("pasted", "A pasted note"),
    ]
    assert context.size_chars == len("Plan detailsA pasted note")


@pytest.mark.parametrize(
    ("name", "text", "message"),
    [
        ("file.pdf", "not read", "unsupported file type"),
        ("blank", " \n", "text is empty"),
    ],
)
def test_rejects_unsupported_and_empty_context(name, text, message, tmp_path):
    context = SessionContext()
    if name.endswith(".pdf"):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        add = lambda: context.add_file(path)
    else:
        add = lambda: context.add_text(text, name=name)

    with pytest.raises(SessionContextError, match=message):
        add()
    assert context.documents() == ()


def test_unreadable_file_names_the_selected_file(tmp_path):
    path = tmp_path / "missing.txt"

    with pytest.raises(SessionContextError, match="missing.txt"):
        SessionContext().add_file(path)


def test_context_limit_rejects_new_item_without_dropping_existing():
    context = SessionContext()
    context.add_text("first")
    context.add_text("x" * (MAX_CONTEXT_CHARS - 5))

    with pytest.raises(SessionContextError, match="40000-character"):
        context.add_text("y")
    assert len(context.documents()) == 2
    assert context.size_chars == MAX_CONTEXT_CHARS


def test_clear_and_document_snapshot_are_independent():
    context = SessionContext()
    context.add_text("one")
    snapshot = context.documents()

    context.add_text("two")
    context.clear()

    assert [document.text for document in snapshot] == ["one"]
    assert context.documents() == ()
    assert context.size_chars == 0


def test_remove_updates_size_and_rejects_bad_indices():
    context = SessionContext()
    context.add_text("first")
    context.add_text("second")

    removed = context.remove(0)

    assert removed.text == "first"
    assert context.documents()[0].text == "second"
    assert context.size_chars == len("second")
    with pytest.raises(IndexError):
        context.remove(4)
