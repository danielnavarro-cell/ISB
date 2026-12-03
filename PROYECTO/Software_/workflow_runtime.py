"""Server configuration, fictitious source, and temporary-state isolation."""
import os
import hashlib
from pathlib import Path
import numpy as np
from cryptography.fernet import Fernet
from evaluation_store import EvaluationStore
from mail_service import MockTransport, SMTPTransport, DisabledTransport,email_enabled

ROOT = Path(__file__).resolve().parent.parent


def public_demo_only(config=None):
    """Cloud bundle marker cannot be disabled by browser state or a secret."""
    if (Path(__file__).resolve().parent/'cloud_demo.flag').exists():
        return True
    value=os.getenv('IMPULSO_PUBLIC_DEMO_ONLY',(config or {}).get('public_demo_only',False))
    return value is True or str(value).lower() in ('true','1','yes')


def runtime(secrets_config=None, *, user_claims=None):
    config = secrets_config or {}
    mode = os.getenv("IMPULSO_MODE",config.get("mode","demo"))
    if mode not in ("demo","oidc"):
        raise ValueError("IMPULSO_MODE debe ser demo u oidc.")
    demo_only=public_demo_only(config)
    default = ROOT/".impulso_private"/("demo" if mode=="demo" else "oidc")
    if demo_only and mode=='oidc' and user_claims is not None:
        from web_research import research_directory
        key_id=hashlib.sha256(str(os.getenv('IMPULSO_DATA_KEY',config.get('data_key',''))).encode()).hexdigest()
        directory=research_directory(key_id)
    else:
        directory = Path(os.getenv("IMPULSO_PRIVATE_DIR",str(config.get("private_dir",default))))
    directory.mkdir(parents=True,exist_ok=True)
    key = os.getenv("IMPULSO_DATA_KEY",config.get("data_key", ""))
    if not key:
        if mode != "demo":
            raise ValueError("Configura IMPULSO_DATA_KEY en el servidor antes de habilitar OIDC.")
        key_file = directory/"development.key"
        try:
            fd = os.open(key_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd,"wb") as stream:
                stream.write(Fernet.generate_key())
        key = key_file.read_bytes().decode()
    if demo_only and mode=='oidc' and user_claims is not None:
        from web_research import ResearchEvaluationStore
        store=ResearchEvaluationStore(directory/'history.sqlite3',key.encode(),claims=user_claims,config=config)
    else:
        store = EvaluationStore(directory/"history.sqlite3",key.encode(),synthetic_only=demo_only)
    transport=mail_transport(config,mode=mode,demo_only=demo_only)
    return mode,store,transport


def mail_transport(config=None,*,mode="demo",demo_only=False):
    """Same transport factory for Streamlit and launcher; no connection/DB."""
    if not email_enabled():return DisabledTransport()
    config=config or {}
    mail = config.get("mail",{})
    mail_mode = os.getenv("IMPULSO_MAIL_MODE",mail.get("mode","mock"))
    if mail_mode=="mock":
        transport = MockTransport()
    else:
        options={name:os.getenv("IMPULSO_SMTP_"+name.upper(),mail.get(name,""))
                 for name in ("host","username","password","sender")}
        options['tls_mode']=os.getenv('IMPULSO_SMTP_TLS_MODE',mail.get('tls_mode','starttls'))
        options['port']=os.getenv('IMPULSO_SMTP_PORT',mail.get('port',465 if options['tls_mode']=='ssl' else 587))
        try:
            allowed=os.getenv('IMPULSO_SMTP_ALLOWED_RECIPIENTS',mail.get('allowed_recipients'))
            if isinstance(allowed,str):
                allowed=[address.strip() for address in allowed.split(',') if address.strip()]
            if allowed is not None and not isinstance(allowed,list):
                raise ValueError('La lista SMTP de destinatarios debe ser una lista o direcciones separadas por comas.')
            if mail_mode!='smtp' or (demo_only and mode!='oidc'):
                raise ValueError('SMTP no habilitado para esta configuración.')
            # Local password authentication stays intact. Explicit SMTP setup
            # may test delivery locally, restricted to authorized inboxes.
            if (mode=='demo' or demo_only) and not allowed:
                raise ValueError('Configura allowed_recipients o IMPULSO_SMTP_ALLOWED_RECIPIENTS para autorizar destinatarios de prueba.')
            options['allowed_recipients']=allowed
            options['fictitious_only']=mode=='demo' or demo_only or mail.get('test_only',False) is True
            transport = SMTPTransport(**options)
        except ValueError as exc:
            # Email configuration must not disable authenticated history/PDF.
            # Do not expose configuration values or try a network connection.
            transport = MockTransport()
            transport.configuration_error='Envío por correo no configurado. '+str(exc)+' Descargue el informe PDF.'
    return transport


def synthetic_ecg():
    """Deterministic teaching signal, not a simulated clinical diagnosis."""
    fs = 1000
    t = np.arange(30000)/fs
    signal = .02*np.sin(2*np.pi*.3*t)
    for beat in np.arange(.6,29.8,.8):
        signal += np.exp(-.5*((t-beat)/.015)**2)+.18*np.exp(-.5*((t-beat-.25)/.06)**2)
    return ("amplitud_sintetica\n"+"\n".join(f"{v:.6f}" for v in signal)).encode()


def clear_evaluation_state(state):
    """Call BEFORE widgets render. Preserve only the authenticated session token."""
    token = state.get("auth_token")
    for key in list(state):
        del state[key]
    if token:
        state["auth_token"] = token
    state["route"] = "Inicio"


if __name__=="__main__":
    import argparse
    import getpass
    parser = argparse.ArgumentParser(description="Crear una cuenta local de demostración (sin datos reales).")
    parser.add_argument("--create-demo-user",required=True)
    parser.add_argument("--display",default="Operador de demostración")
    parser.add_argument("--role",choices=["particular","profesional"],default="particular")
    args = parser.parse_args()
    mode,store,_transport = runtime()
    if mode!="demo":
        parser.error("Las cuentas locales solo están disponibles en modo demo.")
    password = getpass.getpass("Contraseña nueva (mínimo 12 caracteres): ")
    if password!=getpass.getpass("Repetir contraseña: "):
        parser.error("Las contraseñas no coinciden.")
    store.create_demo_account(args.create_demo_user,password,args.display,args.role)
    print("Cuenta creada. Inicia Streamlit y accede con ella. No hay contraseñas por defecto.")
