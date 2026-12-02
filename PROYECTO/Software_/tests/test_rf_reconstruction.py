"""Reconstruction guards only; no real downloads, training or legacy models."""
import importlib.util
from pathlib import Path
import hashlib
import io
from urllib.error import HTTPError

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('verified_rf_rebuild', ROOT/'RandomForest/rebuild_verified.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def table():
    rows = []
    for split, records in zip(('DS1', 'DS2'), runner.dl.get_split('mitbih')):
        for record in records:
            for beat, label in enumerate(('N','S','V','F','Q')):
                rows.append(dict(db='mitbih', patient_id=runner.dl.get_patient_id('mitbih',record),
                    role='train' if split=='DS1' else 'internal_eval', peak_source='gt',
                    rr_policy=runner.dl.RR_POLICY, record=record, split=split, beat_idx=beat,
                    r_sample=360*(beat+1), clase_aami=label, **dict.fromkeys(runner.FEATURE_COLUMNS,1.)))
    return pd.DataFrame(rows)


def test_checksum_rejects_modified_input(tmp_path):
    path=tmp_path/'101.dat';path.write_bytes(b'original')
    with pytest.raises(ValueError, match='Checksum'):
        runner.verify_checksum(path,hashlib.sha256(b'other').hexdigest())
    assert path.read_bytes()==b'original'


def test_existing_verified_file_never_opens_network(tmp_path,monkeypatch):
    path=tmp_path/'101.dat';path.write_bytes(b'original')
    monkeypatch.setattr(runner,'urlopen',lambda *a,**k:pytest.fail('Network must not run'))
    assert runner.download_checked('https://physionet.org/unused',path,hashlib.sha256(b'original').hexdigest())=='reused'


def test_bad_download_never_becomes_input(tmp_path,monkeypatch):
    class Response(io.BytesIO):
        url='https://physionet.org/files/mitdb/1.0.0/101.dat'
    monkeypatch.setattr(runner,'urlopen',lambda *a,**k:Response(b'wrong'))
    destination=tmp_path/'101.dat'
    with pytest.raises(ValueError):
        runner.download_checked(Response.url,destination,hashlib.sha256(b'expected').hexdigest())
    assert not destination.exists()


def test_temporary_http_failure_retries_without_duplicate_input(tmp_path,monkeypatch):
    class Response(io.BytesIO):
        url='https://physionet.org/files/mitdb/1.0.0/101.dat'
    calls=[]
    def retrieve(*args,**kwargs):
        calls.append(1)
        if len(calls)==1:raise HTTPError(Response.url,502,'gateway',None,None)
        return Response(b'valid')
    monkeypatch.setattr(runner,'urlopen',retrieve)
    monkeypatch.setattr(runner.time,'sleep',lambda value:None)
    destination=tmp_path/'101.dat'
    runner.download_checked(Response.url,destination,hashlib.sha256(b'valid').hexdigest())
    assert len(calls)==2 and destination.read_bytes()==b'valid'


def test_permanent_http_failure_does_not_retry(tmp_path,monkeypatch):
    calls=[]
    def retrieve(*args,**kwargs):
        calls.append(1)
        raise HTTPError('https://physionet.org/missing',404,'missing',None,None)
    monkeypatch.setattr(runner,'urlopen',retrieve)
    with pytest.raises(HTTPError):runner.download_checked('https://physionet.org/missing',tmp_path/'101.dat')
    assert len(calls)==1


def test_ds2_missing_is_not_downloaded(tmp_path,monkeypatch):
    monkeypatch.setattr(runner.dl,'get_split',lambda *a,**k:(['101'],['100']))
    checksums={r+ext:'0'*64 for r in ('100','101') for ext in ('.dat','.hea','.atr')}
    with pytest.raises(FileNotFoundError,match='DS2 existente incompleto'):
        runner.plan_sources(tmp_path,tmp_path/'existing',checksums)


def test_routing_is_local_and_restored_on_failure(monkeypatch,tmp_path):
    old_ensure,old_load=runner.dl.ensure_downloaded,runner.dl.load_record
    with pytest.raises(RuntimeError):
        with runner.verified_inputs({'101':tmp_path/'101'},{}):
            assert runner.dl.ensure_downloaded('mitbih','101')==tmp_path/'101'
            with pytest.raises(ValueError):runner.dl.ensure_downloaded('icentia','101')
            raise RuntimeError('synthetic failure')
    assert runner.dl.ensure_downloaded is old_ensure and runner.dl.load_record is old_load


def test_complete_dataset_keeps_q_context():
    frame=table()
    runner.validate_dataset(frame)
    assert len(frame[frame.clase_aami=='Q'])==43
    with pytest.raises(ValueError,match='incompleta'):
        runner.validate_dataset(frame[frame.record!='101'])


@pytest.mark.parametrize('defect',['order','nonfinite','patient','rr','detector'])
def test_invalid_tables_rejected(defect):
    frame=table()
    if defect=='order':frame=frame[list(frame.columns[:-109])+list(reversed(runner.FEATURE_COLUMNS))]
    if defect=='nonfinite':frame.loc[0,'rr_prev']=np.inf
    if defect=='patient':frame.loc[0,'patient_id']='not_the_patient'
    if defect=='rr':frame['rr_policy']='legacy_unknown'
    if defect=='detector':frame['peak_source']='xqrs'
    with pytest.raises(ValueError):runner.validate_dataset(frame)


def test_cv_is_patient_grouped_ds1_only():
    frame=table();ds1=frame[(frame.split=='DS1') & (frame.clase_aami!='Q')]
    folds=runner.patient_folds(ds1)
    seen=[]
    for train,valid in folds:
        assert not set(ds1.iloc[train].patient_id)&set(ds1.iloc[valid].patient_id)
        seen.extend(valid)
    assert sorted(seen)==list(range(len(ds1)))
    with pytest.raises(ValueError):runner.patient_folds(frame[frame.clase_aami!='Q'])


def test_fixed_grid_and_selection_uses_cv_scores_only():
    grid=runner.candidate_grid()
    assert len(grid)==6 and {p['class_weight'] for p in grid}=={None,'balanced','balanced_subsample'}
    assert all(p['random_state']==42 for p in grid)
    assert runner.select_candidate([dict(params=grid[0],mean_macro_f1=.7),dict(params=grid[1],mean_macro_f1=.8)])==grid[1]
    assert runner.select_candidate([dict(params=grid[0],mean_macro_f1=.8),dict(params=grid[1],mean_macro_f1=.8)])==grid[0]
    with pytest.raises(ValueError):runner.select_candidate([dict(params=grid[0],mean_macro_f1=float('nan'))])


def test_run_lock_cannot_be_overwritten(tmp_path):
    path=tmp_path/'training_protocol.json'
    runner.write_json(path,dict(seed=42),exclusive=True)
    with pytest.raises(FileExistsError):runner.write_json(path,dict(seed=99),exclusive=True)
    assert '42' in path.read_text()


def numpy_adapter():
    import sys
    sys.path.insert(0,str(ROOT/'RandomForest'))
    import train_verified_numpy
    return train_verified_numpy


def test_arrow_targets_become_numpy_without_changing_features_or_values():
    from sklearn.utils import _safe_indexing
    helper=runner.p2_helpers()
    frame=table()
    X,y,groups=helper.xy(frame)
    original=frame.copy(deep=True)
    X2,y2,g2=numpy_adapter().numpy_targets((X,y,groups))
    assert X2 is X and isinstance(y2,np.ndarray) and isinstance(g2,np.ndarray)
    assert y2.tolist()==list(y) and g2.tolist()==list(groups)
    assert _safe_indexing(y2,np.array([1,0])).tolist()==[y2[1],y2[0]]
    pd.testing.assert_frame_equal(frame,original)


@pytest.mark.parametrize('existing',['model','cv_results.json','evaluation_started.json','completed.json'])
def test_compatibility_adapter_cannot_restart_existing_fit_or_evaluation(existing,tmp_path,monkeypatch):
    adapter=numpy_adapter()
    monkeypatch.setattr(adapter.experiment,'ROOT',tmp_path)
    output=tmp_path/'resultados_bitalino/run'
    output.mkdir(parents=True)
    (output/'training_protocol.json').write_text('{}')
    path=output/existing
    path.mkdir() if existing=='model' else path.write_text('{}')
    with pytest.raises(ValueError,match='No reiniciar'):
        adapter.train(output,resume_pre_fit=True)
    assert (output/'training_protocol.json').exists()


def test_finalization_reuses_saved_outputs_and_rejects_corrupt_metrics():
    import sys
    sys.path.insert(0,str(ROOT/'RandomForest'))
    import finalize_verified
    from sklearn.metrics import classification_report,confusion_matrix
    predictions=pd.DataFrame(dict(record=['100']*4,patient_id=['100']*4,r_sample=[1,2,3,4],
                                  reference=['N','S','V','F'],prediction=['N','S','V','F']))
    report=classification_report(predictions.reference,predictions.prediction,
                                 labels=runner.CLASSES,output_dict=True,zero_division=0)
    metrics=dict(n_test=4,ds2_predict_calls=1,macro_f1=1.,classification_report=report,
                 confusion_matrix=confusion_matrix(predictions.reference,predictions.prediction,
                                                   labels=runner.CLASSES).tolist())
    y,p=finalize_verified.verify_saved_predictions(predictions,metrics)
    assert y.tolist()==p.tolist()
    metrics['macro_f1']=.5
    with pytest.raises(ValueError,match='Macro-F1'):
        finalize_verified.verify_saved_predictions(predictions,metrics)
