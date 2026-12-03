"""Focused local integration, without public deployment or RF inference."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import numpy as np
import pytest
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest
import qrs_integration as integration
from p4_pipeline import AnalysisConfig,analyze_file,report_dict,display_signal
from p4_charts import comparison_figure
from workflow_runtime import runtime,synthetic_ecg
from evaluation_store import validate_person

APP=Path(__file__).resolve().parents[1]/'app.py'


@pytest.mark.parametrize('method',integration.METHODS)
@pytest.mark.parametrize('fs',[100,360,1000])
def test_selected_detector_gets_its_contract_and_preserves_sample_grid(method,fs):
    if not integration.detector_catalog()[method]['available']:
        pytest.skip('Optional detector not installed')
    t=np.arange(12*fs)/fs
    signal=sum(np.exp(-.5*((t-b)/.012)**2) for b in np.arange(.8,11.5,.8))
    data=('amplitude\n'+'\n'.join(map(str,signal))).encode()
    function=integration.FUNCTIONS[method]
    original=getattr(integration.peak_detection,function)
    with patch.object(integration.peak_detection,function,wraps=original) as selected:
        with patch.object(integration.peak_detection,integration.FUNCTIONS[next(k for k in integration.METHODS if k!=method)],side_effect=AssertionError('unselected detector')):
            result=analyze_file(data,AnalysisConfig(fs_csv=fs,detector=method))
    assert selected.call_count==1
    expected=result.filtered if method=='find_peaks' else result.raw
    np.testing.assert_array_equal(selected.call_args.args[0],expected)
    assert selected.call_args.args[1]==fs
    assert result.acquisition['samples']==12*fs and result.fs==fs
    assert result.peaks.dtype.kind=='i' and np.all(np.diff(result.peaks)>0)
    assert np.all((result.peaks>=0)&(result.peaks<len(result.raw)))
    np.testing.assert_allclose(result.rr_table.rr_ms,np.diff(result.peaks)/fs*1000)
    report=report_dict(result)
    assert report['detector_info']['key']==method and not report['detector_info']['resampled']
    assert report['detector']==integration.NAMES[method]
    assert report['filtering']['role']==('find_peaks_detection' if method=='find_peaks' else 'reference_only')
    assert report['filtering']['display_signal']=='morphology'


def test_missing_optional_module_does_not_block_baseline(monkeypatch):
    original=integration.find_spec
    monkeypatch.setattr(integration,'find_spec',lambda name:None if name=='ecgdetectors' else original(name))
    assert not integration.detector_catalog()['pantompkins']['available']
    with pytest.raises(integration.DetectorUnavailable):
        analyze_file(synthetic_ecg(),AnalysisConfig(detector='pantompkins'))
    assert len(analyze_file(synthetic_ecg(),AnalysisConfig(detector='find_peaks')).peaks)>0


def test_comparison_is_explicit_reuses_selected_and_exact_markers():
    result=analyze_file(synthetic_ecg(),AnalysisConfig())
    with patch.object(integration,'run_detector',wraps=integration.run_detector) as routing:
        comparison=integration.compare_result(result)
    assert routing.call_count==2
    assert comparison['runs'][result.config.detector].peaks is result.peaks
    fig=comparison_figure(result,comparison,5,10)
    assert len(fig.data)==2+len(comparison['runs'])
    for trace,run in zip(fig.data[2:],comparison['runs'].values()):
        p=run.peaks[(run.peaks>=5000)&(run.peaks<=10000)]
        np.testing.assert_array_equal(trace.x,p/result.fs)
        np.testing.assert_array_equal(trace.y,display_signal(result)[p])
    rows=integration.positional_agreement(comparison['runs'],result.fs)
    assert len(rows)==3
    assert not any(k in row for row in rows for k in ('TP','FP','FN','sensibilidad','VPP','F1'))


def test_one_comparison_failure_keeps_other_methods():
    result=analyze_file(synthetic_ecg(),AnalysisConfig())
    original=integration.run_detector
    def fail_one(method,*args,**kwargs):
        if method=='pantompkins':raise integration.DetectorUnavailable('test missing dependency')
        return original(method,*args,**kwargs)
    with patch.object(integration,'run_detector',side_effect=fail_one):
        comparison=integration.compare_result(result)
    assert set(comparison['runs'])=={'find_peaks','xqrs'} and 'pantompkins' in comparison['errors']


def test_invalid_indices_are_rejected_instead_of_rescaled():
    for indices in (np.array([4.5]),np.array([2,2]),np.array([-1]),np.array([30000])):
        with patch.object(integration.peak_detection,'detect_r_peaks',return_value=(indices,{})):
            with pytest.raises(ValueError,match='índices incompatibles'):
                analyze_file(synthetic_ecg(),AnalysisConfig(detector='find_peaks'))


def test_local_selector_comparison_pdf_and_person_cleanup(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.delenv('IMPULSO_PUBLIC_DEMO_ONLY',raising=False)
    _,store,_=runtime()
    store.create_demo_account('operator','test-password-1234','Operador ficticio')
    token=store.login('operator','test-password-1234')
    eid=store.create(token,validate_person('Persona','Ficticia',30),True,True)
    app=AppTest.from_file(str(APP),default_timeout=40)
    app.session_state['auth_token']=token
    app.session_state['evaluation_id']=eid
    app.session_state['route']='Análisis'
    app.run()
    assert not app.exception
    app.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
    for method in integration.METHODS:
        app.selectbox(key='qrs_method').select(method).run()
        assert not app.exception
        next(b for b in app.button if b.label=='Analizar registro completo').click().run()
        assert not app.exception
        result=app.session_state['analysis']
        assert result.config.detector==method and result.acquisition['samples']==30000
        assert 'qrs_comparison' not in app.session_state
        record=store.get(token,eid)
        assert record['report']['metrics']==result.metrics
        assert record['report']['detector']==integration.NAMES[method]
        pdf=store.ensure_pdf(token,eid)
        reader=PdfReader(BytesIO(pdf))
        text='\n'.join(page.extract_text() for page in reader.pages)
        assert integration.NAMES[method] in text and '30000muestras' in ''.join(text.split())
        from pdf_checks import technical_report
        assert technical_report(reader)==record['report']
    with patch.object(integration,'run_detector',wraps=integration.run_detector) as dispatch:
        app.button(key='qrs_compare').click().run()
        assert not app.exception and dispatch.call_count==2
        app.slider(key='viewport_3').set_value((5.,7.)).run()
        assert not app.exception and dispatch.call_count==2
    app.segmented_control(key='route').set_value('Resultados').run()
    app.button(key='finish_evaluation').click().run()
    app.button(key='finish_no').click().run()
    assert not app.exception and app.session_state['analysis'] is None
    assert 'qrs_comparison' not in app.session_state and 'qrs_method' not in app.session_state
    app.button(key='new').click().run()
    assert app.text_input(key='person_first').value==''


def test_real_basal_upload_xqrs_full_record_and_pdf(tmp_path,monkeypatch):
    """Private experimental input; no identifiers or annotated clinical labels."""
    path=APP.parents[1]/'Data/BASAL/BASAL D3.txt'
    if not path.exists() or not integration.detector_catalog()['xqrs']['available']:
        pytest.skip('Local BASAL D3 and optional XQRS required')
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.delenv('IMPULSO_PUBLIC_DEMO_ONLY',raising=False)
    _,store,_=runtime()
    store.create_demo_account('operator','test-password-1234','Operador ficticio')
    token=store.login('operator','test-password-1234')
    eid=store.create(token,validate_person('Persona','Ficticia',30),True,True)
    app=AppTest.from_file(str(APP),default_timeout=40)
    app.session_state['auth_token']=token
    app.session_state['evaluation_id']=eid
    app.session_state['route']='Análisis'
    app.run()
    app.segmented_control(key='source').set_value('Subir archivo').run()
    app.file_uploader[0].upload('BASAL D3.txt',path.read_bytes()).run()
    app.selectbox(key='qrs_method').select('xqrs').run()
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    assert not app.exception
    result=app.session_state['analysis']
    assert result.acquisition['samples']==31350 and len(result.raw)==31350 and result.fs==1000
    assert result.metrics['n_peaks']==48 and result.metrics['bpm']==93.3
    assert result.acquisition['analysis_scope']=='full_record'
    report=store.get(token,eid)['report']
    assert report['metrics']==result.metrics and report['detector']=='XQRS'
    reader=PdfReader(BytesIO(store.ensure_pdf(token,eid)))
    text='\n'.join(page.extract_text() for page in reader.pages)
    assert '31350muestras' in ''.join(text.split()) and 'XQRS' in text and '93,3' in text
    from pdf_checks import technical_report
    assert technical_report(reader)==report
