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
    RX filler (126). ECC follows the EOS marker and covers format + info + EOS."""
    ecc = _compute_ecc([fmt] + info_body + [eos])
    info = info_body + [eos, ecc]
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


# DX sequence as transmitted: the ECC comes AFTER the EOS and includes it.
# Fictional MMSI, checksum worked out by hand (not with _compute_ecc): the two
# equal MMSI fields cancel, as do 100/100 and the seven 126s pairwise
# -> 120 ^ 126 ^ 117 = 115.
ON_AIR_INFO = [11, 11, 11, 11, 10, 100, 11, 11, 11, 11, 10, 100,
               126, 126, 126, 126, 126, 126, 126]


def raw_stream(fmt, info):
    symbols = PHASING + [fmt, 105, fmt, 104]
    for s in info:
        symbols.extend([s, 126])
    return [(s, True) for s in symbols]


def test_ecc_is_read_after_eos():
    msg = MessageParser().parse(raw_stream(120, ON_AIR_INFO + [117, 115]))
    assert msg.ecc_received == 115
    assert msg.ecc_valid is True


def test_ecc_detects_corrupted_symbol():
    damaged = [12] + ON_AIR_INFO[1:]
    msg = MessageParser().parse(raw_stream(120, damaged + [117, 115]))
    assert msg.ecc_valid is False


def test_ecc_unknown_when_recording_ends_at_eos():
    msg = MessageParser().parse(raw_stream(120, ON_AIR_INFO + [117]))
    assert msg.eos_marker == "RQ"
    assert msg.ecc_valid is None


def test_last_info_symbol_before_eos_is_kept():
    """The symbol before the EOS is data, not the ECC: a distress time must survive."""
    info = [11, 11, 11, 11, 10, 107, 5, 60, 10, 10, 33, 5, 10]
    msg = parse(112, info, eos=127)
    assert msg.time_utc == "05:10 UTC"


def test_parse_multiple_prefers_copy_with_valid_ecc():
    """The same message from two bit phases: the copy with a valid ECC wins."""
    bad = raw_stream(120, ON_AIR_INFO + [117, 0])
    good = raw_stream(120, ON_AIR_INFO + [117, 115])
    msgs = MessageParser().parse_multiple([bad, good])
    assert len(msgs) == 1
    assert msgs[0].ecc_valid is True


def _ack(subsequent):
    return ([112, 0, 12, 34, 56, 70, 110, 11, 11, 11, 11, 10, 107,
             5, 60, 10, 10, 33, 5, 10] + subsequent)


def test_distress_ack_subsequent_communication():
    """Last field of a distress acknowledgement: how further traffic is to be held."""
    assert parse(116, _ack([100]), eos=127).to_dict()["subsequent_comm"] == "F3E/G3E All modes TP"
    assert parse(116, _ack([126]), eos=127).to_dict()["subsequent_comm"] == "No information"
    assert parse(116, _ack([]), eos=127).to_dict()["subsequent_comm"] is None


def test_distress_alert_subsequent_communication():
    alert = [11, 11, 11, 11, 10, 107, 5, 60, 10, 10, 33, 5, 10, 100]
    assert parse(112, alert, eos=127).to_dict()["subsequent_comm"] == "F3E/G3E All modes TP"


def _freq(symbols):
    msg = parse(120, [23, 0, 91, 95, 0, 100, 0, 12, 34, 56, 70, 100, 126] + symbols + symbols)
    return msg.frequency


def test_vhf_channel_mode_follows_m493_table_5():
    """The M digit: 0 = per Appendix 18, 1/2 = ship/coast frequency used as simplex."""
    assert _freq([90, 0, 64])["description"] == "VHF Channel 64"
    assert _freq([90, 10, 60])["description"] == "VHF Channel 60 (simplex, ship frequency)"
    assert _freq([90, 20, 60])["description"] == "VHF Channel 60 (simplex, coast frequency)"
    assert _freq([90, 0, 64])["channel"] == 64
