"""Independent, read-only HealthyPi 5 USB capture; no Streamlit or processing.

Run with .venv/Scripts/python.exe Software_/healthypi_reader.py --help.
Opening a port requires explicit --openview-closed and an OS process check.
No serial commands, flush, input-buffer reset, firmware writes or reconnection.
"""
import argparse
from collections import Counter
import csv
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import math
from numbers import Real
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from healthypi_protocol import HealthyPiFramer, decode_ecg, PROTOCOL_VERSION, OPENVIEW_COMMIT, FIRMWARE_COMMIT


def serial_api():
    try:
        import serial
        from serial.tools import list_ports
    except ImportError as exc:
        raise RuntimeError('pyserial is required in .venv; no dependencies were installed automatically.') from exc
    return serial, list_ports


def available_ports():
    _, list_ports = serial_api()
    # Do not export hardware serial numbers or device-location identifiers.
    return [dict(port=p.device, description=p.description, vid=p.vid, pid=p.pid)
            for p in sorted(list_ports.comports(), key=lambda p: p.device)]


def assert_openview_closed(confirmed, *, process_names=None):
    if confirmed is not True:
        raise PermissionError('Close OpenView completely and confirm --openview-closed before opening the port.')
    if process_names is None:
        if os.name != 'nt':
            raise RuntimeError('Automatic OpenView process check is implemented for Windows only.')
        # Get-Process works without WMI access (tasklist can be denied on this PC).
        command = ('[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); '
                   '@(Get-Process -ErrorAction Stop | Select-Object -ExpandProperty ProcessName) '
                   '| ConvertTo-Json -Compress')
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command], capture_output=True,
                                text=True, encoding='utf-8', errors='strict', timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError('Could not check OpenView processes; serial port was not opened.')
        try:
            process_names = json.loads(result.stdout)
        except (ValueError, TypeError) as exc:
            raise RuntimeError('Process check returned invalid data; serial port was not opened.') from exc
        if not isinstance(process_names, list) or not all(isinstance(n, str) for n in process_names):
            raise RuntimeError('Process list is not verifiable; serial port was not opened.')
    if any('openview' in name.lower().replace('_', '').replace('-', '').replace(' ', '') for name in process_names):
        raise PermissionError('OpenView is running. Close it; COM8 was not opened.')


