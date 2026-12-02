"""Producer acceptance: synthetic DSP checks, never model inference/training."""
from copy import deepcopy
from dataclasses import replace
import hashlib

import numpy as np
import pandas as pd
import pytest

import feature_producer as api
from features import FEATURE_COLUMNS,extract_beat_features
from filters import preprocess_ecg
from rf_integration import bind_feature_provenance
from rhythm_adapter import r_peaks_fingerprint
from test_rf_experimental import setup as frozen_fixture


@pytest.fixture
def contract(monkeypatch):
    value=dict(producer_version=api.PRODUCER_VERSION,scope=api.SCOPE,inference_authorized=False,
        feature_count=109,feature_columns=FEATURE_COLUMNS.copy(),fs=360,unit='mV',lead='MLII',
        preprocessing=dict(bandpass_hz=[.5,40],notch_hz=60,zero_phase=True,
            butterworth_order=4,notch_quality=30,invert=False))
    monkeypatch.setattr(api,'producer_contract',lambda:deepcopy(value))
    return value


@pytest.fixture
def inputs(contract):
    fs=360;n=3600;r=np.array([36,360,648,936,1224,3528])
    t=np.arange(n)/fs
    signal=.03*np.sin(2*np.pi*.3*t)+sum(np.exp(-.5*((t-p/fs)/.015)**2) for p in r)
    source=dict(source='SYNTHETIC_UNIT_FIXTURE',version='1',signal_stage='original',
        signal_sha256=api.signal_fingerprint(signal),record_id='fixture-record',patient_id='fixture-patient',
        fs=360,unit='mV',lead='MLII',transformations=[])
    metadata=api.SignalMetadata('unit-eval','fixture-record',360,'mV','MLII',source,'fixture-patient')
    peak=dict(method='SYNTHETIC_REFERENCE',version='1',signal_sha256=source['signal_sha256'],
              r_peaks_sha256=r_peaks_fingerprint(r))
    return signal,r,metadata,peak


def produce(inputs,**kwargs):
    signal,r,metadata,peaks=inputs
    return api.produce_feature_batch(signal,r,metadata,peak_source='annotated',peak_provenance=peaks,**kwargs)


def test_exact_features_identity_time_and_no_mutation(inputs):
    signal,r,metadata,peak=inputs
    original=signal.copy();original_r=r.copy()
    result=produce(inputs)
    expected=extract_beat_features(preprocess_ecg(signal,360),r,360)
    expected.index=pd.Index(r,name='r_sample_original')
    pd.testing.assert_frame_equal(result.all_features,expected)
    assert list(result.batch.features.columns)==FEATURE_COLUMNS and result.batch.features.shape==(6,109)
    assert result.row_metadata.original_time_s.tolist()==(r/360).tolist()
    assert result.row_metadata.record_id.unique().tolist()==[metadata.record_id]
    assert result.provenance['identity']['patient_id']==metadata.patient_id
    assert result.provenance['inference_authorized'] is False and not result.inference_authorized
    assert not result.row_metadata.signal_quality_assessed.any()
    assert result.row_metadata.signal_quality_eligible.isna().all()  # finite features do not prove SQI
    assert result.provenance['all_R_context_sha256']==r_peaks_fingerprint(r)
    np.testing.assert_array_equal(signal,original);np.testing.assert_array_equal(r,original_r)


def test_exclusion_happens_after_rr_context_and_labels_never_predict(inputs):
    full=produce(inputs);mask=np.ones(6,dtype=bool);mask[2]=False
    result=produce(inputs,eligibility_mask=mask,exclusion_reasons=(None,None,'Q_reference_excluded',None,None,None))
    pd.testing.assert_frame_equal(full.all_features,result.all_features)
    assert len(result.batch.r_peaks)==6 and len(result.batch.features)==5
    assert result.batch.features.loc[936,'rr_prev']==pytest.approx(.8)
    assert result.batch.exclusion_reasons[2]=='Q_reference_excluded'
    assert all(c not in result.batch.features for c in ('label','clase_aami','record_id','patient_id'))


