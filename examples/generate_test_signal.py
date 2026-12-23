#!/usr/bin/env python3
"""
Generate a synthetic DSC transmission as a WAV file.

Lets you verify the decoder end-to-end without owning a radio:

    python examples/generate_test_signal.py test_call.wav
    python -m dsc_decoder test_call.wav

The generated burst mimics a routine shore-station test call
(ITU-R M.493 format 120 "Individual call", TC1 118 "Test"):

    dot pattern -> phasing block (DX/RX) -> address + category + self-ID
    + telecommands -> EOS -> ECC -> EOS EOS, with DX/RX time diversity.

All MMSIs are fictional. The audio is what you would hear on VHF channel 70
after FM demodulation: 1200 baud FSK, 1300 Hz = bit 1 ("B"), 2100 Hz =
bit 0 ("Y"), per M.493 Annex 1 section 1.1.5.
"""

import argparse
import sys
import wave
from pathlib import Path

import numpy as np

# Allow running from the repository root without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dsc_decoder.protocol.constants import (  # noqa: E402
    PARITY_TABLE, BAUD_RATE, F_MARK, F_SPACE,
    SYMBOL_PREAMBLE, SYMBOL_RQ,
)

RX_PHASING = [111, 110, 109, 108, 107, 106, 105, 104]
DOT_PATTERN_BITS = 200  # alternating 1/0 bits before phasing


def mmsi_symbols(mmsi: str) -> list:
    """9-digit MMSI -> 5 symbols (10 digits on-wire, trailing filler 0)."""
    if len(mmsi) != 9 or not mmsi.isdigit():
        raise ValueError(f"MMSI must be exactly 9 digits: {mmsi!r}")
    d = mmsi + "0"
    return [int(d[i:i + 2]) for i in range(0, 10, 2)]


def build_info_symbols(fmt: int, address: str, category: int,
                       self_id: str, tc1: int, tc2: int, eos: int) -> list:
    """Build the DX information stream: header + telecommands + EOS + ECC.

    The ECC follows the EOS and is the XOR of the format specifier and every
    information symbol including the EOS (M.493 Annex 1 section 3.1)."""
    info = mmsi_symbols(address) + [category] + mmsi_symbols(self_id) + [tc1, tc2]
    ecc = fmt
    for s in info + [eos]:
        ecc ^= s & 0x7F
    return info + [eos, ecc]


def interleave_on_air(fmt: int, info: list) -> list:
    """Interleave DX/RX symbol streams per M.493 time diversity.

    On-air layout (positions relative to phasing start):
      even pos 0..14   DX phasing: 125 x6 then format specifier x2
      odd  pos 1..15   RX phasing: 111 110 ... 104
      even pos 16+2k   DX info[k]
      odd  pos >= 17   RX echo of the DX symbol sent 5 positions earlier
    """
    eos = info[-2]  # the EOS is sent once before the ECC and twice after it
    dx = [SYMBOL_PREAMBLE] * 6 + [fmt, fmt] + info + [eos, eos]
    on_air = [0] * (2 * len(dx))
    for i, s in enumerate(dx):
        on_air[2 * i] = s
    for j, r in enumerate(RX_PHASING):
        on_air[2 * j + 1] = r
    for p in range(17, len(on_air), 2):
        on_air[p] = on_air[p - 5]
    return on_air


def symbols_to_bits(symbols: list) -> np.ndarray:
    """Symbols -> on-air bit sequence via the 10-bit parity table."""
    bits = "".join(PARITY_TABLE[s] for s in symbols)
    return np.array([int(b) for b in bits], dtype=np.int8)


def fsk_modulate(bits: np.ndarray, sample_rate: int, amplitude: float) -> np.ndarray:
    """Phase-continuous FSK at BAUD_RATE; 1 -> F_MARK, 0 -> F_SPACE."""
    n_samples = int(np.ceil(len(bits) * sample_rate / BAUD_RATE))
    # Map each output sample to its bit (bit boundaries are non-integer
    # sample counts at 22050 Hz / 1200 baud, so index per sample).
    bit_idx = np.minimum((np.arange(n_samples) * BAUD_RATE / sample_rate
                          ).astype(int), len(bits) - 1)
    freqs = np.where(bits[bit_idx] == 1, F_MARK, F_SPACE).astype(np.float64)
    phase = 2.0 * np.pi * np.cumsum(freqs) / sample_rate
    return (amplitude * np.sin(phase)).astype(np.float32)


def main():
    parser = argparse.ArgumentParser(
        description="Generate a synthetic DSC test-call WAV for decoder testing")
    parser.add_argument("output", type=Path, help="Output WAV file path")
    parser.add_argument("--address", default="123456789",
                        help="Called-station MMSI, 9 digits (default: fictional)")
    parser.add_argument("--self-id", default="987654321",
                        help="Calling-station MMSI, 9 digits (default: fictional)")
    parser.add_argument("--sample-rate", type=int, default=22050)
    parser.add_argument("--amplitude", type=float, default=0.5,
                        help="Tone amplitude 0..1 (default 0.5)")
    parser.add_argument("--noise", type=float, default=0.01,
                        help="Gaussian noise sigma to add (0 = clean signal)")
    parser.add_argument("--silence", type=float, default=0.5,
                        help="Seconds of lead-in/lead-out (default 0.5)")
    args = parser.parse_args()

    fmt = 120         # Individual call
    category = 108    # Safety
    tc1 = 118         # Test
    tc2 = 126         # No information

    info = build_info_symbols(fmt, args.address, category,
                              args.self_id, tc1, tc2, SYMBOL_RQ)
    on_air = interleave_on_air(fmt, info)

    dots = np.tile(np.array([1, 0], dtype=np.int8), DOT_PATTERN_BITS // 2)
    bits = np.concatenate([dots, symbols_to_bits(on_air)])

    burst = fsk_modulate(bits, args.sample_rate, args.amplitude)
    silence = np.zeros(int(args.silence * args.sample_rate), dtype=np.float32)
    audio = np.concatenate([silence, burst, silence])

    if args.noise > 0:
        rng = np.random.default_rng(42)  # deterministic output
        audio = audio + rng.normal(0, args.noise, len(audio)).astype(np.float32)

    pcm = np.clip(audio * 32767, -32768, 32767).astype(np.int16)
    with wave.open(str(args.output), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(args.sample_rate)
        wf.writeframes(pcm.tobytes())

    duration = len(pcm) / args.sample_rate
    print(f"Wrote {args.output} ({duration:.2f}s, {len(bits)} bits, "
          f"{len(on_air)} on-air symbols)")
    print(f"Message: format {fmt} Individual call, {args.self_id} -> "
          f"{args.address}, category Safety, TC1 Test")
    print(f"Decode with: python -m dsc_decoder {args.output}")


if __name__ == "__main__":
    main()
