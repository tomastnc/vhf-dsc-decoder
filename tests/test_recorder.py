"""Software trigger in recorder/dsc_monitor.py (no radio needed).

Earlier versions appended the trigger chunk to the recording although the
pre-buffer already ended with it, so 0.1 s of audio was saved twice.
"""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "recorder"))
from dsc_monitor import DSCMonitorSoftTrigger  # noqa: E402

SR = 22050


def chunks(n, start, tone):
    t0 = start * SR // 10
    out = []
    rng = np.random.default_rng(start)
    for i in range(n):
        t = (t0 + i * (SR // 10) + np.arange(SR // 10)) / SR
        x = rng.normal(0, 0.001, SR // 10)
        if tone:
            x = x + 0.3 * np.sin(2 * np.pi * 1300 * t)
        out.append(x.astype(np.float32))
    return out


def test_trigger_chunk_is_recorded_once(tmp_path):
    mon = DSCMonitorSoftTrigger(output_dir=str(tmp_path))
    fed = chunks(20, 0, tone=False) + chunks(6, 20, tone=True)
    for c in fed:
        mon._process_chunk(c)
    assert mon.recording
    n = len(mon.record_buffer)
    assert all(a is b for a, b in zip(mon.record_buffer, fed[-n:]))
    assert all(a is not b for a, b in zip(mon.record_buffer, mon.record_buffer[1:]))
