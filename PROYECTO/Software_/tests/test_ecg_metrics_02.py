"""Retrospective default and immutable result snapshots; no patient classification."""
from dataclasses import replace
from io import BytesIO
import hashlib
import json
import numpy as np
import pytest
from unittest.mock import patch
from cryptography.fernet import Fernet
from pypdf import PdfReader
from p4_pipeline import AnalysisConfig, analyze_file, report_dict, ANALYSIS_VERSION, display_signal
from workflow_runtime import synthetic_ecg
from qrs_integration import compare_result
from p4_charts import ecg_figure, rr_figure, plot_snapshot
from evaluation_store import EvaluationStore, validate_person
from streamlit.testing.v1 import AppTest
from pathlib import Path
from p4_pipeline import matches_stored_analysis

APP=Path(__file__).resolve().parents[1]/'app.py'


def test_new_default_is_xqrs_and_has_analysis_identity():
    assert AnalysisConfig().detector=='xqrs'
    r=analyze_file(synthetic_ecg(),AnalysisConfig())
    report=report_dict(r)
    assert report['detector']=='XQRS'
    assert report['analysis_version']==ANALYSIS_VERSION
    assert report['analysis_id']
    assert report['r_peaks_samples']==r.peaks.tolist()
    from p4_pipeline import report_text
    assert report['analysis_id'].encode() in report_text(r)
    assert b'XQRS' in report_text(r)


def test_same_peaks_metrics_markers_and_comparison_does_not_mutate():
    r=analyze_file(synthetic_ecg(),AnalysisConfig())
    before=json.dumps(report_dict(r),sort_keys=True)
    peaks=r.peaks.copy();filtered=r.filtered.copy()
    comparison=compare_result(r)
    assert comparison['runs']['xqrs'].peaks is r.peaks
    assert comparison['analysis_id']==report_dict(r)['analysis_id']
    assert json.dumps(report_dict(r),sort_keys=True)==before
    np.testing.assert_array_equal(r.peaks,peaks)
    np.testing.assert_array_equal(r.filtered,filtered)
    rr=np.diff(peaks)*1000/r.fs
    assert len(rr)==len(peaks)-1
    np.testing.assert_allclose(r.rr_table.rr_ms,rr)
    assert r.metrics['bpm']==pytest.approx(round(60000/rr.mean(),1))
    assert r.metrics['sdnn_rr_ms']==pytest.approx(round(np.std(rr),1))
    for a,b in [(0,30),(5,10)]:
        q=peaks[(peaks/r.fs>=a)&(peaks/r.fs<=b)]
        trace=ecg_figure(r,a,b).data[2]
        np.testing.assert_array_equal(trace.x,q/r.fs)
        np.testing.assert_array_equal(trace.y,display_signal(r)[q])
        snap=plot_snapshot(r,a,b)
        np.testing.assert_array_equal(snap['r_time'],q/r.fs)
    np.testing.assert_array_equal(rr_figure(r).data[0].y,rr)


