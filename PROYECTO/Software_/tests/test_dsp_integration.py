"""Separate display/detection paths, explicit hardware evidence and no ML fallback."""
import sys
import subprocess
from pathlib import Path
import numpy as np
import pytest
from scipy.signal import sosfilt, sosfilt_zi
import filters
from ecg_import import load_ecg_file
from ecg_replay import CausalProcessor, ReplayConfig, OnlinePeakDetector
from p4_pipeline import AnalysisConfig, analyze_file, report_dict
from workflow_runtime import synthetic_ecg


@pytest.mark.parametrize('fs,source,band,expected',[
    (1000,'bitalino',None,40),(360,'mitbih',(.1,100),100),
    (125,'healthypi5',None,56.25),(128,'healthypi5',None,57.6),
    (1000,None,(.01,250),150)])
def test_band_caps_do_not_certify_unknown_hardware(fs,source,band,expected):
    plan=filters.plan_band(fs,source,analog_band=band)
    assert plan.high==pytest.approx(expected) and plan.high<fs/2
    assert plan.low==.05 and plan.as_dict()['clinical_validation'] is False
    assert plan.analog_band_verified is (band is not None)


@pytest.mark.parametrize('fs,band',[(0,None),(float('nan'),None),(128,(40,2)),(128,(0,float('inf')))])
def test_invalid_band_inputs_fail(fs,band):
    with pytest.raises(ValueError):filters.plan_band(fs,analog_band=band)


def test_adc_calibration_is_never_inferred():
    adc=np.array([0,512,1023]);before=adc.copy()
    with pytest.raises((ValueError,TypeError)):filters.bitalino_adc_to_mv(adc)
    with pytest.raises(ValueError):filters.bitalino_adc_to_mv(adc,n_bits=10,vcc=3.3,gain=1100,verified=False,evidence='datasheet only')
    result=filters.bitalino_adc_to_mv(adc,n_bits=10,vcc=3.3,gain=1100,verified=True,evidence='controlled test calibration')
    np.testing.assert_allclose(result,(adc/1024-.5)*3.3/1100*1000)
    np.testing.assert_array_equal(adc,before)
    with pytest.raises(ValueError):filters.bitalino_adc_to_mv([-1],n_bits=10,vcc=3.3,gain=1100,verified=True,evidence='test')


def test_adaptive_rules_are_opt_in_and_do_not_calibrate_adc():
    fs=360;t=np.arange(fs*8)/fs;x=512+40*np.sin(2*np.pi*.2*t)+10*np.sin(2*np.pi*60*t)
    y,plan=filters.filter_morphology(x,fs,mains=0,source='bitalino',unit='ADC',adaptive=True)
    assert plan.low==.05 and plan.high==40 and np.isfinite(y).all()
    assert any('calibr' in s for s in plan.limitations)
    _,fixed=filters.filter_morphology(x,fs,mains=0,unit='mV')
    assert fixed.low==.05 and fixed.high==150
    _,adapt=filters.filter_morphology(x,fs,mains=0,unit='mV',adaptive=True)
    assert adapt.low==.67


@pytest.mark.parametrize('fs',[125,128,1000])
def test_causal_display_state_and_detection_are_independent(fs):
    t=np.arange(fs*8)/fs;x=512+10*np.sin(2*np.pi*.2*t)+100*np.exp(-((t%1-.5)/.02)**2)
    p=CausalProcessor(fs,ReplayConfig(mains_hz=0),source='healthypi5' if fs<200 else 'bitalino')
    old,_=sosfilt(p.sos,x,zi=sosfilt_zi(p.sos)*x[0])
    display,_=sosfilt(p.display_sos,x,zi=sosfilt_zi(p.display_sos)*x[0])
    ds=[];ys=[];events=[]
    for a in range(0,len(x),37):
        d,e=p.process(x[a:a+37],a);ds.extend(d);ys.extend(p.last_display);events.extend(e)
    np.testing.assert_allclose(ds,old,rtol=0,atol=1e-10)
    np.testing.assert_allclose(ys,display,rtol=0,atol=1e-10)
    detector=OnlinePeakDetector(fs);assert events==detector.feed(old,0)
    assert p.display_plan.high<fs/2 and len(set(a for a,b in events))==len(events)


