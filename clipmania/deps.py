"""External dependency checker for ffmpeg, ffprobe, streamlink, and yt-dlp."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

console = Console()


@dataclass
class DepInfo:
    """Information about an external dependency."""

    name: str
    path: str | None
    version: str | None
    required: bool


def _get_version(cmd: str) -> str | None:
    """Run ``<cmd> --version`` and return the first line of output."""
    try:
        result = subprocess.run(
            [cmd, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        first_line = (result.stdout or result.stderr or "").strip().splitlines()[0]
        return first_line
    except (FileNotFoundError, subprocess.TimeoutExpired, IndexError):
        return None


def ensure_interpreter_scripts_on_path() -> None:
    """Put the running interpreter's script dir (e.g. ``.venv/Scripts``) on PATH.

    yt-dlp and streamlink are usually pip-installed into the same environment as
    clipmania. Without this, running ``.venv/Scripts/python -m clipmania`` from a
    shell that hasn't activated the venv can't find them.
    """
    exe_dir = Path(sys.executable).resolve().parent
    candidates = [exe_dir / "Scripts", exe_dir / "bin", exe_dir]
    # venv launchers: sys.executable may be the base python; sys.prefix is the venv.
    prefix = Path(sys.prefix)
    candidates += [prefix / "Scripts", prefix / "bin"]
    current = os.environ.get("PATH", "").split(os.pathsep)
    norm = {os.path.normcase(os.path.abspath(p)) for p in current if p}
    extra = []
    for d in candidates:
        key = os.path.normcase(str(d))
        if d.is_dir() and key not in norm and str(d) not in extra:
            extra.append(str(d))
            norm.add(key)
    if extra:
        os.environ["PATH"] = os.pathsep.join(extra + current)


def check_dependency(name: str, required: bool = True) -> DepInfo:
    """Check whether *name* is available on ``PATH``."""
    path = shutil.which(name)
    version = _get_version(name) if path else None
    return DepInfo(name=name, path=path, version=version, required=required)


# All four tools — streamlink is only strictly required for live capture.
_DEPS = [
    ("ffmpeg", True),
    ("ffprobe", True),
    ("yt-dlp", True),
    ("streamlink", False),  # only needed for live buffer
]


def check_all_dependencies(verbose: bool = False) -> list[DepInfo]:
    """Verify required dependencies and optionally print a status table.

    Raises :class:`click.ClickException` if any required dependency is missing.
    """
    results: list[DepInfo] = []
    missing: list[str] = []

    for name, required in _DEPS:
        info = check_dependency(name, required=required)
        results.append(info)
        if required and info.path is None:
            missing.append(name)

    if verbose:
        table = Table(title="Dependency Check", show_lines=True)
        table.add_column("Tool", style="bold")
        table.add_column("Status")
        table.add_column("Path")
        table.add_column("Version")

        for dep in results:
            status = "[green]✓ Found[/]" if dep.path else (
                "[red]✗ MISSING[/]" if dep.required else "[yellow]⚠ Not found (optional)[/]"
            )
            table.add_row(
                dep.name,
                status,
                dep.path or "—",
                dep.version or "—",
            )
        console.print(table)

    if missing:
        names = ", ".join(missing)
        raise click.ClickException(
            f"Required dependencies not found: {names}\n"
            "Install them and ensure they are on your PATH.\n"
            "  • FFmpeg: https://ffmpeg.org/download.html\n"
            "  • yt-dlp: pip install yt-dlp\n"
            "  • Streamlink: pip install streamlink"
        )

    return results
