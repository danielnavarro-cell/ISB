from concurrent.futures import ThreadPoolExecutor
import json
from io import BytesIO
from threading import Event
from unittest.mock import patch

from cryptography.fernet import Fernet
from pypdf import PdfReader
import pytest

from evaluation_store import EvaluationStore, validate_person
from mail_service import MailService, MockTransport, SMTPTransport, normalize_email, SUBJECT, Receipt
from p4_pipeline import AnalysisConfig, analyze_file
from workflow_runtime import clear_evaluation_state, synthetic_ecg


@pytest.fixture
def setup(tmp_path):
    store = EvaluationStore(tmp_path/'history.sqlite3',Fernet.generate_key())
    for login in ('alice','bob'):
        store.create_demo_account(login,'test-password-1234',login,'profesional')
    a,b = store.login('alice','test-password-1234'),store.login('bob','test-password-1234')
    person = validate_person('Persona','Ficticia',30,'persona@example.com')
    eid = store.create(a,person,True,synthetic=True)
    content = synthetic_ecg()
    result = analyze_file(content,AnalysisConfig())
    store.save_analysis(a,eid,result,content)
    return store,a,b,eid


def test_registration_identity_consent_unique(setup):
    store,a,b,eid = setup
    record = store.get(a,eid)
    assert record['person']['first_name']=='Persona'
    assert record['operator']['display']=='alice'
    assert record['consent']['accepted_at'] and record['consent']['operator_id']==store.identity(a)['id']
    second = store.create(a,validate_person('Otra','Ficticia',45),True,True)
    assert second!=eid and store.get(a,second).get('report') is None
    with pytest.raises(ValueError):
        store.create(a,record['person'],False)
    assert store.history(b)==[]


@pytest.mark.parametrize('values',[('', 'Apellido',20),('Nombre','',20),('Nombre','Apellido',-1),('Nombre','Apellido',20.5)])
def test_registration_invalid(values):
    with pytest.raises(ValueError): validate_person(*values)


def test_permissions_on_all_record_and_mail_paths(setup):
    store,a,b,eid = setup
    mail = MailService(store,MockTransport())
    for operation in [lambda:store.get(b,eid),lambda:store.source_bytes(b,eid),lambda:store.ensure_pdf(b,eid),
                      lambda:store.finalize(b,eid),lambda:mail.request_verification(b,eid,'test@example.com'),
                      lambda:mail.verify(b,eid,'test@example.com','123456'),
                      lambda:mail.send_pdf(b,eid,'test@example.com',True),
                      lambda:store.save_analysis(b,eid,analyze_file(synthetic_ecg(),AnalysisConfig()),synthetic_ecg())]:
        with pytest.raises(PermissionError): operation()
    for token in ['invalid-token','']:
        with pytest.raises(PermissionError): store.get(token,eid)
    store.logout(a)
    with pytest.raises(PermissionError): store.history(a)


def test_persistence_encryption_and_pdf(setup):
    store,a,_,eid = setup
    pdf = store.ensure_pdf(a,eid)
    assert pdf.startswith(b'%PDF-')
    reader = PdfReader(BytesIO(pdf))
    text = '\n'.join(page.extract_text() for page in reader.pages)
    assert eid in str(reader.metadata.subject)
    for expected in ['Persona Ficticia','XQRS','30 años','Prototipo experimental','XGBoost no ejecutado:']:
        assert expected in text
    assert any(b' m' in page.get_contents().get_data() for page in reader.pages)  # vector ECG paths
    again = EvaluationStore(store.path,store.key)
    assert again.ensure_pdf(a,eid)==pdf
    assert again.source_bytes(a,eid)==synthetic_ecg()
    dbbytes = store.path.read_bytes()
    assert b'Persona' not in dbbytes and b'%PDF-' not in dbbytes and b'amplitud_sintetica' not in dbbytes


