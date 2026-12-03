"""Professional presentation, fictional uploads only; no USB/SMTP connections."""
from pathlib import Path
from io import BytesIO
import pytest
from streamlit.testing.v1 import AppTest
from workflow_runtime import runtime,synthetic_ecg
from pypdf import PdfReader

APP=Path(__file__).resolve().parents[1]/'app.py'

@pytest.fixture
def local(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo');monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    monkeypatch.delenv('IMPULSO_HP5_TEST_REPLAY',raising=False)
    _,store,_=runtime();store.create_demo_account('qa','synthetic-test-password','Operador QA','profesional')
    return store

def login():
    app=AppTest.from_file(str(APP),default_timeout=40).run()
    assert [b.label for b in app.button]==['Acceso particular · demostración','Acceso profesional']
    app.button(key='enter_professional').click().run()
    app.text_input(key='login_name').set_value('qa')
    app.text_input(key='login_password').set_value('synthetic-test-password')
    app.button(key='login_submit').click().run()
    assert not app.exception
    return app

def test_professional_upload_analysis_pdf_history_and_reset(local):
    app=login();app.button(key='new').click().run()
    assert not any(w.key=='person_demo' for w in app.checkbox)
    app.text_input(key='person_first').set_value('Persona')
    app.text_input(key='person_last').set_value('Ficticia')
    app.checkbox(key='person_consent').check()
    app.button(key='register_submit').click().run()
    assert not app.exception and app.segmented_control(key='source').options==['Subir archivo','MIT-BIH · XGBoost experimental']
    assert not any('Analizar' in b.label for b in app.button)
    app.file_uploader[0].upload('ficticio.csv',synthetic_ecg()).run()
    assert app.selectbox(key='qrs_method').value=='xqrs'
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    result=app.session_state['analysis'];token=app.session_state['auth_token'];eid=app.session_state['evaluation_id']
    assert result.config.source_kind=='uploaded'
    assert local.get(token,eid)['report']['metrics']==result.metrics
    assert any('herramientas técnicas' in e.label for e in app.expander)
    app.segmented_control(key='route').set_value('Resultados').run()
    app.button(key='finish_evaluation').click().run()
    pdf=local.ensure_pdf(token,eid)
    reader=PdfReader(BytesIO(pdf));text='\n'.join(p.extract_text() for p in reader.pages)
    assert 'XQRS' in text and result.analysis_id in str(reader.metadata.subject) and 'Alcance de los resultados' in text
    app.button(key='finish_no').click().run()
    assert app.session_state['analysis'] is None
    app.segmented_control(key='route').set_value('Historial').run()
    assert not app.exception and local.get(token,eid)['status']=='finalizada'

def test_old_particular_state_and_query_do_not_grant_access(local):
    app=AppTest.from_file(str(APP),default_timeout=30)
    app.session_state['access_journey']='particular';app.session_state['public_demo_result']='old'
    app.run()
    assert app.button(key='public_demo_run')
    assert 'auth_token' not in app.session_state and not app.get('file_uploader')
    assert 'public_demo_result' not in app.session_state
    app.query_params['report']='00000000-0000-0000-0000-000000000000';app.run()
    assert app.text_input(key='login_name') and not app.get('file_uploader')
    app.text_input(key='login_name').set_value('qa');app.text_input(key='login_password').set_value('incorrect')
    app.button(key='login_submit').click().run()
    assert app.error and 'auth_token' not in app.session_state

def test_local_healthypi_usb_default_no_receiver_or_saved_mode(local,monkeypatch):
    monkeypatch.setenv('IMPULSO_ENABLE_HEALTHYPI','true')
    import healthypi_view_ui
    monkeypatch.setattr(healthypi_view_ui,'ports_for_view',lambda:[])
    app=login();app.segmented_control(key='route').set_value('HealthyPi 5').run()
    assert not app.exception and app.button(key='hp5_connect').disabled
    assert not any(b.key=='hp5_load' for b in app.button)
    controller=app.session_state['_hp5_controller']
    assert not controller.running
    app.segmented_control(key='route').set_value('Inicio').run()
    assert not app.exception and not controller.running

def test_public_unconfigured_has_no_demo_or_upload(local,monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    app=AppTest.from_file(str(APP),default_timeout=30).run()
    app.button(key='enter_professional').click().run()
    assert not app.exception and not app.get('file_uploader')
    assert not any(b.key in ('public_demo_run','enter_particular','new') for b in app.button)
    assert any('pendiente' in msg.value for msg in app.info)
