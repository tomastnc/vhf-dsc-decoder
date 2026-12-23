"""Time-diversity decoding (DECODER_VERSION 1.6.0).

Bit streams are built synthetically, as on air: phasing block, then every
info symbol sent twice (DX at 16+2k, RX echo at 16+2k+5), ECC after EOS and
EOS repeated. MMSIs are fictional.

Background: SymbolDecoder.decode_stream drops codewords that fail parity, so
one bit error shifts every later symbol and breaks the DX/RX interleave.
"""

import random

from dsc_decoder.decoding.diversity import combine, decode_diversity, default_selection
from dsc_decoder.decoding.message_parser import (
    PHASING_LEN, MessageParser, _compute_ecc, find_all_phasings)
from dsc_decoder.decoding.symbol_decoder import SymbolDecoder
from dsc_decoder.protocol.constants import PARITY_TABLE

PHASING_RX = [111, 110, 109, 108, 107, 106]
# Fictional test call 123456780 -> 234567890, Safety, Test, no frequency
INFO = ([12, 34, 56, 78, 0] + [108] + [23, 45, 67, 89, 0] +
        [118, 126] + [126] * 6)


def on_air(fmt=120, info=INFO, eos=117, ecc=None):
    """Symbol positions of one call as transmitted (DX/RX interleaved)."""
    body = info + [eos]
    ecc = _compute_ecc([fmt] + body) if ecc is None else ecc
    dx = body + [ecc, eos, eos]
    n = PHASING_LEN + 2 * len(dx) + 6
    pos = [126] * n
    for i in range(6):
        pos[2 * i] = 125
        pos[2 * i + 1] = PHASING_RX[i]
    pos[12] = pos[14] = fmt
    pos[13], pos[15] = 105, 104
    pos[17] = pos[19] = fmt
    for k, s in enumerate(dx):
        pos[PHASING_LEN + 2 * k] = s
        if PHASING_LEN + 2 * k + 5 < n:
            pos[PHASING_LEN + 2 * k + 5] = s
    return pos


def to_bits(symbols, corrupt=(), lead=137):
    """10-bit codewords; positions in `corrupt` get one bit flipped (parity
    error). `lead` random-ish bits first so alignment is not at bit 0."""
    rng = random.Random(1)
    bits = [rng.randint(0, 1) for _ in range(lead)]
    for i, s in enumerate(symbols):
        cw = [int(b) for b in PARITY_TABLE[s]]
        if i in corrupt:
            cw[2] ^= 1
        bits.extend(cw)
    bits.extend(rng.randint(0, 1) for _ in range(200))
    return bits


def classic(bits):
    """Today's path (decoder_runner before 1.6.0) on one bit stream."""
    sd, windows = SymbolDecoder(), []
    for off in range(10):
        stream = sd.decode_stream(bits, start_offset=off)
        for ph in find_all_phasings([s for s, _ in stream]):
            windows.append(stream[ph: ph + PHASING_LEN + 100])
    p = MessageParser()
    return [m for m in p.parse_multiple(windows) if m.is_valid] if windows else []


def test_positional_stream_keeps_place_of_parity_errors():
    bits = to_bits([1, 2, 3], corrupt={1}, lead=0)
    assert SymbolDecoder().decode_stream_positional(bits)[:3] == [1, None, 3]


def test_clean_call_is_decoded_and_confirmed():
    msgs = decode_diversity([to_bits(on_air())])
    assert len(msgs) == 1
    m = msgs[0]
    assert (m.self_id, m.address) == ("234567890", "123456780")
    assert m.format_code == 120 and m.tc1_code == 118
    assert m.eos_marker == "RQ" and m.ecc_valid is True and m.is_valid


def test_parity_errors_in_dx_are_recovered_from_rx():
    """A dropped symbol in the phasing block and one in the address used to
    lose the call (the classic path shifts); the RX echo carries it."""
    bits = to_bits(on_air(), corrupt={7, 16 + 2 * 2})
    assert not any(m.ecc_valid for m in classic(bits))
    msgs = decode_diversity([bits])
    assert [(m.self_id, m.address, m.ecc_valid) for m in msgs] == \
        [("234567890", "123456780", True)]


