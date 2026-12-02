"""Experimental adapter guards with test doubles only; no fit or model loads."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import rf_integration as api
from data_loader import TABLE_METADATA
from test_rf_integration import _model


class Provider:
    def __init__(self):self.calls=[]
    def load_model(self,path):
        self.calls.append('load')
        return SimpleNamespace(n_features_in_=109,feature_names_in_=np.array(api.FEATURE_COLUMNS),
                               classes_=np.array(['F','N','S','V']))
    def predict_beats(self,X,model_path=None):
        self.calls.append('predict');return np.array(['N']*len(X))
    def predict_proba(self,X,model_path=None):
        self.calls.append('proba')
        return pd.DataFrame(np.tile([.1,.7,.1,.1],(len(X),1)),index=X.index,columns=['F','N','S','V'])


@pytest.fixture
def setup(monkeypatch):
    # Real contract shape from existing tests, never a trained model.
    manifest=deepcopy(_model()['p2_manifest'])
    manifest.update(model_id='impulso_mitbih_gt_rf',model_version='2026-11-27.gt.v1',
                    model_sha256=api.MODEL_B_SHA256,peak_source='gt',
                    params=dict(n_estimators=200,max_depth=20,class_weight='balanced_subsample',random_state=42))
    prep=manifest['preprocessing']
    prep.update(lead='MLII',invert=False,butterworth_order=4,notch_Q=30,amplitude_normalization=None)
    r=np.array([360,648,936,1224])
    rows=[]
    for i,label in enumerate(['N','S','Q','V']):
        rows.append(dict(db='mitbih',patient_id='100',role='internal_eval',peak_source='gt',
                         rr_policy='all_beat_events_v2',record='100',split='DS2',beat_idx=i,
                         r_sample=r[i],clase_aami=label,**dict.fromkeys(api.FEATURE_COLUMNS,1.)))
    frame=pd.DataFrame(rows)[TABLE_METADATA+api.FEATURE_COLUMNS]
    record=dict(record='100',patient_id='100',split='DS2',fs=360,unit='mV',lead='MLII',
                n_samples=2000,physical_signal_sha256=hashlib.sha256(b'UNIT FIXTURE NOT ECG').hexdigest())
    source=dict(records={'100':record},csv_sha256='1'*64)
    monkeypatch.setattr(api,'_verified_model_b_manifest',lambda path:deepcopy(manifest))
    monkeypatch.setattr(api,'_model_b_reference',lambda m:(frame.copy(deep=True),deepcopy(source)))
    provider=Provider()
    monkeypatch.setattr(api,'_model_b_classifier',lambda m:provider)
    session=api.ExperimentalModelB()
    batch=session.make_batch('100',evaluation_id='UNIT-experimental-A')
    return session,batch,provider


def test_exact_original_identity_and_class_probability_order(setup):
    session,batch,provider=setup
    before=batch.features.copy(deep=True)
    result=session.infer(batch,record_id='100',patient_id='100',expected_context=batch.context)
    assert (result.record_id,result.patient_id)==('100','100')
    assert [b.original_r_sample for b in result.classification.beats]==[360,648,936,1224]
    assert [b.label for b in result.classification.beats]==['N','N',None,'N']
    assert list(result.probabilities.columns)==['F','N','S','V']
    assert result.probabilities.index.name=='r_sample_original'
    assert result.probabilities.index.tolist()==[360,648,1224]
    assert result.classification.provenance['validated'] is False
    assert result.classification.provenance['clinical_approved'] is False
    assert provider.calls==['load','predict','proba']
    pd.testing.assert_frame_equal(before,batch.features)
    with pytest.raises(ValueError):
        api.patterns_from_classification(result.classification,expected_context=batch.context)


@pytest.mark.parametrize('bad',['missing','extra','order','nan','inf','duplicate_column','duplicate_index',
                               'unit','fs','lead','context_unit','context_fs','patient','record','source',
                               'features_changed','peaks','other_evaluation','metadata_changed'])
def test_input_rejections_happen_before_loader_or_prediction(setup,bad):
    session,batch,provider=setup
    X=batch.features.copy(deep=True);record='100';patient='100';expected=batch.context
    if bad=='missing':X=X.drop(columns=api.FEATURE_COLUMNS[0])
    elif bad=='extra':X['extra']=1.
    elif bad=='order':X=X[api.FEATURE_COLUMNS[::-1]]
    elif bad=='nan':X.iloc[0,0]=np.nan
    elif bad=='inf':X.iloc[0,0]=np.inf
    elif bad=='duplicate_column':X.columns=[api.FEATURE_COLUMNS[1],*api.FEATURE_COLUMNS[1:]]
    elif bad=='duplicate_index':X.index=pd.Index([360,360,1224],name='r_sample_original')
    elif bad in ('unit','fs','lead'):
        rep=deepcopy(batch.representation);rep[bad]={'unit':'ADC','fs':1000,'lead':'II'}[bad]
        batch=replace(batch,representation=rep)
    elif bad=='context_unit':batch=replace(batch,context=replace(batch.context,unit='ADC'));expected=batch.context
    elif bad=='context_fs':batch=replace(batch,context=replace(batch.context,fs=1000));expected=batch.context
    elif bad=='patient':patient='103'
    elif bad=='record':record='103'
    elif bad=='source':
        provenance=deepcopy(batch.provenance);provenance['peak_source']='detected'
        batch=replace(batch,provenance=provenance)
    elif bad=='features_changed':
        X.iloc[0,0]+=1
    elif bad=='peaks':batch=replace(batch,r_peaks=np.array([360,648,936,936]))
    elif bad=='other_evaluation':expected=replace(batch.context,evaluation_id='UNIT-other')
    else:session.metadata['input_spec']['fs']=1000
    batch=replace(batch,features=X)
    with pytest.raises(ValueError):session.infer(batch,record_id=record,patient_id=patient,expected_context=expected)
    assert provider.calls==[]


def test_rebound_but_modified_feature_values_cannot_impersonate_frozen_csv(setup):
    session,batch,provider=setup
    X=batch.features.copy();X.iloc[0,0]+=1
    batch=replace(batch,features=X)
    provenance=api.bind_feature_provenance(batch.context,batch.r_peaks,X,batch.representation_r_peaks,
        batch.representation,batch.quality_valid,batch.processable,batch.exclusion_reasons,peak_source='annotated')
    with pytest.raises(ValueError):
        session.infer(replace(batch,provenance=provenance),record_id='100',patient_id='100',expected_context=batch.context)
    assert provider.calls==[]


def test_wrong_probability_order_is_rejected(setup,monkeypatch):
    session,batch,provider=setup
    original=provider.predict_proba
    monkeypatch.setattr(provider,'predict_proba',lambda *a,**k:original(*a,**k)[['N','S','V','F']])
    with pytest.raises(ValueError):session.infer(batch,record_id='100',patient_id='100',expected_context=batch.context)


def test_eval_sessions_do_not_share_results_and_loader_not_recreated(setup):
    session,batch,provider=setup
    first=session.infer(batch,record_id='100',patient_id='100',expected_context=batch.context)
    second_batch=session.make_batch('100',evaluation_id='UNIT-experimental-B')
    second=session.infer(second_batch,record_id='100',patient_id='100',expected_context=second_batch.context)
    assert first.classification.context.evaluation_id!=second.classification.context.evaluation_id
    assert first.probabilities is not second.probabilities
    assert provider.calls.count('load')==1


def test_unknown_model_path_rejected_before_any_model_read(tmp_path,monkeypatch):
    monkeypatch.setattr(api,'read_verified_manifest',lambda *a:pytest.fail('Should not inspect unknown models'))
    with pytest.raises(ValueError):api._verified_model_b_manifest(tmp_path/'unknown.pkl')


def test_bad_model_or_sidecar_hash_blocks_before_deserialization(tmp_path,monkeypatch):
    target=tmp_path/'model.joblib';target.write_bytes(b'NOT A MODEL')
    monkeypatch.setattr(api,'MODEL_B_PATH',target)
    monkeypatch.setattr(api,'read_verified_manifest',lambda *a:pytest.fail('Must reject bytes first'))
    with pytest.raises(ValueError,match='SHA|hash'):
        api._verified_model_b_manifest(target)


def test_wrong_sidecar_hash_is_rejected_before_read_or_load(tmp_path,monkeypatch):
    target=tmp_path/'model.joblib';target.write_bytes(b'fixture only')
    sidecar=tmp_path/'model.joblib.json';sidecar.write_text('{}')
    monkeypatch.setattr(api,'MODEL_B_PATH',target)
    monkeypatch.setattr(api,'sha256_file',lambda path:api.MODEL_B_SHA256 if path==target else '0'*64)
    monkeypatch.setattr(api,'read_verified_manifest',lambda *a:pytest.fail('Must reject sidecar first'))
    with pytest.raises(ValueError,match='manifiesto'):
        api._verified_model_b_manifest(target)


def test_environment_mismatch_blocks_before_dataset_or_loader(monkeypatch):
    manifest=deepcopy(_model()['p2_manifest'])
    manifest.update(model_id='impulso_mitbih_gt_rf',model_version='test-v1',model_sha256=api.MODEL_B_SHA256)
    manifest['versions']['scikit-learn']='incompatible'
    monkeypatch.setattr(api,'_verified_model_b_manifest',lambda path:manifest)
    monkeypatch.setattr(api,'_model_b_reference',lambda *a:pytest.fail('No dataset read expected'))
    monkeypatch.setattr(api,'_model_b_classifier',lambda *a:pytest.fail('No loader expected'))
    with pytest.raises(ValueError,match='Versiones'):api.ExperimentalModelB()


def test_all_exclusions_keep_original_entries_without_loading_model(setup):
    session,batch,provider=setup
    X=batch.features.iloc[:0].copy()
    mask=np.zeros(len(batch.r_peaks),dtype=bool)
    reasons=('explicit exclusion',)*len(mask)
    batch=replace(batch,features=X,processable=mask,quality_valid=mask,exclusion_reasons=reasons)
    provenance=api.bind_feature_provenance(batch.context,batch.r_peaks,X,batch.representation_r_peaks,
        batch.representation,mask,mask,reasons,peak_source='annotated')
    result=session.infer(replace(batch,provenance=provenance),record_id='100',patient_id='100',expected_context=batch.context)
    assert len(result.classification.beats)==4 and all(b.label is None for b in result.classification.beats)
    assert result.probabilities.empty and provider.calls==[]


def test_unknown_label_output_never_defaults_to_normal(setup,monkeypatch):
    session,batch,provider=setup
    monkeypatch.setattr(provider,'predict_beats',lambda X,**k:np.array(['Q']*len(X)))
    with pytest.raises(ValueError,match='Salida RF'):
        session.infer(batch,record_id='100',patient_id='100',expected_context=batch.context)
