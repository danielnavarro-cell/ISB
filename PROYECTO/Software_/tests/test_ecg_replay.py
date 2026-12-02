"""Deterministic clock and sample-prefix contracts for recorded ECG replay."""
from pathlib import Path
import hashlib
from unittest.mock import patch
import numpy as np
import pytest
from scipy.signal import sosfilt, sosfilt_zi

from ecg_replay import ECGReplay, ReplayConfig, CausalProcessor, OnlinePeakDetector
from p4_charts import replay_figure


class Clock:
    def __init__(self):
        self.now=0.

    def __call__(self):
        return self.now

    def add(self, seconds):
        self.now+=seconds


def signal(fs=1000, seconds=6.037):
    t=np.arange(round(fs*seconds))/fs
    return .03*np.sin(2*np.pi*.3*t)+sum(np.exp(-.5*((t-b)/.015)**2) for b in np.arange(.5,seconds,.8))


def test_exact_order_catch_up_repeated_poll_and_final_short_block():
    clock=Clock()
    raw=signal()
    replay=ECGReplay(raw,1000,clock=clock)
    assert replay.state=='listo' and replay.cursor==0 and replay.block_size==250
    replay.start()
    replay.start()  # Idempotent: never reset clock/cursor or create another engine.
    clock.add(.249)
    assert replay.advance()==[] and replay.cursor==0
    clock.add(.001)
    blocks=replay.advance()
    assert [(b.start,b.stop) for b in blocks]==[(0,250)]
    clock.add(1.131)  # delayed UI: deliver every pending full block, not last only
    blocks+=replay.advance()
    assert replay.cursor==1250 and replay.advance()==[]
    clock.add(20)
    blocks+=replay.advance()
    assert replay.state=='finalizado' and replay.cursor==len(raw)
    assert blocks[-1].stop==len(raw) and len(blocks[-1].samples)==37
    np.testing.assert_array_equal(np.concatenate([b.samples for b in blocks]),raw)
    assert [b.start for b in blocks]==list(range(0,len(raw),250))
    assert replay.advance()==[] and replay.metrics['processed_samples']==len(raw)


def test_pause_resume_stop_restart_keep_one_source_and_do_not_advance():
    clock=Clock()
    replay=ECGReplay(signal(),1000,clock=clock)
    source=replay.raw
    replay.start()
    clock.add(.51)
    replay.advance()
    replay.pause()
    cursor=replay.cursor
    frozen=replay.elapsed_s
    clock.add(100)
    assert replay.advance()==[] and replay.cursor==cursor and replay.elapsed_s==frozen
    replay.resume()
    clock.add(.25)
    replay.advance()
    assert replay.cursor==750
    replay.stop()
    clock.add(100)
    assert replay.advance()==[] and replay.state=='detenido' and replay.cursor==750
    replay.restart()
    assert replay.raw is source and replay.cursor==0 and replay.peaks.size==0
    assert replay.state=='listo' and replay.elapsed_s==0 and np.isnan(replay.filtered).all()
    replay.start()
    clock.add(.25)
    assert replay.advance()[0].start==0


@pytest.mark.parametrize('fs',[100,360,1000])
@pytest.mark.parametrize('mains',[0,50,60])
def test_filter_state_matches_one_pass_sosfilt_and_not_future(fs,mains):
    raw=signal(fs)
    processor=CausalProcessor(fs,ReplayConfig(mains_hz=mains))
    zi=sosfilt_zi(processor.sos)*raw[0]
    expected,_=sosfilt(processor.sos,raw,zi=zi)
    parts=[]
    for start in range(0,len(raw),37):
        filtered,_=processor.process(raw[start:start+37],start)
        parts.append(filtered)
    np.testing.assert_allclose(np.concatenate(parts),expected,rtol=1e-12,atol=1e-12)
    assert processor.processed==len(raw)
    with pytest.raises(ValueError,match='orden'):
        processor.process(raw[:10],0)


def test_incremental_peak_at_block_boundary_once_and_without_future():
    detector=OnlinePeakDetector(1000,max_bpm=200)
    raw=np.zeros(2000)
    raw[[249,1249,1749]]=10
    assert detector.feed(raw[:250],0)==[]  # no right-hand sample yet, and warmup
    assert detector.feed(raw[250:1250],250)==[]  # 1249 awaits sample 1250
    events=detector.feed(raw[1250:],1250)
    assert events==[(1249,1250),(1749,1750)]
    assert len({p for p,_ in events})==len(events)
    assert all(confirmed==p+1 for p,confirmed in events)


def test_identical_prefix_has_identical_filter_peaks_rr_and_plot():
    clock=Clock()
    a=signal()
    b=a.copy()
    b[3000:]=1000*np.cos(np.arange(len(b)-3000))
    left=ECGReplay(a,1000,clock=clock)
    right=ECGReplay(b,1000,clock=clock)
    left.start();right.start()
    clock.add(3)
    left.advance();right.advance()
    np.testing.assert_array_equal(left.filtered[:3000],right.filtered[:3000])
    np.testing.assert_array_equal(left.peaks,right.peaks)
    assert left.metrics==right.metrics and left.cursor==right.cursor==3000
    assert np.isnan(left.filtered[3000:]).all()
    assert len(left.peaks)>=2
    np.testing.assert_allclose(left.rr_ms,np.diff(left.peaks))
    assert left.metrics['bpm']==pytest.approx(60000/np.mean(left.rr_ms))
    assert all(event.confirmed_sample<3000 for event in left.events)
    assert all(event.latency_ms>=1 for event in left.events)
    fig=replay_figure(left)
    assert all(max(trace.x)<3 for trace in fig.data if len(trace.x))
    assert fig.layout.xaxis.range==(0,10)


def test_load_once_and_invalid_data_are_explicit():
    clock=Clock()
    data=('amplitud\n'+'\n'.join(map(str,signal()))).encode()
    from ecg_import import load_ecg_file
    with patch('ecg_replay.load_ecg_file',wraps=load_ecg_file) as load:
        replay=ECGReplay.from_file(data,ReplayConfig(),evaluation_id='test',clock=clock)
        replay.start()
        clock.add(1);replay.advance();replay.pause();replay.resume();replay.restart()
    assert load.call_count==1 and load.call_args.kwargs['full_record'] is True
    for bad in (np.full(6000,np.nan),np.ones(6000),np.ones(25)):
        with pytest.raises(ValueError):ECGReplay(bad,1000,clock=clock)
    with pytest.raises(ValueError):ECGReplay.from_file(b'amplitude\n1\nNaN',ReplayConfig())


@pytest.mark.parametrize('filename',['BASALD1.txt','BASAL D2.txt','BASAL D3.txt'])
def test_real_basals_finish_without_lost_samples_or_changed_originals(filename):
    path=Path(__file__).resolve().parents[2]/'Data/BASAL'/filename
    if not path.exists():pytest.skip('Local experimental record unavailable')
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    clock=Clock()
    replay=ECGReplay.from_file(path.read_bytes(),ReplayConfig(),clock=clock)
    assert replay.fs==1000 and replay.acquisition['channel']=='A2' and replay.acquisition['unit']=='ADC'
    replay.start()
    total=0
    for jump in (.25,1.113,.002,12.55,200):
        clock.add(jump)
        total+=sum(len(b.samples) for b in replay.advance())
    assert total==len(replay.raw)==replay.cursor and replay.state=='finalizado'
    np.testing.assert_array_equal(replay.rr_ms,np.diff(replay.peaks))
    assert len(replay.peaks)==len(set(replay.peaks)) and np.isfinite(replay.filtered).all()
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
