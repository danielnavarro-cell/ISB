"""Real Streamlit route and SMTP adapter, with all network calls intercepted."""
import json
import os
import re
import smtplib
from unittest.mock import patch
import pytest
from mail_service import MailService,SMTPTransport,is_fictitious_mail_report
from workflow_runtime import mail_transport
from test_evaluation_ui import ui,register_and_analyze


def configure(monkeypatch):
    for name,value in dict(MAIL_MODE='smtp',PUBLIC_URL='https://impulso-ecg.streamlit.app/',SMTP_HOST='smtp.example.test',SMTP_PORT='587',
            SMTP_TLS_MODE='starttls',SMTP_USERNAME='fixture-sender@example.com',
            SMTP_PASSWORD='FIXTURE_SECRET_NOT_LOGGED',SMTP_SENDER='fixture-sender@example.com',
            SMTP_ALLOWED_RECIPIENTS='recipient@example.com').items():
        monkeypatch.setenv('IMPULSO_'+name,value)


def test_smtp_probe_authenticates_without_sending():
    transport=SMTPTransport('smtp.example.test',587,'fixture','fixture','sender@example.com')
    with patch('mail_service.smtplib.SMTP') as smtp:
        assert transport.check_connection()
        smtp.return_value.starttls.assert_called_once()
        smtp.return_value.login.assert_called_once()
        smtp.return_value.send_message.assert_not_called()


def test_auth_plain_rejection_is_preserved_without_login_fallback():
    transport=SMTPTransport('smtp.example.test',587,'fixture','fixture','sender@example.com')
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value
        client.esmtp_features={'auth':'PLAIN LOGIN'}
        client.auth.side_effect=smtplib.SMTPAuthenticationError(535,b'PRIVATE_PROVIDER_DETAIL')
        client.login.side_effect=smtplib.SMTPServerDisconnected('Fallback hid rejection')
        with pytest.raises(smtplib.SMTPAuthenticationError):transport.check_connection()
        client.auth.assert_called_once()
        client.login.assert_not_called()
        client.send_message.assert_not_called()
        client.close.assert_called_once()


def test_quit_disconnect_does_not_erase_smtp_acceptance():
    transport=SMTPTransport('smtp.example.test',587,'fixture','fixture','sender@example.com')
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value
        client.send_message.return_value={}
        client.quit.side_effect=smtplib.SMTPServerDisconnected('QUIT after DATA acceptance')
        client.__exit__.side_effect=client.quit.side_effect
        receipt=transport.send('recipient@example.com','Fixture','Fictitious report',pdf=b'%PDF-fixture')
        assert receipt.accepted and not receipt.simulated
        client.send_message.assert_called_once()
        client.close.assert_called_once()


def test_local_factory_keeps_test_guard_and_public_auth_guard(monkeypatch):
    configure(monkeypatch)
    with patch('mail_service.smtplib.SMTP') as smtp:
        transport=mail_transport(mode='demo')
        assert isinstance(transport,SMTPTransport) and transport.fictitious_only
        assert transport.allowed_recipients=={'recipient@example.com'}
        blocked=mail_transport(mode='demo',demo_only=True)
        assert blocked.simulated and blocked.configuration_error
        smtp.assert_not_called()


def test_ui_creates_fixture_verifies_sends_exact_pdf_and_prevents_duplicate(ui,monkeypatch):
    app,store=ui;configure(monkeypatch)
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        app.run()
        app.button(key='smtp_create_fixture').click().run()
        assert not app.exception and app.session_state['route']=='Resultados'
        eid=app.session_state['evaluation_id'];token=app.session_state['auth_token']
        record=store.get(token,eid);assert is_fictitious_mail_report(record)
        assert app.session_state['analysis'].config.source_kind=='synthetic'
        app.button(key='finish_evaluation').click().run()
        pdf=store.ensure_pdf(token,eid)
        app.button(key='finish_yes').click().run()
        app.button(key='mail_check_connection').click().run()
        assert any('autenticación SMTP correctas' in v.value for v in app.success)
        client.send_message.assert_not_called()
        app.text_input(key='mail_recipient').set_value('recipient@example.com').run()
        app.button(key='mail_request_code').click().run()
        message=client.send_message.call_args.args[0]
        assert not list(message.iter_attachments())
        found=re.search(r'\b\d{6}\b',message.get_content());assert found
        app.text_input(key='mail_code').set_value(found.group())
        app.button(key='mail_verify').click().run()
        assert any('Destinatario verificado' in v.value for v in app.success)
        app.run()
        assert any('Destinatario verificado' in v.value for v in app.success)
        app.button(key='mail_send').click().run()
        assert app.error and client.send_message.call_count==1
        next(c for c in app.checkbox if str(c.key).startswith('mail_confirm_')).check()
        app.button(key='mail_send').click().run()
        assert not app.exception and client.send_message.call_count==2
        assert list(client.send_message.call_args.args[0].iter_attachments())[0].get_payload(decode=True)==pdf
        assert any('No se ha confirmado su entrega' in v.value for v in app.success)
        transport=mail_transport(mode='demo')
        assert MailService(store,transport).send_pdf(token,eid,'recipient@example.com',True)=='aceptado'
        assert client.send_message.call_count==2
        app.button(key='finish_qr').click().run()
        assert app.get('download_button') and any(v.key=='finish_download' for v in app.get('bidi_component'))
        assert store.get(token,eid)['report']==record['report']


