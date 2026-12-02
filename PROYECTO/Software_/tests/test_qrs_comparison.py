"""QRS regression tests. No RF fit/predict and no patient classification."""
import sys
from pathlib import Path
import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import peak_detection as pd
import build_features as bf


def synthetic(fs=360, inverted=False):
    t=np.arange(fs*10)/fs
    ref=(np.arange(1,10)*fs).astype(int)
    x=sum(np.exp(-.5*((t-p/fs)/.012)**2) for p in ref)
    x+=.03*np.sin(2*np.pi*.3*t)
    return (-x if inverted else x),ref


@pytest.mark.parametrize('method',['find_peaks','pantompkins','xqrs'])
@pytest.mark.parametrize('fs',[100,360,1000])
def test_adapters_output_contract(method,fs):
    x,ref=synthetic(fs)
    fn=bf.get_detector(method)
    original=x.copy();p=fn(x,fs)
    assert isinstance(p,np.ndarray) and p.dtype.kind=='i'
    assert np.all(np.diff(p)>0) and np.all((p>=0)&(p<len(x)))
    np.testing.assert_array_equal(x,original)
    assert len(p)>=len(ref)-1


@pytest.mark.parametrize('method',['find_peaks','pantompkins','xqrs'])
def test_invalid_and_flat_inputs(method):
    fn=bf.get_detector(method)
    for x,fs in [(np.ones((5,2)),360),(np.ones(5),360),(np.ones(5000),10),
                 (np.array([np.nan]*5000),360)]:
        with pytest.raises(ValueError):fn(x,fs)
    assert len(fn(np.ones(3600),360))==0


@pytest.mark.parametrize('method',['pantompkins','xqrs'])
def test_negative_QRS_and_timing(method):
    from qrs_evaluation import score_events
    x,ref=synthetic(inverted=True)
    p=bf.get_detector(method)(x,360)
    result=score_events(p,ref,360)
    assert result['TP']>=8 and result['FP']==0


def test_pan_adapter_keeps_native_candidates():
    x,ref=synthetic()
    native,localized=pd.pan_tompkins_details(x,360)
    assert len(native)>=8
    assert np.median(np.abs(localized[:,None]-ref[None,:]).min(axis=1))<18
    np.testing.assert_array_equal(localized,pd.detect_r_peaks_pantompkins(x,360))


def test_baseline_function_unchanged():
    from filters import preprocess_ecg
    x,_=synthetic()
    expected,_=pd.detect_r_peaks(preprocess_ecg(x,360),360)
    np.testing.assert_array_equal(expected,pd.detect_r_peaks_find_peaks(x,360))


def test_temporal_matching_maximum_cardinality_and_duplicates():
    from qrs_evaluation import match_events
    # A nearest-first assignment could consume 104 and miss 110.
    m=match_events(np.array([95,104]),np.array([100,110]),6)
    assert m.tolist()==[0,1]
    assert match_events(np.array([100,100]),np.array([100]),0).tolist()==[0,-1]


def test_metrics_and_missing_reference():
    from qrs_evaluation import score_events
    m=score_events(np.array([100,200,400]),np.array([100,200,300]),1000)
    assert (m['TP'],m['FP'],m['FN'])==(2,1,1)
    assert m['F1']==pytest.approx(2/3)
    assert score_events(np.array([100]),None,1000) is None
    m=score_events(np.array([],dtype=int),np.array([100]),1000)
    assert m['sensibilidad']==0 and m['VPP'] is None and m['F1']==0


def test_matching_tolerance_and_bounds():
    from qrs_evaluation import match_events
    assert match_events(np.array([150]),np.array([100]),50).tolist()==[0]
    assert match_events(np.array([151]),np.array([100]),50).tolist()==[-1]
    for pred,ref in [([2,1],[1]),([np.nan],[1]),([1.2],[1]),([1],[1,1])]:
        with pytest.raises(ValueError):match_events(np.array(pred),np.array(ref),1)


