"""Install or update the local environment for both services."""
import argparse
from pathlib import Path
import os
import subprocess
import sys
import venv

from template_core import DEFAULTS, LOCAL, ROOT, WorkspaceProfile

VENV = ROOT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", action="store_true", help="Start after installing missing dependencies")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        print("Install Python 3.11 or later. Python 3.12 is recommended.", file=sys.stderr)
        return 1
    try:
        if not LOCAL.exists():
            WorkspaceProfile.load(DEFAULTS).save(LOCAL)
        WorkspaceProfile.load(LOCAL)
        if not PYTHON.is_file():
            print("Creating a local Python environment...", flush=True)
            venv.create(VENV, with_pip=True)
        python = [str(PYTHON), "-X", "utf8"]
        ready = VENV / ".installed"
        files = [ROOT / name for name in ("requirements.txt", "staff-system/requirements-lock.txt",
                                           "contracts-system/requirements.txt")]
        signature = "\n".join(f.read_text(encoding="utf-8") for f in files)
        if not args.start or not ready.is_file() or ready.read_text(encoding="utf-8") != signature:
            subprocess.run(python + ["-m", "pip", "install", "-r", str(files[0])], cwd=ROOT, check=True)
            subprocess.run(python + ["-m", "pip", "check"], cwd=ROOT, check=True)
            ready.write_text(signature, encoding="utf-8")
        if args.start:
            return subprocess.call(python + ["workspace.py", "run"], cwd=ROOT)
        print("Setup complete. Run Start.bat or use the local environment to run workspace.py.")
        return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print("Setup failed:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
