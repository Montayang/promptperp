"""Shared distribution boundaries for the source checkout and archives."""

import re
from pathlib import PurePosixPath

PRIVATE_DIRS = {
    ".local",
    ".aws",
    ".ssh",
    ".codex",
    ".venv",
    "venv",
    "credentials",
    "__pycache__",
    "data",
    "log",
    "logs",
    "outputs",
}
PRIVATE_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".log",
    ".sqlite",
    ".sqlite3",
    ".db",
    "-wal",
    "-shm",
    "-journal",
    ".jsonl",
    ".pyc",
    ".zip",
    ".tar.gz",
    ".whl",
)
KEY_HEADER = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")
ASSIGNMENT = re.compile(
    rb"""(?ix)
    \b(api[_-]?key|api[_-]?secret|email[_-]?password|smtp[_-]?password)
    ["']?\s*[:=]\s*["']?[A-Za-z0-9_+/=-]{20,}
    """
)


def forbidden_path(name: str) -> bool:
    path = PurePosixPath(name)
    if path.is_absolute() or "\\" in name or ".." in path.parts:
        return True
    for part in path.parts:
        lower = part.lower()
        if lower in PRIVATE_DIRS or lower.endswith(PRIVATE_SUFFIXES):
            return True
        if lower == ".env" or lower.startswith(".env."):
            return name != ".env.example"
    return False


def sensitive_content(data: bytes) -> bool:
    return bool(KEY_HEADER.search(data) or ASSIGNMENT.search(data))