class SerialConnection:
    """Windows pyserial opens exclusively; fail if another app owns the port."""
    def __init__(self, port, *, openview_closed=False):
        if not isinstance(port, str) or not port.strip():
            raise ValueError('Select an explicit serial port.')
        self.port = port
        self.confirmed = openview_closed
        self.connection = None

    def __enter__(self):
        assert_openview_closed(self.confirmed)
        serial, _ = serial_api()
        if self.port.upper() not in {p['port'].upper() for p in available_ports()}:
            raise OSError(f'{self.port} is not enumerated. Reconnect RP2040 USB and list ports again.')
        connection = serial.Serial(port=None, baudrate=115200, bytesize=serial.EIGHTBITS,
                                   parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                                   timeout=.1, write_timeout=.1, xonxoff=False, rtscts=False,
                                   dsrdtr=False)
        self.connection = connection
        try:
            connection.dtr = True  # official RP2040 USB stream is DTR-gated
            connection.rts = False
            connection.port = self.port
            connection.open()
        except BaseException:
            connection.close()
            raise
        return connection

    def __exit__(self, *exc):
        if self.connection is not None:
            self.connection.close()


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def capture(source, output_dir, seconds=60, *, provenance, clock=time.monotonic):
    """Capture from an already-open read(size) source into a NEW local directory.

    The returned received indices are compact host indices, never original
    acquisition indices. Files retain wire offsets and host read times. A raw
    read receipt log permits deterministic offline reconstruction (incl. gaps).
    """
    if isinstance(seconds, bool) or not isinstance(seconds, Real) or not math.isfinite(seconds) or not 0 < seconds <= 3600:
        raise ValueError('Capture duration must be in (0,3600] seconds.')
    if not isinstance(provenance, dict) or provenance.get('kind') not in ('serial_real', 'synthetic_test'):
        raise ValueError('Explicit serial_real or synthetic_test provenance is required.')
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=False)  # never overwrite captures
    capture_id = str(uuid4())
    parser = HealthyPiFramer()
    types = Counter()
    samples = 0
    status = 'running'
    error_type = None
    raw_digest = hashlib.sha256()
    began = clock()
    elapsed = 0.
    read_count = 0
    _write_json(output_dir/'metadata.json', dict(status='running', capture_id=capture_id,
                provenance=provenance, protocol=PROTOCOL_VERSION))
    try:
        with (output_dir/'raw.bin').open('xb') as raw, \
             (output_dir/'reads.jsonl').open('x', encoding='utf-8') as receipts, \
             (output_dir/'packets.csv').open('x', encoding='utf-8', newline='') as packet_file, \
             (output_dir/'ecg.csv').open('x', encoding='utf-8', newline='') as ecg_file:
            packet_writer = csv.writer(packet_file)
            packet_writer.writerow(['packet_index','stream_byte_offset','packet_type','payload_bytes',
                                    'received_elapsed_s','continuity_epoch','ecg_samples'])
            ecg_writer = csv.writer(ecg_file)
            ecg_writer.writerow(['received_index','packet_index','sample_offset_in_packet',
                                 'stream_byte_offset','received_elapsed_s','continuity_epoch','adc_count'])
            while clock()-began < seconds:
                data = source.read(4096)
                elapsed = clock()-began
                if not isinstance(data, bytes):
                    raise TypeError('Serial read must return bytes.')
                offset = parser.stats.bytes_received
                raw.write(data)
                raw_digest.update(data)
                receipts.write(json.dumps(dict(read_index=read_count, byte_offset=offset,
                                               bytes=len(data), elapsed_s=elapsed))+'\n')
                read_count += 1
                for frame in parser.feed(data, elapsed):
                    types[frame.packet_type] += 1
                    batch = decode_ecg(frame, samples, capture_id)
                    packet_writer.writerow([frame.packet_index,frame.stream_byte_offset,frame.packet_type,
                                            len(frame.payload),elapsed,frame.continuity_epoch,
                                            len(batch.samples) if batch else 0])
                    if batch:
                        for i, value in enumerate(batch.samples):
                            ecg_writer.writerow([samples+i,frame.packet_index,i,frame.stream_byte_offset,
                                                 elapsed,frame.continuity_epoch,value])
                        samples = batch.received_end_index
                # read() has a 100 ms timeout. Processing is bounded per read;
                # there is no UI, callback, DSP, write-to-device or sleeping.
            status = 'completed' if samples else 'no_verified_ecg'
    except KeyboardInterrupt:
        status = 'interrupted'
    except Exception as exc:
        status, error_type = 'failed', type(exc).__name__
        raise
    finally:
        elapsed = clock()-began
        metadata = dict(
            capture_id=capture_id, protocol=PROTOCOL_VERSION, status=status,
            error_type=error_type, provenance=provenance,
            started_utc=datetime.fromtimestamp(time.time()-elapsed, timezone.utc).isoformat(),
            requested_duration_s=float(seconds), elapsed_host_s=elapsed,
            baudrate=115200, serial_format='8N1', serial_commands_sent=0,
            channel='ecg', lead=None, unit='ADC', wire_dtype='signed_int32_little_endian',
            sampling_rate_hz=None, sampling_rate_status='unconfirmed_firmware_not_identified',
            openview_3_4_display_rate_hz=125, rp2040_next_2_1_2_source_rate_hz=128,
            physical_conversion=None, adc_resolution_bits=None,
            device_sequence_available=False, device_timestamp_available=False,
            crc_available=False, checksum_verified=False,
            confirmed_lost_samples=None, device_continuity='not_assessable_from_this_wire_format',
            received_ecg_samples=samples, host_reads=read_count,
            received_sample_throughput_sps=samples/elapsed if elapsed else None,
            packet_types={str(k):v for k,v in types.items()},
            known_non_ecg_packets=types[4], unknown_type_packets=sum(v for k,v in types.items() if k not in (2,3,4)),
            framer=parser.finish(), raw_sha256=raw_digest.hexdigest(),
            decoder_sha256=hashlib.sha256(Path(__file__).with_name('healthypi_protocol.py').read_bytes()).hexdigest(),
            reader_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            official_sources=dict(openview_commit=OPENVIEW_COMMIT, firmware_commit=FIRMWARE_COMMIT),
            limitations=['Host indices count received samples, not original acquisition positions.',
                         'Read times are not acquisition times; throughput is not sampling frequency.',
                         'Framing validates structure, not signal integrity; no wire CRC/sequence.',
                         'Unknown firmware prevents verified fs; no mV calibration or lead inferred.'])
        _write_json(output_dir/'metadata.json', metadata)
    return metadata


