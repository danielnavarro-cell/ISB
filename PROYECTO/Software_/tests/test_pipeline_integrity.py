"""Task 02: synthetic regression tests; never fit or load the saved RF."""
import importlib.util
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'Software_'))
import features as f
import data_loader as dl
import build_features as bf


def module(name):
    path = ROOT / 'RandomForest' / (name + ' (1).py')
    spec = importlib.util.spec_from_file_location('rf_' + name, path)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


def feature_frame():
    return pd.DataFrame(np.ones((2, 109)), columns=f.FEATURE_COLUMNS)


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'additional', 'order', 'nan', 'inf', 'text'])
def test_feature_contract_rejects(defect):
    frame = feature_frame()
    if defect == 'missing': frame = frame.drop(columns='rr_prev')
    if defect == 'duplicate': frame = pd.concat([frame, frame[['rr_prev']]], axis=1)
    if defect == 'additional': frame['bpm'] = 80
    if defect == 'order': frame = frame[frame.columns[::-1]]
    if defect in ('nan', 'inf'): frame.iloc[0, 0] = float(defect)
    if defect == 'text': frame['rr_prev'] = '1.0'
    with pytest.raises(ValueError): module('classifier')._check_columns(frame)


def test_valid_feature_contract():
    module('classifier')._check_columns(feature_frame())
    assert len(f.FEATURE_COLUMNS) == 109


def table():
    a,b = dl.get_split('mitbih')
    rows=[]
    for split, records in [('DS1', a), ('DS2', b)]:
        for rec in records:
            rows.append(dict(db='mitbih', patient_id=dl.get_patient_id('mitbih',rec),
                             role='train' if split=='DS1' else 'internal_eval',
                             peak_source='gt', rr_policy='all_beat_events_v2',
                             record=rec, split=split, beat_idx=0, r_sample=360, clase_aami='N',
                             **{c:1. for c in f.FEATURE_COLUMNS}))
    return pd.DataFrame(rows)


@pytest.mark.parametrize('defect', ['201_202', 'wrong_split', 'unknown_record', 'icentia', 'patient', 'role', 'mixed_peaks', 'old_rr'])
def test_training_rejects_partition(defect):
    frame=table()
    if defect=='201_202': frame.loc[frame.split=='DS2','record']='202'
    if defect=='wrong_split': frame.loc[0,'split']='DS2'
    if defect=='unknown_record': frame.loc[0,'record']='999'
    if defect=='icentia': frame.loc[0,'db']='icentia'
    if defect=='patient': frame.loc[0,'patient_id']='wrong'
    if defect=='role': frame.loc[0,'role']='external_eval'
    if defect=='mixed_peaks': frame.loc[0,'peak_source']='xqrs'
    if defect=='old_rr': frame.loc[0,'rr_policy']='legacy'
    with pytest.raises(ValueError): module('train').split_ds(frame)


def test_training_valid_and_xy():
    train=module('train');a,b=train.split_ds(table())
    X,y,g=train.xy(a)
    assert X.shape==(22,109) and len(b)==21
    assert set(g)==set(a.patient_id)
    assert list(X.columns)==f.FEATURE_COLUMNS


def synthetic_record(excluded=True):
    return dl.Record('icentia','p00943','p00943',np.sin(np.arange(1440)/20),360,250,'test',
                     np.array([360,1080]),np.array(['N','N']),np.array(['N','N']),
                     {'excluded_samples':np.array([720]) if excluded else np.array([],dtype=int)})


def test_Q_context_matches_gt_and_detected(monkeypatch):
    monkeypatch.setattr(dl,'load_record',lambda *args,**kw:synthetic_record())
    gt,_=bf.process_record('icentia','p00943','external_eval',None,18)
    auto,log=bf.process_record('icentia','p00943','external_eval',lambda x,fs:np.array([360,720,1080]),18)
    np.testing.assert_allclose(gt[f.RR_COLUMNS],auto[f.RR_COLUMNS])
    np.testing.assert_allclose(gt.rr_prev,[1,1])
    assert len(gt)==2 and log['sobre_excluidos']==1
    assert set(gt.clase_aami)=={'N'}
    assert set(gt.role)=={'external_eval'} and set(gt.rr_policy)=={'all_beat_events_v2'}


def test_empty_reference_and_only_excluded(monkeypatch):
    rec=synthetic_record();rec.ann_samples=np.array([],dtype=int);rec.ann_aami=np.array([],dtype=str)
    rec.ann_symbols=np.array([],dtype=str)
    monkeypatch.setattr(dl,'load_record',lambda *args,**kw:rec)
    _,log=bf.process_record('icentia','p00943','external_eval',lambda x,fs:np.array([720]),18)
    assert np.isnan(log['vpp_%'])
    rec.extra['excluded_samples']=np.array([],dtype=int)
    result,log=bf.process_record('icentia','p00943','external_eval',lambda x,fs:np.array([720]),18)
    assert result.empty and log['falsos_positivos']==1


