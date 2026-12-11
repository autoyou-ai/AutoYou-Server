"""Deleting a note removes the attachments only it used, and nothing else."""

import base64
from pathlib import Path

import pytest

from autoyou_agents.notes_agent.notes_tool import NotesTool


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOYOU_TEST_ROOT", str(tmp_path))
    return NotesTool(str(tmp_path / "notes.db"))


def _note(tool, title):
    return int(tool.create_note(title, "Synthetic body")["note_id"])


def _attach(tool, note_id, name, **where):
    attachment = tool.save_media_attachment(name, base64.b64encode(b"synthetic " + name.encode()).decode(), "image/png", **where)
    assert tool.append_media_attachment_to_note(note_id=note_id, attachment=attachment)["success"]
    return attachment


def _rows(tool):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(tool._db_path)) as db:
        return {row[0] for row in db.execute("SELECT id FROM media_attachments")}


def test_a_deleted_notes_own_attachment_goes_with_it(tool):
    keep, gone = _note(tool, "Kept"), _note(tool, "Deleted")
    own = _attach(tool, gone, "own.png", source="phone")
    shared = _attach(tool, gone, "shared.png", source="phone")
    assert tool.append_media_attachment_to_note(note_id=keep, attachment=shared)["success"]
    chat = _attach(tool, gone, "chat.png", source="chat", session_id="synthetic-session", message_id="synthetic-message")

    assert tool.delete_note(gone)

    assert not Path(own["path"]).exists()
    assert Path(shared["path"]).is_file(), "another note still shows it"
    assert Path(chat["path"]).is_file(), "a chat message still shows it"
    assert _rows(tool) == {shared["id"], chat["id"]}


def test_a_path_outside_the_notes_media_folder_is_never_removed(tool, tmp_path):
    note = _note(tool, "Outside")
    outside = tmp_path / "elsewhere.png"
    outside.write_bytes(b"synthetic outside")
    attachment = _attach(tool, note, "inside.png", source="phone")
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(tool._db_path)) as db, db:
        db.execute("UPDATE media_attachments SET path=? WHERE id=?", (str(outside), attachment["id"]))

    assert tool.delete_note(note)
    assert outside.read_bytes() == b"synthetic outside"


def test_note_responses_never_say_where_attachments_sit_on_the_computer():
    from autoyou_agents.notes_agent.website.backend.app import normalize_note_payload
    note = {"id": 1, "title": "Synthetic", "content": "Body", "metadata": {
        "media_attachments": [{"id": 1, "filename": "photo.png", "mimetype": "image/png", "size_bytes": 3, "path": "/synthetic/server/photo.png"}],
        "native_url": "https://example.invalid"}}
    payload = normalize_note_payload(note)
    attachment = payload["metadata"]["media_attachments"][0]
    assert "path" not in attachment and attachment["filename"] == "photo.png" and attachment["id"] == 1
    assert payload["metadata"]["native_url"] == "https://example.invalid"
    assert note["metadata"]["media_attachments"][0]["path"], "the stored note keeps its paths"
