"""Create a new project from a reviewed source list, never from a directory walk."""
from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from template_core import ROOT, WorkspaceProfile


class ProjectTemplate:
    """A reusable source tree. The mutable workspace.json is always regenerated."""

    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()

    def _sources(self):
        manifest = self.root / "template-files.txt"
        if manifest.is_symlink() or not manifest.is_file():
            raise ValueError("A regular template-files.txt is required.")
        names = manifest.read_text(encoding="utf-8").splitlines()
        seen = set()
        for entry in names:
            relative = Path(entry)
            invalid = (
                not entry or relative.is_absolute() or relative.drive or "\\" in entry
                or relative.as_posix() != entry or entry.casefold() in seen
                or any(p.startswith(".") or p.casefold() in {"private", "instance", "uploads",
                       "__pycache__", "backups", "workspace.json"} or ":" in p for p in relative.parts)
                or relative.suffix not in {".py", ".css", ".js", ".sql", ".html", ".bat", ".cmd", ".md"}
                and entry not in {"LICENSE", "defaults.json", "template-files.txt", "requirements.txt",
                                  "staff-system/requirements-lock.txt", "contracts-system/requirements.txt"}
            )
            if invalid:
                raise ValueError(f"Invalid source entry: {entry}")
            path = self.root / relative
            if path.resolve() != path or not path.is_file():
                raise ValueError(f"Missing source or link in source tree: {entry}")
            seen.add(entry.casefold())
            yield entry, path
        if not {"license", "defaults.json", "workspace.py", "template-files.txt"} <= seen:
            raise ValueError("Incomplete source manifest.")

    def create(self, destination, *, config=None, **overrides):
        """Without an explicit profile, ignore both the live profile and process settings."""
        settings = WorkspaceProfile.load(config or self.root / "defaults.json", **overrides)
        sources = list(self._sources())
        target = Path(destination).expanduser()
        if target.exists() or target.is_symlink():
            raise FileExistsError("Choose a new destination. Existing projects are never overwritten.")
        target = target.resolve()
        if target.suffix.lower() == ".zip":
            target.parent.mkdir(parents=True, exist_ok=True)
            with ZipFile(target, "x", compression=ZIP_DEFLATED) as bundle:
                for entry, path in sources:
                    bundle.writestr("people-template/" + entry, path.read_bytes())
                bundle.writestr("people-template/.gitignore", IGNORE)
                bundle.writestr("people-template/workspace.json", settings.to_json().encode("utf-8"))
        else:
            target.mkdir(parents=True)
            for entry, path in sources:
                output = target / entry
                output.parent.mkdir(exist_ok=True, parents=True)
                with output.open("xb") as handle:
                    handle.write(path.read_bytes())
            with (target / ".gitignore").open("x", encoding="utf-8", newline="\n") as out:
                out.write(IGNORE)
            settings.save(target / "workspace.json")
        return target


IGNORE = """# Per-copy configuration, private storage and local tools
workspace.json
private/
instance/
uploads/
backups/
.venv/
.env
.env.*
__pycache__/
*.py[cod]
*.sqlite*
*.db
*.log
*.zip
*.running
*.pem
session-secret
secret_key.txt
staff-api-token
"""