def test_old_report_and_pdf_are_not_recomputed_or_upgraded(tmp_path):
    store=EvaluationStore(tmp_path/'isolated.sqlite3',Fernet.generate_key())
    store.create_demo_account('qa','test-password-1234','Operador ficticio')
    token=store.login('qa','test-password-1234')
    oldid=store.create(token,validate_person('Prueba','Ficticia',30),True,True)
    old=analyze_file(synthetic_ecg(),AnalysisConfig(detector='find_peaks'))
    store.save_analysis(token,oldid,old,synthetic_ecg())
    # Simulate an existing snapshot written before analysis identity existed.
    with store.db() as db:
        row=store._owned(db,token,oldid);payload=store.unpack(row['payload'])
        for key in ('analysis_version','analysis_id','r_peaks_samples'):payload['report'].pop(key,None)
        db.execute('UPDATE evaluations SET payload=? WHERE id=?',(store.pack(payload),oldid))
    old_record=store.get(token,oldid);old_pdf=store.ensure_pdf(token,oldid)
    newid=store.create(token,validate_person('Otra','Ficticia',31),True,True)
    new=analyze_file(synthetic_ecg(),AnalysisConfig())
    store.save_analysis(token,newid,new,synthetic_ecg())
    record=store.get(token,newid)
    assert record['report']==report_dict(new)
    assert record['overview']['r_time']==(new.peaks/new.fs).tolist()
    pdf=store.ensure_pdf(token,newid)
    reader=PdfReader(BytesIO(pdf));text='\n'.join(p.extract_text() for p in reader.pages)
    technical=reader.trailer['/Root']['/Metadata'].get_data().decode('utf-8')
    for value in [ANALYSIS_VERSION,record['report']['analysis_id']]:assert value in technical
    for value in ['XQRS',f"{new.metrics['bpm']:.1f}".replace('.',',')]:
        assert value in text
    for key in ('report','plot','overview'):
        assert store.get(token,oldid)[key]==old_record[key]
    with patch('p4_pipeline.analyze_file',side_effect=AssertionError('must not recompute')):
        assert store.ensure_pdf(token,oldid)==old_pdf
    assert 'analysis_version' not in store.get(token,oldid)['report']


@pytest.mark.parametrize('peaks',[np.array([],dtype=int),np.array([100],dtype=int)])
def test_insufficient_peaks_no_misleading_metrics(peaks):
    with patch('peak_detection.detect_r_peaks_xqrs',return_value=peaks):
        r=analyze_file(synthetic_ecg(),AnalysisConfig(detector='xqrs'))
    assert r.metrics['bpm'] is None and r.metrics['mean_rr_ms'] is None
    assert r.metrics['sdnn_rr_ms'] is None and r.metrics['n_rr']==0


@pytest.mark.parametrize('peaks',[np.array([20,20]),np.array([-1,100]),np.array([1,30000]),np.array([5.5])])
def test_invalid_xqrs_indices_are_rejected(peaks):
    with patch('peak_detection.detect_r_peaks_xqrs',return_value=peaks):
        with pytest.raises(ValueError):analyze_file(synthetic_ecg(),AnalysisConfig(detector='xqrs'))


@pytest.mark.parametrize('fs',[125,128,360,1000])
@pytest.mark.parametrize('invert',[False,True])
def test_xqrs_gets_only_original_oriented_samples(fs,invert):
    t=np.arange(10*fs)/fs
    raw=np.sin(t)+sum(5*np.exp(-.5*((t-b)/.015)**2) for b in [1,2,3,4,5,6,7,8])
    content=('ecg_adc\n'+'\n'.join(map(str,raw))).encode()
    original=__import__('peak_detection').detect_r_peaks_xqrs
    with patch('peak_detection.detect_r_peaks_xqrs',wraps=original) as method:
        r=analyze_file(content,AnalysisConfig(fs_csv=fs,invert=invert,mains_hz=0))
    np.testing.assert_array_equal(method.call_args.args[0],r.raw*(-1 if invert else 1))
    assert method.call_count==1 and r.fs==fs and len(r.raw)==10*fs
    assert len(r.rr_table)==len(r.peaks)-1
    np.testing.assert_allclose(r.rr_table.rr_ms,np.diff(r.peaks)*1000/fs)


def test_invalid_quality_hides_metrics_and_is_retained_in_report():
    from types import SimpleNamespace
    quality=SimpleNamespace(summary=dict(window_counts={'invalid':1,'compromised':0}))
    with patch('p4_pipeline.assess_quality',return_value=quality):
        r=analyze_file(synthetic_ecg(),AnalysisConfig())
    assert r.metrics['bpm'] is None and r.metrics['mean_rr_ms'] is None
    assert r.metrics['sdnn_rr_ms'] is None and len(r.peaks)>2
    assert report_dict(r)['quality_summary']==quality.summary
    assert any('inválidas' in w for w in report_dict(r)['cautions'])


