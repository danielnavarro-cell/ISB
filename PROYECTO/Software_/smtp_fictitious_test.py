"""Interactive real SMTP test: generated ECG only, existing MailService.

Run from the PowerShell session containing SMTP environment variables.
Never requests, prints or saves SMTP credentials. No Streamlit/auth changes.
"""
from pathlib import Path
import argparse
import getpass
import hashlib
import json
import os
import secrets
from uuid import uuid4

from cryptography.fernet import Fernet
from evaluation_store import EvaluationStore
from mail_service import MailService,SMTPTransport,normalize_email,MAIL_ERROR_MESSAGES
from p4_pipeline import AnalysisConfig,analyze_file
from workflow_runtime import synthetic_ecg

ROOT=Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT=ROOT/'.impulso_private/smtp_fictitious_tests'


def smtp_options(environ):
    """Read values in memory only; errors list names, never their contents."""
    required=('USERNAME','PASSWORD')
    missing=['IMPULSO_SMTP_'+name for name in required if not environ.get('IMPULSO_SMTP_'+name)]
    if missing:
        raise ValueError('Faltan variables en ESTA terminal: '+', '.join(missing)+'. No introduzcas credenciales en este script.')
    return dict(host=environ.get('IMPULSO_SMTP_HOST','smtp.gmail.com'),
        port=environ.get('IMPULSO_SMTP_PORT','587'),
        tls_mode=environ.get('IMPULSO_SMTP_TLS_MODE','starttls'),
        username=environ['IMPULSO_SMTP_USERNAME'],password=environ['IMPULSO_SMTP_PASSWORD'],
        sender=environ.get('IMPULSO_SMTP_SENDER') or environ['IMPULSO_SMTP_USERNAME'])


