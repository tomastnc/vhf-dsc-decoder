#!/usr/bin/env python3
"""
DSC Monitor with Software Trigger

Runs rtl_fm WITHOUT squelch (continuous audio stream).
Detects DSC signals using RMS envelope analysis in software.
Captures complete messages with pre-buffer and holdoff timer.

Key difference from squelch-based monitor:
- rtl_fm always outputs data (no gating)
- Signal detection in Python (not rtl_fm)
- Holdoff timer keeps recording through signal dips
- Pre-buffer captures message start
- Result: Complete, unfragmented DSC recordings
"""

import subprocess
import struct
import shutil
import numpy as np
import wave
from datetime import datetime, timezone
from pathlib import Path
import argparse
import signal
import sys
from collections import deque


class DSCMonitorSoftTrigger:
    """Monitor using software-based signal detection."""

    def __init__(self,
                 frequency='156.525M',
                 sample_rate=22050,
                 gain=42.0,
                 trigger_threshold=15.0,
                 min_power=0.005,
                 holdoff_seconds=5.0,
                 pre_record=3.0,
                 post_record=5.0,
                 min_duration=1.0,
                 max_duration=30.0,
                 min_trigger_chunks=3,
                 output_dir='dsc_recordings',
                 debug=False):
        self.frequency = frequency
        self.sample_rate = sample_rate
        self.gain = gain
        self.trigger_threshold = trigger_threshold
        self.min_power = min_power
        self.holdoff_seconds = holdoff_seconds
        self.pre_record = pre_record
        self.post_record = post_record
        self.min_duration = min_duration
        self.max_duration = max_duration
        self.min_trigger_chunks = min_trigger_chunks
        self.output_dir = Path(output_dir)
        self.debug = debug

        self.output_dir.mkdir(parents=True, exist_ok=True)

        # Chunk size: 100ms of audio
        self.chunk_samples = int(self.sample_rate * 0.1)
        self.chunk_bytes = self.chunk_samples * 2  # 16-bit = 2 bytes/sample

        # Pre-record circular buffer (stores chunks)
        pre_chunks = int(self.pre_record / 0.1)
        self.pre_buffer = deque(maxlen=pre_chunks)

        # Recording state
        self.recording = False
        self.record_buffer = []
        self.holdoff_counter = 0  # chunks remaining in holdoff
        self.post_counter = 0     # chunks remaining in post-record
        self.consecutive_signal = 0  # consecutive chunks with signal

        # Stats
        self.running = True
        self.files_saved = 0
        self.total_chunks = 0

        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

    def _signal_handler(self, signum, frame):
        print("\n[INFO] Shutting down...")
        self.running = False

    def _start_rtl_fm(self):
        """Start rtl_fm WITHOUT squelch - continuous audio stream.

        Explicit `-M fm` avoids mode ambiguity across rtl_fm versions;
        a fairly high gain improves audio RMS on distant DSC stations.
        """
        cmd = [
            'rtl_fm',
            '-M', 'fm',     # Narrow FM (explicit across rtl_fm versions)
            '-f', self.frequency,
            '-s', str(self.sample_rate),
            '-g', str(self.gain),
            '-l', '0',      # NO squelch!
            '-E', 'dc',     # DC blocking filter
        ]

        print(f"[INFO] DSC Monitor - Software Trigger")
        print(f"[INFO] Frequency: {self.frequency}")
        print(f"[INFO] Sample rate: {self.sample_rate} Hz")
        print(f"[INFO] Gain: {self.gain} dB")
        print(f"[INFO] Squelch: DISABLED (software detection)")
        print(f"[INFO] Trigger: amplitude > {self.min_power} AND SNR > {self.trigger_threshold}x, {self.min_trigger_chunks} consecutive chunks ({self.min_trigger_chunks * 0.1:.1f}s)")
        print(f"[INFO] Holdoff: {self.holdoff_seconds}s")
        print(f"[INFO] Pre-record: {self.pre_record}s")
        print(f"[INFO] Post-record: {self.post_record}s")
        print(f"[INFO] Output: {self.output_dir.absolute()}")
        print(f"[INFO] Listening...")
        print()

        stderr_log = self.output_dir / 'rtl_fm_stderr.log'
        self._stderr_file = open(stderr_log, 'a')
        print(f"[INFO] rtl_fm stderr → {stderr_log}")

        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=self._stderr_file,
            bufsize=0
        )

    def _decode_chunk(self, raw_bytes):
        """Decode raw 16-bit signed integers to float32 audio."""
        num_samples = len(raw_bytes) // 2
        if num_samples == 0:
            return np.array([], dtype=np.float32)
        audio = struct.unpack(f'{num_samples}h', raw_bytes[:num_samples * 2])
        return np.array(audio, dtype=np.float32) / 32768.0

    def _goertzel_amplitude(self, samples, target_freq):
        """Goertzel algorithm - returns normalized amplitude at target frequency."""
        n = len(samples)
        k = int(0.5 + n * target_freq / self.sample_rate)
        w = 2.0 * np.pi * k / n
        coeff = 2.0 * np.cos(w)
        s0 = s1 = s2 = 0.0
        for sample in samples:
            s0 = sample + coeff * s1 - s2
            s2 = s1
            s1 = s0
        power = s1 * s1 + s2 * s2 - coeff * s1 * s2
        return np.sqrt(power) / n

    def _background_amplitude(self, audio_chunk):
        """Average amplitude across multiple non-DSC frequencies for stable noise floor."""
        bg_freqs = [3000, 3500, 4000, 4500, 5000]
        return np.mean([self._goertzel_amplitude(audio_chunk, f) for f in bg_freqs])

    def _is_signal(self, audio_chunk):
        """Detect DSC FSK tones using absolute power + SNR ratio.

        Two conditions must BOTH be met:
        1. Absolute amplitude at 1300 or 2100 Hz exceeds min_power
           (prevents triggering on quiet noise where ratios are meaningless)
        2. SNR ratio exceeds threshold
           (confirms the tone stands out from background)
        """
        if len(audio_chunk) == 0:
            return False

        space_amp = self._goertzel_amplitude(audio_chunk, 1300)
        mark_amp = self._goertzel_amplitude(audio_chunk, 2100)
        dsc_amp = max(space_amp, mark_amp)

        # Condition 1: absolute power floor
        if dsc_amp < self.min_power:
            return False

        # Condition 2: SNR ratio
        bg_amp = self._background_amplitude(audio_chunk)
        if bg_amp < 1e-10:
            return False
        snr = dsc_amp / bg_amp

        return snr > self.trigger_threshold

    def _check_disk_space(self):
        """Check if enough disk space remains. Returns free bytes."""
        try:
            usage = shutil.disk_usage(self.output_dir)
            return usage.free
        except OSError:
            return 0

    def _save_recording(self):
        """Save buffered audio to WAV file."""
        if not self.record_buffer:
            return

        audio = np.concatenate(self.record_buffer)
        duration = len(audio) / self.sample_rate

        if duration < self.min_duration:
            if self.debug:
                print(f"  [DEBUG] Too short ({duration:.2f}s), discarding")
            self.record_buffer = []
            return

        # Check disk space (1 GB minimum)
        free = self._check_disk_space()
        if free < 1_073_741_824:
            free_mb = free / (1024 * 1024)
            print(f"[WARN] Disk space low ({free_mb:.0f} MB free), NOT saving recording")
            self.record_buffer = []
            return

        # UTC timestamps: DSC/GMDSS is UTC-centric, and UTC filenames
        # stay unambiguous across DST changes.
        timestamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%SZ')
        filename = self.output_dir / f'dsc_{timestamp}.wav'

        audio_int16 = np.clip(audio * 32768, -32768, 32767).astype(np.int16)

        with wave.open(str(filename), 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(audio_int16.tobytes())

        self.files_saved += 1
        print(f"[SAVED] {filename.name} ({duration:.1f}s) - File #{self.files_saved}")

        self.record_buffer = []

    def _process_chunk(self, audio_chunk):
        """Process one 100ms audio chunk through state machine."""
        self.total_chunks += 1
        signal_present = self._is_signal(audio_chunk)

        holdoff_chunks = int(self.holdoff_seconds / 0.1)
        post_chunks = int(self.post_record / 0.1)
        max_chunks = int(self.max_duration / 0.1)

        if not self.recording:
            # NOT recording - buffer and watch for trigger
            self.pre_buffer.append(audio_chunk)

            if signal_present:
                self.consecutive_signal += 1
                if self.debug and self.consecutive_signal == 1:
                    space_a = self._goertzel_amplitude(audio_chunk, 1300)
                    mark_a = self._goertzel_amplitude(audio_chunk, 2100)
                    bg_a = self._background_amplitude(audio_chunk)
                    dsc_a = max(space_a, mark_a)
                    snr = dsc_a / bg_a if bg_a > 1e-10 else 0
                    print(f"  [DEBUG] Signal candidate (amp={dsc_a:.4f}, SNR={snr:.1f}x), need {self.min_trigger_chunks} consecutive...")

                if self.consecutive_signal >= self.min_trigger_chunks:
                    # TRIGGER! Sustained signal confirmed
                    self.recording = True
                    self.holdoff_counter = holdoff_chunks
                    self.post_counter = 0

                    # Grab pre-buffer. It already ends with this chunk (appended
                    # above); appending it again saved 0.1 s twice and shifted
                    # the rest of the call by 12 symbols.
                    self.record_buffer = list(self.pre_buffer)

                    space_a = self._goertzel_amplitude(audio_chunk, 1300)
                    mark_a = self._goertzel_amplitude(audio_chunk, 2100)
                    bg_a = self._background_amplitude(audio_chunk)
                    dsc_a = max(space_a, mark_a)
                    snr = dsc_a / bg_a if bg_a > 1e-10 else 0
                    print(f"[TRIGGER] Sustained DSC signal ({self.consecutive_signal} chunks, amp={dsc_a:.4f}, SNR={snr:.1f}x)")
            else:
                if self.debug and self.consecutive_signal > 0:
                    print(f"  [DEBUG] Signal lost after {self.consecutive_signal} chunk(s), resetting")
                self.consecutive_signal = 0

        else:
            # RECORDING - add chunk and manage timers
            self.record_buffer.append(audio_chunk)

            if signal_present:
                # Signal still present - reset holdoff
                self.holdoff_counter = holdoff_chunks
                self.post_counter = 0
            else:
                # Signal gone - count down holdoff first, then post-record
                if self.holdoff_counter > 0:
                    self.holdoff_counter -= 1
                else:
                    self.post_counter += 1

                    if self.post_counter >= post_chunks:
                        # Post-record complete - save and stop
                        print(f"[END] Signal ended, saving...")
                        self._save_recording()
                        self.recording = False
                        self.holdoff_counter = 0
                        self.post_counter = 0

            # Safety: max duration limit
            if len(self.record_buffer) >= max_chunks:
                print(f"[END] Max duration reached, saving...")
                self._save_recording()
                self.recording = False
                self.holdoff_counter = 0
                self.post_counter = 0

        # Status output every 30 seconds
        if self.total_chunks % 300 == 0:
            space_a = self._goertzel_amplitude(audio_chunk, 1300)
            mark_a = self._goertzel_amplitude(audio_chunk, 2100)
            bg_a = self._background_amplitude(audio_chunk)
            dsc_a = max(space_a, mark_a)
            snr = dsc_a / bg_a if bg_a > 1e-10 else 0
            state = "RECORDING" if self.recording else "listening"
            buf_s = len(self.record_buffer) * 0.1 if self.recording else 0
            print(f"[STATUS] {state} | amp={dsc_a:.4f} SNR={snr:.1f}x | Files={self.files_saved} | Buf={buf_s:.1f}s")

    def run(self):
        """Main monitor loop."""
        process = self._start_rtl_fm()

        try:
            while self.running:
                raw = process.stdout.read(self.chunk_bytes)
                if not raw:
                    print("[WARN] No data from rtl_fm, restarting...")
                    process.kill()
                    process.wait()
                    import time
                    time.sleep(2)
                    process = self._start_rtl_fm()
                    continue

                audio_chunk = self._decode_chunk(raw)
                if len(audio_chunk) > 0:
                    self._process_chunk(audio_chunk)

        except Exception as e:
            print(f"[ERROR] {e}")
        finally:
            if self.recording and self.record_buffer:
                print("[INFO] Saving current recording before exit...")
                self._save_recording()
            process.kill()
            process.wait()
            print(f"[INFO] Stopped. Total files saved: {self.files_saved}")


def main():
    parser = argparse.ArgumentParser(description='DSC Monitor - Software Trigger')
    parser.add_argument('--frequency', '-f', default='156.525M')
    parser.add_argument('--gain', '-g', type=float, default=42.0)
    parser.add_argument('--threshold', '-t', type=float, default=5.0,
                        help='DSC tone SNR trigger threshold (amplitude ratio)')
    parser.add_argument('--min-power', type=float, default=0.005,
                        help='Minimum absolute amplitude at DSC freq to trigger (noise ~0.0005, signal ~0.01+)')
    parser.add_argument('--min-trigger-chunks', type=int, default=3,
                        help='Consecutive 100ms chunks with signal required to trigger (3 = 0.3s)')
    parser.add_argument('--holdoff', type=float, default=5.0,
                        help='Seconds to keep recording after signal dips')
    parser.add_argument('--pre-record', type=float, default=3.0)
    parser.add_argument('--post-record', type=float, default=5.0)
    parser.add_argument('--min-duration', type=float, default=1.0)
    parser.add_argument('--max-duration', type=float, default=30.0)
    parser.add_argument('--output-dir', '-o', default='dsc_recordings')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args()

    monitor = DSCMonitorSoftTrigger(
        frequency=args.frequency,
        gain=args.gain,
        trigger_threshold=args.threshold,
        min_power=args.min_power,
        min_trigger_chunks=args.min_trigger_chunks,
        holdoff_seconds=args.holdoff,
        pre_record=args.pre_record,
        post_record=args.post_record,
        min_duration=args.min_duration,
        max_duration=args.max_duration,
        output_dir=args.output_dir,
        debug=args.debug,
    )
    monitor.run()


if __name__ == '__main__':
    main()
