"""Synthetic media for video tests (generated with ffmpeg lavfi; nothing is committed).

- cfr.mp4: 4 s, 30 fps, 320x180 with sine audio. Mean luma rises with the frame number and the chroma
  changes at frame 60, giving one hard cut at 2.000 s.
- vfr.mp4: 90 frames, no audio; frames 0-29 at 30 fps, then 10 fps (t = 1 + (N-30)/10 s).
  Mean luma rises with N.
- asym.mp4 / rot.mp4: asymmetric test pattern, and the same stream with a 90 degree display matrix.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from andaaz.runtime import LocalStore, RunContext

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="session")
def synth(tmp_path_factory) -> dict[str, Path]:
    d = tmp_path_factory.mktemp("synth")
    cfr, vfr, asym, rot = d / "cfr.mp4", d / "vfr.mp4", d / "asym.mp4", d / "rot.mp4"
    _ff("-f", "lavfi", "-i",
        "nullsrc=s=320x180:r=30:d=4,format=yuv420p,"
        "geq=lum='clip(X*0.5+N*1.5,0,255)':cb='if(lt(N,60),80,200)':cr='if(lt(N,60),200,60)'",
        "-f", "lavfi", "-i", "sine=f=440:d=4", "-c:v", "libx264", "-g", "30", "-bf", "2",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(cfr))
    _ff("-f", "lavfi", "-i",
        "nullsrc=s=320x180:r=30:d=3,format=yuv420p,geq=lum='clip(X*0.5+N*1.2,0,255)':cb=128:cr=128",
        "-vf", "setpts='if(lt(N,30),N/30,1+(N-30)/10)/TB'", "-fps_mode", "passthrough",
        "-c:v", "libx264", "-g", "15", "-bf", "0", "-an", str(vfr))
    _ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-an", str(asym))
    _ff("-display_rotation", "90", "-i", str(asym), "-c", "copy", str(rot))
    return {"cfr": cfr, "vfr": vfr, "asym": asym, "rot": rot}


@pytest.fixture
def make_ctx(tmp_path):
    def _make(recording_id: str = "synth-01", model=None) -> RunContext:
        return RunContext(recording_id, "t1", LocalStore(tmp_path / "store"), model=model, offline=True)
    return _make


def vfr_time_ms(n: int) -> float:
    return n * 1000 / 30 if n < 30 else 1000 + (n - 30) * 100
