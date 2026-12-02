"""Safe access/export checks: no physical USB or external SMTP."""
import pytest
from unittest.mock import patch
from cryptography.fernet import Fernet
from workflow_runtime import runtime
from report_qr import app_link
from test_evaluation_ui import ui,register_and_analyze
from mail_service import SMTPTransport
from PIL import Image
from io import BytesIO
import zxingcpp
import re
import smtplib


@pytest.mark.parametrize('url,lan',[
    ('http://192.168.10.20:8501/',True),
    ('https://impulso.company/subpath/',False)])
def test_qr_exact_configured_root_roundtrip(monkeypatch,url,lan):
    # Addresses are test vectors only: never configured as a real deployment.
    from report_qr import qr_png,is_lan_link
    monkeypatch.setenv('IMPULSO_PUBLIC_URL',url)
    actual=app_link()
    assert actual==url and is_lan_link(actual)==lan
    assert zxingcpp.read_barcode(Image.open(BytesIO(qr_png(actual)))).text==actual


def test_smtp_ui_confirmation_failure_retry_and_exact_pdf(ui,monkeypatch):
    import workflow_ui
    app,store=ui
    eid=register_and_analyze(app);token=app.session_state['auth_token']
    transport=SMTPTransport('smtp.example.test',587,'fake','test-only','operator@example.com',
                            allowed_recipients=['recipient@example.com'])
    monkeypatch.setattr(workflow_ui,'runtime',lambda config:('demo',store,transport))
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        app.button(key='finish_evaluation').click().run()
        assert not app.exception
        pdf=store.ensure_pdf(token,eid);report=store.get(token,eid)['report']
        client.send_message.assert_not_called()
        app.button(key='finish_yes').click().run()
        app.text_input(key='mail_recipient').set_value('recipient@example.com').run()
        app.button(key='mail_request_code').click().run()
        message=client.send_message.call_args.args[0]
        assert not list(message.iter_attachments())
        code=re.search(r'\b\d{6}\b',message.get_content()).group()
        app.text_input(key='mail_code').set_value(code)
        app.button(key='mail_verify').click().run()
        app.button(key='mail_send').click().run()
        assert app.error and client.send_message.call_count==1  # no confirmation
        next(c for c in app.checkbox if str(c.key).startswith('mail_confirm_')).check()
        client.send_message.side_effect=smtplib.SMTPDataError(554,b'private-provider-text')
        app.button(key='mail_send').click().run()
        assert not app.exception and store.get(token,eid)['mail_status']=='fallido'
        assert store.ensure_pdf(token,eid)==pdf and app.get('bidi_component')
        assert 'private-provider-text' not in '\n'.join(m.value for m in app.error)
        client.send_message.side_effect=None
        app.button(key='mail_send').click().run()
        assert not app.exception and store.get(token,eid)['mail_status']=='aceptado'
        message=client.send_message.call_args.args[0]
        attachment=list(message.iter_attachments())[0]
        assert attachment.get_content_type()=='application/pdf'
        assert attachment.get_payload(decode=True)==pdf
        assert any('No se ha confirmado' in m.value for m in app.success)
        assert store.get(token,eid)['report']==report
        app.button(key='finish_accepted').click().run()
        assert not app.exception and app.session_state['route']=='Inicio'
        assert store.ensure_pdf(token,eid)==pdf

def test_incomplete_smtp_must_not_block_store_or_pdf(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','oidc')
    monkeypatch.setenv('IMPULSO_DATA_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('IMPULSO_MAIL_MODE','smtp')
    with patch('mail_service.smtplib.SMTP') as connect:
        _,store,transport=runtime({'mail':{'host':'smtp.example.test'}})
    assert store.path.exists() and transport.simulated
    assert transport.configuration_error
    connect.assert_not_called()

@pytest.mark.parametrize('path',['report/123','historial/private','evaluations/123',
    'subpath/4e18cc75-8573-4d46-95ef-d17f18a02e48','subpath/%72eport/123'])
def test_qr_rejects_private_resource_paths(monkeypatch,path):
    monkeypatch.delenv('IMPULSO_PUBLIC_URL',raising=False)
    with pytest.raises(ValueError):app_link('https://impulso.company/'+path)
