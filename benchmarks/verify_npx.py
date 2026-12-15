"""Verify the exact npm release archive with a fresh npx cache and an offline snapshot."""
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SENSITIVE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|\.npmrc|\.git|credentials?\.json|"
    r"client_secret[^/]*\.json|token\.json|id_rsa|[^/]+\.(?:key|pem|p12|pfx))($|/)"
)
SECRET = re.compile(
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,}|"
    rb"npm_[A-Za-z0-9]{36,}|AIza[0-9A-Za-z_-]{35}|sk-[A-Za-z0-9_-]{32,})\b"
)


def check_archive(archive, package):
    expected = {p.lstrip("/") for p in package["files"]} | {"package.json", "README.md", "LICENSE"}
    if not {"godlike_seo/geo.py", "godlike_seo/dashboard.py",
            "benchmarks/read.md", "benchmarks/prompts.json"}.issubset(expected):
        raise ValueError("Missing GEO or benchmark assets in the package manifest")
    entry = package["bin"]["godlike-seo"].removeprefix("./")
    seen = set()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            path = PurePosixPath(member.name)
            name = member.name.removeprefix("package/")
            if (not member.isfile() or not member.name.startswith("package/")
                    or ".." in path.parts or "\\" in name or name in seen
                    or name not in expected or SENSITIVE.search(name)):
                raise ValueError("Unexpected or sensitive npm archive entry")
            data = tar.extractfile(member).read()
            if SECRET.search(data):
                raise ValueError(f"Possible credential in {name}. Review privately.")
            if name == entry and not data.startswith(b"#!/usr/bin/env node\n"):
                raise ValueError("The npm executable requires a Node shebang with LF endings")
            if name != "package.json" and data != (ROOT / name).read_bytes():
                raise ValueError(f"Source mismatch for {name}")
            seen.add(name)
    if seen != expected or entry not in seen:
        raise ValueError(f"Missing package entries: {sorted(expected - seen)}")
    return len(seen)


def main():
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    npm, npx = (shutil.which(exe + (".cmd" if os.name == "nt" else "")) for exe in ("npm", "npx"))
    if not npm or not npx:
        raise SystemExit("Install Node.js and npm before checking the release.")
    with tempfile.TemporaryDirectory(prefix="godlike-npx-") as directory:
        tmp = Path(directory)
        env = dict(os.environ, npm_config_cache=str(tmp / "cache"), npm_config_audit="false",
                   npm_config_fund="false", npm_config_update_notifier="false")
        env.pop("PYTHONPATH", None)
        env.pop("NODE_PATH", None)
        subprocess.run([npm, "pack", "--ignore-scripts", "--silent", "--pack-destination",
                        str(tmp)], cwd=ROOT, env=env, check=True)
        archive = tmp / f"godlike-seo-toolkit-{package['version']}.tgz"
        count = check_archive(archive, package)
        cmd = [npx, "--offline", "--yes", f"--package=./{archive.name}", "godlike-seo"]
        snapshot = [{"url": "https://shop.test/",
                     "html": "<title>Camping tents</title><h1>Camping tents</h1><p>Camp gear</p>"}]
        (tmp / "pages.json").write_text(json.dumps(snapshot), encoding="utf-8")
        for args in (["--help"], ["research", "--help"], ["dashboard", "--help"],
                     ["geo", "https://shop.test/", "--snapshot", "pages.json"]):
            result = subprocess.run(cmd + args, cwd=tmp, env=env, capture_output=True,
                                    timeout=180, check=False)
            if result.returncode or not result.stdout.strip():
                raise SystemExit(f"npx check failed for {args[0]} (exit {result.returncode})")
            if args[0] == "geo" and b"shop.test" not in result.stdout:
                raise SystemExit("The GEO check did not return the snapshot host")
        print(f"Verified {archive.name}, {count} entries and 4 isolated npx calls")


if __name__ == "__main__":
    main()
