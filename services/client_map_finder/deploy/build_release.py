"""Export the two customer-map services from one Git commit."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile


PROJECT_ROOT = Path(__file__).resolve().parents[3]
SERVICE_PATHS = {
    "client_map_finder": ("app", "pyproject.toml", "deploy"),
    "crm_connector": ("app", "pyproject.toml", "deploy/crm-connector.service"),
}
REQUIRED_PATHS = (
    "services/client_map_finder/app/main.py",
    "services/client_map_finder/app/api/router.py",
    "services/client_map_finder/deploy/client-map-finder.service",
    "services/crm_connector/app/api/live_map_router.py",
    "services/crm_connector/app/application/live_map_bridge.py",
)
PRIVATE_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12", ".pfx"}


def git(repo: Path, *args: str, output=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE if output is None else output,
        stderr=subprocess.PIPE,
        check=True,
    )


def build_release(repo: Path, reference: str, output: Path) -> Path:
    commit = git(repo, "rev-parse", "--verify", "--end-of-options", reference + "^{commit}").stdout.decode().strip()
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) is None:
        raise ValueError("Git returned an invalid commit ID")
    for source in REQUIRED_PATHS:
        try:
            git(repo, "cat-file", "-e", f"{commit}:{source}")
        except subprocess.CalledProcessError as exc:
            raise ValueError(f"Commit {commit[:12]} is missing {source}") from exc

    target = output / commit
    output.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"Release already exists at {target}")

    with tempfile.TemporaryDirectory(prefix=".client-map-release-", dir=output) as tmp:
        staging = Path(tmp) / commit
        staging.mkdir()
        artifacts = {}
        for service, sources in SERVICE_PATHS.items():
            service_paths = [f"services/{service}/{source}" for source in sources]
            archive = staging / f"{service}.tar.gz"
            with archive.open("wb") as stream:
                git(repo, "archive", "--format=tar.gz", commit, "--", *service_paths, output=stream)

            with tarfile.open(archive, mode="r:gz") as tar:
                for member in tar:
                    path = PurePosixPath(member.name)
                    if (
                        path.is_absolute()
                        or ".." in path.parts
                        or not (member.isreg() or member.isdir())
                        or path.suffix.lower() in PRIVATE_SUFFIXES
                        or path.name == ".env"
                        or path.name.startswith(".env.") and path.name != ".env.example"
                    ):
                        raise ValueError(f"Unsafe release member in {service}: {member.name}")

            with archive.open("rb") as stream:
                artifacts[archive.name] = hashlib.file_digest(stream, "sha256").hexdigest()

        manifest = {"commit": commit, "sha256": artifacts}
        (staging / "release.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(build_release(PROJECT_ROOT, args.revision, args.output.resolve()))
    except subprocess.CalledProcessError as exc:
        parser.exit(1, exc.stderr.decode(errors="replace").strip() + "\n")
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, str(exc) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