@pytest.mark.parametrize('value',['a@b.com\nBcc:x@y.com','a@b.com,x@y.com','a..b@example.com','a@localhost','@example.com'])
def test_email_injection_and_invalid_addresses(value):
    with pytest.raises(ValueError): normalize_email(value)


def test_email_verification_confirmation_and_no_duplicate(setup):
    store,a,_,eid = setup
    store.ensure_pdf(a,eid)
    transport = MockTransport()
    mail = MailService(store,transport)
    with patch.object(transport,'send',wraps=transport.send) as send:
        with pytest.raises(ValueError): mail.send_pdf(a,eid,'persona@example.com',False)
        with pytest.raises(ValueError): mail.send_pdf(a,eid,'persona@example.com',True)
        assert send.call_count==0
        code = mail.request_verification(a,eid,'persona@example.com')
        assert send.call_args.kwargs.get('pdf') is None
        with pytest.raises(ValueError): mail.verify(a,eid,'otra@example.com',code)
        mail.verify(a,eid,'persona@example.com',code)
        with pytest.raises(ValueError): mail.send_pdf(a,eid,'otra@example.com',True)
        assert mail.send_pdf(a,eid,'persona@example.com',True)=='aceptado'
        assert send.call_args.args[1]==SUBJECT and send.call_args.kwargs['pdf'].startswith(b'%PDF-')
        count=send.call_count
        assert mail.send_pdf(a,eid,'persona@example.com',True)=='aceptado'
        assert send.call_count==count
    store.finalize(a,eid)
    assert store.get(a,eid)['status']=='finalizada'
    with store.db() as db:
        events=[store.unpack(row[0]) for row in db.execute("SELECT detail FROM events WHERE kind='consentimiento_envio'")]
    assert events[0]['explicit'] and events[0]['simulated']


def test_verification_attempt_limit_and_expiration(setup):
    store,a,_,eid = setup
    store.ensure_pdf(a,eid)
    mail = MailService(store,MockTransport())
    code = mail.request_verification(a,eid,'test@example.com')
    wrong = '000000' if code!='000000' else '111111'
    for _ in range(5):
        with pytest.raises(ValueError): mail.verify(a,eid,'test@example.com',wrong)
    with pytest.raises(ValueError): mail.verify(a,eid,'test@example.com',code)
    with store.db() as db:
        db.execute('UPDATE verification SET tries=0,expires=0')
    with pytest.raises(ValueError): mail.verify(a,eid,'test@example.com',code)


def test_failed_send_retry_retains_results(setup):
    store,a,_,eid = setup
    pdf=store.ensure_pdf(a,eid)
    transport=MockTransport()
    mail=MailService(store,transport)
    code=mail.request_verification(a,eid,'test@example.com')
    mail.verify(a,eid,'test@example.com',code)
    transport.fail=True
    assert mail.send_pdf(a,eid,'test@example.com',True)=='fallido'
    assert store.ensure_pdf(a,eid)==pdf and store.get(a,eid)['report']['metrics']['n_peaks']>0
    transport.fail=False
    assert mail.send_pdf(a,eid,'test@example.com',True)=='aceptado'


def test_concurrent_send_reservation(setup):
    store,a,_,eid=setup
    store.ensure_pdf(a,eid)
    transport=MockTransport()
    mail=MailService(store,transport)
    code=mail.request_verification(a,eid,'test@example.com')
    mail.verify(a,eid,'test@example.com',code)
    entered,release=Event(),Event()
    def slow_send(*args,**kwargs):
        entered.set()
        assert release.wait(5)
        return Receipt(True,True,'mock')
    with patch.object(transport,'send',side_effect=slow_send) as send:
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(mail.send_pdf,a,eid,'test@example.com',True)
            assert entered.wait(5)
            assert mail.send_pdf(a,eid,'test@example.com',True)=='pendiente'
            release.set()
            assert first.result()=='aceptado'
        assert send.call_count==1


