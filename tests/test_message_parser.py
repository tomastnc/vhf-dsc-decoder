"""Tests for MessageParser — M.493 format-specific layouts.

Symbol streams are built synthetically (phasing block + interleaved DX/RX).
All MMSIs are fictional. The all-ships layouts mirror real traffic observed
on VHF channel 70: format 116 has no address field, so the info stream
starts directly with the category — a distress acknowledgement (TC1 110)
then carries the distress vessel's MMSI, nature, position and time.

Run with:  python -m pytest tests/
"""

from dsc_decoder.decoding.message_parser import MessageParser, _compute_ecc


PHASING = [125, 111, 125, 110, 125, 109, 125, 108,
           125, 107, 125, 106]  # + fmt/105/fmt/104 appended per message


def build_stream(fmt, info_body, eos=122):
    """On-air symbol stream: phasing block, then DX info interleaved with
    RX filler (126). ECC is appended before the EOS marker."""
    ecc = _compute_ecc([fmt] + info_body)
    info = info_body + [ecc, eos]
    symbols = PHASING + [fmt, 105, fmt, 104]
    for s in info:
        symbols.extend([s, 126])
    return [(s, True) for s in symbols]


def parse(fmt, info_body, eos=122):
    return MessageParser().parse(build_stream(fmt, info_body, eos))


def test_all_ships_distress_ack():
    """Format 116 has no address field: info starts with category.
    Distress ack (TC1=110) carries the distress vessel's MMSI, nature,
    position and time — same payload as the original distress alert."""
    info = ([112] +                    # category: Distress
            [0, 12, 34, 56, 70] +      # self-ID 001234567 (coast station)
            [110] +                    # TC1: Distress acknowledgement
            [11, 11, 11, 11, 10] +     # distress vessel MMSI 111111111
            [107] +                    # nature: undesignated
            [5, 60, 10, 10, 33] +      # position 56°01'N 010°33'E
            [5, 10])                   # time 05:10 UTC
    msg = parse(116, info)

    assert msg.format_code == 116
    assert msg.address == "ALL SHIPS"
    assert msg.category_code == 112
    assert msg.self_id == "001234567"
    assert msg.tc1_code == 110
    assert msg.distress_mmsi == "111111111"
    assert msg.distress_nature_code == 107
    assert msg.position is not None
    assert abs(msg.position['lat'] - (56 + 1 / 60)) < 1e-6
    assert abs(msg.position['lon'] - (10 + 33 / 60)) < 1e-6
    assert msg.time_utc == "05:10 UTC"
    assert msg.ecc_valid is True
    assert msg.is_valid


def test_all_ships_safety_announcement():
    """Non-distress all-ships call: category, self-ID, TC1, TC2, frequency."""
    info = ([108] +                    # category: Safety
            [0, 12, 34, 56, 70] +      # self-ID 001234567
            [100] +                    # TC1: F3E/G3E All modes TP
            [126] +                    # TC2: no information
            [90, 0, 16])               # VHF channel 16
    msg = parse(116, info, eos=117)

    assert msg.format_code == 116
    assert msg.address == "ALL SHIPS"
    assert msg.category_code == 108
    assert msg.self_id == "001234567"
    assert msg.tc1_code == 100
    assert msg.tc2_code == 126
    assert msg.frequency is not None
    assert msg.frequency['channel'] == 16
    assert msg.is_valid


def test_individual_call_regression():
    """Format 120 (addressed layout) must keep parsing as before."""
    info = ([0, 12, 34, 56, 70] +      # address 001234567
            [108] +                    # category: Safety
            [11, 11, 11, 11, 10] +     # self-ID 111111111
            [118] +                    # TC1: Test
            [126])                     # TC2: no information
    msg = parse(120, info, eos=117)

    assert msg.format_code == 120
    assert msg.address == "001234567"
    assert msg.self_id == "111111111"
    assert msg.category_code == 108
    assert msg.tc1_code == 118
    assert msg.is_valid
