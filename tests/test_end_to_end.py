"""End-to-end: synthetic burst (examples/generate_test_signal.py) -> WAV ->
python -m dsc_decoder. All MMSIs are fictional.

Covers three failure modes found on real recordings:
- the recording starts mid-bit (bit windows must not be fixed from sample 0),
- the recorder saved one 0.1 s chunk twice (everything after it shifted),
- parity errors in the DX track (the RX echo must carry the call).
"""

import importlib.util
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from dsc_decoder.audio.repeated_block import drop_repeated_block

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "generate_test_signal", REPO / "examples" / "generate_test_signal.py")
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

SR = 22050
ADDRESS, SELF_ID = "123456789", "987654321"
DOTS = 200


def on_air():
    info = gen.build_info_symbols(120, ADDRESS, 108, SELF_ID, 118, 126, gen.SYMBOL_RQ)
    return gen.interleave_on_air(120, info)


def audio(corrupt_positions=(), lead_samples=11025):
    bits = np.concatenate([np.tile(np.array([1, 0], dtype=np.int8), DOTS // 2),
                           gen.symbols_to_bits(on_air())])
    for pos in corrupt_positions:          # one flipped bit = parity error
        bits[DOTS + 10 * pos + 2] ^= 1
    burst = gen.fsk_modulate(bits, SR, 0.5)
    rng = np.random.default_rng(42)
    x = np.concatenate([np.zeros(lead_samples, np.float32), burst,
                        np.zeros(SR // 2, np.float32)])
    x = x + rng.normal(0, 0.01, len(x)).astype(np.float32)
    return np.clip(x * 32767, -32768, 32767).astype(np.int16)


def decode(samples, tmp_path):
    p = tmp_path / "call.wav"
    with wave.open(str(p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(samples.tobytes())
    out = subprocess.run([sys.executable, "-m", "dsc_decoder", str(p),
                          "--all-messages", "--output", "json"],
                         cwd=REPO, capture_output=True, text=True, check=True).stdout
    msgs = json.loads(out)
    return msgs if isinstance(msgs, list) else [msgs]


def confirmed(msgs):
    return [(m["self_id_mmsi"], m["address_mmsi"]) for m in msgs if m["ecc_valid"]]


def test_round_trip(tmp_path):
    msgs = decode(audio(), tmp_path)
    assert confirmed(msgs) == [(SELF_ID, ADDRESS)]
    assert msgs[0]["eos_marker"] == "RQ" and msgs[0]["tc1"] == "Test"


@pytest.mark.parametrize("shift", range(0, 19, 3))
def test_any_start_phase_within_a_bit(tmp_path, shift):
    """1 bit = 18.4 samples at 22 050 Hz; every start offset must decode."""
    assert confirmed(decode(audio(lead_samples=11025 + shift), tmp_path)) == \
        [(SELF_ID, ADDRESS)]


@pytest.mark.parametrize("at", [0.62, 0.70, 0.78])
def test_chunk_saved_twice_is_removed(tmp_path, at):
    x = audio()
    i, size = int(at * SR), 2205
    doubled = np.concatenate([x[:i + size], x[i:i + size], x[i + size:]])
    assert np.array_equal(drop_repeated_block(doubled), x)
    assert confirmed(decode(doubled, tmp_path)) == [(SELF_ID, ADDRESS)]


def test_parity_errors_in_dx_track_are_recovered(tmp_path):
    """A parity error in the phasing block and in the address used to shift
    the stream and lose the call; the RX echo carries the symbols."""
    assert confirmed(decode(audio(corrupt_positions=[7, 16 + 2 * 2]), tmp_path)) == \
        [(SELF_ID, ADDRESS)]


def test_repeated_block_helper_leaves_clean_audio_and_silence_alone():
    x = audio()
    assert np.array_equal(drop_repeated_block(x), x)
    silence = np.zeros(20000, np.int16)
    assert np.array_equal(drop_repeated_block(silence), silence)
