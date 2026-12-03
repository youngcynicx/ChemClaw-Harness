"""Seal a portable development checkpoint and a consistent run database backup."""

import argparse
from hashlib import file_digest
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRECTORIES = ("baseline", "cad", "chemclaw_v03", "configs", "tests", "tools", "web")
EVIDENCE_DIRECTORIES = ("baseline", "integration-mini-a", "integration-mini-b", "integration-mini-c", "layout", "skills",
                        "workbench-api-smoke", "workbench-api-final", "reliability-faults", "reliability-faults-verified",
                        "release-verification")
COMPRESSED_ARTIFACTS = {".gz", ".mp4", ".png"}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def included(path):
    relative = path.relative_to(ROOT)
    return (path.is_file() and not path.is_symlink() and not any(part.startswith(".") or part == "__pycache__"
                                                               for part in relative.parts)
            and path.suffix not in {".pyc", ".part"} and not path.name.endswith(("-wal", "-shm")))


def sqlite_backup(path, backup, only_run=None):
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as source, sqlite3.connect(backup) as target:
        source.backup(target)
        if only_run:
            if not target.execute("SELECT 1 FROM runs WHERE run_id=?", (only_run,)).fetchone():
                raise ValueError(f"Archived run not found: {only_run}")
            target.execute("DELETE FROM events WHERE run_id<>?", (only_run,))
            target.execute("DELETE FROM intents WHERE run_id<>?", (only_run,))
            target.execute("DELETE FROM runs WHERE run_id<>?", (only_run,))
            target.execute("DELETE FROM commands")
            target.commit()
            target.execute("VACUUM")
        if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"Invalid database backup: {path}")


def collect(output, with_full=False, source_only=False, full_run=None):
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    paths = set(path for path in ROOT.iterdir() if included(path))
    for name in SOURCE_DIRECTORIES:
        paths.update(path for path in (ROOT / name).rglob("*") if included(path))
    if not source_only:
        selected = EVIDENCE_DIRECTORIES + (("integration-full",) if with_full else ())
        if full_run:
            selected = tuple(name for name in selected if not name.startswith("integration-mini-"))
        for name in selected:
            paths.update(path for path in (ROOT / "evidence" / name).rglob("*") if included(path))
        paths.update(path for path in (ROOT / "evidence").iterdir() if included(path))
    full_root = ROOT / "evidence" / "integration-full"
    if full_run:
        if not re.fullmatch("ZIF8-[A-Z0-9]+", full_run):
            raise ValueError("Expected the exact ID of a completed full campaign")
        selected = full_root / "runs" / full_run
        if not (selected / "video" / "video_index.json").is_file():
            raise ValueError("The selected campaign requires its verified complete recording")
        paths.update(path for path in selected.rglob("*") if included(path))
        for name in ("campaign.sqlite3", "default-execution-verification.json"):
            path = full_root / name
            if included(path):
                paths.add(path)
    names = {}
    with TemporaryDirectory(prefix="chemclaw-pack-", dir=output.parent) as scratch:
        temp = Path(scratch)
        staging = temp / output.name
        with ZipFile(staging, "x", compression=ZIP_DEFLATED, compresslevel=4) as bundle:
            for i, path in enumerate(sorted(paths)):
                relative = path.relative_to(ROOT).as_posix()
                name = f"{ROOT.name}/{relative}"
                actual = path
                if path.name == "campaign.sqlite3":
                    actual = temp / f"database-{i}.sqlite3"
                    sqlite_backup(path, actual, full_run if path.parent == full_root else None)
                names[name] = digest(actual)
                compression = ZIP_STORED if path.suffix in COMPRESSED_ARTIFACTS else ZIP_DEFLATED
                bundle.write(actual, name, compress_type=compression)
            manifest = "".join(f"{result}  {name.removeprefix(ROOT.name + '/')}\n" for name, result in names.items())
            bundle.writestr(f"{ROOT.name}/SHA256SUMS", manifest)
        with ZipFile(staging) as bundle:
            if len(bundle.namelist()) != len(names) + 1:
                raise ValueError("Duplicate or missing archive members")
            for name, known in names.items():
                with bundle.open(name) as item:
                    if file_digest(item, "sha256").hexdigest() != known:
                        raise ValueError(f"Changed file while packaging: {name}")
        staging.rename(output)
    (output.parent / (output.name + ".sha256")).write_text(f"{digest(output)}  {output.name}\n", encoding="ascii")
    print(f"{len(names)} verified files, {output.stat().st_size} bytes")
    print(f"CHECKPOINT={output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--with-full", action="store_true", help="Include the completed full campaign matrix evidence")
    scope.add_argument("--source-only", action="store_true", help="Include runtime, models, CAD, documentation and tests")
    scope.add_argument("--full-run", help="Include one finished full protocol with videos and its own SQLite state")
    args = parser.parse_args()
    collect(args.out, args.with_full, args.source_only, args.full_run)
