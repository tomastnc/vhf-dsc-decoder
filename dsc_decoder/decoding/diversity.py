"""Time-diversity decoding (DECODER_VERSION 1.6.0).

M.493 sends every symbol twice: DX at position 2k after the phasing block and
an RX echo five positions later. The classic path (SymbolDecoder.decode_stream
+ MessageParser) drops codewords that fail parity, so one bit error shifts all
later symbols and only the DX track is read. Here symbol positions are kept,
both tracks and all bit phases vote, and the ECC settles DX/RX conflicts.

A message is only returned when its ECC checks: every symbol up to the ECC
must have been read in at least one track, at most MAX_AMBIGUOUS symbols may
have conflicting readings, and the EOS must be repeated. A symbol lost in
both tracks is never filled in from the ECC (the ECC would then check nothing).
"""

from collections import Counter
from functools import reduce
from itertools import product
from typing import Dict, List, Sequence

import numpy as np

from ..protocol.constants import (
    FORMAT_CODES, SYMBOL_BQ, SYMBOL_EOS, SYMBOL_RQ)
from .message_parser import PHASING_LEN, DSCMessage, MessageParser
from .symbol_decoder import SymbolDecoder

# Phasing block: DX 125 on even positions, RX 111..104 on odd; format
# specifier on DX 12 and 14 (echoed on RX 17 and 19).
PHASING_TEMPLATE = {0: 125, 1: 111, 2: 125, 3: 110, 4: 125, 5: 109, 6: 125,
                    7: 108, 8: 125, 9: 107, 10: 125, 11: 106, 13: 105, 15: 104}
FORMAT_POSITIONS = (12, 14, 17, 19)
MIN_TEMPLATE_MATCHES = 7      # of 14; real calls with bit errors score 8-14
MAX_AMBIGUOUS = 2             # conflicting symbols the ECC may choose between
RX_DELAY = 5
MAX_INFO = 45                 # info symbols searched for the EOS
MERGE_BITS = 2                # phasing hits this close are the same call
EOS_NAMES = {SYMBOL_RQ: "RQ", SYMBOL_BQ: "BQ", SYMBOL_EOS: "EOS"}
WINDOW = PHASING_LEN + 2 * MAX_INFO + RX_DELAY + 1

_BITS = 10
_LUT = np.full(1 << _BITS, -1, dtype=np.int16)
for _code in range(1 << _BITS):
    _sym, _ok = SymbolDecoder().decode_symbol(format(_code, "010b"))
    if _ok:
        _LUT[_code] = _sym


def symbols_at_every_bit(bits: Sequence[int]) -> np.ndarray:
    """Symbol (or -1 on parity error) of the codeword starting at each bit.
    Element i + 10*k equals decode_stream_positional(bits, i)[k]."""
    a = np.asarray(bits, dtype=np.int64)
    n = len(a) - _BITS + 1
    if n <= 0:
        return np.empty(0, dtype=np.int16)
    codes = np.zeros(n, dtype=np.int64)
    for j in range(_BITS):
        codes = (codes << 1) | a[j:j + n]
    return _LUT[codes]


def _phasing_hits(sym: np.ndarray) -> np.ndarray:
    n = len(sym)
    padded = np.concatenate([sym, np.full(_BITS * WINDOW, -1, dtype=sym.dtype)])
    score = np.zeros(n, dtype=np.int16)
    for p, v in PHASING_TEMPLATE.items():
        score += padded[_BITS * p:_BITS * p + n] == v
    return np.nonzero(score >= MIN_TEMPLATE_MATCHES)[0]


def _readings(votes: Dict[int, Counter], positions) -> List[int]:
    c: Counter = Counter()
    for p in positions:
        c.update(votes.get(p, {}))
    return [s for s, _ in c.most_common(2)]


def _xor(symbols) -> int:
    return reduce(lambda a, b: a ^ b, symbols, 0)


def _resolve(votes: Dict[int, Counter]):
    """(format, body incl. EOS, ecc) whose ECC checks, or None."""
    fmt = _readings(votes, FORMAT_POSITIONS)[:1]
    if not fmt or fmt[0] not in FORMAT_CODES:
        return None
    fmt = fmt[0]
    info = [_readings(votes, (PHASING_LEN + 2 * k, PHASING_LEN + 2 * k + RX_DELAY))
            for k in range(MAX_INFO)]
    for e in range(8, MAX_INFO - 1):
        if not set(info[e]) & set(EOS_NAMES):
            continue
        if any(not r for r in info[:e + 2]):
            continue             # a symbol up to the ECC is lost in both tracks
        ambiguous = [i for i in range(e + 1) if len(info[i]) > 1]
        if len(ambiguous) > MAX_AMBIGUOUS:
            continue
        repeats = [info[j] for j in (e + 2, e + 3) if j < MAX_INFO]
        for choice in product(*[info[i] for i in ambiguous]):
            body = [r[0] for r in info[:e + 1]]
            for i, v in zip(ambiguous, choice):
                body[i] = v
            if body[e] not in EOS_NAMES or not any(body[e] in r for r in repeats):
                continue
            for ecc in info[e + 1]:
                if _xor([fmt] + body) == ecc:
                    return fmt, body, ecc
    return None


