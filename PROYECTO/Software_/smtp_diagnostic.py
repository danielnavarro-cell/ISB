"""Gmail SMTP diagnostics only: never MAIL/RCPT/DATA or verification emails.

Runs in the credential-bearing terminal. No debug logging, credentials or raw
provider replies are printed/stored. Production SMTP/UI behavior is unchanged.
"""
import argparse
import ast
import hashlib
import hmac
import inspect
import json
import math
import os
from pathlib import Path
import re
import secrets
import smtplib
import socket
import ssl
import subprocess
import sys
import textwrap
from time import perf_counter
import tomllib
from typing import Any
from uuid import uuid4

from mail_service import SMTPTransport
from workflow_runtime import mail_transport

ROOT=Path(__file__).resolve().parents[1]
ENV_KEYS=tuple('IMPULSO_SMTP_'+v for v in ('HOST','PORT','TLS_MODE','USERNAME','PASSWORD','SENDER','ALLOWED_RECIPIENTS'))+('IMPULSO_MAIL_MODE',)


def error_details(exc):
    chain=exc;seen=set();timeout=False;types=[];codes=[]
    while chain is not None and id(chain) not in seen:
        seen.add(id(chain));timeout |= isinstance(chain,TimeoutError)
        types.append(type(chain).__name__)
        codes.append({name:getattr(chain,name) for name in ('errno','winerror') if isinstance(getattr(chain,name,None),int)})
        chain=chain.__cause__ or chain.__context__
    category=('timeout' if timeout else 'certificate_verification' if isinstance(exc,ssl.SSLCertVerificationError)
              else 'authentication_rejected' if isinstance(exc,smtplib.SMTPAuthenticationError)
              else 'dns' if isinstance(exc,socket.gaierror)
              else 'tls' if isinstance(exc,ssl.SSLError)
              else 'disconnected' if isinstance(exc,smtplib.SMTPServerDisconnected)
              else 'unsupported' if isinstance(exc,smtplib.SMTPNotSupportedError)
              else 'os_error' if isinstance(exc,OSError) else 'smtp_error')
    result=dict(error_type=type(exc).__name__,error_category=category,exception_chain=types,os_codes=codes)
    if isinstance(getattr(exc,'smtp_code',None),int):result['smtp_code']=exc.smtp_code
    if isinstance(getattr(exc,'winerror',None),int):result['winerror']=exc.winerror
    if isinstance(exc,smtplib.SMTPAuthenticationError):
        # Retain only a numeric status and fixed categories, never a raw reply,
        # URL, account identifier, credential or server session identifier.
        raw=exc.smtp_error
        if isinstance(raw,bytes):raw=raw.decode('ascii',errors='replace')
        if isinstance(raw,str):
            message=raw[:4096]
            status=re.search(r'(?m)^[245]\.[0-9]{1,3}\.[0-9]{1,3}(?=\s|$)',message)
            if status:result['enhanced_status']=status.group(0)
            known=(('app_password_required',('application-specific password required',)),
                   ('browser_login_requested',('please log in via your web browser','please log in with your web browser')),
                   ('too_many_attempts',('too many login attempts',)),
                   ('credentials_not_accepted',('username and password not accepted','badcredentials')))
            for reason,phrases in known:
                if any(phrase in message.lower() for phrase in phrases):
                    result['provider_reason']=reason;break
    return result


class Trace:
    def __init__(self,write=print):self.events=[];self.write=write;self.failure=None;self.peer=None
    def start(self,stage):
        self.write('  '+stage+' …',flush=True)
        return perf_counter()
    def finish(self,stage,started,*,error=None,details=None):
        row:dict[str,Any]=dict(stage=stage,ok=error is None,duration_s=round(perf_counter()-started,4))
        if details:row.update(details)
        if error is not None:
            row.update(error_details(error));self.failure=stage
        self.events.append(row)
        self.write('  '+stage+': '+('OK' if error is None else 'FALLO '+row['error_category'])+
                   f" ({row['duration_s']:.3f} s)",flush=True)
    def run(self,stage,operation,details=None):
        started=self.start(stage)
        try:value=operation()
        except Exception as exc:
            self.finish(stage,started,error=exc);raise
        self.finish(stage,started,details=details(value) if details else None)
        return value


class TLSContext:
    def __init__(self,context,trace):self.context=context;self.trace=trace
    def wrap_socket(self,*args,**kwargs):
        return self.trace.run('tls_handshake',lambda:self.context.wrap_socket(*args,**kwargs),
            lambda sock:dict(tls_version=sock.version(),cipher=sock.cipher()[0]))


