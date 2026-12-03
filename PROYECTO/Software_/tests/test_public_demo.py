"""Public synthetic journey must stop before private storage and authentication."""
from pathlib import Path
from unittest.mock import patch
from io import BytesIO
import copy
import hashlib
import pytest
from pypdf import PdfReader
from streamlit.testing.v1 import AppTest

APP=Path(__file__).resolve().parents[1]/'app.py'


def test_public_welcome_has_separate_demo_and_professional_actions(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path/'must_not_exist'))
    with patch('workflow_ui.runtime',side_effect=AssertionError('private runtime forbidden')):
        app=AppTest.from_file(str(APP),default_timeout=30).run()
        assert not app.exception
        assert app.button(key='enter_particular')
        assert app.button(key='enter_professional')
        assert not app.get('file_uploader') and not app.text_input
        assert not (tmp_path/'must_not_exist').exists()


@pytest.fixture
def anonymous(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_MODE','oidc')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path/'must_not_exist'))
    with patch('workflow_ui.runtime',side_effect=AssertionError('private runtime forbidden')), \
         patch('sqlite3.connect',side_effect=AssertionError('SQLite forbidden')), \
         patch('mail_service.SMTPTransport.send',side_effect=AssertionError('SMTP forbidden')):
        app=AppTest.from_file(str(APP),default_timeout=30)
        app.secrets['impulso']={'professional_emails':[]}
        yield app.run()
    assert not (tmp_path/'must_not_exist').exists()


def run_demo(app):
    app.button(key='enter_particular').click().run()
    app.button(key='public_demo_run').click().run()
    assert not app.exception
    return app.session_state['public_demo_session']


def test_full_demo_pdf_and_exploration_never_open_private_storage(anonymous):
    from workflow_runtime import synthetic_ecg
    app=anonymous
    demo=run_demo(app)
    assert demo.result.config.source_kind=='synthetic'
    assert demo.result.source_sha256==hashlib.sha256(synthetic_ecg()).hexdigest()
    assert len(demo.result.raw)==30000 and demo.result.fs==1000
    assert len(app.metric)==4 and 'auth_token' not in app.session_state
    assert not app.text_input and not app.get('file_uploader')
    assert not any(b.key in ('new','hp5_connect','qrs_compare','mail_send') for b in app.button)
    app.button(key='public_demo_prepare_pdf').click().run()
    assert not app.exception
    before=demo.pdf
    pages=PdfReader(BytesIO(before)).pages
    text=''.join(p.extract_text() for p in pages)
    assert 'DEMOSTRACIÓN' in text and 'Persona Ficticia' in text and 'no pertenece a una persona real' in text.lower()
    reader=PdfReader(BytesIO(before))
    assert demo.result.analysis_id in str(reader.metadata.subject)
    assert 'XGBoost no ejecutado' in text
    from pdf_checks import technical_report
    assert technical_report(reader)['classification']['available'] is False
    assert not technical_report(reader)['classification'].get('beats')
    assert any(e.key=='public_demo_download' for e in app.get('bidi_component'))
    for section in ('Intervalos RR','Método y límites','Señal ECG'):
        app.segmented_control(key='public_demo_section').set_value(section).run()
        assert not app.exception
        assert app.session_state['public_demo_session'] is demo
        assert demo.pdf==before
    assert app.session_state['analysis'] is None


def test_demo_cleanup_does_not_touch_professional_working_data(anonymous):
    app=anonymous
    app.session_state['analysis']={'private_marker':'never_render_in_demo'}
    run_demo(app)
    app.button(key='public_demo_prepare_pdf').click().run()
    app.button(key='public_demo_professional').click().run()
    assert not app.exception and app.session_state['analysis']=={'private_marker':'never_render_in_demo'}
    for key in ('public_demo_session','public_demo_result','public_demo_download','public_demo_window','public_demo_prepare_pdf'):
        assert key not in app.session_state
    assert 'auth_token' not in app.session_state and not app.get('file_uploader')
    assert any('pendiente' in msg.value for msg in app.info)
    app.button(key='entry_home').click().run()
    assert not app.exception and app.button(key='enter_particular')
    assert 'public_demo_session' not in app.session_state


def test_report_query_cannot_use_public_demo_as_authorization(anonymous):
    app=anonymous
    run_demo(app)
    app.query_params['report']='00000000-0000-0000-0000-000000000000'
    app.run()
    assert not app.exception and 'auth_token' not in app.session_state
    assert not any(b.key=='public_demo_run' for b in app.button)
    assert 'public_demo_session' not in app.session_state
    assert not app.get('dataframe') and not app.get('file_uploader')


def test_invalid_or_non_synthetic_demo_state_is_not_exportable(anonymous):
    from public_demo import demo_pdf
    app=anonymous
    demo=run_demo(app)
    invalid=copy.deepcopy(demo)
    invalid.result.source_sha256='0'*64
    with pytest.raises(ValueError,match='sintética'):demo_pdf(invalid)
    app.session_state['public_demo_session']=invalid
    app.run()
    assert not app.exception and 'public_demo_session' not in app.session_state
    assert not app.metric


def test_home_reset_and_second_session_have_no_demo_leak(anonymous):
    app=anonymous
    first=run_demo(app)
    other=AppTest.from_file(str(APP),default_timeout=30).run()
    assert not other.exception and 'public_demo_session' not in other.session_state
    second=run_demo(other)
    assert first.result.analysis_id!=second.result.analysis_id
    assert app.session_state['public_demo_session'] is first
    app.button(key='public_demo_home').click().run()
    assert not app.exception and app.button(key='enter_particular')
    assert 'public_demo_session' not in app.session_state
    assert other.session_state['public_demo_session'] is second


def test_unavailable_analysis_does_not_create_fictional_measurements(anonymous):
    app=anonymous
    app.button(key='enter_particular').click().run()
    with patch('public_demo.new_demo',side_effect=ValueError('Detector no disponible')):
        app.button(key='public_demo_run').click().run()
    assert not app.exception and app.error
    assert not app.metric and 'public_demo_session' not in app.session_state
    assert not any(b.key=='public_demo_prepare_pdf' for b in app.button)
