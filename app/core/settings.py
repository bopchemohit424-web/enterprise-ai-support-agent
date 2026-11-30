import os
from pathlib import Path


def local_state_root() -> Path:
    state_home = (
        Path(os.environ["LOCALAPPDATA"]) if os.name == "nt"
        else Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    )
    return state_home / "enterprise-ai-support-agent"


def outside_onedrive(path: Path, label: str) -> Path:
    path = path.expanduser().resolve()
    sync_roots = [
        Path(value).resolve()
        for name, value in os.environ.items()
        if name.lower().startswith("onedrive") and value
    ]
    if any(path.is_relative_to(root) for root in sync_roots) or any(
        part.casefold().startswith("onedrive") for part in path.parts
    ):
        raise ValueError(f"Use a {label} path outside OneDrive.")
    return path


def database_path() -> Path:
    default = local_state_root() / "support.sqlite3"
    return outside_onedrive(Path(os.environ.get("SUPPORT_DB_PATH", default)), "database")