@pytest.mark.parametrize('bad',['duplicate','unordered','outside','negative','float','empty'])
def test_invalid_r_rejected(inputs,bad):
    signal,r,metadata,peak=inputs
    if bad=='duplicate':r[1]=r[0]
    elif bad=='unordered':r=r[::-1]
    elif bad=='outside':r[-1]=len(signal)
    elif bad=='negative':r[0]=-1
    elif bad=='float':r=r.astype(float)
    else:r=np.array([],dtype=int)
    with pytest.raises(ValueError):api.produce_feature_batch(signal,r,metadata,peak_source='annotated',peak_provenance=peak)


@pytest.mark.parametrize('bad',['empty','short','nan','inf','constant','complex','text','two_dimensions'])
def test_invalid_signal_rejected(inputs,bad):
    signal,r,metadata,peak=inputs
    if bad=='empty':signal=np.array([])
    elif bad=='short':signal=signal[:100]
    elif bad=='nan':signal[1]=np.nan
    elif bad=='inf':signal[1]=np.inf
    elif bad=='constant':signal=np.ones(len(signal))
    elif bad=='complex':signal=signal.astype(complex)
    elif bad=='text':signal=signal.astype(str)
    else:signal=signal[:,None]
    with pytest.raises(ValueError):api.produce_feature_batch(signal,r,metadata,peak_source='annotated',peak_provenance=peak)


@pytest.mark.parametrize('bad',['fs','unit','lead','identity','patient','missing_provenance','raw_hash',
                               'filtered_input','transformation','R_hash','R_signal_hash','peak_origin'])
def test_metadata_and_provenance_rejections(inputs,bad):
    signal,r,metadata,peak=inputs
    source=deepcopy(metadata.source_provenance);origin='annotated'
    if bad=='fs':metadata=replace(metadata,fs=1000)
    elif bad=='unit':metadata=replace(metadata,unit='ADC')
    elif bad=='lead':metadata=replace(metadata,lead='II')
    elif bad=='identity':metadata=replace(metadata,evaluation_id='')
    elif bad=='patient':metadata=replace(metadata,patient_id='different')
    elif bad=='missing_provenance':source={}
    elif bad=='raw_hash':source['signal_sha256']='0'*64
    elif bad=='filtered_input':source['signal_stage']='filtered'
    elif bad=='transformation':source['transformations']=[{'kind':'calibration','factor':123}]
    elif bad=='R_hash':peak=dict(peak,r_peaks_sha256='0'*64)
    elif bad=='R_signal_hash':peak=dict(peak,signal_sha256='0'*64)
    else:origin='unknown'
    metadata=replace(metadata,source_provenance=source)
    with pytest.raises(ValueError):api.produce_feature_batch(signal,r,metadata,peak_source=origin,peak_provenance=peak)


def test_annotated_vs_detected_explicit_and_inspection_only(inputs):
    a=produce(inputs)
    signal,r,metadata,peak=inputs
    b=api.produce_feature_batch(signal,r,metadata,peak_source='detected',peak_provenance=dict(peak,method='SYNTHETIC_DETECTOR_STUB'))
    pd.testing.assert_frame_equal(a.all_features,b.all_features)
    assert a.batch.provenance['peak_source']=='annotated' and b.batch.provenance['peak_source']=='detected'
    assert not a.inference_authorized and not b.inference_authorized


def test_incomplete_windows_preserve_recipe_and_optional_eligibility_policy(inputs):
    a=produce(inputs);b=produce(inputs,require_complete_windows=True)
    assert not a.row_metadata.window_complete.iloc[0] and not a.row_metadata.window_complete.iloc[-1]
    assert a.row_metadata.warnings.str.contains('incomplete_window').sum()==2
    assert len(a.batch.features)==6 and len(b.batch.features)==4
    pd.testing.assert_frame_equal(a.all_features,b.all_features)
    np.testing.assert_array_equal(a.batch.r_peaks,b.batch.r_peaks)


def test_single_r_retains_nonfinite_inspection_rows_but_no_eligible_row(inputs):
    signal,r,metadata,peak=inputs;r=r[1:2]
    peak=dict(peak,r_peaks_sha256=r_peaks_fingerprint(r))
    result=api.produce_feature_batch(signal,r,metadata,peak_source='annotated',peak_provenance=peak)
    assert result.all_features.shape==(1,109) and result.batch.features.shape==(0,109)
    assert result.provenance['generated_nonfinite_values']>=5
    assert not result.row_metadata.rr_context_sufficient.any()
    assert 'insufficient_rr_context' in result.batch.exclusion_reasons[0]


