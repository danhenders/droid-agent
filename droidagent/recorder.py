"""Records the phone's screen while the agent works, in segments (Android's recorder stops at 3 minutes)."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

SEGMENT_S = 170


class Recorder:
    def __init__(self, serial: str, out: Path, bit_rate: int = 4_000_000):
        self.serial, self.out, self.bit_rate = serial, out, bit_rate
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.segments: list[str] = []
        self.started_at: float | None = None

    def _adb(self, *args, timeout=None):
        return subprocess.run(["adb", "-s", self.serial, *args], capture_output=True, timeout=timeout)

    def _loop(self):
        n = 0
        while not self._stop.is_set():
            remote = f"/sdcard/da_seg_{n:02d}.mp4"
            self.segments.append(remote)
            self._adb("shell", "screenrecord", "--time-limit", str(SEGMENT_S), "--bit-rate", str(self.bit_rate), remote)
            n += 1

    def start(self):
        self._adb("shell", "rm -f /sdcard/da_seg_*.mp4")
        self.started_at = time.time()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        time.sleep(1.0)  # let the first frame land before the agent acts

    def stop(self) -> Path | None:
        time.sleep(1.5)  # show the final screen for a moment
        self._stop.set()
        self._adb("shell", "pkill -INT screenrecord")
        if self._thread:
            self._thread.join(timeout=15)
        time.sleep(1.0)
        local = []
        for i, remote in enumerate(self.segments):
            dst = self.out.parent / f".seg_{i:02d}.mp4"
            if self._adb("pull", remote, str(dst), timeout=120).returncode == 0 and dst.stat().st_size > 1000:
                local.append(dst)
        self._adb("shell", "rm -f /sdcard/da_seg_*.mp4")
        if not local:
            return None
        if len(local) == 1:
            local[0].rename(self.out)
        else:
            listing = self.out.parent / ".segments.txt"
            listing.write_text("".join(f"file '{p.name}'\n" for p in local))
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                            "-c", "copy", str(self.out)], check=False)
            for p in local:
                p.unlink(missing_ok=True)
            listing.unlink(missing_ok=True)
        return self.out if self.out.exists() else None