class DiagnosticSMTP(smtplib.SMTP):
    debuglevel=0
    def __init__(self,host,port,timeout,trace,family=socket.AF_UNSPEC):
        self.trace=trace;self.family_requested=family;self._banner=False;self._hostname_started=None
        self.auth_methods_tried=[];self.auth_attempts=[]
        # Same native constructor/order/default EHLO hostname as the service.
        try:super().__init__(host,port,timeout=timeout)
        except Exception as exc:
            if self._hostname_started is not None:self.trace.finish('local_hostname',self._hostname_started,error=exc)
            self.close()
            raise
        if self._hostname_started is not None:self.trace.finish('local_hostname',self._hostname_started)

    def connect(self,*args,**kwargs):
        self._banner=True
        try:result=super().connect(*args,**kwargs)
        finally:self._banner=False
        if result[0]==220:self._hostname_started=self.trace.start('local_hostname')
        return result

    def getreply(self):
        if not self._banner:return super().getreply()
        def banner():
            result=super(DiagnosticSMTP,self).getreply()
            if result[0]!=220:raise smtplib.SMTPConnectError(*result)
            return result
        return self.trace.run('smtp_banner_220',banner,lambda r:dict(smtp_code=r[0]))

    def _get_socket(self,host,port,timeout):
        if self.family_requested==socket.AF_UNSPEC:
            native_get_socket=getattr(super(),'_get_socket')
            sock=self.trace.run('tcp_connect_auto_including_dns',lambda:native_get_socket(host,port,timeout))
        else:
            addresses=self.trace.run('dns_family',lambda:socket.getaddrinfo(host,port,self.family_requested,socket.SOCK_STREAM))
            if not addresses:raise socket.gaierror('No address in requested family')
            last=None
            for family,kind,protocol,_,address in addresses:
                candidate=socket.socket(family,kind,protocol);candidate.settimeout(timeout)
                try:
                    self.trace.run('tcp_connect_forced',lambda:candidate.connect(address))
                    sock=candidate;break
                except OSError as exc:last=exc;candidate.close()
            else:
                assert last is not None
                raise last
        self.peer=dict(ip_version=6 if sock.family==socket.AF_INET6 else 4,remote_ip=sock.getpeername()[0])
        self.trace.peer=self.peer
        return sock

    def ehlo(self,*args,**kwargs):
        def operation():
            result=super(DiagnosticSMTP,self).ehlo(*args,**kwargs)
            if result[0]!=250:raise smtplib.SMTPHeloError(*result)
            return result
        return self.trace.run('ehlo_tls' if isinstance(self.sock,ssl.SSLSocket) or getattr(self,'tls_active',False) else 'ehlo_plain',
                              operation,lambda r:dict(smtp_code=r[0]))

    def docmd(self,cmd,args=''):
        if cmd.upper() in ('MAIL','RCPT','DATA','BDAT','SEND','SOML','SAML'):
            raise RuntimeError('Mail sending is forbidden in this diagnostic')
        if cmd.upper() not in ('STARTTLS','QUIT'):return super().docmd(cmd,args)
        expected=220 if cmd.upper()=='STARTTLS' else 221
        def operation():
            result=super(DiagnosticSMTP,self).docmd(cmd,args)
            if result[0]!=expected:raise smtplib.SMTPResponseException(*result)
            return result
        return self.trace.run('starttls_command' if cmd.upper()=='STARTTLS' else 'quit',operation,
                              lambda r:dict(smtp_code=r[0]))

    def starttls(self,*,context=None):
        self.ehlo_or_helo_if_needed()
        if not self.has_extn('starttls'):
            def fail():raise smtplib.SMTPNotSupportedError('STARTTLS unavailable')
            return self.trace.run('starttls_capability',fail)
        # Native smtplib only calls wrap_socket on this transparent proxy;
        # the original verifying SSLContext still performs the handshake/SNI.
        proxy:Any=TLSContext(context or ssl.create_default_context(),self.trace)
        result=super().starttls(context=proxy)
        self.tls_active=True
        return result

    def auth(self,mechanism,authobject,*,initial_response_ok=True):
        name=mechanism if mechanism in ('PLAIN','LOGIN','CRAM-MD5') else 'other'
        self.auth_methods_tried.append(name)
        started=perf_counter();row:dict[str,Any]=dict(mechanism=name)
        try:
            value=super().auth(mechanism,authobject,initial_response_ok=initial_response_ok)
            row.update(ok=True,smtp_code=value[0]);return value
        except Exception as exc:
            row.update(ok=False,**error_details(exc));raise
        finally:
            row['duration_s']=round(perf_counter()-started,4);self.auth_attempts.append(row)
            self.trace.write('  AUTH '+name+': '+('OK' if row['ok'] else 'FALLO')+
                             (' SMTP '+str(row['smtp_code']) if 'smtp_code' in row else '')+
                             (' / '+row['enhanced_status'] if 'enhanced_status' in row else '')+
                             (' / '+row['provider_reason'] if 'provider_reason' in row else ''),flush=True)

    def send_message(self,*args,**kwargs):raise RuntimeError('No emails in diagnostic')
    def sendmail(self,*args,**kwargs):raise RuntimeError('No emails in diagnostic')
    def mail(self,*args,**kwargs):raise RuntimeError('No emails in diagnostic')
    def rcpt(self,*args,**kwargs):raise RuntimeError('No emails in diagnostic')
    def data(self,*args,**kwargs):raise RuntimeError('No emails in diagnostic')


