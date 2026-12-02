"""Synthetic wire fixtures derived from pinned ProtoCentral sources, not ECG validation.

golden_type2 is a hand-written 29-byte frame, not built by the decoder. Type 3
fixtures pack the documented 8 ECG + 4 BioZ int32 LE + 2 vital bytes. Amplitude
extrema test signed wire arithmetic, not the biological/sensor operating range.
Optional real capture tests use a LOCAL external directory, never repository ECG.
"""
import csv
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import random
import struct
from unittest.mock import Mock, patch

import pytest

from healthypi_protocol import HealthyPiFramer, Frame, decode_ecg
from healthypi_reader import capture, verify_capture, assert_openview_closed, SerialConnection


GOLDEN_TYPE2 = bytes.fromhex(
    '0a fa 16 00 02 fe ff ff ff '
    '00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 '
    '00 0b')


def wire(packet_type, payload, *, padded=True):
    return b'\x0a\xfa'+struct.pack('<H', len(payload))+bytes([packet_type])+payload+(b'\x00\x0b' if padded else b'\x0b')


def type3(values):
    return wire(3, struct.pack('<8i4iBB', *values, 111, 222, 333, 444, 75, 16))


def decoded(frames):
    result = []
    for frame in frames:
        batch = decode_ecg(frame, len(result), 'synthetic-capture')
        if batch:
            result.extend(batch.samples)
    return result


@pytest.mark.parametrize('split', range(30))
def test_handwritten_type2_fragmented_at_every_boundary(split):
    assert len(GOLDEN_TYPE2) == 29
    parser = HealthyPiFramer()
    frames = parser.feed(GOLDEN_TYPE2[:split], .01)+parser.feed(GOLDEN_TYPE2[split:], .02)
    assert decoded(frames) == [-2]
    batch = decode_ecg(frames[0], 0, 'synthetic-capture')
    assert batch.unit == 'ADC' and batch.channel == 'ecg'
    assert batch.sampling_rate_hz is None and batch.lead is None
    assert batch.acquisition_time_s is None and batch.acquisition_start_index is None
    assert parser.stats.framed_packets == 1 and parser.stats.discarded_bytes == 0


def test_type3_signed_endianness_aux_channels_never_enter_ecg():
    values = [-2147483648, -2, -1, 0, 1, 65536, 0x0afa0b00, 2147483647]
    parser = HealthyPiFramer()
    frame, = parser.feed(type3(values), .1)
    batch = decode_ecg(frame, 90, 'synthetic')
    assert list(batch.samples) == values and batch.received_end_index == 98
    assert batch.received_elapsed_s == .1 and len(frame.payload) == 50


@pytest.mark.parametrize('seed', range(8))
def test_concat_random_chunks_markers_inside_payload_and_original_byte_offsets(seed):
    stream = GOLDEN_TYPE2 + type3([0x0afa0b00]*8) + wire(4, b'\xff'*19) + GOLDEN_TYPE2
    parser = HealthyPiFramer()
    rng = random.Random(seed)
    frames = []
    index = 0
    while index < len(stream):
        size = rng.randint(1, 19)
        frames.extend(parser.feed(stream[index:index+size], index*.0001))
        index += size
    assert decoded(frames) == [-2]+[0x0afa0b00]*8+[-2]
    assert [f.stream_byte_offset for f in frames] == [0,29,86,112]
    assert [f.packet_index for f in frames] == [0,1,2,3]
    assert parser.finish()['partial_at_end_bytes'] == 0


@pytest.mark.parametrize('padded', [False, True])
def test_official_openview_footer_variants(padded):
    payload = GOLDEN_TYPE2[5:27]
    assert decoded(HealthyPiFramer().feed(wire(2,payload,padded=padded),0)) == [-2]


def test_noise_invalid_lengths_invalid_footer_resynchronize_without_padding():
    bad_length = b'\x0a\xfa\xff\xff\x02'
    # 20-byte legacy layout is NOT silently interpreted as the 22-byte layout.
    unconfirmed = wire(2,b'\x00'*20)
    wrong_tail = GOLDEN_TYPE2[:-2]+b'\x33\x44'
    stream = b'boot log\r\n'+bad_length+unconfirmed+wrong_tail+GOLDEN_TYPE2
    parser = HealthyPiFramer()
    frames = parser.feed(stream,0)
    assert decoded(frames) == [-2]
    assert frames[0].stream_byte_offset == len(stream)-29
    assert frames[0].continuity_epoch > 0
    stats = parser.finish()
    assert stats['invalid_length'] == 2 and stats['invalid_footer'] == 1
    assert stats['discarded_bytes'] == len(stream)-29


