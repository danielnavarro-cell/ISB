"""System integration with a fixed public reference and isolated fictional history."""
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import hashlib
import numpy as np
import pandas as pd
import pytest
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest
from ecg_system import analyze_public_reference,public_reference,PUBLIC_SHA,summarize_compatibility
from p4_pipeline import analyze_file,AnalysisConfig,report_dict,matches_stored_analysis
from test_professional_ui import local,login
from ecg_import import acquisition_metadata

ROOT=Path(__file__).resolve().parents[2]
APP=ROOT/'Software_/app.py'


@pytest.mark.parametrize('resolutions,expected',[
    ([4,1,1,1,1,10],10),([10],10),([4,1],None)])
def test_adc_resolution_is_aligned_to_selected_column(resolutions,expected):
    header=dict(channels=[2],column=['nSeq','I1','I2','O1','O2','A2'],resolution=resolutions)
    assert acquisition_metadata(header,'A2')['adc_bits']==expected


@pytest.fixture(scope='module')
def public_analysis():
    return analyze_public_reference()


def test_public_native_samples_classification_and_original_alignment(public_analysis):
    result,content=public_analysis
    raw,meta,original=public_reference()
    assert original==content and hashlib.sha256(content).hexdigest()==PUBLIC_SHA
    np.testing.assert_array_equal(result.raw,raw)
    assert result.fs==360 and meta['unit']=='mV' and meta['channel']=='MLII'
    ml=result.classification_info
    assert ml['available'] and ml['quality_policy']=='strict' and not ml['clinical_validation']
    assert ml['classified']==1862 and ml['excluded']==6 and ml['detected']==1868
    rows=pd.DataFrame(ml['beats'])
    np.testing.assert_array_equal(rows.r_sample_original,result.peaks)
    np.testing.assert_allclose(rows.time_original_s,result.peaks/360)
    assert rows.loc[~rows.classified,'predicted_class'].eq('').all()
    assert rows.loc[~rows.classified,'exclusion_reason'].ne('').all()
    assert rows.record.eq('101').all() and rows.patient_id.eq('101').all()
    assert sum(ml['class_counts'].values())==ml['classified']
    assert result.aami_labels is None  # Experimental predictions do not authorize patterns.
    assert matches_stored_analysis(result,report_dict(result))


@pytest.mark.parametrize('failure',[OSError('model missing'),RuntimeError('runtime missing'),ImportError('extractor dependency missing')])
def test_ml_failure_preserves_complete_ecg_processing(failure):
    with patch('ecg_system.XGBoostService',side_effect=failure):
        result,_=analyze_public_reference()
    assert len(result.raw)==650000 and result.metrics['n_peaks']==1868
    assert not result.classification_info['available'] and result.classification_info['error']
    assert str(failure) in result.classification_info['reason']
    assert result.metrics['bpm'] is not None


@pytest.mark.parametrize('folder',['BASAL','HIPERVENTILACION','HIPOVENTILACION','ACTIV,AEROBICA'])
def test_real_hardware_ecg_only_preserves_original(folder):
    path=sorted((ROOT/'Data'/folder).glob('*.txt'))[0]
    content=path.read_bytes();before=hashlib.sha256(content).hexdigest()
    result=analyze_file(content,AnalysisConfig(channel='A2'))
    assert result.fs==1000 and result.acquisition['unit']=='ADC'
    assert result.classification_info is None and not report_dict(result)['classification']['available']
    assert summarize_compatibility(result.acquisition)['policy']=='ecg_only'
    assert len(result.raw)==result.acquisition['samples'] and result.metrics['n_peaks']>0
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before


def test_saved_healthypi_capture_is_not_calibrated_by_loading_csv():
    path=ROOT/'resultados_bitalino/p4_live_01b/live_60s_01/wire_capture/ecg.csv'
    raw=pd.read_csv(path).adc_count.to_numpy()
    content=('\n'.join(map(str,raw))+'\n').encode()
    result=analyze_file(content,AnalysisConfig(fs_csv=128,mains_hz=0))
    np.testing.assert_array_equal(result.raw,raw)
    assert len(raw)==7690 and result.fs==128
    assert not report_dict(result)['classification']['available']
    assert summarize_compatibility(result.acquisition)['policy']=='ecg_only'
    assert any('nominales' in w for w in result.warnings)


def test_partial_flat_signal_withholds_unreliable_global_metrics():
    from workflow_runtime import synthetic_ecg
    x=np.loadtxt(BytesIO(synthetic_ecg()),skiprows=1)
    x[5000:10000]=x[5000]
    content=('\n'.join(map(str,x))+'\n').encode()
    result=analyze_file(content,AnalysisConfig())
    assert result.quality.summary['window_counts']['invalid']>=1
    assert result.metrics['bpm'] is None and result.metrics['mean_rr_ms'] is None
    assert not report_dict(result)['classification']['available']


