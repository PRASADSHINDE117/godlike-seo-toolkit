"""Start the bundled Python code. Use an isolated dependency cache if needed."""
import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "requirements.txt"
MODULES = ("aiohttp", "bs4", "lxml", "requests", "certifi", "openpyxl", "playwright",
           "click", "rich", "flask", "jinja2")


def main():
    if sys.version_info < (3, 9):
        sys.exit("Set GODLIKE_PYTHON to a Python 3.9+ executable.")
    if all(find_spec(name) is not None for name in MODULES):
        sys.path.insert(0, str(ROOT))
        from godlike_seo.cli import main as run
        sys.argv[0] = "godlike-seo"
        return run()

    digest = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()[:16]
    cache = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    env = cache / "godlike-seo" / f"{sys.implementation.cache_tag}-{digest}"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if Path(sys.prefix).resolve() == env.resolve():
        sys.exit("Missing Python dependencies. Check the selected interpreter and requirements.txt.")
    if not (env / "ready").exists() or not python.exists():
        print("Preparing isolated Python dependencies for Godlike SEO...", file=sys.stderr)
        try:
            subprocess.run([sys.executable, "-I", "-m", "venv", str(env)], check=True, stdout=sys.stderr)
            subprocess.run([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
                            "--quiet", "-r", str(REQUIREMENTS)], check=True, stdout=sys.stderr)
            (env / "ready").touch()
        except (OSError, subprocess.CalledProcessError):
            sys.exit("Setup failed. Check Python venv, pip and package index access, or set GODLIKE_PYTHON.")
    sys.exit(subprocess.call([str(python), "-I", "-X", "utf8", __file__, *sys.argv[1:]]))


if __name__ == "__main__":
    main()
