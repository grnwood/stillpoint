"""Shared native-crash logging for StillPoint GUI processes."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile


_FAULTHANDLER_FILE = None


def latest_faulthandler_report(content: str) -> str:
    """Keep the latest crash header and faulting-thread stack in issue reports."""
    offset = content.rfind("Fatal Python error:")
    report = content[offset:] if offset >= 0 else content
    if len(report) > 64000:
        report = report[:32000] + "\n[Crash report truncated]\n" + report[-32000:]
    return report.strip()


def arm_startup_timeout(seconds=20):
    """Capture Python frames if a packaging startup check freezes in native code."""
    if _FAULTHANDLER_FILE is not None:
        import faulthandler
        faulthandler.dump_traceback_later(seconds, file=_FAULTHANDLER_FILE)


def enable_faulthandler_log() -> Path | None:
    """Append fatal Python/native crash traces to StillPoint's shared log."""
    global _FAULTHANDLER_FILE
    if _FAULTHANDLER_FILE is not None:
        return Path(os.environ["STILLPOINT_FAULTHANDLER_LOG"])
    if os.getenv("SP_DISABLE_FAULTHANDLER", "0") not in ("0", "false", "False", ""):
        return None
    try:
        import faulthandler

        log_path = Path(
            os.getenv("STILLPOINT_FAULTHANDLER_LOG")
            or (Path(tempfile.gettempdir()) / "stillpoint-faulthandler.log")
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _FAULTHANDLER_FILE = open(log_path, "a", buffering=1)
        faulthandler.enable(_FAULTHANDLER_FILE)
        os.environ["STILLPOINT_FAULTHANDLER_LOG"] = str(log_path)
        return log_path
    except Exception:
        return None