def test_test_smtp_blocks_other_records_without_removing_pdf(ui,monkeypatch):
    app,store=ui;eid=register_and_analyze(app);token=app.session_state['auth_token']
    configure(monkeypatch)
    with patch('mail_service.smtplib.SMTP') as smtp:
        app.button(key='finish_evaluation').click().run()
        assert not app.exception and app.button(key='finish_yes').disabled
        assert any(v.key=='finish_download' for v in app.get('bidi_component'))
        with pytest.raises(ValueError,match='evaluación ficticia integrada'):
            MailService(store,mail_transport(mode='demo')).request_verification(token,eid,'recipient@example.com')
        smtp.assert_not_called()


def test_launcher_preserves_smtp_and_ecg_environment_without_exposing_credentials(tmp_path,monkeypatch,capsys):
    import bitalino_local_config as launcher
    configure(monkeypatch);monkeypatch.setenv('IMPULSO_XGB_RUNTIME','existing-runtime')
    monkeypatch.setattr(launcher,'ROOT',tmp_path)
    monkeypatch.setattr(launcher,'prepare_profiles',lambda *_:dict(files=0))
    monkeypatch.setattr(launcher,'configuration_status',lambda *_:dict(ready=4,blocked=8))
    monkeypatch.setattr('sys.argv',['bitalino_local_config.py','--launch','--profiles',str(tmp_path/'profiles.json')])
    captured={}
    def launch(*args,**kwargs):
        captured.update({k:os.getenv(k) for k in ('IMPULSO_MAIL_MODE','IMPULSO_SMTP_PASSWORD',
            'IMPULSO_BITALINO_RESEARCH','IMPULSO_BITALINO_PROFILES','IMPULSO_ENABLE_HEALTHYPI','IMPULSO_XGB_RUNTIME')})
        return 0
    monkeypatch.setattr(launcher.subprocess,'call',launch)
    assert launcher.main()==0
    output=capsys.readouterr().out
    assert 'FIXTURE_SECRET_NOT_LOGGED' not in output and 'fixture-sender@example.com' not in output
    assert json.loads(output.split('\nInicio local.')[0])['mail']['fictitious_only']
    assert captured['IMPULSO_MAIL_MODE']=='smtp'
    assert captured['IMPULSO_SMTP_PASSWORD']=='FIXTURE_SECRET_NOT_LOGGED'
    assert captured['IMPULSO_BITALINO_RESEARCH']=='true' and captured['IMPULSO_ENABLE_HEALTHYPI']=='false'
    assert captured['IMPULSO_XGB_RUNTIME']=='existing-runtime'


def test_verification_status_is_owned_bound_and_expires(ui,monkeypatch):
    app,store=ui
    eid=register_and_analyze(app);token=app.session_state['auth_token']
    store.ensure_pdf(token,eid)
    from mail_service import MockTransport
    service=MailService(store,MockTransport())
    address='recipient@example.com'
    assert service.verification_status(token,eid,address)=='no_solicitada'
    code=service.request_verification(token,eid,address)
    assert service.verification_status(token,eid,address)=='pendiente'
    service.verify(token,eid,address,code)
    assert service.verification_status(token,eid,address)=='verificado'
    assert service.verification_status(token,eid,'different@example.com')=='no_solicitada'
    with pytest.raises(PermissionError):service.verification_status('invalid-token',eid,address)
    with store.db() as db:db.execute('UPDATE verification SET expires=0 WHERE evaluation=?',(eid,))
    assert service.verification_status(token,eid,address)=='caducado'
    with pytest.raises(ValueError):service.send_pdf(token,eid,address,True)
    with store.db() as db:db.execute('UPDATE verification SET expires=9999999999,tries=5,verified=0 WHERE evaluation=?',(eid,))
    assert service.verification_status(token,eid,address)=='bloqueado'
    with pytest.raises(ValueError):service.send_pdf(token,eid,address,True)


