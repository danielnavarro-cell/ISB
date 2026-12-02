"""HealthyPi 5 USB framing/ECG only. No DSP, UI, calibration or serial I/O.

Layout verified against ProtoCentral OpenView v3.4.0 (commit 9a367a4)
and RP2040 firmware v2.1.2 (4084989). See P4_LIVE_01A.md for exact sources.
Wire: 0A FA, uint16 LE payload length, uint8 type, payload, [00] 0B.
Neither sequence numbers, acquisition timestamps nor CRC are on this wire.
"""
from dataclasses import dataclass, asdict
import math
from numbers import Real, Integral
import struct

PROTOCOL_VERSION = 'impulso_healthypi_usb_v1'
OPENVIEW_COMMIT = '9a367a418120d01d12339dc2ba659572feb64318'
FIRMWARE_COMMIT = '4084989f10e8c7f2e0e6cb47659f1a1a6a7330f6'
PAYLOAD_LENGTHS = {2: 22, 3: 50, 4: 19}


@dataclass
class FramerStats:
    bytes_received: int = 0
    framed_packets: int = 0
    discarded_bytes: int = 0
    invalid_candidates: int = 0
    invalid_length: int = 0
    invalid_footer: int = 0
    timed_out_candidates: int = 0
    partial_at_end_bytes: int = 0


@dataclass(frozen=True)
class Frame:
    packet_index: int
    stream_byte_offset: int
    packet_type: int
    payload: bytes
    received_elapsed_s: float
    continuity_epoch: int


@dataclass(frozen=True)
class ECGBatch:
    capture_id: str
    received_start_index: int  # count of DECODED samples, not a device counter
    samples: tuple[int, ...]
    packet_index: int
    packet_type: int
    stream_byte_offset: int
    received_elapsed_s: float  # host read completion, shared by all samples
    continuity_epoch: int
    channel: str = 'ecg'
    unit: str = 'ADC'
    sampling_rate_hz: float | None = None
    acquisition_start_index: int | None = None
    acquisition_time_s: float | None = None
    lead: str | None = None
    integrity: str = 'structural_only_no_crc'

    @property
    def received_end_index(self):
        return self.received_start_index + len(self.samples)


class HealthyPiFramer:
    """Bounded incremental parser; respects length even with markers in payload.

    feed(b'', now) services the 500 ms incomplete-frame timeout. Every removed
    byte is counted. No missing samples or device sequence are reconstructed.
    A continuity_epoch change records host framing uncertainty, not lost ECG.
    """
    def __init__(self, *, timeout_s=.5, max_payload=8192):
        if isinstance(timeout_s, bool) or not isinstance(timeout_s, Real) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError('timeout_s must be finite and positive.')
        if isinstance(max_payload, bool) or not isinstance(max_payload, Integral) or not 50 <= max_payload <= 8192:
            raise ValueError('max_payload must be an integer in [50,8192].')
        self.timeout_s = float(timeout_s)
        self.max_payload = int(max_payload)
        self.stats = FramerStats()
        self._buffer = bytearray()
        self._offset = 0
        self._epoch = 0
        self._last_data_s = None
        self._last_call_s = None
        self._finished = False

    @property
    def pending_bytes(self):
        return len(self._buffer)

    def _discard(self, count):
        if count:
            del self._buffer[:count]
            self._offset += count
            self.stats.discarded_bytes += count
            self._epoch += 1

    def _invalid(self, kind):
        self.stats.invalid_candidates += 1
        setattr(self.stats, kind, getattr(self.stats, kind) + 1)
        self._discard(1)  # rescan; do not discard the next valid SOF wholesale

    def feed(self, data: bytes, received_elapsed_s: float):
        if self._finished:
            raise ValueError('Cannot feed a finished parser.')
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError('Feed serial bytes, not text or amplitudes.')
        now = received_elapsed_s
        if isinstance(now, bool) or not isinstance(now, Real) or not math.isfinite(now) or now < 0:
            raise ValueError('Host elapsed time must be finite and nonnegative.')
        if self._last_call_s is not None and now < self._last_call_s:
            raise ValueError('Host clock must be monotonic.')
        self._last_call_s = float(now)
        if self._buffer and self._last_data_s is not None and now-self._last_data_s > self.timeout_s:
            self._invalid('timed_out_candidates')
            self._discard(len(self._buffer))  # old partial bytes cannot join a later read
        if data:
            self.stats.bytes_received += len(data)
            self._buffer.extend(data)
            self._last_data_s = float(now)
        frames = []
        while self._buffer:
            index = self._buffer.find(b'\x0a\xfa')
            if index < 0:
                self._discard(len(self._buffer)-(1 if self._buffer[-1] == 0x0a else 0))
                break
            self._discard(index)
            if len(self._buffer) < 5:
                break
            length = int.from_bytes(self._buffer[2:4], 'little')
            packet_type = self._buffer[4]
            if not 0 < length <= self.max_payload or (packet_type in PAYLOAD_LENGTHS and length != PAYLOAD_LENGTHS[packet_type]):
                self._invalid('invalid_length')
                continue
            footer = 5 + length
            if len(self._buffer) <= footer:
                break
            if self._buffer[footer] == 0x0b:
                end = footer+1
            elif self._buffer[footer] == 0:
                if len(self._buffer) <= footer+1:
                    break
                if self._buffer[footer+1] != 0x0b:
                    self._invalid('invalid_footer')
                    continue
                end = footer+2
            else:
                self._invalid('invalid_footer')
                continue
            frames.append(Frame(self.stats.framed_packets, self._offset, packet_type,
                                bytes(self._buffer[5:footer]), float(now), self._epoch))
            self.stats.framed_packets += 1
            del self._buffer[:end]
            self._offset += end
        return tuple(frames)

    def finish(self):
        """Record a final incomplete tail without padding or emitting samples."""
        if not self._finished:
            self.stats.partial_at_end_bytes = len(self._buffer)
            self._buffer.clear()
            self._finished = True
        return asdict(self.stats)


def decode_ecg(frame: Frame, received_start_index: int, capture_id: str):
    """Only known ECG layouts: type 2 = 1 sample; type 3 = 8 samples.

    Other physiological fields and type 4 PPG are deliberately not interpreted.
    Values retain the signed int32 LE wire representation, without ADC scaling.
    OpenView's nominal rate is not promoted to a verified hardware sample rate.
    """
    if not isinstance(capture_id, str) or not capture_id.strip():
        raise ValueError('A capture identity is required.')
    if isinstance(received_start_index, bool) or not isinstance(received_start_index, Integral) or received_start_index < 0:
        raise ValueError('Invalid received sample index.')
    if frame.packet_type not in (2, 3):
        return None
    if len(frame.payload) != PAYLOAD_LENGTHS[frame.packet_type]:
        raise ValueError('Unconfirmed ECG payload layout; no samples decoded.')
    count = 1 if frame.packet_type == 2 else 8
    values = struct.unpack_from('<'+'i'*count, frame.payload, 0)
    return ECGBatch(capture_id, int(received_start_index), values, frame.packet_index,
                    frame.packet_type, frame.stream_byte_offset,
                    frame.received_elapsed_s, frame.continuity_epoch)
