"""One SQLite connection per unit of work, closed when the work ends."""
from contextlib import contextmanager
import sqlite3
from typing import Any, Iterator


@contextmanager
def sqlite_connection(database: Any, *args: Any, **kwargs: Any) -> Iterator[sqlite3.Connection]:
    """Commit on success or roll back on error, like ``with sqlite3.connect()``, then close.

    ``with sqlite3.connect(...)`` only ends the transaction: the file stays open
    until garbage collection, and a busy server ran out of file descriptors.
    ``sqlite3.connect`` is looked up on each call so the secure storage adapter,
    which replaces it in Maximus mode, still applies; its connections close on
    exit already, and a second close does nothing.
    """
    connection = sqlite3.connect(database, *args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()