@pytest.mark.parametrize('method',['find_peaks','pantompkins','xqrs'])
def test_build_features_integration(monkeypatch,method):
    import data_loader as dl
    x,ref=synthetic()
    rec=dl.Record('mitbih','100','100',x,360,360,'MLII',ref,
                  np.array(['N']*len(ref)),np.array(['N']*len(ref)),
                  {'excluded_samples':np.array([],dtype=int)})
    monkeypatch.setattr(dl,'load_record',lambda *a,**kw:rec)
    frame,log=bf.process_record('mitbih','100','DS2',bf.get_detector(method),18,peak_source=method)
    from features import FEATURE_COLUMNS,validate_feature_frame
    validate_feature_frame(frame,dl.TABLE_METADATA)
    assert frame.shape[1]==119 and len(frame)>=8
    assert set(frame.rr_policy)=={'all_beat_events_v2'}
    assert set(frame.peak_source)=={method}


def test_manual_reference_rejects_AI_origin(tmp_path):
    from qrs_evaluation import load_independent_reference
    import json
    path=tmp_path/'D1_R.csv';path.write_text('sample,time_s\n100,0.1\n')
    path.with_suffix('.json').write_text(json.dumps({'origin':'AI_visual','completed':True}))
    with pytest.raises(ValueError):load_independent_reference(path,'hash',1000,2000)


def test_independent_reference_verifies_scope_hash_and_time(tmp_path):
    from qrs_evaluation import load_independent_reference
    import json
    path=tmp_path/'D1_R.csv';path.write_text('sample,time_s\n100,0.1\n')
    meta={'origin':'human_manual_independent','blind':True,'completed':True,'annotator':'reviewer_test',
          'signal_sha256':'hash','fs':1000,'n_samples':2000}
    path.with_suffix('.json').write_text(json.dumps(meta))
    assert load_independent_reference(path,'hash',1000,2000).tolist()==[100]
    with pytest.raises(ValueError):load_independent_reference(path,'wrong',1000,2000)
    with pytest.raises(ValueError):load_independent_reference(path,'hash',360,2000)
    path.write_text('sample,time_s\n100,0.2\n')
    with pytest.raises(ValueError):load_independent_reference(path,'hash',1000,2000)


def test_builder_passes_raw_signal_to_detector(monkeypatch):
    import data_loader as dl
    x,ref=synthetic()
    rec=dl.Record('mitbih','100','100',x,360,360,'MLII',ref,
                  np.array(['N']*len(ref)),np.array(['N']*len(ref)),
                  {'excluded_samples':np.array([],dtype=int)})
    monkeypatch.setattr(dl,'load_record',lambda *a,**kw:rec)
    def spy(signal,fs):
        np.testing.assert_array_equal(signal,x)
        return ref
    bf.process_record('mitbih','100','DS2',spy,18)


def test_matcher_cardinality_exhaustive_small_cases():
    from itertools import combinations,combinations_with_replacement
    from functools import lru_cache
    from qrs_evaluation import match_events
    for size in range(1,4):
        for ref in combinations(range(5),size):
            for pred in combinations_with_replacement(range(5),size):
                @lru_cache(None)
                def optimal(i,j):
                    if i==len(pred) or j==len(ref):return 0
                    return max(optimal(i+1,j),optimal(i,j+1),
                               1+optimal(i+1,j+1) if abs(pred[i]-ref[j])<=1 else 0)
                assert (match_events(np.array(pred),np.array(ref),1)>=0).sum()==optimal(0,0)


@pytest.mark.parametrize('method',['find_peaks','pantompkins','xqrs'])
def test_real_MIT_cache_builder_contract(monkeypatch,method):
    import data_loader as dl
    from features import validate_feature_frame
    path=Path(__file__).resolve().parents[2]/'resultados_bitalino/tarea_03/cache_mitdb/100.npz'
    if not path.exists():pytest.skip('Optional public 60s experiment cache not fetched')
    z=np.load(path,allow_pickle=False)
    symbols=z['symbols'];classes=np.array([dl.symbol_to_aami(s) for s in symbols])
    rec=dl.Record('mitbih','100','100',z['signal'],360,360,'MLII',z['reference'],symbols,classes,
                  {'excluded_samples':np.array([],dtype=int)})
    monkeypatch.setattr(dl,'load_record',lambda *a,**kw:rec)
    frame,log=bf.process_record('mitbih','100','DS2',bf.get_detector(method),18,peak_source=method)
    validate_feature_frame(frame,dl.TABLE_METADATA)
    assert not frame.empty and set(frame.clase_aami)<=set(dl.AAMI_CLASSES)
    assert log['emparejados']==len(frame)
    assert frame.r_sample.between(0,len(rec.signal)-1).all()
