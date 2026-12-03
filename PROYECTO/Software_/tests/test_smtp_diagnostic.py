"""Native smtplib protocol with fake sockets; no external network or emails."""
import base64
import json
import smtplib
import socket
import ssl
from unittest.mock import patch
import pytest

from smtp_diagnostic import DiagnosticSMTP,probe,inheritance_check,current_service_timeout


class FakeSocket:
    family=socket.AF_INET6
    def __init__(self,lines):self.lines=list(lines);self.commands=[];self.closed=False
    def makefile(self,*args):return self
    def readline(self,*args):
        item=self.lines.pop(0)
        if isinstance(item,Exception):raise item
        return item
    def sendall(self,data):self.commands.append(data)
    def getpeername(self):return ('2001:db8::1',587,0,0)
    def close(self):self.closed=True
    def settimeout(self,value):self.timeout=value
    def connect(self,address):self.connected_address=address
    def version(self):return 'TLSv1.3'
    def cipher(self):return ('TLS_FAKE_TEST',None,None)


def lines(auth=b'235 authenticated\r\n',quit_reply=b'221 bye\r\n'):
    return [b'220 PRIVATE_SERVER_BANNER\r\n',b'250-server\r\n',b'250 STARTTLS\r\n',
            b'220 go TLS\r\n',b'250-server\r\n',b'250 AUTH PLAIN\r\n',auth,quit_reply]


class Context:
    def __init__(self,sock,error=None):self.sock=sock;self.error=error;self.hostname=None
    def wrap_socket(self,sock,*,server_hostname):
        self.hostname=server_hostname
        if self.error:raise self.error
        return self.sock


def run(sock,*,no_auth=False,context=None,state=None,family=socket.AF_UNSPEC,auth_method='auto',write=None):
    context=context or Context(sock)
    with patch('socket.create_connection',return_value=sock) as connect, \
         patch('socket.getfqdn',return_value='private-pc.invalid'), \
         patch('ssl.create_default_context',return_value=context):
        result=probe('smtp.gmail.com',587,20,family,'PRIVATE_USERNAME','PRIVATE_PASSWORD',
                     state if state is not None else {'attempted':False},no_auth=no_auth,auth_method=auth_method,
                     write=write if write is not None else lambda *a,**k:None)
    return result,context,connect


def test_native_smtp_stages_tls_sni_auth_quit_no_mail_or_secret_logging():
    sock=FakeSocket(lines());result,context,connect=run(sock)
    assert result['ok'] and result['authenticated']
    assert result['auth_methods_tried']==['PLAIN']
    assert result['peer']['ip_version']==6
    assert context.hostname=='smtp.gmail.com'
    connect.assert_called_once_with(('smtp.gmail.com',587),20,None)
    stages=[e['stage'] for e in result['events']]
    assert stages==['tcp_connect_auto_including_dns','smtp_banner_220','local_hostname','ehlo_plain',
                    'starttls_command','tls_handshake','ehlo_tls','authentication','quit']
    assert not any(command.upper().startswith((b'MAIL',b'RCPT',b'DATA')) for command in sock.commands)
    encoded=json.dumps(result)
    for secret in ('PRIVATE_USERNAME','PRIVATE_PASSWORD','PRIVATE_SERVER_BANNER','private-pc.invalid',
                   base64.b64encode(b'\0PRIVATE_USERNAME\0PRIVATE_PASSWORD').decode()):
        assert secret not in encoded


def test_banner_timeout_is_not_reported_as_authentication():
    sock=FakeSocket([TimeoutError('PRIVATE_ERROR')]);result,_,_=run(sock)
    assert result['failure_stage']=='smtp_banner_220'
    assert result['error_category']=='timeout' and not result['authenticated']
    assert result['peer']['ip_version']==6 and sock.closed
    assert 'PRIVATE_ERROR' not in json.dumps(result)


def test_tls_certificate_failure_is_exact_stage_and_keeps_sni_validation():
    sock=FakeSocket(lines());context=Context(sock,ssl.SSLCertVerificationError('PRIVATE_REASON'))
    result,context,_=run(sock,context=context)
    assert result['failure_stage']=='tls_handshake'
    assert result['error_category']=='certificate_verification'
    assert context.hostname=='smtp.gmail.com'
    assert not any(c.startswith(b'AUTH') for c in sock.commands)


def test_authentication_rejected_code_without_provider_text():
    result,_,_=run(FakeSocket(lines(auth=b'535 PRIVATE_PROVIDER_TEXT\r\n')))
    assert result['failure_stage']=='authentication' and result['smtp_code']==535
    assert result['error_category']=='authentication_rejected'
    assert 'PRIVATE_PROVIDER_TEXT' not in json.dumps(result)


def test_quit_timeout_distinguished_from_successful_authentication():
    result,_,_=run(FakeSocket(lines(quit_reply=TimeoutError('private'))))
    assert result['authenticated'] and not result['ok']
    assert result['failure_stage']=='quit'


def test_no_auth_mode_never_sends_auth():
    wire=lines();wire.pop(-2)
    sock=FakeSocket(wire);result,_,_=run(sock,no_auth=True)
    assert result['ok'] and not result['authenticated']
    assert not any(command.startswith(b'AUTH') for command in sock.commands)