def test_dx_rx_conflict_is_settled_by_ecc():
    pos = on_air()
    pos[16 + 2 * 8] = 12           # self-ID symbol 3: DX says 12, RX says 67
    msgs = decode_diversity([to_bits(pos)])
    assert [m.self_id for m in msgs] == ["234567890"]


def test_symbol_lost_in_both_tracks_gives_nothing():
    """Never guess: ECC could fill one unknown, but would then check nothing."""
    k = 3
    bits = to_bits(on_air(), corrupt={16 + 2 * k, 16 + 2 * k + 5})
    assert decode_diversity([bits]) == []


def test_wrong_ecc_gives_nothing():
    assert decode_diversity([to_bits(on_air(ecc=5))]) == []


def test_noise_gives_nothing():
    rng = random.Random(7)
    noise = [[rng.randint(0, 1) for _ in range(16000)] for _ in range(4)]
    assert decode_diversity(noise) == []


def test_votes_from_several_phases_are_merged():
    """Each bit phase misses a different symbol in both tracks; together
    they have every symbol."""
    k = 4
    a = to_bits(on_air(), corrupt={16 + 2 * k, 16 + 2 * k + 5})
    b = to_bits(on_air(), corrupt={16 + 2 * 9, 16 + 2 * 9 + 5})
    msgs = decode_diversity([a, b])
    assert [(m.self_id, m.address) for m in msgs] == [("234567890", "123456780")]


def test_two_calls_in_one_recording_come_in_time_order():
    reply = INFO[6:11] + [108] + INFO[0:5] + [118, 126] + [126] * 6
    bits = to_bits(on_air()) + to_bits(on_air(info=reply, eos=122))
    msgs = decode_diversity([bits])
    assert [(m.self_id, m.eos_marker) for m in msgs] == \
        [("234567890", "RQ"), ("123456780", "BQ")]
    assert msgs[0].bit_start < msgs[1].bit_start


def test_combine_prefers_confirmed_and_drops_shifted_ghosts():
    good = decode_diversity([to_bits(on_air())])[0]
    ghost = MessageParser().parse([(s, True) for s in on_air()[2:]] + [(0, True)] * 30)
    ghost.self_id, ghost.ecc_valid, ghost.is_valid = "910000000", False, True
    assert combine([ghost], [good]) == [good]


def test_combine_keeps_classic_when_nothing_is_confirmed():
    ghost = MessageParser().parse([(s, True) for s in on_air()])
    ghost.ecc_valid = False
    assert combine([ghost], []) == [ghost]


def test_combine_keeps_confirmed_classic_message_not_found_by_diversity():
    good = decode_diversity([to_bits(on_air())])[0]
    other = MessageParser().parse([(s, True) for s in on_air(info=INFO[6:11] + [108] + INFO[0:5] + INFO[11:])])
    assert other.ecc_valid
    assert combine([other, good], [good]) == [good, other]


def test_combine_never_drops_unconfirmed_distress_or_urgency():
    """A shifted ghost may go, but a possible distress/urgency call must stay
    visible even when another call in the file is confirmed."""
    good = decode_diversity([to_bits(on_air())])[0]
    keep = []
    for fmt, cat, tc1 in ((112, None, None), (120, 112, None), (120, 110, None),
                          (116, 108, 110), (120, 108, 112)):
        m = MessageParser().parse([(s, True) for s in on_air()])
        m.format_code, m.ecc_valid = fmt, False
        if cat is not None:
            m.category_code = cat
        if tc1 is not None:
            m.tc1_code = tc1
        m.self_id = f"{fmt}{cat}{tc1}"
        keep.append(m)
    assert combine(keep, [good]) == [good] + keep


def test_default_selection_never_hides_distress_or_urgency():
    """Without --all-messages the CLI shows one message, but never at the cost
    of a distress/urgency call that sorted later in the list."""
    routine = decode_diversity([to_bits(on_air())])[0]
    alarm = MessageParser().parse([(s, True) for s in on_air()])
    alarm.format_code, alarm.ecc_valid, alarm.self_id = 112, False, "alarm"
    other = MessageParser().parse([(s, True) for s in on_air()])
    other.self_id = "other"
    assert default_selection([routine, other, alarm]) == [routine, alarm]
    assert default_selection([alarm, routine]) == [alarm]
    assert default_selection([routine, other]) == [routine]
    assert default_selection([]) == []
