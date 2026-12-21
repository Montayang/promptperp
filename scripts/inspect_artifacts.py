from __future__ import annotations

import stat
import tarfile
import zipfile
from pathlib import Path

from public_content import forbidden_path, sensitive_content

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
PRIVATE_MARKERS = (
    b"bian" + b"bot",
    b"monday_" + b"original",
    b"buffered_" + b"relative_momentum",
    b"br" + b"m-production-",
)


def inspect_member(name: str, content: bytes) -> None:
    parts = set(Path(name).parts)
    if forbidden_path(name) or parts & {"Strategies", "Clients"}:
        raise RuntimeError(f"artifact contains forbidden path: {name}")
    if sensitive_content(content):
        raise RuntimeError(f"artifact contains credential-like material: {name}")
    if any(marker in content.lower() for marker in PRIVATE_MARKERS):
        raise RuntimeError(f"artifact contains private project marker: {name}")


def main() -> None:
    artifacts = sorted(DIST.glob("*"))
    if not any(path.suffix == ".whl" for path in artifacts) or not any(
        path.name.endswith(".tar.gz") for path in artifacts
    ):
        raise RuntimeError("both wheel and source distribution are required")
    for artifact in artifacts:
        if artifact.is_symlink() or not artifact.is_file():
            raise RuntimeError("expected a regular distribution file")
        if artifact.suffix == ".whl":
            with zipfile.ZipFile(artifact) as archive:
                for info in archive.infolist():
                    if stat.S_ISLNK(info.external_attr >> 16):
                        raise RuntimeError("wheel contains a symbolic link")
                    inspect_member(info.filename, archive.read(info))
        elif artifact.name.endswith(".tar.gz"):
            with tarfile.open(artifact, "r:gz") as archive:
                for member in archive.getmembers():
                    if not member.isdir() and not member.isfile():
                        raise RuntimeError(
                            "source distribution contains a link or special file"
                        )
                    if member.isfile():
                        handle = archive.extractfile(member)
                        assert handle is not None
                        inspect_member(member.name, handle.read())
        else:
            raise RuntimeError(f"unexpected distribution artifact: {artifact.name}")
    print(f"artifact inspection passed: {len(artifacts)} files")


if __name__ == "__main__":
    main()
