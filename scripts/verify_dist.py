"""Check the two release archives without extracting them and write SHA256SUMS.txt."""

from __future__ import annotations

import argparse
import hashlib
import stat
import tarfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
REQUIRED = {
    "hh_agent/py.typed",
    "hh_agent/data/tech_taxonomy.json",
    "hh_agent/data/esco_ru_snapshot.csv",
    "hh_agent/__init__.py",
}


def check_names(names: list[str], prefix: str) -> None:
    if len(names) != len(set(names)):
        raise ValueError("Duplicate archive member")
    missing = {prefix + name for name in REQUIRED} - set(names)
    if missing:
        raise ValueError(f"Missing package data: {sorted(missing)}")
    for name in names:
        path = PurePosixPath(name)
        if (
            path.is_absolute() or ":" in name or "\\" in name or ".." in path.parts or str(path) != name.rstrip("/")
            or {"private", ".git", "outputs", "_site", "__pycache__", ".cache"} & set(path.parts)
            or path.name.startswith((".env", ".coverage"))
            or path.name in {"config.local.toml", "policy.local.json"}
            or path.suffix in {".db", ".sqlite", ".sqlite3", ".pyc"}
        ):
            raise ValueError(f"Unexpected package entry: {name}")


def verify_dist(directory: Path, version: str) -> str:
    stem = f"hh_agent-{version}"
    wheel = directory / f"{stem}-py3-none-any.whl"
    source = directory / f"{stem}.tar.gz"
    manifest = directory / "SHA256SUMS.txt"
    files = set(directory.iterdir())
    if files - {manifest} != {wheel, source} or any(f.is_symlink() or not f.is_file() for f in files):
        raise ValueError(f"Expected only the wheel and sdist for {version}")
    with zipfile.ZipFile(wheel) as z:
        if any(stat.S_ISLNK(item.external_attr >> 16) for item in z.infolist()):
            raise ValueError("Unexpected link in wheel")
        check_names([item.filename for item in z.infolist() if not item.is_dir()], "")
        if z.testzip() is not None:
            raise ValueError("Corrupt wheel")
    with tarfile.open(source, "r:gz") as archive:
        if any(not (member.isfile() or member.isdir()) for member in archive):
            raise ValueError("Unexpected link or device in source distribution")
        check_names([member.name for member in archive if member.isfile()], f"{stem}/src/")
    lines = []
    for package in (wheel, source):
        with package.open("rb") as stream:
            lines.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {package.name}\n")
    contents = "".join(lines)
    if manifest.exists():
        if manifest.read_bytes() != contents.encode("ascii"):
            raise ValueError("Existing manifest does not match the packages")
    else:
        manifest.write_bytes(contents.encode("ascii"))
    return contents


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--tag")
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if args.tag and args.tag != f"v{version}":
        parser.error("Release tag must match pyproject.toml")
    print(verify_dist(args.directory, version), end="")