def test_new_pipeline_changes_display_only_and_reports_no_classifier():
    data=synthetic_ecg();r=analyze_file(data,AnalysisConfig(detector='xqrs'))
    np.testing.assert_array_equal(r.filtered,filters.preprocess_ecg(r.raw,r.fs))
    assert not np.array_equal(r.morphology,r.filtered)
    from qrs_integration import run_detector
    np.testing.assert_array_equal(r.peaks,run_detector('xqrs',r.raw,r.filtered,r.fs,200).peaks)
    report=report_dict(r)
    assert report['classification']['family']=='xgboost' and report['classification']['available'] is False
    assert report['filtering']['morphology_display']['low']==.05
    assert r.aami_labels is None and r.aami_provenance is None
    from p4_charts import ecg_figure,plot_snapshot
    fig=ecg_figure(r,0,10);p=r.peaks[r.peaks<=10*r.fs]
    np.testing.assert_array_equal(fig.data[2].x,p/r.fs)
    np.testing.assert_array_equal(fig.data[2].y,r.morphology[p])
    snapshot=plot_snapshot(r,0,10)
    assert snapshot['r_amp']==r.morphology[p].tolist()


def test_archived_view_falls_back_without_recomputing():
    from p4_pipeline import display_signal
    from types import SimpleNamespace
    x=np.arange(5.);r=SimpleNamespace(filtered=x)
    assert display_signal(r) is x


def test_xgboost_pending_route_has_no_rf_or_approximate_extractor():
    from xgboost_integration import classifier_status, predict_beats, ClassifierUnavailable, validate_delivery_contract
    status=classifier_status()
    assert status['family']=='xgboost' and status['available'] is False
    with pytest.raises(ClassifierUnavailable):predict_beats(None)
    with pytest.raises(ValueError):validate_delivery_contract({'feature_count':29})
    # A separate interpreter also works when historical tests were collected.
    source=Path(__file__).resolve().parents[1]
    script="import sys;sys.path.insert(0,sys.argv[1]);import p4_pipeline,ecg_replay,xgboost_integration;assert 'rf_integration' not in sys.modules;assert 'feature_producer' not in sys.modules;assert 'joblib' not in sys.modules"
    subprocess.run([sys.executable,'-B','-c',script,str(source)],check=True,capture_output=True,text=True)


def test_header_facts_do_not_imply_calibration_or_sensor_revision():
    from ecg_import import acquisition_metadata
    facts=acquisition_metadata({'device':'bitalino_rev','channels':[2],'resolution':[10]},'A2')
    assert facts['adc_bits']==10 and facts['device']=='bitalino_rev'
    assert facts['analog_band_hz'] is None and facts['amplitude_calibration_verified'] is False
    assert not any('mac' in k.lower() or 'patient' in k.lower() for k in facts)


def test_causal_display_has_no_access_to_future_or_other_session():
    fs=128;x=np.arange(1000,dtype=float);other=x.copy();other[500:]*=5
    left=CausalProcessor(fs,ReplayConfig(mains_hz=0),source='healthypi5')
    right=CausalProcessor(fs,ReplayConfig(mains_hz=0),source='healthypi5')
    left.process(x[:500],0);right.process(other[:500],0)
    np.testing.assert_array_equal(left.last_display,right.last_display)
    assert left.display_zi is not right.display_zi


def test_structurally_complete_metadata_does_not_authorize_inference():
    import xgboost_integration as api
    metadata={key:'documented-by-P2-pending-verification' for key in api.P2_REQUIRED}
    metadata.update(feature_columns=list(api.FEATURE_NAMES),classes=list(api.CLASSES),
                    model_sha256='1'*64,extractor_sha256='2'*64)
    result=api.validate_delivery_contract(metadata)
    assert not result['compatible'] and not result['inference_enabled']
    with pytest.raises(api.ClassifierUnavailable):api.predict_beats(np.ones((1,29)))
