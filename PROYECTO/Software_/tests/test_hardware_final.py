"""Controlled synthetic timing/shape tests, never clinical hardware validation."""
from pathlib import Path
import numpy as np
import pytest
from healthypi_processing import HealthyPiProcessor,LiveConfig,Frequency


def synthetic_ecg(fs,negative=False):
    t=np.arange(round(18*fs))/fs
    # Independent synthetic labels are declared before running any detector.
    beats=np.cumsum([2.5,.8,1.1,.7,.9,1.05,.75,.85,1.0,.8,.7,1.1,.9,.75,.95,.85])
    signal=.01*np.sin(2*np.pi*.25*t)
    for at in beats:
        signal+=(-1 if negative else 1)*np.exp(-.5*((t-at)/.013)**2)
        signal+=.8*np.exp(-.5*((t-at-.36)/.09)**2)  # broad T, not an annotated R
    return np.rint(signal*10000).astype(np.int32),np.rint(beats*fs).astype(int)


def run(raw,fs,sizes=(29,)):
    engine=HealthyPiProcessor('controlled',LiveConfig(Frequency(fs,'manual','synthetic unit fixture')))
    cursor=block=0
    while cursor<len(raw):
        stop=min(len(raw),cursor+sizes[block%len(sizes)])
        engine.push(raw[cursor:stop],start=cursor,host_elapsed_s=stop/fs)
        cursor=stop;block+=1
    engine.finish()
    return engine


@pytest.mark.parametrize('fs',[125,128])
@pytest.mark.parametrize('negative',[False,True])
def test_r_polarity_and_broad_t_do_not_create_extra_beats(fs,negative):
    raw,truth=synthetic_ecg(fs,negative)
    engine=run(raw,fs)
    # Causal filtered fiducials have phase delay; this is a synthetic timing tolerance.
    assert len(engine.peaks)==len(truth)
    assert np.max(abs(engine.peaks-truth))/fs<=.08


def test_band_limited_noise_is_not_treated_as_a_clean_qrs_train():
    from scipy.signal import butter,sosfilt
    fs=128;rng=np.random.default_rng(412)
    noise=sosfilt(butter(3,[2,35],btype='bandpass',fs=fs,output='sos'),rng.normal(0,1000,60*fs))
    engine=run(np.rint(noise).astype(np.int32),fs)
    # Not an accuracy claim; controlled noise contains no generated cardiac complexes.
    assert len(engine.peaks)<=6


@pytest.mark.parametrize('fs',[125,128])
@pytest.mark.parametrize('sizes',[(1,),(3,17,49),(100000,)])
def test_causal_filter_integrity_indices_and_variable_confirmation(fs,sizes):
    from ecg_replay import CausalProcessor,ReplayConfig
    raw,_=synthetic_ecg(fs)
    engine=run(raw,fs,sizes)
    reference=CausalProcessor(fs,ReplayConfig(mains_hz=0),source='healthypi5')
    expected,_=reference.process(raw,0)
    np.testing.assert_array_equal(engine.raw,raw)
    np.testing.assert_allclose(engine.filtered,expected,rtol=0,atol=1e-10)
    np.testing.assert_allclose(engine.display,reference.last_display,rtol=0,atol=1e-10)
    one=run(raw,fs,(len(raw),))
    np.testing.assert_array_equal(engine.peaks,one.peaks)
    np.testing.assert_allclose(engine.rr_ms,np.diff(engine.peaks)/fs*1000)
    assert all(0<=e['received_sample']<=e['confirmed_received_sample']<len(raw) for e in engine.events)
    assert np.all(np.diff(engine.peaks)>0)


def test_detector_uses_only_prefix_and_rejects_nonconsecutive_samples():
    from healthypi_qrs import HealthyPiQRSDetector
    x,_=synthetic_ecg(128);other=x.copy();other[1000:]*=-3
    a=HealthyPiQRSDetector(128);b=HealthyPiQRSDetector(128)
    assert a.feed(x[:1000],0)==b.feed(other[:1000],0)
    with pytest.raises(ValueError):a.feed(x[1000:1100],1001)
    with pytest.raises(ValueError):a.feed(np.array([np.nan]),1000)
    assert a.processed==1000


@pytest.mark.parametrize('bpm',[45,100,180])
def test_detector_does_not_force_a_target_heart_rate(bpm):
    fs=128;t=np.arange(22*fs)/fs
    truth=np.rint(np.arange(2.5,21,60/bpm)*fs).astype(int)
    signal=sum(np.exp(-.5*((t-p/fs)/.015)**2) for p in truth)
    engine=run(np.rint(signal*10000).astype(np.int32),fs)
    assert len(engine.peaks)==len(truth)
    assert np.max(abs(engine.peaks-truth))/fs<=.08


def test_actual_hardware_metadata_does_not_authorize_ml():
    import json
    from ecg_import import load_ecg_file
    from ecg_system import summarize_compatibility
    from xgboost_integration import ECGMetadata
    root=Path(__file__).resolve().parents[2]
    saved=json.loads((root/'resultados_bitalino/p4_system_final_integration/BITALINO_COMPATIBILIDAD.json').read_text())
    for row in saved:
        assert row['unit']=='ADC' and row['adc_bits_header']==10 and not row['policy']['classification_candidate']
    path=root/'Data/BASAL/BASALD1.txt'
    _,fs,meta=load_ecg_file(path.read_bytes(),full_record=True)
    assert fs==1000 and meta['unit']=='ADC' and summarize_compatibility(meta)['policy']=='ecg_only'
    with pytest.raises(ValueError):ECGMetadata('hardware','experimental','0'*64,database='bitalino',unit='ADC',fs=1000).validate()