def test_cv_selected_params_not_defaults():
    train=module('train')
    results=pd.DataFrame([dict(n_estimators=200,max_depth=20.,f1_macro_mean=.9),
                          dict(n_estimators=400,max_depth=np.nan,f1_macro_mean=.8)])
    chosen=train.select_cv_params(results)
    assert chosen['n_estimators']==200 and chosen['max_depth']==20
    assert chosen['random_state']==42
    results.loc[0,'max_depth']=np.nan
    assert train.select_cv_params(results)['max_depth'] is None


def test_cv_uses_patient_groups_without_fitting(monkeypatch):
    train=module('train');frame=table();ds1=frame[frame.split=='DS1'].copy()
    captured=[]
    def fake_cv(estimator,X,y,cv,groups,**kwargs):
        for tr,te in cv.split(X,y,groups):
            assert set(groups[tr]).isdisjoint(groups[te])
        captured.append(groups)
        return np.ones(5)*.5
    monkeypatch.setattr(train,'cross_val_score',fake_cv)
    train.search_hyperparams(ds1)
    assert captured and set(captured[0])==set(ds1.patient_id)


def test_root_help_imports_without_training():
    result=subprocess.run([sys.executable,str(ROOT/'RandomForest/train (1).py'),'--help'],
                          cwd=ROOT,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_csv_duplicate_header_rejected(tmp_path):
    frame=table();path=tmp_path/'bad.csv';frame.to_csv(path,index=False)
    text=path.read_text().replace('rr_next,','rr_prev,',1);path.write_text(text)
    with pytest.raises(ValueError): module('train').load_data(path)


def test_model_metadata_schema(tmp_path):
    import model_metadata as mm
    manifest=mm.make_manifest(table(),{'n_estimators':200},classes=['N','S','V','F'],
                              data_hash='test_hash',selection='fixed')
    assert manifest['feature_columns']==f.FEATURE_COLUMNS
    assert manifest['rr_policy']=='all_beat_events_v2'
    assert manifest['training']['db']=='mitbih'
    assert manifest['training']['records']==dl.get_split('mitbih')[0]
    mm.validate_manifest(manifest)
    manifest['feature_columns']=manifest['feature_columns'][::-1]
    with pytest.raises(ValueError):mm.validate_manifest(manifest)


@pytest.mark.parametrize('defect', ['missing', 'duplicate', 'additional', 'order', 'nan', 'inf'])
def test_training_rejects_bad_features(defect):
    frame=table()
    if defect=='missing':frame=frame.drop(columns='rr_prev')
    if defect=='duplicate':frame=pd.concat([frame,frame[['rr_prev']]],axis=1)
    if defect=='additional':frame['bpm']=70
    if defect=='order':
        cols=list(frame.columns);a=cols.index('rr_prev');cols[a],cols[a+1]=cols[a+1],cols[a];frame=frame[cols]
    if defect in ('nan','inf'):frame.loc[0,'rr_prev']=float(defect)
    with pytest.raises(ValueError):module('train').split_ds(frame)


def test_icentia_external_only():
    frame=table().iloc[:1].copy()
    frame['db']='icentia';frame['record']='p00943';frame['patient_id']='p00943'
    frame['role']='external_eval';frame['split']='external_eval'
    dl.validate_partition_frame(frame,db='icentia',splits=('external_eval',))
    with pytest.raises(ValueError):module('train').split_ds(frame)
    frame['split']='DS1'
    with pytest.raises(ValueError):dl.validate_partition_frame(frame,db='icentia',splits=('DS1',))


def test_missing_Q_is_not_inserted_into_detector(monkeypatch):
    monkeypatch.setattr(dl,'load_record',lambda *a,**kw:synthetic_record())
    auto,log=bf.process_record('icentia','p00943','external_eval',lambda x,fs:np.array([360,1080]),18)
    np.testing.assert_allclose(auto.rr_prev,[2,2])
    assert log['sobre_excluidos']==0


def test_false_positive_remains_RR_context(monkeypatch):
    monkeypatch.setattr(dl,'load_record',lambda *a,**kw:synthetic_record(excluded=False))
    auto,log=bf.process_record('icentia','p00943','external_eval',lambda x,fs:np.array([360,720,1080]),18)
    np.testing.assert_allclose(auto.rr_prev,[1,1])
    assert log['falsos_positivos']==1 and len(auto)==2


def test_validate_only_from_other_cwd(tmp_path):
    path=tmp_path/'valid.csv';table().to_csv(path,index=False)
    result=subprocess.run([sys.executable,str(ROOT/'RandomForest/train (1).py'),
                           '--data',str(path),'--validate-only'],cwd=tmp_path,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert not (tmp_path/'models').exists()
    result=subprocess.run([sys.executable,str(ROOT/'RandomForest/classifier (1).py'),'--help'],
                           cwd=tmp_path,capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_main_passes_selected_CV_params_without_fit(monkeypatch,tmp_path):
    train=module('train');path=tmp_path/'data.csv';table().to_csv(path,index=False)
    monkeypatch.setattr(train,'MODEL_DIR',tmp_path/'outputs')
    results=pd.DataFrame([dict(n_estimators=200,max_depth=20,f1_macro_mean=.8)])
    monkeypatch.setattr(train,'search_hyperparams',lambda ds1:results)
    class StopBeforeFit(Exception):pass
    def intercept(a,b,params):
        assert params['n_estimators']==200 and params['max_depth']==20
        assert set(a.split)=={'DS1'} and set(b.split)=={'DS2'}
        raise StopBeforeFit
    monkeypatch.setattr(train,'train_and_evaluate',intercept)
    with pytest.raises(StopBeforeFit):train.main(['--data',str(path),'--cv'])


def test_direct_fit_and_cv_reject_bad_partition_before_estimator(monkeypatch):
    train=module('train');a,b=train.split_ds(table())
    def forbidden(*a,**kw):pytest.fail('No estimator may be created in this test')
    monkeypatch.setattr(train,'RandomForestClassifier',forbidden)
    with pytest.raises(ValueError):train.train_and_evaluate(b,a)
    with pytest.raises(ValueError):train.search_hyperparams(b)


def test_legacy_model_rejected_before_deserialization(monkeypatch,tmp_path):
    classifier=module('classifier');path=tmp_path/'legacy.joblib';path.write_bytes(b'not an actual model')
    monkeypatch.setattr(classifier.joblib,'load',lambda *a:pytest.fail('Must not deserialize legacy model'))
    with pytest.raises(ValueError,match='manifiesto'):classifier.load_model(path)


def test_metadata_bound_to_model_and_class_order(tmp_path):
    import json
    import model_metadata as mm
    path=tmp_path/'dummy.joblib';path.write_bytes(b'not deserialized')
    manifest=mm.make_manifest(table(),{'n_estimators':200},classes=['F','N','S','V'],data_hash='test',selection='fixed')
    mm.save_manifest(path,manifest)
    assert mm.read_verified_manifest(path)['classes']==['F','N','S','V']
    path.write_bytes(b'changed')
    with pytest.raises(ValueError,match='hash'):mm.read_verified_manifest(path)


def test_build_exports_external_provenance_and_finite_features(monkeypatch,tmp_path):
    monkeypatch.setattr(dl,'load_record',lambda *a,**kw:synthetic_record())
    monkeypatch.setattr(dl,'get_split',lambda *a,**kw:([],['p00943']))
    path=bf.build('icentia','gt',out_dir=tmp_path)
    result=f.read_feature_csv(path,dl.TABLE_METADATA)
    assert len(result.columns)==119
    assert set(result.split)=={'external_eval'} and set(result.role)=={'external_eval'}
    assert set(result.peak_source)=={'gt'} and set(result.rr_policy)=={'all_beat_events_v2'}
    np.testing.assert_allclose(result.rr_prev,[1,1])
    with pytest.raises(ValueError):module('train').load_data(path)


def test_validated_model_load_checks_estimator_names_without_inference(monkeypatch,tmp_path):
    import model_metadata as mm
    from types import SimpleNamespace
    classifier=module('classifier');path=tmp_path/'fake.joblib';path.write_bytes(b'not a real pickle')
    manifest=mm.make_manifest(table(),{},classes=['F','N','S','V'],data_hash='test',selection='fixed')
    mm.save_manifest(path,manifest)
    estimator=SimpleNamespace(n_features_in_=109,feature_names_in_=f.FEATURE_COLUMNS,classes_=['F','N','S','V'])
    monkeypatch.setattr(classifier.joblib,'load',lambda p:estimator)
    assert classifier.load_model(path) is estimator
    classifier._MODEL_CACHE.clear();estimator.feature_names_in_=f.FEATURE_COLUMNS[::-1]
    with pytest.raises(ValueError):classifier.load_model(path)
