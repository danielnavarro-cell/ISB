"""Causal integration checks: controlled data and read-only 01A real capture."""
import csv
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
from unittest.mock import patch

import numpy as np
import pytest
from scipy.signal import sosfilt, sosfilt_zi

from ecg_replay import CausalProcessor, ReplayConfig
from healthypi_processing import Frequency, LiveConfig, HealthyPiProcessor, WireProcessor, filter_response
from healthypi_live import ProcessingTap, live_capture

CAPTURE=Path(__file__).resolve().parents[2]/'resultados_bitalino/p4_live_01a/capturas/real_60s_01'


def config(fs=128,**kwargs):
    return LiveConfig(Frequency(fs,'manual','controlled test scenario, not firmware certification'),**kwargs)


def signal(fs=128):
    t=np.arange(fs*12)/fs
    values=512+10*np.sin(2*np.pi*.3*t)
    for beat in np.arange(.5,12,.8):values+=300*np.exp(-.5*((t-beat)/.015)**2)
    return np.rint(values).astype(np.int32)


def process_chunks(raw,cfg,sizes):
    e=HealthyPiProcessor('test',cfg)
    cursor=0;i=0
    while cursor<len(raw):
        end=min(len(raw),cursor+sizes[i%len(sizes)])
        e.push(raw[cursor:end],start=cursor,host_elapsed_s=end/cfg.frequency.hz)
        assert all(w.end_sample<=end for w in e.quality_windows())
        assert all(p<end for p in e.peaks)
        cursor=end;i+=1
    e.finish()
    return e


@pytest.mark.parametrize('fs',[125,128])
@pytest.mark.parametrize('sizes',[[1],[7,13,29,128],[100000]])
def test_filter_and_peaks_invariant_and_rr_use_configured_fs(fs,sizes):
    raw=signal(fs)
    one=process_chunks(raw,config(fs),[len(raw)])
    split=process_chunks(raw,config(fs),sizes)
    reference=CausalProcessor(fs,ReplayConfig(mains_hz=0))
    expected,_=sosfilt(reference.sos,raw,zi=sosfilt_zi(reference.sos)*raw[0])
    np.testing.assert_array_equal(split.raw,raw)
    np.testing.assert_allclose(split.filtered,expected,rtol=0,atol=1e-10)
    np.testing.assert_array_equal(split.peaks,one.peaks)
    assert len(split.peaks)>5 and np.all(np.diff(split.peaks)>0)
    np.testing.assert_allclose(split.rr_ms,np.diff(split.peaks)/fs*1000,rtol=0,atol=1e-12)
    assert split.summary()['bpm']==60000/np.mean(split.rr_ms)
    assert split.summary()['experimental'] and split.summary()['fs_uncertain']
    assert split.summary()['confirmed_lost_samples'] is None
    assert np.isfinite(split.filtered).all()
    assert [w.metrics for w in split.quality_windows()]==[w.metrics for w in one.quality_windows()]
    # HealthyPi v2 confirms derivative-energy maxima, not each positive sample maximum.
    assert all(0<=e['confirmation_delay_samples']<=round(.08*fs)+1 for e in split.events)
    assert all(e['confirmation_delay_nominal_ms']==e['confirmation_delay_samples']*1000/fs for e in split.events)


@pytest.mark.parametrize('fs',[125,128])
def test_notch_near_nyquist_requires_review_and_is_stable(fs):
    r=filter_response(fs,60)
    assert r['stable'] and r['max_pole_radius']<1
    assert r['max_notch_change_0_5_to_40_db']<1
    assert r['response_db']['60.0'] < -150
    with pytest.raises(ValueError):config(fs,notch_hz=60)
    raw=signal(fs)
    e=process_chunks(raw,config(fs,notch_hz=60,notch_reviewed=True),[1,23,256])
    one=process_chunks(raw,config(fs,notch_hz=60,notch_reviewed=True),[len(raw)])
    np.testing.assert_allclose(e.filtered,one.filtered,rtol=0,atol=1e-10)
    assert np.isfinite(e.filtered).all()
    assert config(fs).notch_hz==0


def test_frequency_and_provenance_are_not_guessed():
    for fs in (None,0,True,float('nan'),float('inf'),99):
        with pytest.raises(ValueError):Frequency(fs,'manual','reason')
    with pytest.raises(ValueError):Frequency(128,'auto','reason')
    with pytest.raises(ValueError):Frequency(128,'manual','')
    for source in ('verified_spec','manual','estimate'):
        assert as_source(source)==source
    with pytest.raises(ValueError):config(100,notch_hz=60,notch_reviewed=True)