def test_unknown_types_do_not_become_ecg_and_timeout_and_tail_are_explicit():
    parser = HealthyPiFramer()
    unknown, = parser.feed(wire(0x55,b'anything'),0)
    assert decode_ecg(unknown,0,'test') is None
    assert parser.feed(GOLDEN_TYPE2[:10],.1) == ()
    assert parser.feed(b'',.7) == ()
    assert parser.stats.timed_out_candidates == 1
    assert decoded(parser.feed(GOLDEN_TYPE2,.8)) == [-2]
    parser.feed(GOLDEN_TYPE2[:12],.9)
    stats = parser.finish()
    assert stats['partial_at_end_bytes'] == 12
    assert parser.finish() == stats
    with pytest.raises(ValueError):parser.feed(b'',1)


def test_bad_clock_and_input_are_rejected():
    parser = HealthyPiFramer()
    for t in (True, -1, float('nan'), float('inf')):
        with pytest.raises(ValueError):parser.feed(b'', t)
    with pytest.raises(TypeError):parser.feed('ECG',0)
    parser.feed(b'',1)
    with pytest.raises(ValueError):parser.feed(b'',.9)
    with pytest.raises(ValueError):decode_ecg(Frame(0,0,3,b'\0'*10,0,0),0,'test')


class Clock:
    def __init__(self):self.now = 0.
    def __call__(self):return self.now


class FakeSerial:
    def __init__(self, chunks, clock):self.chunks = iter(chunks);self.clock = clock
    def read(self, size):
        self.clock.now += .1
        return next(self.chunks,b'')


def test_capture_reconstructs_exact_raw_and_indices_and_never_invents_fs(tmp_path):
    clock = Clock()
    stream = GOLDEN_TYPE2+wire(4,b'\0'*19)+type3(range(8))
    source = FakeSerial([stream[:4],stream[4:31],stream[31:]],clock)
    dest = tmp_path/'new_capture'
    meta = capture(source,dest,1,provenance={'kind':'synthetic_test'},clock=clock)
    assert meta['status'] == 'completed' and meta['received_ecg_samples'] == 9
    assert (dest/'raw.bin').read_bytes() == stream
    assert meta['raw_sha256'] == hashlib.sha256(stream).hexdigest()
    assert meta['sampling_rate_hz'] is None and meta['confirmed_lost_samples'] is None
    assert meta['known_non_ecg_packets'] == 1 and meta['serial_commands_sent'] == 0
    assert verify_capture(dest)['received_ecg_samples'] == 9
    with (dest/'ecg.csv').open() as f:rows=list(csv.DictReader(f))
    assert [int(r['received_index']) for r in rows] == list(range(9))
    assert [int(r['adc_count']) for r in rows] == [-2]+list(range(8))
    with pytest.raises(FileExistsError):capture(source,dest,1,provenance={'kind':'synthetic_test'},clock=clock)
    (dest/'ecg.csv').write_text((dest/'ecg.csv').read_text().replace(',-2',',-3'))
    with pytest.raises(ValueError):verify_capture(dest)


def test_timeout_is_reproducible_from_receipts_and_partial_tail(tmp_path):
    clock = Clock()
    class Source:
        n=0
        def read(self,size):
            self.n+=1
            clock.now += .7 if self.n==2 else .1
            return {1:GOLDEN_TYPE2[:10],2:GOLDEN_TYPE2,3:GOLDEN_TYPE2[:8]}.get(self.n,b'')
    dest=tmp_path/'gap'
    meta=capture(Source(),dest,1,provenance={'kind':'synthetic_test'},clock=clock)
    assert meta['framer']['timed_out_candidates']==1
    assert meta['framer']['partial_at_end_bytes']==8
    assert verify_capture(dest)['received_ecg_samples']==1


