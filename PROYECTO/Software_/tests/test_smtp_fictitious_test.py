"""Interactive caller tests: all SMTP intercepted, no real addresses or sends."""
from pathlib import Path
from unittest.mock import patch
import json
import re
import smtplib
import pytest

from smtp_fictitious_test import run_test
from mail_service import SUBJECT


@pytest.fixture
def env():
    return dict(IMPULSO_SMTP_USERNAME='fixture-sender@example.com',
                IMPULSO_SMTP_PASSWORD='FIXTURE_SECRET_NEVER_LOG',
                IMPULSO_SMTP_HOST='smtp.example.test',IMPULSO_SMTP_PORT='587',
                IMPULSO_SMTP_TLS_MODE='starttls')


def result_file(tmp_path):
    return next(tmp_path.glob('*/RESULTADO.json'))


def test_missing_credentials_stop_before_prompt_or_connection(tmp_path):
    output=[]
    with patch('mail_service.smtplib.SMTP') as smtp:
        status=run_test(output_root=tmp_path,environ={},write=output.append,
                        read=lambda _:pytest.fail('Must not request missing credentials'))
    assert status==2 and 'IMPULSO_SMTP_PASSWORD' in ' '.join(output)
    smtp.assert_not_called()


def test_verify_confirm_exact_fictitious_pdf_and_receipt(tmp_path,env):
    from pypdf import PdfReader
    output=[];answers=iter(['recipient@example.com','VERIFICAR','ENVIAR PDF','RECIBIDO'])
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        def code(_):
            message=client.send_message.call_args.args[0]
            assert not list(message.iter_attachments())
            found=re.search(r'\b\d{6}\b',message.get_content());assert found
            return found.group()
        status=run_test(output_root=tmp_path,environ=env,read=lambda _:next(answers),
                        read_code=code,write=output.append)
    assert status==0 and client.send_message.call_count==2
    message=client.send_message.call_args.args[0]
    assert message['Subject']==SUBJECT
    pdf=next(tmp_path.glob('*/IMPULSO_INFORME_FICTICIO.pdf'))
    assert list(message.iter_attachments())[0].get_payload(decode=True)==pdf.read_bytes()
    assert 'DEMOSTRACIÓN' in ''.join(p.extract_text() for p in PdfReader(pdf).pages)
    summary=json.loads(result_file(tmp_path).read_text(encoding='utf-8'))
    assert summary['mail_status']=='aceptado' and summary['recipient_verified']
    assert summary['synthetic'] and not summary['simulated']
    assert summary['inbox_receipt_user_confirmed']
    texts=' '.join(output)+json.dumps(summary)
    assert env['IMPULSO_SMTP_PASSWORD'] not in texts
    assert env['IMPULSO_SMTP_USERNAME'] not in texts
    assert summary['message_id_present']


@pytest.mark.parametrize('cancel_at',['verification','pdf'])
def test_no_message_or_attachment_without_authorization(tmp_path,env,cancel_at):
    answers=iter(['recipient@example.com','' if cancel_at=='verification' else 'VERIFICAR',''])
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        def code(_):
            found=re.search(r'\b\d{6}\b',client.send_message.call_args.args[0].get_content());assert found
            return found.group()
        status=run_test(output_root=tmp_path,environ=env,read=lambda _:next(answers),
                        read_code=code,write=lambda _:None)
    assert status==2
    assert client.send_message.call_count==(0 if cancel_at=='verification' else 1)
    assert next(tmp_path.glob('*/IMPULSO_INFORME_FICTICIO.pdf')).is_file()


def test_wrong_code_never_sends_pdf(tmp_path,env):
    answers=iter(['recipient@example.com','VERIFICAR'])
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        status=run_test(output_root=tmp_path,environ=env,read=lambda _:next(answers),
                        read_code=lambda _:'incorrect',write=lambda _:None)
    assert status==1 and client.send_message.call_count==1
    assert not list(client.send_message.call_args.args[0].iter_attachments())


def test_authentication_failure_does_not_expose_provider_or_password(tmp_path,env):
    answers=iter(['recipient@example.com','VERIFICAR']);output=[]
    with patch('mail_service.smtplib.SMTP') as smtp:
        smtp.return_value.login.side_effect=smtplib.SMTPAuthenticationError(535,b'PRIVATE_PROVIDER_SECRET')
        status=run_test(output_root=tmp_path,environ=env,read=lambda _:next(answers),write=output.append)
    assert status==1
    assert 'autenticación SMTP' in ' '.join(output)
    assert 'PRIVATE_PROVIDER_SECRET' not in ' '.join(output)
    assert env['IMPULSO_SMTP_PASSWORD'] not in ' '.join(output)
    assert next(tmp_path.glob('*/IMPULSO_INFORME_FICTICIO.pdf')).is_file()


def test_existing_allowed_recipients_cannot_be_extended_by_prompt(tmp_path,env):
    env['IMPULSO_SMTP_ALLOWED_RECIPIENTS']='allowed@example.com'
    with patch('mail_service.smtplib.SMTP') as smtp:
        status=run_test(output_root=tmp_path,environ=env,
                        read=lambda _:'other@example.com',write=lambda _:None)
    assert status==2
    smtp.assert_not_called()


def test_smtp_acceptance_does_not_claim_inbox_delivery(tmp_path,env):
    answers=iter(['recipient@example.com','VERIFICAR','ENVIAR PDF',''])
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value;client.send_message.return_value={}
        def code(_):
            found=re.search(r'\b\d{6}\b',client.send_message.call_args.args[0].get_content());assert found
            return found.group()
        status=run_test(output_root=tmp_path,environ=env,read=lambda _:next(answers),read_code=code,write=lambda _:None)
    summary=json.loads(result_file(tmp_path).read_text(encoding='utf-8'))
    assert status==3 and summary['mail_status']=='aceptado'
    assert not summary['inbox_receipt_user_confirmed']
