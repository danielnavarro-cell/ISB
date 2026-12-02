from io import BytesIO
from pathlib import Path
import smtplib
from unittest.mock import patch
import pytest
from PIL import Image
import zxingcpp
from streamlit.testing.v1 import AppTest
from report_qr import app_link,qr_png
from mail_service import MailService,SMTPTransport,MockTransport,mail_error_code
from workflow_runtime import runtime

APP=Path(__file__).resolve().parents[1]/'app.py'


@pytest.mark.parametrize('url',['','http://localhost:8501','http://127.0.0.1:8501','http://0.0.0.0:8501',
                               'https://YOUR_DOMAIN.example','https://example.com','http://public.company',
                               'https://app.company/?report=123','https://user:password@app.company'])
def test_qr_has_no_default_or_fake_address(url,monkeypatch):
    monkeypatch.delenv('IMPULSO_PUBLIC_URL',raising=False)
    with pytest.raises(ValueError):app_link(url)


def test_qr_environment_is_exact_app_root(monkeypatch):
    # Only syntax/data encoding is tested; this is not a hosting claim.
    monkeypatch.setenv('IMPULSO_PUBLIC_URL','https://impulso.company/subpath')
    link=app_link()
    assert link=='https://impulso.company/subpath/'
    assert zxingcpp.read_barcode(Image.open(BytesIO(qr_png(link)))).text==link
    assert '?' not in link


def test_anonymous_demo_never_initializes_store_or_mail(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path/'must-not-exist'))
    with patch('workflow_ui.runtime',side_effect=AssertionError('private store must remain closed')):
        app=AppTest.from_file(str(APP),default_timeout=30).run()
        assert not app.exception and not app.metric
        assert app.button(key='enter_particular')
        assert not any(b.key=='public_demo_run' for b in app.button)
        assert 'auth_token' not in app.session_state and not (tmp_path/'must-not-exist').exists()


def test_professional_entry_still_requires_authentication(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    app=AppTest.from_file(str(APP),default_timeout=30).run()
    app.button(key='enter_professional').click().run()
    assert not app.exception and app.text_input(key='login_password')
    assert [e.key for e in app.get('bidi_component')]==['impulso_appearance'] and not app.get('dataframe')


@pytest.mark.parametrize('exception,expected',[
    (smtplib.SMTPAuthenticationError(535,b'SECRET provider text'),'authentication_failed'),
    (smtplib.SMTPRecipientsRefused({'person@example.com':(550,'private')}),'recipient_refused'),
    (smtplib.SMTPSenderRefused(550,'private','sender@example.com'),'sender_refused'),
    (TimeoutError('secret'),'acceptance_uncertain'),
    (ConnectionError('secret'),'connection_failed'),
    (smtplib.SMTPDataError(554,b'secret'),'provider_failed'),
])
def test_mail_errors_are_safe_categories(exception,expected):
    assert mail_error_code(exception)==expected


def test_smtp_defaults_from_server_configuration(tmp_path,monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','oidc')
    monkeypatch.setenv('IMPULSO_DATA_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('IMPULSO_MAIL_MODE','smtp')
    for variable in ('PORT','TLS_MODE'):
        monkeypatch.delenv('IMPULSO_SMTP_'+variable,raising=False)
    with patch('mail_service.smtplib.SMTP') as connect:
        _,_,transport=runtime({'mail':{'host':'smtp.company','username':'user','password':'test-only','sender':'noreply@example.com'}})
        assert isinstance(transport,SMTPTransport) and transport.port==587 and transport.tls_mode=='starttls'
        connect.assert_not_called()
