from __future__ import annotations

import os


def set_below_normal_priority(enabled: bool = True) -> bool:
    """Set a Windows process priority class; returns False outside Windows."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        handle = ctypes.windll.kernel32.GetCurrentProcess()
        priority = 0x00004000 if enabled else 0x00000020  # BELOW_NORMAL vs NORMAL
        return bool(ctypes.windll.kernel32.SetPriorityClass(handle, priority))
    except Exception:
        return False