def _to_message(fmt: int, body: List[int], ecc: int, bit_start: int) -> DSCMessage:
    """Parse the resolved call through MessageParser (one clean stream), then
    state the ECC result that was actually verified above."""
    dx = body + [ecc] + [body[-1]] * 3
    n = PHASING_LEN + 2 * len(dx) + RX_DELAY + 1
    pos = [126] * n
    for p, v in PHASING_TEMPLATE.items():
        pos[p] = v
    for p in FORMAT_POSITIONS:
        pos[p] = fmt
    for k, s in enumerate(dx):
        pos[PHASING_LEN + 2 * k] = s
        pos[PHASING_LEN + 2 * k + RX_DELAY] = s
    msg = MessageParser().parse([(s, True) for s in pos])
    msg.eos_marker = EOS_NAMES[body[-1]]
    msg.ecc_received = msg.ecc_computed = ecc
    msg.ecc_valid = True
    msg.bit_start = bit_start
    return msg


def decode_diversity(bitstreams: Sequence[Sequence[int]]) -> List[DSCMessage]:
    """ECC-confirmed calls in time order. bitstreams: one per bit phase of the
    same audio (FSKDemodulator.demodulate_phases), bit indices aligned."""
    syms = [symbols_at_every_bit(b) for b in bitstreams]
    hits = sorted((int(i), ph) for ph, s in enumerate(syms) for i in _phasing_hits(s))
    groups: List[List[tuple]] = []
    for hit in hits:
        if groups and hit[0] - groups[-1][-1][0] <= MERGE_BITS:
            groups[-1].append(hit)
        else:
            groups.append([hit])

    out: List[DSCMessage] = []
    for group in groups:
        votes: Dict[int, Counter] = {}
        for i, ph in group:
            s = syms[ph]
            for p in range(WINDOW):
                j = i + _BITS * p
                if j >= len(s):
                    break
                if s[j] >= 0:
                    votes.setdefault(p, Counter())[int(s[j])] += 1
        resolved = _resolve(votes)
        if resolved:
            msg = _to_message(*resolved, bit_start=group[0][0])
            if msg.is_valid:
                out.append(msg)
    return out


def _key(m: DSCMessage) -> tuple:
    return (m.format_code, m.self_id, m.address, m.distress_mmsi, m.tc1_code,
            m.eos_marker)


def combine(classic: List[DSCMessage], diverse: List[DSCMessage]) -> List[DSCMessage]:
    """Messages for one recording. If anything is ECC-confirmed (by either
    path) only confirmed messages are kept: unconfirmed classic results next
    to a confirmed call are typically the same call read shifted (ghost MMSI).
    Otherwise the classic result is returned unchanged. Unconfirmed
    distress/urgency messages are always kept (see _is_alarm)."""
    confirmed: List[DSCMessage] = []
    seen = set()
    for m in list(diverse) + [m for m in classic if m.ecc_valid]:
        if _key(m) not in seen:
            seen.add(_key(m))
            confirmed.append(m)
    if not confirmed:
        return list(classic)
    # A possible distress/urgency call is never suppressed, confirmed or not.
    kept = [m for m in classic if not m.ecc_valid and _is_alarm(m)
            and _key(m) not in seen]
    return confirmed + kept


def _is_alarm(m: DSCMessage) -> bool:
    return (m.format_code == 112 or m.category_code in (110, 112)
            or m.tc1_code in (110, 112))


def default_selection(messages: List[DSCMessage]) -> List[DSCMessage]:
    """One message for the default (non --all-messages) view: the first one,
    plus every distress/urgency call so that none is hidden behind it."""
    return [m for i, m in enumerate(messages) if i == 0 or _is_alarm(m)]


def decode_bitstreams(bitstreams, windows) -> List[DSCMessage]:
    """Classic parse of the phasing windows combined with time diversity."""
    parser = MessageParser()
    classic = [m for m in parser.parse_multiple(windows) if m.is_valid] if windows else []
    return combine(classic, decode_diversity(bitstreams))


__all__ = ["decode_diversity", "combine", "decode_bitstreams", "default_selection",
           "symbols_at_every_bit"]
