from pathlib import Path
import pytest
from streamlit.testing.v1 import AppTest
from workflow_runtime import runtime

APP=Path(__file__).resolve().parents[1]/'app.py'


@pytest.fixture
def ui(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    _,store,_=runtime()
    store.create_demo_account('demo','test-password-1234','Operador ficticio')
    at=AppTest.from_file(str(APP),default_timeout=30).run()
    at.button(key='enter_professional').click().run()
    at.text_input(key='login_name').set_value('demo')
    at.text_input(key='login_password').set_value('test-password-1234')
    at.button(key='login_submit').click().run()
    assert not at.exception
    return at,store


def register_and_analyze(at):
    at.button(key='new').click().run()
    at.text_input(key='person_first').set_value('Persona')
    at.text_input(key='person_last').set_value('Ficticia')
    at.number_input(key='person_age').set_value(30)
    at.checkbox(key='person_consent').check()
    at.button(key='register_submit').click().run()
    assert not at.exception
    from workflow_runtime import synthetic_ecg
    at.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
    eid=at.session_state['evaluation_id']
    next(b for b in at.button if b.label=='Analizar registro completo').click().run()
    assert not at.exception and at.session_state['analysis'] is not None
    assert len(at.get('download_button'))==0
    at.segmented_control(key='route').set_value('Resultados').run()
    assert not at.exception
    return eid


def test_end_to_end_no_mail_cleanup_history_and_new_person(ui):
    at,store=ui
    eid=register_and_analyze(at)
    token=at.session_state['auth_token']
    at.button(key='finish_evaluation').click().run()
    assert not at.exception and [e.key for e in at.get('bidi_component')]==['impulso_appearance','finish_download']
    at.button(key='finish_back').click().run()
    assert not at.exception and store.get(token,eid)['status']=='analizada'
    assert [e.key for e in at.get('bidi_component')]==['impulso_appearance']
    at.button(key='finish_evaluation').click().run()
    at.button(key='finish_no').click().run()
    assert not at.exception and at.session_state['route']=='Inicio'
    assert at.session_state['analysis'] is None
    for field in ('person_first','person_last','mail_recipient','evaluation_id','demo_mailbox','source'):
        assert field not in at.session_state
    assert store.get(token,eid)['status']=='finalizada'
    at.segmented_control(key='route').set_value('Historial').run()
    assert not at.exception and at.get('bidi_component')
    at.segmented_control(key='route').set_value('Inicio').run()
    at.button(key='new').click().run()
    assert at.text_input(key='person_first').value==''
    assert not at.checkbox(key='person_consent').value


def test_end_to_end_simulated_mail(ui):
    at,store=ui
    eid=register_and_analyze(at)
    at.button(key='finish_evaluation').click().run()
    assert at.button(key='finish_yes').disabled
    assert any('no configurado' in m.value for m in at.info)
    assert store.get(at.session_state['auth_token'],eid)['mail_status']=='no_solicitado'
    assert at.get('bidi_component')
    at.button(key='finish_no').click().run()
    assert not at.exception and at.session_state['route']=='Inicio'
    assert 'demo_mailbox' not in at.session_state


def test_second_session_cannot_access_first_history(ui):
    at,store=ui
    eid=register_and_analyze(at)
    store.create_demo_account('other','test-password-5678','Otra identidad')
    other_token=store.login('other','test-password-5678')
    other=AppTest.from_file(str(APP),default_timeout=30).run()
    other.session_state['auth_token']=other_token
    other.session_state['route']='Historial'
    other.run()
    assert not other.exception and any('todavía no tiene' in item.value for item in other.info)
    other.session_state['evaluation_id']=eid
    other.session_state['route']='Resultados'
    # A forged application state still reaches an owner check, never record data.
    other.run()
    assert other.exception or other.error
    assert 'Persona Ficticia' not in '\n'.join(m.value for m in other.markdown)


def test_pdf_download_is_session_data_without_media_link():
    at=AppTest.from_string("from private_pdf_download import private_pdf_download\nprivate_pdf_download('PDF',b'%PDF-test','test.pdf','private_test')").run()
    assert not at.exception and len(at.get('bidi_component'))==1
    assert len(at.get('download_button'))==0