def test_disconnection_preserves_partial_capture_and_interruption_stops(tmp_path):
    clock=Clock()
    source=FakeSerial([GOLDEN_TYPE2],clock)
    count=0
    def disconnected(size):
        nonlocal count
        count+=1;clock.now+=.1
        if count==1:return GOLDEN_TYPE2
        raise OSError('synthetic disconnect')
    source.read=disconnected
    with pytest.raises(OSError):capture(source,tmp_path/'failed',1,provenance={'kind':'synthetic_test'},clock=clock)
    assert verify_capture(tmp_path/'failed')['received_ecg_samples']==1
    meta=json.loads((tmp_path/'failed/metadata.json').read_text())
    assert meta['status']=='failed' and meta['error_type']=='OSError'
    source.read=Mock(side_effect=KeyboardInterrupt)
    meta=capture(source,tmp_path/'interrupted',1,provenance={'kind':'synthetic_test'},clock=clock)
    assert meta['status']=='interrupted' and meta['received_ecg_samples']==0


def test_openview_process_guard_and_serial_closes_on_errors():
    with pytest.raises(PermissionError):assert_openview_closed(False,process_names=[])
    for name in ('OpenView.exe','protocentral_openview.exe','OpenView3.exe'):
        with pytest.raises(PermissionError):assert_openview_closed(True,process_names=[name])
    assert_openview_closed(True,process_names=['other.exe'])
    connection=Mock()
    serial=Mock();serial.Serial.return_value=connection
    with patch('healthypi_reader.assert_openview_closed'),patch('healthypi_reader.serial_api',return_value=(serial,None)),patch('healthypi_reader.available_ports',return_value=[{'port':'COM8'}]):
        with pytest.raises(RuntimeError):
            with SerialConnection('COM8',openview_closed=True):raise RuntimeError('consumer failure')
        connection.close.assert_called_once()
        connection.write.assert_not_called()
        connection.reset_input_buffer.assert_not_called()
        assert connection.dtr is True and connection.rts is False
        connection.reset_mock();connection.open.side_effect=OSError('port busy')
        with pytest.raises(OSError):
            with SerialConnection('COM8',openview_closed=True):pass
        connection.close.assert_called_once()


@pytest.mark.parametrize('stdout,returncode', [('[]',1),('not json',0),('"OpenView.exe"',0)])
def test_unverifiable_process_check_never_authorizes_port(stdout,returncode):
    import healthypi_reader
    if healthypi_reader.os.name!='nt':pytest.skip('Windows process-check path.')
    result=Mock(stdout=stdout,returncode=returncode)
    with patch('healthypi_reader.subprocess.run',return_value=result):
        with pytest.raises(RuntimeError):assert_openview_closed(True)


def test_no_serial_object_is_opened_if_selected_port_is_missing():
    serial=Mock()
    with patch('healthypi_reader.assert_openview_closed'),patch('healthypi_reader.serial_api',return_value=(serial,None)),patch('healthypi_reader.available_ports',return_value=[{'port':'COM7'}]):
        with pytest.raises(OSError):
            with SerialConnection('COM8',openview_closed=True):pass
        serial.Serial.assert_not_called()


def test_real_capture_when_explicitly_available():
    directory=os.getenv('IMPULSO_HP5_REAL_CAPTURE_DIR')
    if not directory:pytest.skip('No real HealthyPi USB capture supplied; synthetic tests are not hardware evidence.')
    checked=verify_capture(Path(directory))
    assert checked['provenance']['kind']=='serial_real'
    assert checked['received_ecg_samples']>0


@pytest.mark.parametrize('chunk_size',[1,29,128,4096])
def test_real_clean_capture_is_independent_of_usb_read_partition(chunk_size):
    directory=os.getenv('IMPULSO_HP5_REAL_CAPTURE_DIR')
    if not directory:pytest.skip('Real wire capture unavailable.')
    directory=Path(directory)
    meta=json.loads((directory/'metadata.json').read_text())
    if meta['framer']['invalid_candidates'] or meta['framer']['discarded_bytes']:
        pytest.skip('This partition-invariance check requires a clean real stream; receipt replay tests corruption separately.')
    parser=HealthyPiFramer()
    values=[]
    with (directory/'raw.bin').open('rb') as f:
        while data:=f.read(chunk_size):
            values.extend(decoded(parser.feed(data,0)))
    with (directory/'ecg.csv').open() as f:expected=[int(r['adc_count']) for r in csv.DictReader(f)]
    assert values==expected
    assert parser.finish()==meta['framer']
