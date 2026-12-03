import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import pytest
from cryptography.fernet import Fernet
from streamlit.testing.v1 import AppTest
from evaluation_store import EvaluationStore,validate_person
from workflow_runtime import runtime,synthetic_ecg
from p4_pipeline import analyze_file,AnalysisConfig
from mail_service import SMTPTransport,RecipientNotAllowed
from build_cloud_bundle import build

APP=Path(__file__).resolve().parents[1]/'app.py'


def test_public_repository_only_keeps_fixed_fictional_subject_and_source(tmp_path):
    store=EvaluationStore(tmp_path/'demo.sqlite3',Fernet.generate_key(),synthetic_only=True)
    store.create_demo_account('test','test-password-1234','Operador demo')
    token=store.login('test','test-password-1234')
    eid=store.create(token,validate_person('Discarded','Identity',88,'discarded@example.com'),True)
    record=store.get(token,eid)
    assert record['person']==dict(first_name='Persona',last_name='Ficticia',age=30,email='')
    data=synthetic_ecg()
    result=analyze_file(data,AnalysisConfig(source_kind='uploaded'))
    with pytest.raises(ValueError,match='solo acepta'):store.save_analysis(token,eid,result,data)
    result=analyze_file(data,AnalysisConfig(source_kind='synthetic'))
    with pytest.raises(ValueError,match='solo acepta'):store.save_analysis(token,eid,result,data+b'0\n')
    store.save_analysis(token,eid,result,data)
    assert store.source_bytes(token,eid)==data


def test_public_smtp_requires_test_inboxes_and_restricts_before_connection(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_MODE','oidc')
    monkeypatch.setenv('IMPULSO_DATA_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MAIL_MODE','smtp')
    config={'mail':dict(host='smtp.gmail.com',username='test@example.com',password='test-only',sender='test@example.com')}
    _,_,disabled=runtime(config)
    assert disabled.simulated and disabled.configuration_error
    config['mail']['allowed_recipients']=['allowed@example.com']
    _,store,transport=runtime(config)
    assert store.synthetic_only
    with patch('mail_service.smtplib.SMTP') as connect:
        with pytest.raises(RecipientNotAllowed):transport.send('other@example.com','Test','No attachment')
        connect.assert_not_called()


@pytest.mark.parametrize('email,verified,accepted',[
    ('other@example.com',True,False),('owner@example.com',False,False),('owner@example.com',True,True)])
def test_professional_cloud_allowlist_and_research_only_ui(tmp_path,monkeypatch,email,verified,accepted):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_MODE','oidc')
    monkeypatch.setenv('IMPULSO_DATA_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    app=AppTest.from_file(str(APP),default_timeout=30)
    app.secrets['impulso']={'professional_emails':['owner@example.com']}
    app.user.update(is_logged_in=True,email=email,email_verified=verified,iss='https://accounts.google.com',sub='fake-sub',name='Not patient data')
    app.run()
    assert not app.exception
    if not accepted:
        assert app.error and 'auth_token' not in app.session_state
        return
    assert not app.button(key='new').disabled
    app.session_state['route']='Registro';app.run()
    assert not app.exception and not app.text_input
    assert not app.get('file_uploader')
    assert not any('COM' in str(w.value) for w in app.selectbox)


def test_cloud_bundle_exact_entrypoint_and_marker_cannot_be_disabled(tmp_path):
    destination=tmp_path/'package'
    manifest=build(destination)
    assert 'PROYECTO/Software_/app.py' in manifest
    assert all(not n.endswith(('.joblib','.sqlite3')) and '/Data/' not in n for n in manifest)
    (destination/'unexpected.csv').write_text('not permitted')
    with pytest.raises(ValueError):build(destination)
    (destination/'unexpected.csv').unlink()
    script="""
import sys,json
sys.path.insert(0,'PROYECTO/Software_')
from workflow_runtime import public_demo_only
from streamlit.testing.v1 import AppTest
app=AppTest.from_file('PROYECTO/Software_/app.py',default_timeout=30).run()
assert not app.exception
assert app.button(key='enter_professional')
assert public_demo_only({'public_demo_only':False})
assert app.button(key='enter_particular')
app.button(key='enter_particular').click().run()
app.button(key='public_demo_run').click().run()
assert not app.exception and len(app.metric)==4
app.button(key='public_demo_prepare_pdf').click().run()
assert app.session_state['public_demo_session'].pdf.startswith(b'%PDF-')
app.button(key='public_demo_home').click().run()
app.button(key='enter_professional').click().run()
assert not app.exception and not app.get('file_uploader')
assert 'auth_token' not in app.session_state
print('CLOUD_DEMO_BUNDLE_OK')
"""
    result=subprocess.run([sys.executable,'-c',script],cwd=destination,capture_output=True,text=True,timeout=45)
    assert result.returncode==0,result.stderr
    assert 'CLOUD_DEMO_BUNDLE_OK' in result.stdout