def test_professional_ml_history_pdf_permissions_and_theme(local,public_analysis):
    app=login();app.button(key='new').click().run()
    app.text_input(key='person_first').set_value('Persona')
    app.text_input(key='person_last').set_value('Ficticia')
    app.checkbox(key='person_consent').check()
    app.button(key='register_submit').click().run()
    app.segmented_control(key='source').set_value('MIT-BIH · XGBoost experimental').run()
    with patch('ecg_system.analyze_public_reference',return_value=public_analysis):
        app.button(key='analyze_public_reference').click().run()
    assert not app.exception
    result=app.session_state['analysis'];token=app.session_state['auth_token'];eid=app.session_state['evaluation_id']
    record=local.get(token,eid)
    assert matches_stored_analysis(result,record['report'])
    assert record['report']['classification']==result.classification_info
    app.segmented_control(key='section').set_value('Clasificación y ritmo').run()
    assert not app.exception and any('XGBoost experimental' in w.value for w in app.warning)
    assert any('Información técnica y alcance · Clasificación' in e.label for e in app.expander)
    # The appearance control must not trigger model execution or alter data.
    with patch('ecg_system.analyze_public_reference',side_effect=AssertionError('unnecessary inference')):
        for theme in ('Oscuro','Claro'):
            with patch('app_theme.current_mode',return_value='dark' if theme=='Oscuro' else 'light'):
                app.run()
            assert not app.exception and app.session_state['analysis'] is result
    app.segmented_control(key='route').set_value('Resultados').run()
    app.button(key='finish_evaluation').click().run()
    assert not app.exception
    pdf=local.ensure_pdf(token,eid)
    pages=PdfReader(BytesIO(pdf)).pages
    assert len(pages)==2
    text=''.join(p.extract_text() for p in pages)
    assert 'XGBoost' in text and '1862clasificados' in ''.join(text.split()) and '6 excluidos' in text
    assert 'REFERENCIA PÚBLICA' in text
    reader=PdfReader(BytesIO(pdf))
    assert result.analysis_id in str(reader.metadata.subject)
    from pdf_checks import technical_report
    assert technical_report(reader)==record['report']
    app.button(key='finish_no').click().run()
    app.segmented_control(key='route').set_value('Historial').run()
    assert not app.exception and local.ensure_pdf(token,eid)==pdf
    local.create_demo_account('other','other-fictional-password','Otro operador','profesional')
    other=local.login('other','other-fictional-password')
    with pytest.raises(PermissionError):local.ensure_pdf(other,eid)
    with pytest.raises(PermissionError):local.get(other,eid)


def test_anonymous_public_reference_never_opens_private_storage(tmp_path,monkeypatch,public_analysis):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path/'must_not_exist'))
    with patch('workflow_ui.runtime',side_effect=AssertionError('private store forbidden')), \
         patch('sqlite3.connect',side_effect=AssertionError('database forbidden')), \
         patch('ecg_system.analyze_public_reference',return_value=public_analysis):
        app=AppTest.from_file(str(APP),default_timeout=60).run()
        app.button(key='enter_particular').click().run()
        app.segmented_control(key='public_demo_source').set_value('MIT-BIH · XGBoost').run()
        app.session_state['public_demo_mit_result']='obsolete'
        app.run()
        assert not app.exception and not app.button(key='public_demo_mit_run').disabled
        app.button(key='public_demo_mit_run').click().run()
        app.button(key='public_demo_mit_pdf').click().run()
        assert not app.exception and app.session_state['public_demo_mit_pdf_bytes'].startswith(b'%PDF-')
        assert not app.get('file_uploader') and 'auth_token' not in app.session_state
        assert not (tmp_path/'must_not_exist').exists()


def test_public_assets_are_explicit_and_hash_verified():
    import build_cloud_bundle as builder
    assert {'ecg_system.py','classification_ui.py','xgboost_worker.py'}<=set(builder.FILES)
    assert 'rf_integration.py' not in builder.FILES and 'healthypi_live.py' not in builder.FILES
    assert set(p.name for p in (ROOT/'Software_/ml_assets').iterdir())=={
        'IMPULSO_XGBoost29_Entrega.zip','mitbih_101.npz','provenance.json',
        'mitbih_100.npz','mitbih_100_archived.json','mitbih_200.npz','mitbih_200_archived.json'}