def probe(host,port,timeout,family,username,password,auth_state,*,no_auth=False,auth_method='auto',write=print):
    trace=Trace(write);client=None;authenticated=False
    try:
        client=DiagnosticSMTP(host,port,timeout,trace,family)
        client.starttls(context=ssl.create_default_context())
        client.ehlo()
        if not no_auth and username and password and not auth_state['attempted']:
            auth_state['attempted']=True
            def authenticate():
                if auth_method=='auto':return client.login(username,password)
                mechanism=auth_method.upper()
                if mechanism not in client.esmtp_features.get('auth','').split():
                    raise smtplib.SMTPNotSupportedError('Requested AUTH mechanism unavailable')
                client.user=username;client.password=password
                return client.auth(mechanism,getattr(client,'auth_'+auth_method))
            trace.run('authentication',authenticate,lambda r:dict(smtp_code=r[0]))
            authenticated=True
        else:
            reason='no_auth_requested' if no_auth else 'credentials_missing' if not (username and password) else 'already_attempted_on_other_route'
            trace.events.append(dict(stage='authentication',ok=None,status='skipped',reason=reason))
        client.quit()
        return dict(ok=True,peer=client.peer,authenticated=authenticated,events=trace.events,failure_stage=None,
                    auth_methods_tried=client.auth_methods_tried,auth_attempts=client.auth_attempts)
    except Exception as exc:
        return dict(ok=False,peer=trace.peer,authenticated=authenticated,events=trace.events,
                    failure_stage=trace.failure or 'smtp_initialization',
                    auth_methods_tried=getattr(client,'auth_methods_tried',[]),auth_attempts=getattr(client,'auth_attempts',[]),
                    **error_details(exc))
    finally:
        if client is not None:client.close()


def inheritance_child(payload):
    key=bytes.fromhex(payload['nonce'])
    return {name:dict(present=bool(os.getenv(name)),identical=hmac.compare_digest(
        hmac.new(key,os.getenv(name,'').encode(),hashlib.sha256).hexdigest(),digest))
        for name,digest in payload['expected'].items()}


def inheritance_check():
    key=secrets.token_bytes(32)
    payload=dict(nonce=key.hex(),expected={name:hmac.new(key,os.getenv(name,'').encode(),hashlib.sha256).hexdigest() for name in ENV_KEYS})
    # Same .venv interpreter and default environment inheritance as the launcher.
    child=subprocess.run([sys.executable,'-B',__file__,'--inheritance-child'],input=json.dumps(payload),
                         capture_output=True,text=True,timeout=20)
    if child.returncode:return dict(ok=False,error='child_probe_failed')
    fields=json.loads(child.stdout)
    return dict(ok=all(v['identical'] for v in fields.values()),variables=fields,
                launcher_uses_inherited_environment=True,running_streamlit_environment_inspected=False)


