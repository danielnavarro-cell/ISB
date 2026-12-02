"""Synthetic technical SQI tests, not clinical validation."""
import json
import numpy as np
import pytest
from ecg_quality import assess_quality,StreamingQuality,QualityConfig,sample_validity_mask,beat_validity_mask


def ecg(seconds=10,fs=1000):
    t=np.arange(round(seconds*fs))/fs
    x=.02*np.sin(2*np.pi*.3*t)
    for p in np.arange(.6,seconds,.8):
        x+=np.exp(-.5*((t-p)/.012)**2)+.18*np.exp(-.5*((t-p-.25)/.06)**2)
    return x


ADC=dict(adc_resolution_bits=10,adc_min=0,adc_max=1023,adc_range_source='synthetic declared unsigned 10-bit')


def test_unmodified_synthetic_ecg_does_not_assert_clinical_normality():
    raw=ecg();before=raw.copy()
    report=assess_quality(raw,1000,'mV')
    assert len(report.windows)==2 and all(w.status=='no_flags' for w in report.windows)
    assert not report.metadata['continuity_assessed'] and not report.metadata['adc_saturation_assessed']
    assert sample_validity_mask(report).all()
    assert not sample_validity_mask(report,require_continuity=True).any()
    np.testing.assert_array_equal(raw,before)
    json.dumps(report.to_dict(),allow_nan=False)


@pytest.mark.parametrize('unit,value',[('mV',0),('ADC',512),('u. originales',5)])
def test_constant_raw_signal_reported_without_changing_import_rejection(unit,value):
    report=assess_quality(np.full(5000,value),1000,unit)
    assert 'constant' in report.windows[0].flags and report.windows[0].status=='invalid'
    assert not sample_validity_mask(report).any()


@pytest.mark.parametrize('unit,scale',[('mV',1e-5),('ADC',.1)])
def test_near_constant_threshold_is_unit_specific_and_configurable(unit,scale):
    x=scale*np.sin(np.arange(5000)/50)
    report=assess_quality(x,1000,unit)
    assert 'near_constant' in report.windows[0].flags
    unknown=assess_quality(x,1000,'u. originales')
    assert 'near_constant' not in unknown.windows[0].flags
    config=QualityConfig(near_constant_adc_span=1e-9,near_constant_mv_span=1e-9)
    assert 'near_constant' not in assess_quality(x,1000,unit,config=config).windows[0].flags


def test_saturation_only_with_known_applicable_resolution_and_range():
    x=512+100*ecg(5);x[1000:1300]=1023
    known=assess_quality(x,1000,'ADC',metadata=ADC)
    assert 'adc_rail_occupancy' in known.windows[0].flags
    assert known.windows[0].metrics['adc_rail_fraction']==pytest.approx(.06)
    for unit,meta in [('mV',ADC),('ADC',{}),('ADC',{'adc_resolution_bits':10}),
                      ('ADC',{**ADC,'adc_max':2047}),('ADC',{**ADC,'adc_range_source':''})]:
        report=assess_quality(x,1000,unit,metadata=meta)
        assert not report.metadata['adc_saturation_assessed']
        assert 'adc_rail_occupancy' not in report.windows[0].flags


def test_out_of_adc_range_not_confused_with_saturation():
    x=512+100*ecg(5);x[100]=2000
    w=assess_quality(x,1000,'ADC',metadata=ADC).windows[0]
    assert 'adc_out_of_range' in w.flags and 'adc_rail_occupancy' not in w.flags
    assert w.status=='invalid'


def test_controlled_high_frequency_noise_and_step_are_warnings_not_diagnoses():
    t=np.arange(5000)/1000
    noisy=ecg(5)+.6*np.sin(2*np.pi*100*t)
    w=assess_quality(noisy,1000,'mV').windows[0]
    assert 'possible_hf_noise' in w.flags and w.status=='compromised'
    step=ecg(5);step[2500:]+=10
    w=assess_quality(step,1000,'mV').windows[0]
    assert 'abrupt_change' in w.flags and 2500 in w.metrics['abrupt_change_samples']
    assert 'counter_discontinuity' not in w.flags


@pytest.mark.parametrize('bad',[np.nan,np.inf,-np.inf])
def test_non_finite_values_are_counted_never_interpolated(bad):
    x=ecg(5);x[30]=bad
    report=assess_quality(x,1000,'mV');w=report.windows[0]
    assert w.status=='invalid' and w.metrics['non_finite_samples']==1
    assert w.metrics['hf_ratio'] is None
    json.dumps(report.to_dict(),allow_nan=False)
    assert np.isnan(x[30]) if np.isnan(bad) else x[30]==bad


def test_insufficient_data_empty_pending_and_final_tail_are_not_good_quality():
    stream=StreamingQuality(1000,'mV')
    assert stream.snapshot().summary['status']=='insufficient'
    stream.push(ecg(1),0)
    assert stream.snapshot().windows==() and stream.snapshot().pending_samples==1000
    report=stream.finish()
    assert len(report.windows)==1 and not report.windows[0].complete
    assert report.windows[0].status=='insufficient' and not sample_validity_mask(report).any()
    assert assess_quality([],1000,'mV').summary['status']=='insufficient'


