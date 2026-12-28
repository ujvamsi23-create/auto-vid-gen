"""Subprocess helpers that keep background CLI tools hidden on Windows."""

from __future__ import annotations

import os
import subprocess
from typing import Any


def hidden_subprocess_kwargs(extra_flags: int = 0) -> dict[str, Any]:
    """Return Windows subprocess kwargs that suppress child console windows."""
    if os.name != "nt":
        return {"creationflags": extra_flags} if extra_flags else {}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | extra_flags
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
    startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    return {"creationflags": flags, "startupinfo": startupinfo}
