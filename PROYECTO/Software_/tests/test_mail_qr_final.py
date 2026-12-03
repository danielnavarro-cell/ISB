"""Mail/QR consolidation only; fake identities and mocked SMTP, never a network send."""
from unittest.mock import patch
import pytest
from mail_service import MockTransport,SMTPTransport,mail_error_code
from workflow_runtime import runtime
from test_evaluation_ui import ui,register_and_analyze


def test_local_smtp_configuration_without_changing_authentication(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','smtp')
    for key,value in dict(HOST='smtp.example.test',PORT='587',TLS_MODE='starttls',
            USERNAME='fixture-user',PASSWORD='fixture-only',SENDER='sender@example.com',
            ALLOWED_RECIPIENTS='recipient@example.com').items():
        monkeypatch.setenv('IMPULSO_SMTP_'+key,value)
    with patch('mail_service.smtplib.SMTP') as smtp:
        mode,_,transport=runtime()
        assert mode=='demo' and isinstance(transport,SMTPTransport)
        assert transport.allowed_recipients=={'recipient@example.com'}
        smtp.assert_not_called()
        monkeypatch.setenv('IMPULSO_SMTP_ALLOWED_RECIPIENTS','')
        _,_,blocked=runtime()
        assert blocked.simulated and blocked.configuration_error
        smtp.assert_not_called()


def test_mock_modal_keeps_verification_confirmation_and_exact_attachment(ui,monkeypatch):
    import workflow_ui
    app,store=ui;eid=register_and_analyze(app);token=app.session_state['auth_token']
    transport=MockTransport()
    monkeypatch.setattr(workflow_ui,'runtime',lambda config:('demo',store,transport))
    with patch.object(transport,'send',wraps=transport.send) as send:
        app.button(key='finish_evaluation').click().run()
        pdf=store.ensure_pdf(token,eid)
        assert not app.button(key='finish_yes').disabled
        app.button(key='finish_yes').click().run()
        app.text_input(key='mail_recipient').set_value('recipient@example.com').run()
        app.button(key='mail_request_code').click().run()
        code=app.session_state['demo_mailbox'][1]
        assert len(code)==6 and code.isdigit()
        assert send.call_args.kwargs.get('pdf') is None
        app.text_input(key='mail_code').set_value(code)
        app.button(key='mail_verify').click().run()
        app.button(key='mail_send').click().run()
        assert send.call_count==1 and app.error  # explicit confirmation is required
        next(c for c in app.checkbox if str(c.key).startswith('mail_confirm_')).check()
        app.button(key='mail_send').click().run()
        assert not app.exception and send.call_args.kwargs['pdf']==pdf
        assert store.get(token,eid)['mail_status']=='aceptado'
        assert store.get(token,eid)['delivery']['simulated'] is True
        assert any('No hubo envío real' in m.value for m in app.success)


def test_modal_qr_is_downloadable_public_entry(ui,monkeypatch):
    app,_=ui;register_and_analyze(app)
    monkeypatch.setenv('IMPULSO_PUBLIC_URL','https://impulso-ecg.streamlit.app/')
    app.button(key='finish_evaluation').click().run()
    app.button(key='finish_qr').click().run()
    assert not app.exception
    assert any(e.proto.label=='Descargar QR' for e in app.get('download_button'))
    assert any(t.value=='https://impulso-ecg.streamlit.app/' for t in app.text)
    assert any('No contiene un reporte' in t.value for t in app.caption)


def test_partial_refusal_is_reported_as_recipient_error():
    smtp=SMTPTransport('smtp.example.test',587,'fixture','fixture','sender@example.com')
    with patch('mail_service.smtplib.SMTP') as connect:
        connect.return_value.send_message.return_value={'recipient@example.com':(550,b'private detail')}
        with pytest.raises(Exception) as error:
            smtp.send('recipient@example.com','Fixture','No health data',pdf=b'%PDF-fixture')
        assert mail_error_code(error.value)=='recipient_refused'


def test_bad_smtp_configuration_preserves_pdf_and_blocks_fake_success(ui,monkeypatch):
    import workflow_ui
    app,store=ui;register_and_analyze(app)
    transport=MockTransport()
    transport.configuration_error='Envío por correo no configurado. Falta configuración SMTP privada.'
    monkeypatch.setattr(workflow_ui,'runtime',lambda config:('demo',store,transport))
    app.button(key='finish_evaluation').click().run()
    assert not app.exception and app.button(key='finish_yes').disabled
    assert any(e.key=='finish_download' for e in app.get('bidi_component'))
    assert any(transport.configuration_error in m.value for m in app.info)


def test_future_render_url_uses_same_validator_without_replacing_current_url(monkeypatch):
    from report_qr import app_link
    # URL shape only, not an assigned or published hosting claim.
    fixture='https://impulso-fixture.onrender.com/'
    monkeypatch.delenv('IMPULSO_PUBLIC_URL',raising=False)
    assert app_link(fixture)==fixture
    monkeypatch.setenv('IMPULSO_PUBLIC_URL','https://impulso-ecg.streamlit.app/')
    assert app_link(fixture)=='https://impulso-ecg.streamlit.app/'


def test_finalization_history_action_preserves_current_evaluation(ui):
    app,store=ui;eid=register_and_analyze(app);token=app.session_state['auth_token']
    before=store.get(token,eid)
    app.button(key='finish_evaluation').click().run()
    pdf=store.ensure_pdf(token,eid)
    app.button(key='finish_history').click().run()
    assert not app.exception and app.session_state['route']=='Historial'
    assert app.session_state['evaluation_id']==eid
    assert store.get(token,eid)['report']==before['report']
    assert store.get(token,eid)['status']==before['status']
    assert store.ensure_pdf(token,eid)==pdf