def test_ui_smtp_failure_keeps_pdf_and_allows_confirmed_retry(ui,monkeypatch):
    app,store=ui;configure(monkeypatch)
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        app.run();app.button(key='smtp_create_fixture').click().run()
        eid=app.session_state['evaluation_id'];token=app.session_state['auth_token']
        app.button(key='finish_evaluation').click().run();pdf=store.ensure_pdf(token,eid)
        app.button(key='finish_yes').click().run()
        app.text_input(key='mail_recipient').set_value('recipient@example.com').run()
        client.login.side_effect=smtplib.SMTPAuthenticationError(535,b'PRIVATE_PROVIDER_DETAIL')
        app.button(key='mail_request_code').click().run()
        assert any('535/5.7.8' in v.value for v in app.error)
        client.send_message.assert_not_called()
        client.login.side_effect=None
        app.button(key='mail_request_code').click().run()
        code=re.search(r'\b\d{6}\b',client.send_message.call_args.args[0].get_content()).group()
        app.text_input(key='mail_code').set_value(code)
        app.button(key='mail_verify').click().run()
        next(c for c in app.checkbox if str(c.key).startswith('mail_confirm_')).check()
        client.send_message.side_effect=TimeoutError('PRIVATE_NETWORK_DETAIL')
        app.button(key='mail_send').click().run()
        assert store.get(token,eid)['mail_status']=='fallido'
        assert store.ensure_pdf(token,eid)==pdf
        assert any(v.key=='finish_download' for v in app.get('bidi_component'))
        assert not app.exception
        client.send_message.side_effect=None
        app.button(key='mail_send').click().run()
        assert store.get(token,eid)['mail_status']=='aceptado'
        assert list(client.send_message.call_args.args[0].iter_attachments())[0].get_payload(decode=True)==pdf


def test_powershell_test_launcher_child_inheritance_and_parent_restoration(tmp_path):
    """Execute the real launcher with only its child entrypoint substituted.

    No profile scan, SQLite, SMTP connection, real credentials or Streamlit.
    """
    from pathlib import Path
    import subprocess
    root=Path(__file__).resolve().parents[2]
    child=tmp_path/'check_child.py'
    child.write_text("""import os
assert os.environ['IMPULSO_MODE']=='demo'
assert os.environ['IMPULSO_MAIL_MODE']=='smtp'
assert os.environ['IMPULSO_SMTP_ALLOWED_RECIPIENTS']=='recipient@example.com'
assert os.environ['IMPULSO_SMTP_PASSWORD']=='QA_CREDENTIAL_NOT_REAL'
assert os.environ['IMPULSO_XGB_RUNTIME']=='keep-runtime'
assert os.environ['IMPULSO_BITALINO_RESEARCH']=='keep-bitalino'
print('CHILD_INHERITANCE_OK')
""",encoding='utf-8')
    # A private child process contains only fixture configuration; never inspect
    # or serialize actual SMTP environment values from the caller.
    env={k:v for k,v in os.environ.items() if not k.startswith('IMPULSO_')}
    env.update(IMPULSO_MODE='demo',IMPULSO_MAIL_MODE='mock',IMPULSO_SMTP_ALLOWED_RECIPIENTS='before@example.com',
        IMPULSO_SMTP_HOST='smtp.example.test',IMPULSO_SMTP_PORT='587',IMPULSO_SMTP_TLS_MODE='starttls',
        IMPULSO_SMTP_USERNAME='fixture@example.com',IMPULSO_SMTP_SENDER='fixture@example.com',
        IMPULSO_SMTP_PASSWORD='QA_CREDENTIAL_NOT_REAL',IMPULSO_XGB_RUNTIME='keep-runtime',
        IMPULSO_BITALINO_RESEARCH='keep-bitalino')
    script=f"""$ErrorActionPreference='Stop'
$launchText=[IO.File]::ReadAllText('Iniciar_IMPULSO_Local.ps1')
$launchText=$launchText.Replace("$configurationScript = Join-Path $projectRoot 'Software_\\bitalino_local_config.py'", "$configurationScript = '{child.as_posix()}'")
& ([ScriptBlock]::Create($launchText)) -CorreoPrueba -DestinatarioAutorizado 'recipient@example.com' -Comprobar
if ($env:IMPULSO_MODE -ne 'demo' -or $env:IMPULSO_MAIL_MODE -ne 'mock' -or $env:IMPULSO_SMTP_ALLOWED_RECIPIENTS -ne 'before@example.com') {{ throw 'Environment not restored' }}
Write-Output 'PARENT_RESTORED_OK'
"""
    # Literal dollar expressions must survive PowerShell string interpolation.
    script=script.replace('"$configurationScript = Join-Path $projectRoot', '"`$configurationScript = Join-Path `$projectRoot')
    script=script.replace('"$configurationScript = \'', '"`$configurationScript = \'')
    result=subprocess.run(['powershell.exe','-NoProfile','-Command',script],cwd=root,env=env,
                          capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr
    assert 'CHILD_INHERITANCE_OK' in result.stdout and 'PARENT_RESTORED_OK' in result.stdout
    assert 'QA_CREDENTIAL_NOT_REAL' not in result.stdout+result.stderr
    env['IMPULSO_MODE']='oidc'
    blocked=subprocess.run(['powershell.exe','-NoProfile','-Command',script],cwd=root,env=env,
                           capture_output=True,text=True,timeout=30)
    assert blocked.returncode!=0 and 'OIDC' in blocked.stderr
    assert 'CHILD_INHERITANCE_OK' not in blocked.stdout
