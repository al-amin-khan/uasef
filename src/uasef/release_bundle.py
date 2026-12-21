"""Package explicitly named Git blobs after a clean application check."""
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from . import verification


def validate(root, output, files):
    target = Path(output).absolute()
    if target.resolve().is_relative_to(Path(root).resolve()) or target.suffix.lower() != ".zip":
        raise ValueError("Choose a new .zip outside the project")
    if target.exists() or target.is_symlink() or not target.parent.is_dir():
        raise ValueError("Bundle destination must be a new file in an existing directory")
    validate_files(files)
    return target


def validate_files(files):
    if not files or not all(isinstance(name, str) for name in files) or len({name.casefold() for name in files}) != len(files):
        raise ValueError("List distinct release files with --include")
    for name in files:
        parts = name.split("/")
        if (not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) and not part.endswith(".")
                    for part in parts)
                or any(part.lower() in {"data", "node_modules", "test-results"} or
                       re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[0-9]|lpt[0-9])", part.split(".")[0])
                       for part in parts)
                or name.lower().endswith((".sqlite", ".sqlite3", ".db", ".pem", ".key"))):
            raise ValueError(f"Unsupported bundle path: {name}")


def build(root, target, files, commit):
    def git(*args):
        process = subprocess.run(["git", "--literal-pathspecs", *args], cwd=root,
                                 capture_output=True, timeout=60)
        if process.returncode:
            raise ValueError("Unable to read committed release files")
        return process.stdout

    entries = git("ls-tree", "-z", commit, "--", *files).split(b"\0")
    blobs = {}
    for entry in filter(None, entries):
        meta, name = entry.decode("utf-8").split("\t", 1)
        mode, kind, oid = meta.split()
        if mode not in ("100644", "100755") or kind != "blob":
            raise ValueError("Only regular tracked files may be packaged")
        blobs[name] = (mode, oid)
    if set(blobs) != set(files):
        raise ValueError("One or more release files are missing from the checked commit")
    with tempfile.TemporaryFile() as stream:
        with zipfile.ZipFile(stream, "w") as archive:
            archive.comment = commit.encode("ascii")
            for name, (mode, oid) in sorted(blobs.items()):
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = int(mode, 8) << 16
                archive.writestr(info, git("cat-file", "blob", oid), compress_type=zipfile.ZIP_DEFLATED)
        size = stream.tell()
        stream.seek(0)
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
        if not verification.current_revision(root, commit):
            raise ValueError("Repository changed during packaging")
        stream.seek(0)
        with target.open("xb") as dest:
            shutil.copyfileobj(stream, dest)
    return {"sha256": digest.hexdigest(), "bytes": size, "files": sorted(blobs)}
