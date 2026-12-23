"""Windows virtual-memory cap for CPU GGUF LoRA training without starving desktop apps."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import psutil


def limit_resident_memory(pid: int) -> None:
    """Apply a generous but bounded working-set soft cap via Windows Job Object."""
    avail_mb = psutil.virtual_memory().available // (1024 * 1024)
    limit_bytes = max(3072, min(7168, int(avail_mb * 0.72))) * 1024 * 1024
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1F0FFF, False, pid)
    if handle:
        try:
            kernel32.SetProcessWorkingSetSizeEx(handle, ctypes.c_size_t(512 * 1024**2), ctypes.c_size_t(limit_bytes), 0)
        finally:
            kernel32.CloseHandle(handle)
