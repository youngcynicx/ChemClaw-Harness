"""Restore the locally held, accepted offline runtime into a Git checkout."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_SHA256 = "79e22385fd8a9edd08ce6bf290e12f256bb112bd634df61b9c6744e420fe1cb0"
PREFIX = "ChemClaw-Harness/"
MANIFEST = "baseline/frozen_v041b.json"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def restore(archive):
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError("Archive SHA-256 does not match the accepted Agent Runtime release")

    with ZipFile(archive) as bundle:
        snapshot = json.loads(bundle.read(PREFIX + MANIFEST))["snapshot_sha256"]
        original = {}
        for member in bundle.infolist():
            name = member.filename
            if not name.startswith(PREFIX) or member.is_dir():
                raise ValueError(f"Unexpected archive entry: {name}")
            name = name.removeprefix(PREFIX)
            relative = PurePosixPath(name)
            target = ROOT.joinpath(*relative.parts)
            if (relative.is_absolute() or ".." in relative.parts
                    or not target.resolve().is_relative_to(ROOT) or target.is_symlink()
                    or name in original):
                raise ValueError(f"Invalid archive path: {name}")
            original[name] = target

        if set(snapshot) - original.keys():
            raise ValueError("The accepted archive is missing frozen files")

        pending = []
        for name, target in original.items():
            if not target.exists():
                pending.append((name, target))
            elif not target.is_file():
                raise ValueError(f"Expected a file at: {name}")
            elif name in snapshot and digest(target) != snapshot[name]:
                raise ValueError(f"Existing frozen file differs: {name}")
            elif name == MANIFEST and target.read_bytes() != bundle.read(PREFIX + MANIFEST):
                raise ValueError("Existing frozen manifest differs from the accepted release")

        for name, target in pending:
            data = bundle.read(PREFIX + name)
            if name in snapshot and sha256(data).hexdigest() != snapshot[name]:
                raise ValueError(f"Frozen file checksum differs: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            output = target.open("xb")
            try:
                with output:
                    output.write(data)
            except OSError:
                target.unlink(missing_ok=True)
                raise

    print(f"Restored {len(pending)} local files and verified {len(snapshot)} frozen files.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    try:
        restore(parser.parse_args().archive)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Asset restoration failed: {exc}\n")