def run_test(*,output_root=DEFAULT_OUTPUT,read=input,read_code=getpass.getpass,
             write=print,environ=None):
    """Return 0 only for SMTP acceptance plus the user's receipt declaration.

    1: failure; 2: cancelled/configuration missing; 3: SMTP accepted, inbox
    receipt still unconfirmed. Automated tests must replace SMTP with a mock.
    """
    environ=os.environ if environ is None else environ
    try:
        options=smtp_options(environ)
        recipient=normalize_email(read('Correo destinatario autorizado para la prueba ficticia: '))
        configured=environ.get('IMPULSO_SMTP_ALLOWED_RECIPIENTS')
        allowed=([normalize_email(v.strip()) for v in configured.split(',') if v.strip()]
                 if configured is not None else [recipient])
        if recipient not in allowed:
            raise ValueError('El destinatario no está en IMPULSO_SMTP_ALLOWED_RECIPIENTS; no se envió ningún mensaje.')
        transport=SMTPTransport(**options,allowed_recipients=allowed)
    except ValueError as exc:
        write(str(exc));return 2

    # This store cannot accept uploaded ECG. It never opens the normal history.
    directory=Path(output_root)/uuid4().hex
    directory.mkdir(parents=True,exist_ok=False)
    key=Fernet.generate_key()
    with (directory/'development.key').open('xb') as stream:stream.write(key)
    store=EvaluationStore(directory/'history.sqlite3',key,synthetic_only=True)
    password=secrets.token_urlsafe(32)
    store.create_demo_account('smtp_qa',password,'Operador de prueba ficticia','profesional')
    token=store.login('smtp_qa',password)
    eid=store.create(token,dict(first_name='Persona',last_name='Ficticia',age=30,email=''),True,True)
    content=synthetic_ecg()
    store.save_analysis(token,eid,analyze_file(content,AnalysisConfig(source_kind='synthetic')),content)
    pdf=store.ensure_pdf(token,eid)
    pdf_path=directory/'IMPULSO_INFORME_FICTICIO.pdf'
    pdf_path.write_bytes(pdf)
    record=store.get(token,eid)
    assert record['synthetic'] and record['report']['source_kind']=='synthetic'
    service=MailService(store,transport)
    verified=False;received=False
    write('PRUEBA SMTP REAL: solo identidad y ECG ficticios. No se usarán registros BITalino ni modelos.')
    write('PDF local: '+str(pdf_path))

    def save_result():
        current=store.get(token,eid)
        delivery=current.get('delivery',{})
        summary=dict(evaluation_id=eid,synthetic=True,mail_status=current['mail_status'],
            simulated=False,recipient_verified=verified,inbox_receipt_user_confirmed=received,
            pdf_sha256=hashlib.sha256(pdf).hexdigest(),pdf_file=pdf_path.name,
            error_code=delivery.get('error_code'),
            message_id_present=bool(delivery.get('message_id')),
            meaning='aceptación SMTP; recepción en buzón solo si la declara el usuario')
        (directory/'RESULTADO.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding='utf-8')

    try:
        write('Comprobando TLS y autenticación SMTP (sin enviar mensajes)…')
        try:transport.check_connection()
        except Exception as exc:
            from mail_service import mail_error_code
            write(MAIL_ERROR_MESSAGES[mail_error_code(exc)])
            write('No se enviaron mensajes. El PDF ficticio permanece disponible.')
            return 1
        write('TLS y autenticación correctos. Aún no se envió ningún mensaje.')
        write('Se enviará únicamente un código de verificación a: '+recipient)
        if read('Escribe VERIFICAR para autorizar ese mensaje (Enter cancela): ').strip().upper()!='VERIFICAR':
            write('Cancelado. No se enviaron mensajes.');return 2
        code=service.request_verification(token,eid,recipient)
        assert code is None,'El transporte de la prueba debe ser SMTP real, nunca mock.'
        write('Código aceptado por el servidor SMTP. Consulta tu buzón y spam; aún no se envió el PDF.')
        for attempt in range(5):
            entered=read_code('Código de seis dígitos recibido por correo (no la contraseña SMTP): ')
            try:
                service.verify(token,eid,recipient,entered)
                verified=True;break
            except ValueError as exc:
                write(str(exc))
        if not verified:
            write('Verificación no completada. El PDF no se envió.');return 1
        write('Destinatario verificado: '+recipient)
        write('Adjunto: '+pdf_path.name+' · SHA-256 '+hashlib.sha256(pdf).hexdigest())
        if read('Escribe ENVIAR PDF para confirmar destinatario y adjunto (Enter cancela): ').strip().upper()!='ENVIAR PDF':
            write('Cancelado: solo se envió el código; ningún PDF.');return 2
        while True:
            status=service.send_pdf(token,eid,recipient,confirmed=True)
            save_result()
            if status=='aceptado':
                write('PDF aceptado por el servidor SMTP. Esto no confirma entrega en bandeja de entrada.')
                received=read('Tras abrir el correo y su PDF, escribe RECIBIDO; Enter deja la recepción pendiente: ').strip().upper()=='RECIBIDO'
                store.finalize(token,eid)
                write('Recepción declarada por el usuario.' if received else 'Aceptación SMTP registrada; recepción aún no confirmada.')
                return 0 if received else 3
            if status=='pendiente':
                write('Envío pendiente; no se repetirá automáticamente.');return 1
            error=store.get(token,eid).get('delivery',{}).get('error_code','provider_failed')
            write(MAIL_ERROR_MESSAGES.get(error,MAIL_ERROR_MESSAGES['provider_failed']))
            write('El PDF permanece en '+str(pdf_path))
            if error=='acceptance_uncertain':
                write('Revisa primero tu buzón: reintentar puede duplicar el mensaje.')
            if read('Escribe REINTENTAR para autorizar un nuevo intento, o Enter para salir: ').strip().upper()!='REINTENTAR':
                return 1
    except ValueError as exc:
        # MailService already strips provider text/credentials from errors.
        write(str(exc));write('PDF conservado en '+str(pdf_path));return 1
    finally:
        save_result()
        store.logout(token)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:return run_test()
    except (EOFError,KeyboardInterrupt):
        print('\nPrueba interrumpida. No se reintentará ningún envío automáticamente.');return 2
    except Exception:
        # No traceback or arbitrary provider/configuration text with secrets.
        print('La prueba no pudo completarse. Conserva el PDF local y revisa RESULTADO.json si existe. No se reintenta automáticamente.')
        return 1


if __name__=='__main__':raise SystemExit(main())