def test_continuity_from_explicit_counters_handles_wrap_and_window_boundary():
    x=ecg();seq=np.arange(len(x),dtype=int)%16
    meta=dict(counter_modulus=16,counter_source='synthetic')
    good=assess_quality(x,1000,'mV',metadata=meta,counters=seq)
    assert all(w.metrics['counter_discontinuities']==0 for w in good.windows)
    seq[5000:]=(seq[5000:]+1)%16
    report=assess_quality(x,1000,'mV',metadata=meta,counters=seq)
    assert report.windows[0].metrics['counter_discontinuities']==0
    assert report.windows[1].metrics['counter_discontinuity_samples']==[5000]
    assert 'counter_discontinuity' in report.windows[1].flags
    assert not any('lost_samples' in w.metrics for w in report.windows)
    # A reset/duplicate is a mismatch, not an invented number of losses.
    seq=np.arange(len(x),dtype=int);seq[4000:]-=1
    w=assess_quality(x,1000,'mV',counters=seq).windows[0]
    assert w.metrics['counter_discontinuities']==1


@pytest.mark.parametrize('fs',[100,360,1000])
def test_streaming_blocks_equal_offline_and_never_read_future(fs):
    x=ecg(12.25,fs);seq=np.arange(len(x),dtype=int)%16
    meta=dict(counter_modulus=16,counter_source='synthetic')
    offline=assess_quality(x,fs,'mV',metadata=meta,counters=seq)
    stream=StreamingQuality(fs,'mV',metadata=meta)
    for start in range(0,len(x),round(.25*fs)):
        end=min(start+round(.25*fs),len(x))
        stream.push(x[start:end],start,counters=seq[start:end])
        assert all(w.end_sample<=end for w in stream.snapshot().windows)
    assert stream.finish()==offline
    assert stream.finish()==offline
    assert offline.windows[-1].end_sample==len(x) and not offline.windows[-1].complete


def test_equal_prefix_different_future_has_identical_closed_quality():
    x=ecg();future=x.copy();future[5000:]=np.nan
    a,b=StreamingQuality(1000,'mV'),StreamingQuality(1000,'mV')
    a.push(x[:5000],0);b.push(future[:5000],0)
    assert a.snapshot()==b.snapshot() and len(a.snapshot().windows)==1
    assert a.snapshot().windows[0].end_sample==5000
    b.push(future[5000:],5000)
    assert b.snapshot().windows[0]==a.snapshot().windows[0]


def test_known_acquisition_metadata_does_not_claim_a_measurement_before_closure():
    stream=StreamingQuality(1000,'ADC',metadata={**ADC,'counter_modulus':16})
    assert not stream.snapshot().summary['adc_saturation_assessed']
    stream.push(512+100*ecg(.25),0,counters=np.arange(250)%16)
    assert not stream.snapshot().summary['continuity_assessed']
    assert not stream.snapshot().summary['adc_saturation_assessed']
    stream.push(512+100*ecg(4.75),250,counters=np.arange(250,5000)%16)
    assert stream.snapshot().summary['continuity_assessed']
    assert stream.snapshot().summary['adc_saturation_assessed']


def test_boundary_step_and_flat_run_context_are_conserved():
    x=ecg();x[5000:]+=10
    report=assess_quality(x,1000,'mV')
    assert 5000 in report.windows[1].metrics['abrupt_change_samples']
    x=ecg();x[4700:5300]=.123
    report=assess_quality(x,1000,'mV')
    assert report.windows[1].metrics['longest_constant_run_s']>=.6
    assert 'flat_run' in report.windows[1].flags


def test_mask_covers_feature_window_and_future_rr_context_without_removing_r():
    x=ecg(15);x[5500:5800]=np.nan
    report=assess_quality(x,1000,'mV')
    r=np.array([1000,2000,3000,4000,5100,6000,7000,8000,11000,12000,13000])
    own=beat_validity_mask(report,r,rr_context_beats=0)
    assert own[:4].all() and not own[4:8].any() and own[8:].all()
    context=beat_validity_mask(report,r,rr_context_beats=5)
    assert not context.any()
    np.testing.assert_array_equal(r,[1000,2000,3000,4000,5100,6000,7000,8000,11000,12000,13000])
    tail=assess_quality(ecg(6),1000,'mV')
    assert not beat_validity_mask(tail,[4900],rr_context_beats=0)[0]


def test_original_index_offset_and_exclusive_window_ends():
    report=assess_quality(ecg(5),1000,'mV',start_sample=55000)
    w=report.windows[0]
    assert (w.start_sample,w.end_sample,w.start_time_s,w.end_time_s)==(55000,60000,55.,60.)
    assert beat_validity_mask(report,[56000],rr_context_beats=0)[0]


def test_configurable_windows_preserve_original_sample_grid():
    report=assess_quality(ecg(6.25,360),360,'mV',config=QualityConfig(window_s=2.5))
    assert [(w.start_sample,w.end_sample,w.complete) for w in report.windows]==[
        (0,900,True),(900,1800,True),(1800,2250,False)]
    assert report.windows[-1].end_time_s==6.25


def test_order_validation_and_metadata_do_not_invent_continuity_or_device_identity():
    stream=StreamingQuality(1000,'mV',metadata={'device name':'PRIVATE','counter_modulus':16})
    stream.push(ecg(1),0)
    assert 'device name' not in stream.snapshot().metadata
    with pytest.raises(ValueError):stream.push(ecg(1),0)
    with pytest.raises(ValueError):stream.push(ecg(1),1000,counters=np.arange(1000)%16)
    for counters in ([0,1],np.zeros(5000,dtype=float),np.full(5000,16)):
        with pytest.raises(ValueError):assess_quality(ecg(5),1000,'mV',metadata={'counter_modulus':16},counters=counters)


@pytest.mark.parametrize('config',[{'window_s':0},{'rail_fraction':2},{'hf_ratio':np.nan},{'flat_run_s':True}])
def test_invalid_config_is_explicit(config):
    with pytest.raises(ValueError):QualityConfig(**config)