@pytest.mark.parametrize('bad',['numeric','length','missing_reason'])
def test_invalid_exclusion_masks(inputs,bad):
    mask=np.ones(6,dtype=bool);reasons=(None,)*6
    if bad=='numeric':mask=mask.astype(int)
    elif bad=='length':mask=mask[:2]
    else:mask[2]=False
    with pytest.raises(ValueError):produce(inputs,eligibility_mask=mask,exclusion_reasons=reasons)


def test_quality_report_is_optional_separate_bound_and_uses_existing_mask(inputs,monkeypatch):
    from ecg_quality import assess_quality
    signal,r,metadata,peak=inputs
    report=assess_quality(signal,360,'mV')
    calls=[]
    def mask(report,peaks):calls.append(1);return np.array([False,True,True,True,True,False])
    monkeypatch.setattr(api,'beat_validity_mask',mask)
    result=produce(inputs,quality_report=report,quality_signal_sha256=api.signal_fingerprint(signal))
    assert calls==[1] and result.row_metadata.signal_quality_assessed.all()
    assert result.row_metadata.signal_quality_eligible.tolist()==[False,True,True,True,True,False]
    assert len(result.batch.features)==4
    with pytest.raises(ValueError):produce(inputs,quality_report=report,quality_signal_sha256='0'*64)


def test_signal_identity_can_use_evaluation_without_patient(inputs):
    signal,r,metadata,peak=inputs
    metadata=replace(metadata,patient_id=None,source_provenance=dict(metadata.source_provenance,patient_id=None))
    result=api.produce_feature_batch(signal,r,metadata,peak_source='annotated',peak_provenance=peak)
    assert result.provenance['identity']['patient_id'] is None
    assert result.provenance['identity']['evaluation_id']==metadata.evaluation_id


def test_new_inspection_batch_rejected_even_if_values_equal_frozen_features(frozen_fixture):
    session,batch,provider=frozen_fixture
    rep=dict(batch.representation,producer_scope=api.SCOPE,inference_authorized=False)
    provenance=bind_feature_provenance(batch.context,batch.r_peaks,batch.features,batch.representation_r_peaks,
        rep,batch.quality_valid,batch.processable,batch.exclusion_reasons,peak_source='annotated')
    candidate=replace(batch,representation=rep,provenance=provenance)
    with pytest.raises(ValueError,match='solo inspeccion'):
        session.infer(candidate,record_id='100',patient_id='100',expected_context=batch.context)
    assert provider.calls==[]


def test_archived_six_digit_precision_is_explained_without_rounding_producer(inputs):
    from verify_feature_producer import compare_archived_features
    fresh=produce(inputs).all_features
    before=fresh.copy(deep=True)
    archived=fresh.map(lambda value:float('%.6g'%value))
    stats,summary=compare_archived_features(fresh,archived)
    assert len(stats)==109 and summary['equivalent']
    assert summary['raw_different_values']>0 and summary['out_of_tolerance_values']==0
    assert all(s['maximum_numeric_tolerance']==0 for s in stats if s['feature'] in ('borde','rr_corto'))
    pd.testing.assert_frame_equal(fresh,before)


@pytest.mark.parametrize('defect',['changed_value','missing_row','additional_row','nonfinite','flag_changed'])
def test_comparison_cannot_hide_real_discrepancies(inputs,defect):
    from verify_feature_producer import compare_archived_features
    fresh=produce(inputs).all_features
    archived=fresh.map(lambda value:float('%.6g'%value))
    if defect=='changed_value':archived.iloc[0,0]+=.01
    elif defect=='missing_row':fresh=fresh.iloc[1:]
    elif defect=='additional_row':archived=archived.iloc[1:]
    elif defect=='nonfinite':archived.iloc[0,0]=np.nan
    else:archived.loc[archived.index[0],'borde']=99
    stats,summary=compare_archived_features(fresh,archived)
    assert not summary['equivalent']


def test_filter_nonfinite_output_is_not_silently_imputed(inputs,monkeypatch):
    monkeypatch.setattr(api,'preprocess_ecg',lambda signal,*a,**k:np.full_like(signal,np.nan))
    monkeypatch.setattr(api,'extract_beat_features',lambda *a,**k:pytest.fail('No extractor/interpolation expected'))
    with pytest.raises(ValueError,match='filtrado produjo'):
        produce(inputs)
