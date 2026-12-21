"""Use only synthetic files in a temporary source tree."""

from pathlib import Path

import pytest


@pytest.fixture
def checks(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import inspect_artifacts
    import scan_repository

    return scan_repository, inspect_artifacts


@pytest.mark.parametrize(
    "name",
    [
        ".local/note.txt",
        "other/.env.dev",
        "src/credentials/config",
        "other/.env",
        "state/a.db-wal",
        "tmp/events.jsonl",
        "snapshot.sqlite",
        "backup.tar.gz",
        "keys/identity.p12",
        "../outside",
        "/absolute",
    ],
)
def test_repository_and_archive_share_forbidden_paths(checks, name):
    scan, inspect = checks
    assert scan.forbidden_path(name)
    assert not scan.forbidden_path(".env.example")
    with pytest.raises(RuntimeError, match="forbidden path"):
        inspect.inspect_member(name, b"synthetic")


def test_scanner_rejects_links_and_binary_even_when_tracked(
    checks, tmp_path, monkeypatch, capsys
):
    scan, _ = checks
    (tmp_path / "link").symlink_to(tmp_path / "absent")
    (tmp_path / "binary").write_bytes(b"\xff\x00")
    monkeypatch.setattr(scan, "ROOT", tmp_path)
    monkeypatch.setattr(scan, "EXPECTED_STRATEGY_MODULES", set())
    monkeypatch.setattr(scan, "tracked_files", lambda: ("link", "binary"))
    assert scan.main() == 1
    error = capsys.readouterr().err
    assert "links" in error and "binary" in error


def test_scanners_reject_synthetic_unquoted_and_json_secrets(checks):
    scan, inspect = checks
    for data in (
        b"API_KEY=" + b"X" * 24,
        b'{"apiSecret":"' + b"X" * 24 + b'"}',
        b"-----BEGIN RSA " + b"PRIVATE KEY-----",
    ):
        assert scan.sensitive_content(data)
        with pytest.raises(RuntimeError, match="credential-like"):
            inspect.inspect_member("sample.txt", data)