def verify_capture(path):
    """Re-decode a saved capture using recorded read boundaries/times; no writes.

    This is a reproducibility check, NOT an independent protocol/clinical truth.
    Works on synthetic captures too; provenance is returned unchanged.
    """
    path = Path(path)
    meta = json.loads((path/'metadata.json').read_text(encoding='utf-8'))
    parser = HealthyPiFramer()
    expected = []
    count = 0
    digest = hashlib.sha256()
    with (path/'raw.bin').open('rb') as raw, (path/'reads.jsonl').open(encoding='utf-8') as receipts:
        for line in receipts:
            receipt = json.loads(line)
            if raw.tell() != receipt['byte_offset']:
                raise ValueError('Raw read offsets do not match receipts.')
            data = raw.read(receipt['bytes'])
            if len(data) != receipt['bytes']:
                raise ValueError('Truncated raw capture.')
            digest.update(data)
            for frame in parser.feed(data, receipt['elapsed_s']):
                batch = decode_ecg(frame, count, meta['capture_id'])
                if batch:
                    expected.extend((count+i,frame.packet_index,i,frame.stream_byte_offset,
                                     frame.received_elapsed_s,frame.continuity_epoch,value)
                                    for i,value in enumerate(batch.samples))
                    count = batch.received_end_index
        if raw.read(1):
            raise ValueError('Raw bytes without a read receipt.')
    with (path/'ecg.csv').open(encoding='utf-8', newline='') as f:
        actual = list(csv.reader(f))[1:]
    if len(actual) != len(expected) or count != meta['received_ecg_samples']:
        raise ValueError('ECG row counts differ from the raw capture.')
    for row, values in zip(actual, expected):
        if len(row) != 7 or any(int(row[i]) != values[i] for i in (0,1,2,3,5,6)) or float(row[4]) != values[4]:
            raise ValueError('ECG values/indices/provenance differ from raw bytes.')
    if digest.hexdigest() != meta['raw_sha256'] or parser.finish() != meta['framer']:
        raise ValueError('Capture hash or framing statistics differ.')
    return dict(verified=True, received_ecg_samples=count, provenance=meta['provenance'])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list-ports', action='store_true')
    parser.add_argument('--port', help='Explicit port, e.g. COM8; no automatic open.')
    parser.add_argument('--seconds', type=float, default=60)
    parser.add_argument('--openview-closed', action='store_true')
    parser.add_argument('--output', type=Path, help='NEW directory; existing paths are rejected.')
    parser.add_argument('--verify', type=Path, help='Verify a previous capture without hardware.')
    args = parser.parse_args(argv)
    if args.verify:
        print(json.dumps(verify_capture(args.verify), indent=2))
        return 0
    if args.list_ports or not args.port:
        print(json.dumps(available_ports(), indent=2))
        return 0
    if not math.isfinite(args.seconds) or not 0 < args.seconds <= 3600:
        parser.error('seconds must be in (0,3600].')
    output = args.output or Path(__file__).resolve().parents[1]/'resultados_bitalino'/'p4_live_01a'/'capturas'/(
        datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid4().hex[:8])
    if output.exists():
        parser.error('Output exists; choose a new capture directory.')
    with SerialConnection(args.port, openview_closed=args.openview_closed) as source:
        metadata = capture(source, output, args.seconds,
                           provenance=dict(kind='serial_real', hardware='HealthyPi 5 declared by operator', port=args.port))
    print(json.dumps(dict(output=str(output),status=metadata['status'],
                         received_ecg_samples=metadata['received_ecg_samples'],
                         sampling_rate_hz=None), indent=2))
    return 0 if metadata['status'] == 'completed' else 2


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f'Acquisition stopped: {exc}')
