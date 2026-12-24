"""Where the books live when this runs as a Hermes plugin.

A hosted agent's home folder can be rebuilt with the machine; Hermes' own data folder is the durable place.
"""
import os
from pathlib import Path


def hermes_database() -> Path:
    if os.environ.get("BOOKS_DB"):
        return Path(os.environ["BOOKS_DB"])
    old = Path.home() / ".headless_books" / "books.db"
    if old.exists() and os.environ.get("HERMES_HOSTING") != "nous_cloud":
        return old  # books made before this stay where they are
    try:
        from hermes_constants import get_default_hermes_root  # one set of books for every Hermes profile

        root = get_default_hermes_root()
    except ImportError:
        root = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return Path(root) / "headless_books" / "books.db"


def use_hermes_database() -> Path:
    """Points this process, and any app it starts, at that database."""
    path = hermes_database()
    os.environ["BOOKS_DB"] = str(path)
    return path
