"""
Output formatter for DSC messages.

Formats decoded messages for console display or JSON export.
"""

import json
from typing import List
from ..decoding.message_parser import DSCMessage


class OutputFormatter:
    """
    Formats DSC messages for output.
    """

    def __init__(self, language: str = 'en'):
        """
        Initialize formatter.

        Args:
            language: Output language ('en' or 'sv')
        """
        self.language = language

    def format_message(self, msg: DSCMessage, show_debug: bool = False) -> str:
        """
        Format DSC message for console display.

        Args:
            msg: DSCMessage object
            show_debug: Include debug information

        Returns:
            Formatted string
        """
        lines = []
        lines.append("=" * 70)
        lines.append("DSC MESSAGE DECODED" if self.language == 'en' else "DSC-MEDDELANDE AVKODAT")
        lines.append("=" * 70)

        if msg.format_specifier:
            label = "Format:" if self.language == 'en' else "Format:"
            lines.append(f"{label:22} {msg.format_specifier} ({msg.format_code})")

        if msg.address:
            label = "Address MMSI:" if self.language == 'en' else "Mottagar-MMSI:"
            lines.append(f"{label:22} {msg.address}")

        if msg.self_id:
            label = "Self-ID MMSI:" if self.language == 'en' else "Sändar-MMSI:"
            lines.append(f"{label:22} {msg.self_id}")

        if msg.category:
            label = "Category:" if self.language == 'en' else "Kategori:"
            lines.append(f"{label:22} {msg.category} ({msg.category_code})")
        elif msg.category_code is not None:
            label = "Category code:" if self.language == 'en' else "Kategorikod:"
            lines.append(f"{label:22} {msg.category_code} (unknown)")

        if msg.tc1:
            label = "Telecommand 1:" if self.language == 'en' else "Telekommando 1:"
            lines.append(f"{label:22} {msg.tc1} ({msg.tc1_code})")
        elif msg.tc1_code is not None:
            label = "TC1 code:" if self.language == 'en' else "TC1-kod:"
            lines.append(f"{label:22} {msg.tc1_code}")

        if msg.tc2:
            label = "Telecommand 2:" if self.language == 'en' else "Telekommando 2:"
            lines.append(f"{label:22} {msg.tc2} ({msg.tc2_code})")

        if msg.distress_mmsi:
            label = "Distress vessel MMSI:" if self.language == 'en' else "Nödfartygets MMSI:"
            lines.append(f"{label:22} {msg.distress_mmsi}")

        if msg.distress_nature:
            label = "Nature of Distress:" if self.language == 'en' else "Nödens art:"
            lines.append(f"{label:22} {msg.distress_nature} ({msg.distress_nature_code})")

        if msg.position:
            label = "Position:" if self.language == 'en' else "Position:"
            lines.append(f"{label:22} {msg.position['lat_str']}, {msg.position['lon_str']}")
            if show_debug:
                lines.append(f"{'':22}   Decimal: {msg.position['lat']:.4f}, {msg.position['lon']:.4f}")

        if msg.time_utc:
            label = "Time:" if self.language == 'en' else "Tid:"
            lines.append(f"{label:22} {msg.time_utc}")

        if msg.frequency:
            label = "Subsequent comm:" if self.language == 'en' else "Uppföljn. frekvens:"
            lines.append(f"{label:22} {msg.frequency.get('description', str(msg.frequency))}")

        if msg.eos_marker:
            label = "EOS:" if self.language == 'en' else "Slutmarkör:"
            lines.append(f"{label:22} {msg.eos_marker}")

        # ECC: formula not yet verified against M.493 spec - show raw byte only in debug
        if show_debug and msg.ecc_received is not None:
            lines.append(f"{'ECC raw byte:':22} {msg.ecc_received} "
                         f"(computed {msg.ecc_computed}, formula unverified)")

        # Status
        lines.append("")
        label = "Message Status:" if self.language == 'en' else "Meddelandestatus:"
        lines.append(f"{label:22} {'Valid' if msg.is_valid else 'Invalid/Incomplete'}")

        label = "Confidence:" if self.language == 'en' else "Konfidens:"
        lines.append(f"{label:22} {msg.confidence * 100:.1f}%")

        if show_debug:
            lines.append("")
            lines.append("=" * 70)
            lines.append("DEBUG INFORMATION" if self.language == 'en' else "FELSÖKNINGSINFORMATION")
            lines.append("=" * 70)
            if msg.phasing_idx is not None:
                lines.append(f"Phasing index:       {msg.phasing_idx}")
            if msg.info_symbols:
                lines.append(f"Info DX stream:      {msg.info_symbols[:25]}")
            lines.append(f"Total raw symbols:   {len(msg.raw_symbols)}")

        lines.append("=" * 70)

        return "\n".join(lines)

    def format_bitstream(self, bitstream: List[int], max_bits: int = 200) -> str:
        """
        Format bitstream for display.

        Args:
            bitstream: List of bits
            max_bits: Maximum number of bits to display

        Returns:
            Formatted bitstream string
        """
        bits_str = ''.join(str(b) for b in bitstream[:max_bits])

        # Format in groups of 10 (one symbol)
        formatted = []
        for i in range(0, len(bits_str), 10):
            formatted.append(bits_str[i:i + 10])

        result = []
        result.append("Bitstream (first {} bits):".format(min(max_bits, len(bitstream))))
        result.append("")

        # Display 5 symbols per line (50 bits)
        for i in range(0, len(formatted), 5):
            line = " ".join(formatted[i:i + 5])
            result.append(line)

        if len(bitstream) > max_bits:
            result.append(f"... ({len(bitstream) - max_bits} more bits)")

        return "\n".join(result)

    def format_symbols(self, symbols_with_validity: List[tuple], max_symbols: int = 50) -> str:
        """
        Format decoded symbols for display.

        Args:
            symbols_with_validity: List of (symbol, is_valid) tuples
            max_symbols: Maximum number of symbols to display

        Returns:
            Formatted symbols string
        """
        result = []
        result.append("Decoded symbols (first {}):".format(min(max_symbols, len(symbols_with_validity))))
        result.append("")

        symbols_to_show = symbols_with_validity[:max_symbols]

        # Format as: symbol (✓/✗)
        formatted = []
        for symbol, is_valid in symbols_to_show:
            status = "✓" if is_valid else "✗"
            formatted.append(f"{symbol:3d}{status}")

        # Display 10 symbols per line
        for i in range(0, len(formatted), 10):
            line = " ".join(formatted[i:i + 10])
            result.append(line)

        if len(symbols_with_validity) > max_symbols:
            result.append(f"... ({len(symbols_with_validity) - max_symbols} more symbols)")

        return "\n".join(result)

    def format_json(self, msg: DSCMessage) -> str:
        """
        Format message as JSON.

        Args:
            msg: DSCMessage object

        Returns:
            JSON string
        """
        return json.dumps(msg.to_dict(), indent=2, ensure_ascii=False)

    def format_multiple_messages(self, messages: List[DSCMessage]) -> str:
        """
        Format multiple messages.

        Args:
            messages: List of DSCMessage objects

        Returns:
            Formatted string
        """
        if not messages:
            return "No messages found."

        result = []
        result.append(f"\nFound {len(messages)} message(s):\n")

        for i, msg in enumerate(messages, 1):
            result.append(f"\n--- Message {i} ---\n")
            result.append(self.format_message(msg))

        return "\n".join(result)
