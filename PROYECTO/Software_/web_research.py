"""Server-side boundary for authorized, anonymous research on ephemeral hosting.

Never grants access from query parameters/session_state. Streamlit supplies the
current verified OIDC claims through a callback on every protected operation.
No patient identity, email, device identifier or acquisition date is accepted.
This is temporary encrypted storage, not a clinical records service.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Mapping
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import tempfile

from evaluation_store import EvaluationStore

FICTIONAL_PERSON = dict(first_name='Persona', last_name='Ficticia', age=30, email='')
RESEARCH_CONSENT = ('Confirmo que usaré exclusivamente datos ficticios o ECG de investigación '
                    'anonimizados, con autorización para procesarlos. No introduciré datos personales.')
_processing = ContextVar('impulso_authorized_research', default=None)


@lru_cache(maxsize=32)
def research_directory(key_fingerprint):
    """New isolated directory per server process, never the local private history."""
    return Path(tempfile.mkdtemp(prefix='impulso-research-'))


def professional_subject(claims, config):
    allowed = config.get('professional_emails', [])
    if not isinstance(allowed, (list, tuple)):
        raise PermissionError('professional_emails debe ser una lista del servidor.')
    if (claims.get('is_logged_in') is not True or claims.get('email_verified') is not True
            or str(claims.get('email', '')).strip().lower()
            not in {str(x).strip().lower() for x in allowed}):
        raise PermissionError('Identidad profesional no autorizada para investigación web.')
    issuer = claims.get('iss') or config.get('issuer', '')
    subject = claims.get('sub', '')
    if not isinstance(issuer, str) or not issuer or not isinstance(subject, str) or not subject:
        raise PermissionError('Falta identidad OIDC verificable del servidor.')
    return issuer, subject


def validate_anonymous_source(content):
    """Conservative header allowlist; never rewrites ECG values or their hash.

    An operator must additionally attest anonymization. This cannot establish
    anonymity of a physiological waveform or provenance from header syntax.
    """
    from ecg_import import inspect_ecg_file
    if not isinstance(content, bytes) or len(content) > 32 * 1024 * 1024:
        raise ValueError('Archivo de investigación inválido o superior a 32 MiB.')
    info = inspect_ecg_file(content)
    if info['format'] == 'OpenSignals':
        headers = info['headers']
        documents = [json.loads(h[1:].strip()) for h in headers if h[1:].strip().startswith('{')]
        if len(documents) != 1 or set(documents[0]) != {'ANON'}:
            raise ValueError('Anonimice localmente el identificador del dispositivo como ANON '
                             'y retire fechas/nombres del encabezado antes de subir el TXT.')
        for line in headers:
            if line[1:].strip().startswith('{'):
                continue
            if not (line.startswith('# OpenSignals') or line.strip() == '# EndOfHeader'):
                raise ValueError('Retire comentarios no técnicos del TXT de investigación.')
            if line.startswith('# OpenSignals') and not re.fullmatch(
                    r'# OpenSignals(?: Text File Format)?(?: v?\d+(?:\.\d+)*)?\s*', line):
                raise ValueError('El encabezado OpenSignals contiene información adicional no autorizada.')
        device = documents[0]['ANON']
        allowed = {'sampling rate', 'resolution', 'column', 'channels', 'sensor',
                   'convertedValues', 'device', 'digital IO', 'special', 'mode'}
        if not isinstance(device, dict) or set(device) - allowed:
            raise ValueError('Retire fechas, identificadores y metadatos no permitidos del encabezado.')
        # Reject free-text identifiers even if hidden inside a technical field.
        text = json.dumps(device, ensure_ascii=True)
        if re.search(r'[\w.+-]+@[\w.-]+|(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}', text):
            raise ValueError('El encabezado aún contiene identificadores; anonímicelo localmente.')
        for key in ('device', 'mode'):
            if key in device and device[key] not in ('bitalino', 'BITalino', 'BITALINO', 'live', 0, 1):
                raise ValueError('Metadato de dispositivo/modo no permitido en investigación web.')
        for key, pattern in [('column', r'(?:nSeq|I[1-4]|O[1-2]|A[1-6])'),
                             ('sensor', r'(?:ECG(?:BIT)?|RAW|EMG|EDA|EEG|ACC|LUX|BTN|None)')]:
            if key in device and (not isinstance(device[key], list) or any(
                    not isinstance(v, str) or not re.fullmatch(pattern, v) for v in device[key])):
                raise ValueError('Encabezado técnico no reconocido; retire los textos no necesarios.')
        for key in allowed - {'column', 'sensor', 'device', 'mode'}:
            if key in device:
                values = device[key] if isinstance(device[key], list) else [device[key]]
                if any(not isinstance(v, (int, float, bool)) for v in values):
                    raise ValueError('Solo se admiten valores numéricos en los metadatos de adquisición.')
    else:
        if info['headers']:
            raise ValueError('El CSV anónimo no admite comentarios ni metadatos personales.')
        first = content.decode('utf-8-sig').splitlines()[0].strip()
        try:
            float(first)
        except ValueError:
            if first not in ('ECG', 'ecg', 'amplitude', 'amplitud', 'amplitud_sintetica'):
                raise ValueError('Use una cabecera CSV neutra (ECG o amplitud), sin nombres.')
    return info


class ResearchEvaluationStore(EvaluationStore):
    """Same encrypted owner-scoped repository; tighter web-only permissions."""
    research_only = True

    def __init__(self, path, key, *, claims, config):
        self._claims = claims
        self._config = config
        super().__init__(path, key)
        # Retention of research content is limited, even while a server stays up.
        with self.db() as db:
            # ISO timestamps use T; normalize before SQLite comparison.
            old = "SELECT id FROM evaluations WHERE datetime(created) < datetime('now','-1 day')"
            db.execute('DELETE FROM verification WHERE evaluation IN (' + old + ')')
            db.execute('DELETE FROM events WHERE evaluation IN (' + old + ')')
            db.execute('DELETE FROM evaluations WHERE id IN (' + old + ')')
            db.execute('DELETE FROM sessions WHERE expires < strftime(\'%s\',\'now\')')

    def _subject(self):
        return professional_subject(self._claims(), self._config)

    def oidc_session(self, issuer, subject, display):
        if (issuer, subject) != self._subject():
            raise PermissionError('La identidad solicitada no corresponde a la sesión OIDC.')
        return super().oidc_session(issuer, subject, 'Operador autorizado')

    def _identity(self, db, token):
        issuer, subject = self._subject()
        identity = super()._identity(db, token)
        expected = 'oidc:' + hashlib.sha256((issuer + '\0' + subject).encode()).hexdigest()
        login = db.execute('SELECT login FROM users WHERE id=?', (identity['id'],)).fetchone()[0]
        if login != expected:
            raise PermissionError('La sesión interna pertenece a otra identidad OIDC.')
        return identity

    def create(self, token, person, consent, synthetic=False):
        self.identity(token)
        if person != FICTIONAL_PERSON:
            raise ValueError('En la web solo se registra la identidad administrativa ficticia.')
        eid = super().create(token, person, consent, synthetic)
        with self.db() as db:
            row = self._owned(db, token, eid)
            payload = self.unpack(row['payload'])
            payload.update(identity_fictitious=True, research_only=True,
                           storage='ephemeral_encrypted_max_24h')
            payload['consent'].update(text=RESEARCH_CONSENT,
                                      basis='investigación anónima autorizada por el operador')
            db.execute('UPDATE evaluations SET payload=? WHERE id=? AND owner=?',
                       (self.pack(payload), eid, row['owner']))
        return eid

    def validate_source(self, token, content):
        self.identity(token)
        return validate_anonymous_source(content)

    @contextmanager
    def processing_access(self, token):
        self.identity(token)
        marker = _processing.set((lambda: self.identity(token), self._config.get('bitalino_profiles')))
        try:
            yield
        finally:
            _processing.reset(marker)

    def save_analysis(self, token, eid, result, content):
        self.get(token, eid)  # authorize before parsing or materializing a report
        if result.config.source_kind == 'public_reference':
            from ecg_system import PUBLIC_REFERENCES, reference_sha
            if result.source_sha256 not in {reference_sha(r) for r in PUBLIC_REFERENCES}:
                raise ValueError('Referencia pública fuera del catálogo autorizado.')
        else:
            self.validate_source(token, content)
        return super().save_analysis(token, eid, result, content)


def authorized_processing():
    context = _processing.get()
    if context is None:
        return False
    context[0]()  # recheck the current server identity, never a browser boolean
    return True


def processing_profiles():
    if not authorized_processing():
        return None
    def plain(value):
        # Streamlit Secrets uses nested AttrDict/Mapping, unlike JSON files.
        if isinstance(value, Mapping):
            return {k: plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(v) for v in value]
        return value
    return plain(_processing.get()[1])
