"""Whole-record scope, protected QR and backward-compatible history."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import numpy as np
from PIL import Image
from pypdf import PdfReader
import pytest
import zxingcpp
from cryptography.fernet import Fernet
from streamlit.testing.v1 import AppTest

from ecg_import import load_ecg_file
from filters import preprocess_ecg
from peak_detection import detect_r_peaks_xqrs
from features import compute_all_features
from p4_pipeline import AnalysisConfig,analyze_file,report_dict,display_indices
from evaluation_store import EvaluationStore,validate_person
from report_qr import app_link,qr_png
from workflow_runtime import synthetic_ecg

ROOT=Path(__file__).resolve().parents[2]


def test_basal_entire_record_default_and_single_filter_pass():
    content=(ROOT/'Data/BASAL/BASALD1.txt').read_bytes()
    with patch('p4_pipeline.preprocess_ecg',wraps=preprocess_ecg) as filtering:
        result=analyze_file(content,AnalysisConfig())
        assert filtering.call_count==1
    raw,fs,meta=load_ecg_file(content,full_record=True)
    expected=preprocess_ecg(raw,fs,mains=60)
    peaks=detect_r_peaks_xqrs(raw,fs)
    assert result.config.detector=='xqrs'
    np.testing.assert_array_equal(result.raw,raw)
    np.testing.assert_array_equal(result.filtered,expected)
    np.testing.assert_array_equal(result.peaks,peaks)
    assert result.acquisition['samples']==61950
    assert result.acquisition['duration_s']==61.95 and result.peaks[-1]>60000
    assert result.metrics['bpm']==compute_all_features(peaks,fs)['bpm']
    report=report_dict(result)
    assert report['analysis_scope']=='full_record' and report['parameters']['duration_s'] is None
    assert report['filtering']['scope']=='full_record'
    # Legacy reader still returns its requested window for Flask.
    window,_,_=load_ecg_file(content,seconds=15)
    assert len(window)==15000


def test_csv_beyond_previous_600k_sample_limit_and_bad_tail():
    data=('amplitude\n'+'0\n1\n'*310000).encode()
    raw,fs,meta=load_ecg_file(data,full_record=True)
    assert len(raw)==620000 and meta['duration_s']==620
    malformed=data+b'nan\n'
    with pytest.raises(ValueError):load_ecg_file(malformed,full_record=True)
    with pytest.raises(ValueError):analyze_file(synthetic_ecg(),AnalysisConfig(start_s=2))


def test_record_limit_rejects_instead_of_truncating():
    from ecg_import import MAX_RECORD_SAMPLES
    with patch('ecg_import.inspect_ecg_file',return_value={'total_samples':MAX_RECORD_SAMPLES+1}):
        with pytest.raises(ValueError,match='sin truncamiento'):
            load_ecg_file(b'0\n1\n',full_record=True)


def test_overview_line_budget_even_with_many_peaks():
    result=analyze_file(synthetic_ecg(),AnalysisConfig())
    dense=replace(result,peaks=np.arange(1,len(result.raw),2))
    original_peaks=dense.peaks.copy()
    indices=display_indices(dense,0,30,max_points=800)
    assert len(indices)<=800
    np.testing.assert_array_equal(dense.peaks,original_peaks)


def test_qr_decodes_app_entry_without_patient_data():
    # Deliberate LAN fixture, not a claimed deployed address.
    link=app_link('http://192.168.1.50:8501')
    decoded=zxingcpp.read_barcode(Image.open(BytesIO(qr_png(link))))
    assert decoded.text==link=='http://192.168.1.50:8501/'
    assert 'report=' not in link
    assert 'token=' not in link and 'email=' not in link
    for base in ['javascript:alert(1)','https://user:secret@example.com','https://example.com/?token=secret']:
        with pytest.raises(ValueError):app_link(base)


@pytest.fixture
def archived(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    key=Fernet.generate_key()
    (tmp_path/'development.key').write_bytes(key)
    store=EvaluationStore(tmp_path/'history.sqlite3',key)
    store.create_demo_account('owner','test-password-1234','Operador ficticio')
    store.create_demo_account('other','test-password-5678','Otro operador')
    token=store.login('owner','test-password-1234')
    eid=store.create(token,validate_person('Persona','Ficticia',30),True,True)
    content=synthetic_ecg()
    result=analyze_file(content,AnalysisConfig(source_kind='synthetic'))
    store.save_analysis(token,eid,result,content)
    return store,token,eid


def test_pdf_and_snapshots_span_whole_record(archived):
    store,token,eid=archived
    record=store.get(token,eid)
    assert record['overview']['time'][-1]==29.999
    assert record['plot']['time'][-1]==10
    assert record['report']['acquisition']['samples']==30000
    reader=PdfReader(BytesIO(store.ensure_pdf(token,eid)))
    text='\n'.join(p.extract_text() for p in reader.pages)
    assert 'Mediciones del registro' in text and 'Vista general del ECG' in text
    assert '30000muestras' in ''.join(text.split())
    from pdf_checks import technical_report
    assert technical_report(reader)==record['report']


def test_qr_link_requires_login_and_owner(archived):
    store,token,eid=archived
    store.ensure_pdf(token,eid)
    app=AppTest.from_file(str(ROOT/'Software_/app.py'),default_timeout=30)
    app.query_params['report']=eid
    app.run()
    assert not app.exception and app.text_input(key='login_name')
    assert not any(e.key=='linked_pdf' for e in app.get('bidi_component'))
    app.session_state['auth_token']=token
    app.run()
    assert not app.exception and sum(e.key=='linked_pdf' for e in app.get('bidi_component'))==1
    app.session_state['auth_token']=store.login('other','test-password-5678')
    app.run()
    assert not app.exception and app.error and not any(e.key=='linked_pdf' for e in app.get('bidi_component'))


def test_modal_has_qr_and_email_is_optional(archived,monkeypatch):
    # Explicitly exercise missing configuration, independent of local Secrets.
    monkeypatch.setenv('IMPULSO_PUBLIC_URL','')
    store,token,eid=archived
    app=AppTest.from_file(str(ROOT/'Software_/app.py'),default_timeout=30)
    app.session_state['auth_token']=token
    app.session_state['evaluation_id']=eid
    app.session_state['route']='Resultados'
    app.run()
    assert not app.exception and not app.get('dialog')
    app.button(key='finish_evaluation').click().run()
    app.button(key='finish_qr').click().run()
    assert not app.exception and any('Falta la URL real' in n.value for n in app.info)
    assert not any(n.key=='mail_recipient' for n in app.text_input)
    app.button(key='finish_no').click().run()
    assert not app.exception and store.get(token,eid)['status']=='finalizada'


def test_existing_segment_pdf_stays_unchanged(archived):
    store,token,_=archived
    eid=store.create(token,validate_person('Anterior','Ficticia',40),True,True)
    data=synthetic_ecg()
    result=analyze_file(data,AnalysisConfig(scope='segment',duration_s=10))
    store.save_analysis(token,eid,result,data)
    original=store.ensure_pdf(token,eid)
    store.finalize(token,eid)
    assert store.ensure_pdf(token,eid)==original
    assert store.get(token,eid)['report']['analysis_scope']=='segment'


def test_uploaded_provenance_is_separate_from_demo_identity(archived):
    store,token,eid=archived
    content=synthetic_ecg()  # here treated as a preexisting CSV upload
    result=analyze_file(content,AnalysisConfig(source_kind='uploaded'))
    store.save_analysis(token,eid,result,content)
    record=store.get(token,eid)
    assert record['identity_fictitious'] and not record['synthetic']
    assert record['report']['source_kind']=='uploaded'
    with store.db() as db:
        assert db.execute('SELECT synthetic FROM evaluations WHERE id=?',(eid,)).fetchone()[0]==0