def as_source(source):
    return HealthyPiProcessor('test',LiveConfig(Frequency(128,source,'test evidence'))).summary()['config']['frequency']['source']


def test_no_future_prefix_depends_on_observed_samples_only():
    raw=signal();other=raw.copy();other[640:]+=100000
    a=HealthyPiProcessor('a',config());b=HealthyPiProcessor('b',config())
    for start in range(0,640,64):
        a.push(raw[start:start+64],start=start,host_elapsed_s=(start+64)/128)
        b.push(other[start:start+64],start=start,host_elapsed_s=(start+64)/128)
    np.testing.assert_array_equal(a.filtered,b.filtered)
    np.testing.assert_array_equal(a.peaks,b.peaks)
    assert a.quality_windows()==b.quality_windows()
    assert len(a.quality_windows())==1 and a.quality_windows()[0].end_sample==640


def test_known_gap_resets_filter_quality_and_breaks_rr_without_filling():
    raw=signal()
    e=HealthyPiProcessor('test',config())
    e.push(raw[:700],start=0,host_elapsed_s=6)
    count=len(e.events)
    assert count>0
    e.push(raw[700:],start=700,host_elapsed_s=13,continuity_epoch=3)
    e.finish()
    assert len(e.events)>count
    assert e.events[count]['rr_previous_ms'] is None
    assert len(e.rr_ms)==len(e.events)-2
    assert len(e.raw)==len(raw) and e.boundaries[0]['received_index']==700
    assert all(not(w.start_sample<700<w.end_sample) for w in e.quality_windows())
    assert e.quality_windows()[1].complete is False
    ref=CausalProcessor(128,ReplayConfig(mains_hz=0));expected,_=ref.process(raw[700:],0)
    np.testing.assert_allclose(e.filtered[700:],expected,rtol=0,atol=1e-10)


def test_bad_host_order_duplicates_dtype_and_reconnect_do_not_mix_sessions():
    e=HealthyPiProcessor('one',config())
    raw=signal()
    e.push(raw[:64],start=0,host_elapsed_s=1)
    for start,t,x in [(0,2,raw[:10]),(65,2,raw[:10]),(64,.9,raw[:10]),(64,2,np.array([float('nan')]))]:
        with pytest.raises(ValueError):e.push(x,start=start,host_elapsed_s=t)
    e.finish('disconnected')
    with pytest.raises(ValueError):e.push(raw[:10],start=64,host_elapsed_s=3)
    other=HealthyPiProcessor('two',config())
    assert other.cursor==0 and not other.events and not other.quality_windows()
    assert other.capture_id!=e.capture_id


def test_quality_uses_raw_and_distinguishes_noise_transport_and_unknown_loss():
    rng=np.random.default_rng(3)
    raw=np.rint(1000*np.sin(2*np.pi*55*np.arange(640)/128)+rng.normal(0,1,640)).astype(np.int32)
    e=process_chunks(raw,config(),[17])
    assert 'possible_hf_noise' in e.quality_windows()[0].flags
    assert not e.summary()['adc_saturation_assessed']
    assert not e.summary()['device_continuity_assessed']
    assert e.summary()['confirmed_lost_samples'] is None
    flat=process_chunks(np.full(640,100,dtype=np.int32),config(),[128])
    assert flat.quality_windows()[0].status=='invalid'


def test_wire_bridge_keeps_byte_offsets_and_blocks_reordered_batch():
    payload=struct.pack('<i',200)+b'\0'*18
    packet=b'\x0a\xfa\x16\0\x02'+payload+b'\0\x0b'
    w=WireProcessor('test',[config(125),config(128)])
    w.feed(packet[:10],.1);w.feed(packet[10:]+b'bad'+packet,.2)
    result=w.finish()
    assert result['transport']['framed_packets']==2
    assert result['transport']['discarded_bytes']==3
    assert all(e.cursor==2 and len(e.boundaries)==1 for e in w.engines)
    assert result['confirmed_lost_samples'] is None


def test_live_tap_disconnect_preserves_capture_and_serial_context_closes(tmp_path):
    packet=b'\x0a\xfa\x16\0\x02'+struct.pack('<i',-123)+b'\0'*18+b'\0\x0b'
    class Source:
        n=0
        def read(self,size):
            self.n+=1
            if self.n==1:return packet
            raise OSError('controlled disconnect')
    source=Source()
    with patch('healthypi_live.SerialConnection') as connection:
        connection.return_value.__enter__.return_value=source
        wire,summary=live_capture('COM8',[config()],tmp_path/'new',1,openview_closed=True)
        connection.return_value.__exit__.assert_called_once()
    assert summary['status']=='disconnected' and wire.engines[0].raw.tolist()==[-123]
    assert json.loads((tmp_path/'new/wire_capture/metadata.json').read_text())['status']=='failed'
    assert (tmp_path/'new/wire_capture/raw.bin').read_bytes()==packet
    with pytest.raises(ValueError):wire.engines[0].push(np.array([2]),start=1,host_elapsed_s=2)


