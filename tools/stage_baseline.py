"""Stage the runtime inputs from the exact v0.2-E release approved for v0.3."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
E_NAME = "ChemClaw_Harness_v0.2-E"
E_HASH = "6643da77fb956a1d51cbd59f303d3270db0060b6549ce0b35dc1c080abf498ae"
E_ARCHIVE = ROOT.parent / E_NAME / "release" / "final_20261203" / f"{E_NAME}.zip"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def include(name):
    return (
        name.startswith(("chem-real-to-sim/sim/", "chemclaw-cad/", "tools/", "research/"))
        or name.startswith("chem-real-to-sim/project/") and len(PurePosixPath(name).parts) == 3
        or name in {"chem-real-to-sim/data/records/RUN-0009.log",
                    "chem-real-to-sim/data/reference/hardware-run-index.json",
                    "evidence/e1/calibration-v2/audit_config.json", "RESEARCH_PROTOCOL.md",
                    "TRAJECTORY_AUDIT.md", "PROTOCOL_COMPOSITION.md", "BENCHMARK_REPORT.md"}
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path, default=E_ARCHIVE)
    arguments = parser.parse_args()
    if digest(arguments.archive) != E_HASH:
        raise SystemExit("The archive digest does not match the approved v0.2-E release")
    target = ROOT / "baseline" / "e_runtime"
    with ZipFile(arguments.archive) as archive:
        seal = archive.read(f"{E_NAME}/SHA256SUMS").decode("utf-8")
        entries = [line.split("  ", 1) for line in seal.splitlines()]
        files = {name: sha for sha, name in entries if include(name)}
        for name, sha in files.items():
            path = target.joinpath(*PurePosixPath(name).parts)
            data = archive.read(f"{E_NAME}/{name}")
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(f"Archive seal mismatch: {name}")
            if path.exists():
                if digest(path) != sha:
                    raise ValueError(f"Existing runtime asset differs from seal: {name}")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
    manifest = {"baseline": E_NAME, "archive_sha256": E_HASH,
                "archive": f"../{E_NAME}/release/final_20261203/{E_NAME}.zip",
                "prd_sha256": digest(ROOT / "PRD.md"), "runtime_files": files}
    (ROOT / "baseline" / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Verified and staged {len(files)} v0.2-E source and asset files")


if __name__ == "__main__":
    main()
