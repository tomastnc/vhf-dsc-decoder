"""Remove an audio block that was saved twice in a row.

Earlier versions of recorder/dsc_monitor.py put the trigger chunk both in the
pre-buffer and in the recording, so 0.1 s of audio (120 bits = 12 symbols) is
repeated bit-identically in the middle of the call and everything after it is
shifted. Real received noise never repeats bit-identically, so a match is
always a recording artefact. Harmless on recordings without the repeat.
"""

import numpy as np

# Trigger chunk size in samples: 2205 (0.1 s at 22 050 Hz), 2048 (older recorder)
BLOCK_SIZES = (2205, 2048)


def drop_repeated_block(samples: np.ndarray) -> np.ndarray:
    """Return the audio without the first bit-identical repeat (if any)."""
    for size in BLOCK_SIZES:
        if len(samples) < 2 * size:
            continue
        same = (samples[size:] == samples[:-size]).astype(np.int8)
        edges = np.diff(np.concatenate([[0], same, [0]]))
        for start, end in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
            # Constant audio (digital silence) is "equal" without being a repeat
            run = samples[start:end]
            if end - start >= size and run.max() != run.min():  # (ptp overflows int16)
                return np.concatenate([samples[:start + size], samples[start + 2 * size:]])
    return samples
