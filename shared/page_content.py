"""Project saved Pages and their attachments into the shared content index."""

from datetime import datetime
import logging
from pathlib import Path
import sqlite3

from shared.content_library import ContentLibrary, infer_kind
from shared.media_paths import page_database_path
from shared.sqlite_connection import sqlite_connection


def _attachments(pages, tables, page):
    if "blobs" not in tables:
        return {}
    files = {}
    if "feed_attachments" in tables:
        files.update((row["id"], row) for row in pages.execute(
            "SELECT b.* FROM feed_attachments a JOIN blobs b ON b.id=a.blob_id WHERE a.item_id=?",
            (page["id"],),
        ))
    url = page["url"] or ""
    if url.lower().startswith("blob://") and url[7:] not in files:
        blob = pages.execute("SELECT * FROM blobs WHERE id=?", (url[7:],)).fetchone()
        if blob:
            files[blob["id"]] = blob
    return files


def _publish_attachment(library, index, parent, blob):
    path = Path(blob["path"] or "")
    if not blob["path"] or not path.is_file():
        return None
    legacy_id = "attachment:" + blob["id"]
    source_id = f"{legacy_id}:{parent['source_id']}"
    indexed = index.execute(
        "SELECT id FROM content WHERE source='page_agent' AND source_id=?", (source_id,),
    ).fetchone()
    adopted = False
    if not indexed:
        # Older versions indexed blob URL posts under a bare blob ID. Keep
        # existing library bookmarks, labels and notes when adding their parent.
        adopted = bool(index.execute(
            """UPDATE content SET source_id=? WHERE source='page_agent' AND source_id=?
               AND deleted=0 AND parent_id IN ('', ?)""",
            (source_id, legacy_id, parent["id"]),
        ).rowcount)
    filename = blob["filename"] or path.name
    return library.publish(
        "page_agent", source_id, filename, infer_kind(filename), path=str(path),
        parent_id=parent["id"], source_collection="Attachments", source_labels=parent["source_labels"],
        source_added_at=parent["source_added_at"], force_revision=adopted, _db=index,
    )


def _sync(library, path, item_id=None):
    seen = set()
    # Live writes commit to Pages before projecting. Lock the catalog before
    # reading Pages so a scan cannot overwrite a newer live projection.
    with library.connect() as index:
        index.execute("BEGIN IMMEDIATE")
        with sqlite_connection(path, timeout=30) as pages:
            pages.row_factory = sqlite3.Row
            pages.execute("BEGIN")
            tables = {row[0] for row in pages.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            entries = pages.execute("SELECT * FROM feed_items ORDER BY id") if item_id is None else pages.execute(
                "SELECT * FROM feed_items WHERE id=?", (item_id,),
            )
            for row in entries:
                page = dict(row)
                tags = [tag[0] for tag in pages.execute(
                    "SELECT tag FROM item_tags WHERE item_id=? ORDER BY tag", (page["id"],),
                )] if "item_tags" in tables else []
                try:
                    added_at = datetime.fromisoformat(page.get("added_at") or "").timestamp()
                except (ValueError, TypeError, OSError, OverflowError):
                    added_at = None
                parent = library.publish(
                    "page_agent", str(page["id"]), page["title"] or "Saved page", "page",
                    href="/agent/page_agent/", source_text=page.get("content") or "", source_labels=tags,
                    source_added_at=added_at, _db=index,
                )
                seen.add(parent["id"])
                for blob in _attachments(pages, tables, page).values():
                    child = _publish_attachment(library, index, parent, blob)
                    if child is not None:
                        seen.add(child["id"])
        # Generic content uploads can also name Pages as their destination.
        # Only reconcile rows whose identifiers belong to the native feed.
        scope = """source='page_agent' AND deleted=0 AND
                   ((kind='page' AND source_id NOT GLOB '*[^0-9]*') OR source_id LIKE 'attachment:%')"""
        args = ()
        if item_id is not None:
            scope += " AND parent_id=(SELECT id FROM content WHERE source='page_agent' AND source_id=?)"
            args = (str(item_id),)
        for row in index.execute("SELECT id FROM content WHERE " + scope, args).fetchall():
            if row["id"] not in seen:
                library._tombstone(index, row["id"], library.tick(index))
    return len(seen)


def scan_pages(library, *, cancelled):
    path = page_database_path()
    if not path.is_file() or cancelled():
        return 0
    return _sync(library, path)


def publish_page(path, item_id):
    """Index a committed Page write. The background scan retries failures."""
    try:
        _sync(ContentLibrary(), path, item_id)
    except Exception:
        logging.getLogger(__name__).warning("Could not index saved Page content", exc_info=True)