def test_missing_xqrs_never_silently_falls_back():
    import qrs_integration as integration
    find=integration.find_spec
    with patch.object(integration,'find_spec',side_effect=lambda name:None if name=='wfdb' else find(name)):
        with pytest.raises(integration.DetectorUnavailable):analyze_file(synthetic_ecg(),AnalysisConfig())


def test_ui_default_pending_selector_stale_session_history_and_pdf(tmp_path,monkeypatch):
    from workflow_runtime import runtime
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo');monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    _,store,_=runtime();store.create_demo_account('metrics','test-password-1234','Operador ficticio')
    token=store.login('metrics','test-password-1234')
    eid=store.create(token,validate_person('Persona','Ficticia',30),True,True)
    app=AppTest.from_file(str(APP),default_timeout=40)
    app.session_state['auth_token']=token;app.session_state['evaluation_id']=eid
    app.session_state['route']='Análisis';app.run()
    app.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
    assert not app.exception and app.selectbox(key='qrs_method').value=='xqrs'
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    result=app.session_state['analysis'];saved=store.get(token,eid)
    assert matches_stored_analysis(result,saved['report'])
    app.button(key='qrs_compare').click().run()
    assert app.session_state['analysis'].analysis_id==result.analysis_id
    assert store.get(token,eid)['report']==saved['report']
    # A new choice is pending, never a relabel of the already computed result.
    app.selectbox(key='qrs_method').select('find_peaks').run()
    assert app.session_state['analysis'].config.detector=='xqrs'
    assert store.get(token,eid)['report']==saved['report']
    # A stale object must not replace the actual stored Results snapshot.
    stale=analyze_file(synthetic_ecg(),AnalysisConfig(detector='find_peaks'))
    app.session_state['analysis']=stale
    app.segmented_control(key='route').set_value('Resultados').run()
    assert not app.exception
    assert any('Detector guardado: XQRS' in c.value for c in app.caption)
    assert store.get(token,eid)['report']==saved['report']
    assert not matches_stored_analysis(stale,saved['report'])


def test_xqrs_positions_keep_the_existing_109_feature_contract():
    from features import extract_beat_features,FEATURE_COLUMNS,validate_feature_frame
    r=analyze_file(synthetic_ecg(),AnalysisConfig(fs_csv=360))
    x=extract_beat_features(r.filtered,r.peaks,r.fs)
    assert list(x.columns)==FEATURE_COLUMNS and len(FEATURE_COLUMNS)==109
    assert len(x)==len(r.peaks)
    np.testing.assert_array_equal(x.r_amp,r.filtered[r.peaks])
    validate_feature_frame(x)


def test_invalid_quality_comparison_does_not_restore_unavailable_bpm(tmp_path,monkeypatch):
    from workflow_runtime import runtime
    from ecg_quality import assess_quality
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo');monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    _,store,_=runtime();store.create_demo_account('qa','test-password-1234','Operador ficticio')
    token=store.login('qa','test-password-1234')
    eid=store.create(token,validate_person('Persona','Ficticia',30),True,True)
    invalid=assess_quality(np.zeros(30000),1000,'u. originales')
    with patch('p4_pipeline.assess_quality',return_value=invalid):
        result=analyze_file(synthetic_ecg(),AnalysisConfig())
    store.save_analysis(token,eid,result,synthetic_ecg())
    app=AppTest.from_file(str(APP),default_timeout=40)
    for key,value in dict(auth_token=token,evaluation_id=eid,route='Análisis',analysis=result,
                          source_token=result.source_sha256).items():
        app.session_state[key]=value
    app.run()
    app.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
    app.session_state['analysis']=result
    app.run();app.button(key='qrs_compare').click().run()
    assert not app.exception
    comparison=next(frame.value for frame in app.dataframe if 'bpm' in frame.value.columns)
    assert comparison.bpm.isna().all()
    assert next(m for m in app.metric if m.label=='FC estimada · BPM').value=='—'
