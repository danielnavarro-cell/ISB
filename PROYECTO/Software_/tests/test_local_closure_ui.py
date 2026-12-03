"""Final local presentation: no SMTP, private data or inference in these tests."""
from unittest.mock import patch
import pytest
from test_evaluation_ui import ui,register_and_analyze
from workflow_runtime import mail_transport


def test_runtime_disables_email_even_with_inherited_smtp_configuration(monkeypatch):
    monkeypatch.setenv('IMPULSO_MAIL_MODE','smtp')
    monkeypatch.setenv('IMPULSO_SMTP_PORT','invalid')
    with patch('mail_service.smtplib.SMTP') as smtp:
        transport=mail_transport(mode='demo')
        assert getattr(transport,'disabled',False)
        assert not transport.configuration_error
        with pytest.raises(ValueError,match='suspendido'):
            transport.send('recipient@example.com','Test','No message must leave')
        smtp.assert_not_called()


def test_registration_finalization_history_hide_all_email_controls(ui,monkeypatch):
    app,store=ui
    app.button(key='new').click().run()
    assert not any(w.key=='person_email' for w in app.text_input)
    app.segmented_control(key='route').set_value('Inicio').run()
    eid=register_and_analyze(app);token=app.session_state['auth_token']
    monkeypatch.setenv('IMPULSO_PUBLIC_URL','https://impulso-ecg.streamlit.app/')
    with patch('mail_service.smtplib.SMTP') as smtp:
        app.button(key='finish_evaluation').click().run()
        assert not app.exception
        assert not any(b.key in ('finish_yes','mail_check_connection','mail_request_code','mail_send') for b in app.button)
        assert not any('SMTP' in e.value or 'Correo simulado' in e.value for e in [*app.caption,*app.info,*app.warning])
        assert not any(w.key in ('mail_recipient','mail_code') for w in app.text_input)
        pdf=store.ensure_pdf(token,eid)
        assert any(c.key=='finish_download' for c in app.get('bidi_component'))
        app.button(key='finish_qr').click().run()
        assert any(b.label=='Descargar QR' for b in app.get('download_button'))
        app.button(key='finish_no').click().run()
        assert not app.exception and app.session_state['analysis'] is None
        app.segmented_control(key='route').set_value('Historial').run()
        assert not app.exception
        assert not any('envío:' in c.value or 'Destinatario confirmado:' in c.value for c in app.caption)
        assert store.ensure_pdf(token,eid)==pdf
        smtp.assert_not_called()