def test_cleanup_and_session_isolation():
    a=dict(auth_token='tokenA',analysis=object(),upload=b'previous',person={'first_name':'A'},demo_code='123456')
    b=dict(auth_token='tokenB',evaluation_id='B')
    clear_evaluation_state(a)
    assert a=={'auth_token':'tokenA','route':'Inicio'}
    assert b['evaluation_id']=='B'


def test_authentication_lock_and_expiration(setup):
    store,a,_,eid=setup
    for _ in range(5):
        with pytest.raises(PermissionError): store.login('alice','wrong')
    with pytest.raises(PermissionError): store.login('alice','test-password-1234')
    with store.db() as db:
        db.execute('UPDATE sessions SET expires=0')
    with pytest.raises(PermissionError): store.get(a,eid)


def test_source_binding_and_finalized_immutability(setup):
    store,a,_,eid=setup
    result=analyze_file(synthetic_ecg(),AnalysisConfig())
    with pytest.raises(ValueError): store.save_analysis(a,eid,result,b'another-file')
    store.ensure_pdf(a,eid)
    store.finalize(a,eid)
    with pytest.raises(ValueError): store.save_analysis(a,eid,result,synthetic_ecg())


def test_real_smtp_adapter_uses_tls_but_tests_never_connect():
    transport=SMTPTransport('smtp.example.test',587,'test-user','test-only-secret','no-reply@example.com')
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value
        client.send_message.return_value={}
        receipt=transport.send('person@example.com',SUBJECT,'Fictitious test',pdf=b'%PDF-test',request_id='test')
        assert receipt.accepted and not receipt.simulated
        client.starttls.assert_called_once()
        client.login.assert_called_once_with('test-user','test-only-secret')
        message=client.send_message.call_args.args[0]
        assert message['Subject']==SUBJECT
        assert len(list(message.iter_attachments()))==1


def test_demo_runtime_blocks_real_mail(tmp_path,monkeypatch):
    from workflow_runtime import runtime
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','smtp')
    with patch('mail_service.smtplib.SMTP') as connect:
        _,store,transport=runtime()
        assert transport.disabled and transport.simulated and not transport.configuration_error
        assert store.path.exists()
        connect.assert_not_called()


def test_smtp_workflow_verifies_confirms_attaches_correct_pdf_and_retries(setup):
    import re
    import smtplib
    store,a,_,eid=setup
    expected=store.ensure_pdf(a,eid)
    transport=SMTPTransport('smtp.test.invalid',587,'test-user','test-secret','noreply@example.com')
    mail=MailService(store,transport)
    with patch('mail_service.smtplib.SMTP') as smtp:
        client=smtp.return_value
        client.send_message.return_value={}
        assert mail.request_verification(a,eid,'person@example.com') is None  # real transport never reveals code
        verification=client.send_message.call_args.args[0]
        assert not list(verification.iter_attachments())
        code=re.search(r'\b\d{6}\b',verification.get_content()).group()
        mail.verify(a,eid,'person@example.com',code)
        with pytest.raises(ValueError):mail.send_pdf(a,eid,'person@example.com',False)
        client.send_message.side_effect=smtplib.SMTPAuthenticationError(535,b'DO-NOT-EXPOSE-PRIVATE-PROVIDER-TEXT')
        assert mail.send_pdf(a,eid,'person@example.com',True)=='fallido'
        record=store.get(a,eid)
        assert record['delivery']['error_code']=='authentication_failed'
        assert 'DO-NOT-EXPOSE' not in json.dumps(record)
        assert store.ensure_pdf(a,eid)==expected
        client.send_message.side_effect=None
        assert mail.send_pdf(a,eid,'person@example.com',True)=='aceptado'
        message=client.send_message.call_args.args[0]
        attachment=list(message.iter_attachments())[0]
        assert attachment.get_payload(decode=True)==expected
        assert message['Subject']==SUBJECT and message['To']=='person@example.com'
        record=store.get(a,eid)
        assert record['delivery']['message_id'] and record['delivery']['error_code'] is None
        assert record['delivery']['simulated'] is False