def current_service_timeout():
    source=textwrap.dedent(inspect.getsource(SMTPTransport._connection))
    return sorted({node.value.value for node in ast.walk(ast.parse(source)) if isinstance(node,ast.keyword)
                   and node.arg=='timeout' and isinstance(node.value,ast.Constant) and isinstance(node.value.value,(int,float))})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--family',choices=('all','auto','ipv4','ipv6'),default='all')
    parser.add_argument('--timeout',type=float,default=20)
    parser.add_argument('--no-auth',action='store_true',help='DNS/TCP/STARTTLS only; no authentication.')
    parser.add_argument('--auth-method',choices=('auto','plain','login'),default='auto',
                        help='auto reproduces the service; plain/login isolates one mechanism without fallback.')
    parser.add_argument('--output',type=Path)
    parser.add_argument('--inheritance-child',action='store_true',help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.inheritance_child:
        print(json.dumps(inheritance_child(json.load(sys.stdin))));return 0
    if not math.isfinite(args.timeout) or not 1<=args.timeout<=120:parser.error('--timeout: 1–120 s')
    secrets_path=ROOT/'.streamlit/secrets.toml'
    config=tomllib.loads(secrets_path.read_text(encoding='utf-8')).get('impulso',{}) if secrets_path.is_file() else {}
    mail=config.get('mail',{})
    host=os.getenv('IMPULSO_SMTP_HOST',mail.get('host','smtp.gmail.com'))
    port=int(os.getenv('IMPULSO_SMTP_PORT',mail.get('port',587)))
    tls=os.getenv('IMPULSO_SMTP_TLS_MODE',mail.get('tls_mode','starttls'))
    if host!='smtp.gmail.com' or port!=587 or tls!='starttls':
        print('Configuración efectiva distinta de Gmail:587/STARTTLS; no se abrió ninguna conexión.');return 2
    username=os.getenv('IMPULSO_SMTP_USERNAME',mail.get('username',''))
    password=os.getenv('IMPULSO_SMTP_PASSWORD',mail.get('password',''))
    transport=mail_transport(config,mode=os.getenv('IMPULSO_MODE',config.get('mode','demo')))
    report:dict[str,Any]=dict(service_timeout_s=current_service_timeout(),diagnostic_timeout_s=args.timeout,auth_method=args.auth_method,
                credentials_present=dict(username=bool(username),password=bool(password)),
                effective_required_present={name:bool(os.getenv('IMPULSO_SMTP_'+name.upper(),mail.get(name,'')))
                                            for name in ('host','username','password','sender')},
                setting_sources={name:('environment' if 'IMPULSO_SMTP_'+name.upper() in os.environ else
                                       'project_secrets' if name in mail else 'missing')
                                 for name in ('host','username','password','sender')},
                app_transport='mock' if transport.simulated else 'smtp',
                app_configuration_error=getattr(transport,'configuration_error',None),
                inheritance=inheritance_check(),routes={},emails_sent=0,
                mail_rcpt_data_tested=False,dns_not_bounded_by_socket_timeout=True)
    try:
        report['dns']=dict(ok=True,addresses=[dict(ip_version=6 if af==socket.AF_INET6 else 4,ip=address[0])
             for af,_,_,_,address in socket.getaddrinfo(host,port,0,socket.SOCK_STREAM)])
    except OSError as exc:report['dns']=dict(ok=False,**error_details(exc))
    plans={'auto':socket.AF_UNSPEC,'ipv4':socket.AF_INET,'ipv6':socket.AF_INET6}
    state={'attempted':False}
    for name,family in plans.items():
        if args.family not in ('all',name):continue
        print('RUTA '+name+' (sin envío de correos)',flush=True)
        report['routes'][name]=probe(host,port,args.timeout,family,username,password,state,no_auth=args.no_auth,auth_method=args.auth_method)
    report['authentication_attempted']=state['attempted']
    report['authentication_verified']=any(row['authenticated'] for row in report['routes'].values())
    destination=args.output or ROOT/'resultados_bitalino/p4_smtp_diagnostico_01'/('DIAGNOSTICO_'+uuid4().hex[:8]+'.json')
    destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')
    print('RESULTADO: '+str(destination))
    for name,row in report['routes'].items():
        print(name+': '+('OK' if row['ok'] else 'FALLO en '+str(row['failure_stage']))+
              '; autenticación='+str(row['authenticated']))
    print('Autenticación verificada: '+str(report['authentication_verified'])+'; correos enviados: 0.')
    print('No se probaron MAIL/RCPT/DATA. No se inspeccionaron las variables de una app ya iniciada.')
    return 0 if (args.no_auth and any(r['ok'] for r in report['routes'].values())) or report['authentication_verified'] else 1


if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception:
        print('Diagnóstico interrumpido; no se muestran detalles privados ni se envían mensajes.');raise SystemExit(2)
