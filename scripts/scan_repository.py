from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from public_content import forbidden_path, sensitive_content

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PUBLIC_PREFIXES = (
    "src/promptperp/Clients/",
    "src/promptperp/Strategies/",
)
FORBIDDEN_PUBLIC_TOKENS = (
    "bian" + "bot",
    "monday_" + "original",
    "buffered_" + "relative_momentum",
    "br" + "m-production-",
)
EXPECTED_STRATEGY_MODULES = {
    "src/promptperp/strategies/__init__.py",
    "src/promptperp/strategies/base.py",
    "src/promptperp/strategies/integration.py",
    "src/promptperp/strategies/threshold_momentum.py",
}


def tracked_files() -> tuple[str, ...]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    return tuple(item.decode("utf-8") for item in result.stdout.split(b"\0") if item)


def main() -> int:
    failures: list[tuple[str, int | None, str]] = []
    tracked = tracked_files()
    for relative in tracked:
        path = Path(relative)
        if forbidden_path(relative) or ".egg-info" in relative:
            failures.append((relative, None, "forbidden tracked artifact"))
            continue
        if relative.startswith(FORBIDDEN_PUBLIC_PREFIXES):
            failures.append((relative, None, "private compatibility path"))
            continue
        absolute = ROOT / path
        if any((ROOT / parent).is_symlink() for parent in (path, *path.parents)):
            failures.append((relative, None, "links cannot be published"))
            continue
        if not absolute.is_file():
            failures.append((relative, None, "expected a regular file"))
            continue
        try:
            content = absolute.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            failures.append((relative, None, "unreviewed binary file"))
            continue
        if "\0" in content:
            failures.append((relative, None, "unreviewed binary file"))
            continue
        for number, line in enumerate(content.splitlines(), start=1):
            if sensitive_content(line.encode("utf-8")):
                failures.append((relative, number, "credential-like material"))
            if any(token in line.lower() for token in FORBIDDEN_PUBLIC_TOKENS):
                failures.append((relative, number, "private project marker"))
    strategy_modules = {
        item
        for item in tracked
        if item.startswith("src/promptperp/strategies/") and item.endswith(".py")
    }
    if strategy_modules != EXPECTED_STRATEGY_MODULES:
        failures.append(
            (
                "src/promptperp/strategies",
                None,
                "unexpected bundled strategy module set",
            )
        )
    if failures:
        for path, line, reason in failures:
            location = path if line is None else f"{path}:{line}"
            print(f"{location}: {reason}", file=sys.stderr)
        return 1
    print(f"repository scan passed: {len(tracked)} candidate files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