def test_ipv6_forcing_does_not_replace_tls_server_name():
    sock=FakeSocket(lines())
    with patch('socket.getaddrinfo',return_value=[(socket.AF_INET6,socket.SOCK_STREAM,6,'',('2001:db8::1',587,0,0))]), \
         patch('socket.socket',return_value=sock):
        result,context,_=run(sock,family=socket.AF_INET6)
    assert result['authenticated'] and sock.connected_address[0]=='2001:db8::1'
    assert context.hostname=='smtp.gmail.com'


def test_missing_ipv6_is_reported_as_dns():
    with patch('socket.getaddrinfo',side_effect=socket.gaierror('private')):
        result=probe('smtp.gmail.com',587,20,socket.AF_INET6,'u','p',{'attempted':False},write=lambda *a,**k:None)
    assert result['failure_stage']=='dns_family' and result['error_category']=='dns'


def test_mail_methods_are_explicitly_disabled():
    obj=object.__new__(DiagnosticSMTP)
    for name in ('send_message','sendmail','mail','rcpt','data'):
        with pytest.raises(RuntimeError):getattr(obj,name)('anything')


def test_authentication_only_once_across_address_families():
    state={'attempted':False}
    result,_,_=run(FakeSocket(lines()),state=state)
    assert result['authenticated'] and state['attempted']
    wire=lines();wire.pop(-2)
    sock=FakeSocket(wire);result,_,_=run(sock,state=state)
    assert not result['authenticated'] and not any(c.startswith(b'AUTH') for c in sock.commands)


def test_child_receives_environment_without_outputting_values(monkeypatch):
    monkeypatch.setenv('IMPULSO_SMTP_PASSWORD','PRIVATE_PASSWORD')
    monkeypatch.setenv('IMPULSO_SMTP_USERNAME','PRIVATE_USERNAME')
    report=inheritance_check()
    assert report['ok'] and report['variables']['IMPULSO_SMTP_PASSWORD']==dict(present=True,identical=True)
    assert 'PRIVATE_PASSWORD' not in json.dumps(report) and 'PRIVATE_USERNAME' not in json.dumps(report)
    assert not report['running_streamlit_environment_inspected']


def test_service_timeout_read_from_current_code():
    assert current_service_timeout()==[20]


def test_native_login_fallback_does_not_hide_first_smtp_rejection():
    wire=lines(auth=b'535 PRIVATE_PROVIDER_DETAIL\r\n',quit_reply=b'')
    wire[5]=b'250 AUTH PLAIN LOGIN\r\n'
    result,_,_=run(FakeSocket(wire))
    assert result['error_category']=='disconnected'
    assert result['auth_methods_tried']==['PLAIN','LOGIN']
    assert result['auth_attempts'][0]['smtp_code']==535
    assert result['auth_attempts'][1]['error_category']=='disconnected'
    assert 'PRIVATE_PROVIDER_DETAIL' not in json.dumps(result)


def test_explicit_plain_stops_at_rejection_without_trying_login():
    wire=lines(auth=b'535 PRIVATE_PROVIDER_DETAIL\r\n');wire[5]=b'250 AUTH PLAIN LOGIN\r\n'
    result,_,_=run(FakeSocket(wire),auth_method='plain')
    assert result['auth_methods_tried']==['PLAIN']
    assert result['failure_stage']=='authentication' and result['smtp_code']==535


@pytest.mark.parametrize(('reply','status','reason'),[
    (b'535 5.7.8 Username and Password not accepted. PRIVATE_DETAIL BadCredentials\r\n','5.7.8','credentials_not_accepted'),
    (b'534 5.7.9 Application-specific password required. PRIVATE_DETAIL\r\n','5.7.9','app_password_required'),
    (b'534 5.7.14 Please log in via your web browser. PRIVATE_DETAIL\r\n','5.7.14','browser_login_requested'),
    (b'454 4.7.0 Too many login attempts. PRIVATE_DETAIL\r\n','4.7.0','too_many_attempts'),
])
def test_provider_details_are_allowlisted_without_raw_reply(reply,status,reason):
    result,_,_=run(FakeSocket(lines(auth=reply)),auth_method='plain')
    attempt=result['auth_attempts'][0]
    assert attempt['enhanced_status']==status
    assert attempt['provider_reason']==reason
    encoded=json.dumps(result)
    for value in ('PRIVATE_DETAIL','PRIVATE_USERNAME','PRIVATE_PASSWORD'):
        assert value not in encoded


def test_unrecognized_provider_reply_is_not_recorded_or_interpreted():
    result,_,_=run(FakeSocket(lines(auth=b'535 PRIVATE_DETAIL arbitrary 5.7.8 token\r\n')),auth_method='plain')
    attempt=result['auth_attempts'][0]
    assert 'enhanced_status' not in attempt and 'provider_reason' not in attempt
    assert 'PRIVATE_DETAIL' not in json.dumps(result)


def test_console_only_prints_sanitized_provider_details():
    output=[]
    reply=b'535 5.7.8 Username and Password not accepted. PRIVATE_USERNAME PRIVATE_PASSWORD PRIVATE_DETAIL\r\n'
    run(FakeSocket(lines(auth=reply)),auth_method='plain',write=lambda message,**kwargs:output.append(message))
    text='\n'.join(output)
    assert 'SMTP 535 / 5.7.8 / credentials_not_accepted' in text
    for value in ('PRIVATE_USERNAME','PRIVATE_PASSWORD','PRIVATE_DETAIL'):
        assert value not in text
