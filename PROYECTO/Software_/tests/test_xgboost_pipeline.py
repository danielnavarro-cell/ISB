"""Real trusted XGBoost fixtures and strict producer contracts; never private ECG."""
from pathlib import Path
from dataclasses import replace
import hashlib
import numpy as np
import pandas as pd
import pytest
from xgboost_integration import (XGBoostService,ECGMetadata,FEATURE_NAMES,validate_feature_vectors,
                                model_representation,classifier_status,predict_beats,ClassifierUnavailable)


@pytest.fixture(scope='module')
def service(tmp_path_factory):
    return XGBoostService(output_dir=tmp_path_factory.mktemp('xgb_service'))


@pytest.fixture
def signal_metadata():
    t=np.arange(360*8)/360
    x=.05*np.sin(2*np.pi*.3*t)+sum(np.exp(-((t-p)/.015)**2) for p in np.arange(.5,7.5,.8))
    return x,ECGMetadata('controlled_public_domain_test','synthetic_fixture',hashlib.sha256(x.tobytes()).hexdigest())


def test_real_frozen_twenty_predictions(service):
    directory=service.bundle/'prueba'
    frame=pd.read_csv(directory/'entrada_29_features.csv',dtype=np.float32)
    expected=pd.read_csv(directory/'predicciones_esperadas.csv')
    actual,metadata=service.predict_features(frame,already_serialized=True)
    assert actual.tolist()==expected.clase_predicha.tolist()
    assert metadata['xgboost_version']=='3.1.3' and 'probabilities' not in metadata
    assert not classifier_status()['available']
    with pytest.raises(ClassifierUnavailable):predict_beats(frame)


@pytest.mark.parametrize('defect',['order','missing','extra','duplicate','nan','inf','bool','complex'])
def test_features_reject_bad_contract(defect):
    frame=pd.DataFrame(np.ones((2,29)),columns=FEATURE_NAMES)
    if defect=='order':frame=frame.iloc[:,::-1]
    if defect=='missing':frame=frame.iloc[:,:-1]
    if defect=='extra':frame['extra']=1
    if defect=='duplicate':frame.columns=[*FEATURE_NAMES[:-1],FEATURE_NAMES[0]]
    if defect=='nan':frame.iloc[0,0]=np.nan
    if defect=='inf':frame.iloc[0,0]=np.inf
    if defect=='bool':frame[FEATURE_NAMES[0]]=True
    if defect=='complex':frame=frame.astype(complex)
    with pytest.raises(ValueError):validate_feature_vectors(frame)


@pytest.mark.parametrize('changes',[
    dict(fs=125),dict(original_fs=1000),dict(unit='ADC'),dict(lead='II'),dict(database='bitalino'),
    dict(database='healthypi5'),dict(polarity='inverted'),dict(normalization='zscore'),
    dict(complete_record=False),dict(start_sample_original=10),dict(source_sha256='bad')])
def test_domain_and_metadata_are_enforced(signal_metadata,changes):
    _,meta=signal_metadata
    with pytest.raises(ValueError):replace(meta,**changes).validate()


def test_rounding_matches_original_csv_format():
    frame=pd.DataFrame(np.full((1,29),1.234567891),columns=FEATURE_NAMES)
    x=model_representation(frame)
    assert x.dtype==np.float32 and x[0,0]==np.float32('1.23457')


@pytest.mark.parametrize('kind',['nan','infinite','constant','short','complex'])
def test_invalid_signals_rejected_before_extraction(service,signal_metadata,kind):
    x,meta=signal_metadata;x=x.copy()
    if kind=='nan':x[20]=np.nan
    if kind=='infinite':x[20]=np.inf
    if kind=='constant':x[:]=0
    if kind=='short':x=x[:100]
    if kind=='complex':x=x.astype(complex)
    with pytest.raises(ValueError):service.prepare(x,meta)


@pytest.mark.parametrize('peaks',[[100,100],[100.5,200.5],[-1,200],[200,100],[100,99999]])
def test_original_indices_are_not_silently_corrected(service,signal_metadata,peaks):
    x,meta=signal_metadata
    with pytest.raises(ValueError):service.prepare(x,meta,r_samples=np.asarray(peaks),peak_source='gt')


def test_context_is_retained_and_mutation_breaks_binding(service,signal_metadata):
    x,meta=signal_metadata;peaks=np.arange(180,2500,288)
    prepared=service.prepare(x,meta,r_samples=peaks,peak_source='gt')
    assert len(prepared.features)==len(peaks) and len(prepared.beat_quality_valid)==len(peaks)
    np.testing.assert_array_equal(prepared.r_samples,peaks)
    np.testing.assert_allclose(prepared.features.rr_prev.iloc[1:],np.diff(peaks)/360)
    prepared.features.iloc[0,0]+=1
    with pytest.raises(ValueError,match='modificados'):service.classify(prepared)


def test_full_pipeline_trace_quality_and_session_isolation(service,signal_metadata):
    x,meta=signal_metadata
    a=service.prepare(x,meta)
    result=service.classify(a)
    assert len(result.beats)==len(a.r_samples)
    np.testing.assert_array_equal(result.beats.r_sample_original,a.r_samples)
    np.testing.assert_allclose(result.beats.time_original_s,a.r_samples/360)
    assert set(result.beats.loc[result.beats.classified,'predicted_class'])<={'F','N','S','V'}
    assert result.beats.loc[~result.beats.classified,'predicted_class'].eq('').all()
    assert result.beats.loc[~result.beats.classified,'exclusion_reason'].ne('').all()
    b=service.prepare(x,replace(meta,record_id='second',patient_id='other'))
    assert b.features is not a.features and b.raw is not a.raw and b.binding_sha256!=a.binding_sha256
    assert result.beats.record.eq(meta.record_id).all()


def test_model_tamper_is_rejected(service):
    path=service.bundle/'model.json';original=path.read_bytes()
    try:
        path.write_bytes(original+b' ')
        with pytest.raises(ValueError,match='alterado'):service.verify_originals()
    finally:path.write_bytes(original)
    service.verify_originals()