def test_processing_failure_does_not_erase_bytes_already_read_from_usb(tmp_path):
    packet=b'\x0a\xfa\x16\0\x02'+struct.pack('<i',123)+b'\0'*18+b'\0\x0b'
    class Source:
        n=0
        def read(self,size):
            self.n+=1
            if self.n<=2:return packet
            raise OSError('disconnect after two actual reads')
    with patch('healthypi_live.SerialConnection') as connection,patch('healthypi_live.WireProcessor.feed',side_effect=ValueError('controlled DSP failure')):
        connection.return_value.__enter__.return_value=Source()
        wire,summary=live_capture('COM8',[config()],tmp_path/'isolated',1,openview_closed=True)
    assert (tmp_path/'isolated/wire_capture/raw.bin').read_bytes()==packet*2
    assert summary['status']=='failed' and summary['error_type']=='ValueError'
    assert wire.engines[0].finished


@pytest.mark.parametrize('fs',[125,128])
def test_original_real_capture_stays_identical_for_every_block_partition(fs):
    if not CAPTURE.exists():pytest.skip('Private original HealthyPi capture unavailable.')
    files={p:hashlib.sha256(p.read_bytes()).hexdigest() for p in CAPTURE.iterdir() if p.is_file()}
    with (CAPTURE/'ecg.csv').open() as f:raw=np.array([int(r['adc_count']) for r in csv.DictReader(f)],dtype=np.int32)
    assert len(raw)==7690
    one=process_chunks(raw,config(fs),[len(raw)])
    for sizes in ([1],[3,29,128,257]):
        split=process_chunks(raw,config(fs),sizes)
        np.testing.assert_array_equal(split.raw,raw)
        np.testing.assert_allclose(split.filtered,one.filtered,rtol=0,atol=1e-10)
        np.testing.assert_array_equal(split.peaks,one.peaks)
        np.testing.assert_allclose(split.rr_ms,one.rr_ms,rtol=0,atol=1e-12)
        assert split.quality_windows()==one.quality_windows()
    assert all(hashlib.sha256(p.read_bytes()).hexdigest()==digest for p,digest in files.items())


def test_new_live_recording_replays_exact_online_filter_peaks_rr_and_quality():
    directory=os.getenv('IMPULSO_HP5_LIVE_RESULT')
    if not directory:pytest.skip('No new live processing result supplied.')
    directory=Path(directory)
    meta=json.loads((directory/'wire_capture/metadata.json').read_text())
    assert meta['provenance']['kind']=='serial_real' and meta['received_ecg_samples']>0
    wire=WireProcessor(meta['capture_id'],[config(125),config(128)])
    with (directory/'wire_capture/raw.bin').open('rb') as raw,(directory/'wire_capture/reads.jsonl').open() as receipts:
        for line in receipts:
            read=json.loads(line)
            assert raw.tell()==read['byte_offset']
            wire.feed(raw.read(read['bytes']),read['elapsed_s'])
    wire.finish()
    for i,engine in enumerate(wire.engines):
        dest=directory/f'fs_{engine.fs:g}_{i}'
        with (dest/'senal.csv').open() as f:signal_rows=list(csv.DictReader(f))
        with (dest/'picos_rr.csv').open() as f:peaks=list(csv.DictReader(f))
        np.testing.assert_array_equal(engine.raw,[int(r['original_adc']) for r in signal_rows])
        np.testing.assert_allclose(engine.filtered,[float(r['filtered_adc_derived']) for r in signal_rows],rtol=0,atol=1e-10)
        np.testing.assert_array_equal(engine.peaks,[int(r['received_sample']) for r in peaks])
        np.testing.assert_allclose(engine.rr_ms,[float(r['rr_previous_ms']) for r in peaks if r['rr_previous_ms']],rtol=0,atol=1e-12)
        quality=json.loads((dest/'calidad.json').read_text())
        assert [w.start_sample for w in engine.quality_windows()]==[w['start_sample'] for w in quality]
        assert [w.status for w in engine.quality_windows()]==[w['status'] for w in quality]
