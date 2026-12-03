"""Public demo versus authenticated research. All identities/signals fictitious."""
from pathlib import Path
from dataclasses import asdict
import hashlib
import json
import pytest
from cryptography.fernet import Fernet
from streamlit.testing.v1 import AppTest
from web_research import (ResearchEvaluationStore, FICTIONAL_PERSON,
                          validate_anonymous_source, authorized_processing)

APP = Path(__file__).resolve().parents[1] / 'app.py'


def test_authorized_web_registration_and_upload(tmp_path, monkeypatch):
    monkeypatch.setenv('IMPULSO_MODE', 'oidc')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY', 'true')
    monkeypatch.setenv('IMPULSO_DATA_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR', str(tmp_path / 'not-the-web-history'))
    app = AppTest.from_file(str(APP), default_timeout=30)
    app.secrets['impulso'] = {'professional_emails': ['owner@example.com']}
    app.user.update(is_logged_in=True, email='owner@example.com', email_verified=True,
                    iss='https://accounts.google.com', sub='fictional-subject')
    app.run()
    assert not app.exception
    assert app.button(key='new').label == 'Nueva evaluación'
    assert not app.button(key='new').disabled
    app.button(key='new').click().run()
    assert not app.exception
    assert not app.text_input  # no personal data form on ephemeral hosting
    app.checkbox(key='person_consent').check()
    app.button(key='register_submit').click().run()
    assert not app.exception
    assert app.file_uploader
    assert not any('HealthyPi' in str(x.value) for x in app.segmented_control)


def anonymous_txt():
    from test_bitalino_xgboost import synthetic_opensignals
    content, raw = synthetic_opensignals()
    lines = content.decode().splitlines()
    device = next(iter(json.loads(lines[1][1:]).values()))
    device['device'] = 'bitalino'
    lines[1] = '# ' + json.dumps({'ANON': device})
    return ('\n'.join(lines) + '\n').encode(), raw


@pytest.fixture
def secured(tmp_path):
    claims = dict(is_logged_in=True, email='owner@example.com', email_verified=True,
                  iss='https://accounts.google.com', sub='owner-fixture')
    config = {'professional_emails': ['owner@example.com', 'other@example.com']}
    store = ResearchEvaluationStore(tmp_path/'research.sqlite3', Fernet.generate_key(),
                                    claims=lambda: claims, config=config)
    token = store.oidc_session(claims['iss'], claims['sub'], 'discarded display')
    return store, token, claims, config


def test_server_forces_fictional_registration_and_records_research_basis(secured):
    store, token, _, _ = secured
    with pytest.raises(ValueError, match='ficticia'):
        store.create(token, dict(FICTIONAL_PERSON, first_name='Real person'), True)
    with pytest.raises(ValueError, match='autorización'):
        store.create(token, FICTIONAL_PERSON, False)
    eid = store.create(token, FICTIONAL_PERSON, True)
    row = store.get(token, eid)
    assert row['identity_fictitious'] and row['research_only']
    assert 'anonimizados' in row['consent']['text']
    assert row['storage'] == 'ephemeral_encrypted_max_24h'


@pytest.mark.parametrize('operation', ['get', 'history', 'source_bytes', 'ensure_pdf',
                                      'finalize', 'save_analysis', 'create', 'processing'])
def test_each_sensitive_operation_rechecks_authorization(secured, operation):
    store, token, claims, config = secured
    eid = store.create(token, FICTIONAL_PERSON, True)
    config['professional_emails'] = []  # revoked while token still exists
    actions = {
        'get': lambda: store.get(token, eid), 'history': lambda: store.history(token),
        'source_bytes': lambda: store.source_bytes(token, eid),
        'ensure_pdf': lambda: store.ensure_pdf(token, eid),
        'finalize': lambda: store.finalize(token, eid),
        'save_analysis': lambda: store.save_analysis(token, eid, None, b'not parsed'),
        'create': lambda: store.create(token, FICTIONAL_PERSON, True),
        'processing': lambda: store.processing_access(token).__enter__(),
    }
    with pytest.raises(PermissionError): actions[operation]()


def test_owners_and_tokens_remain_bound_to_current_oidc_identity(secured):
    store, owner_token, claims, _ = secured
    eid = store.create(owner_token, FICTIONAL_PERSON, True)
    claims.update(email='other@example.com', sub='other-fixture')
    with pytest.raises(PermissionError): store.get(owner_token, eid)
    other = store.oidc_session(claims['iss'], claims['sub'], 'Other')
    for action in [lambda: store.get(other, eid), lambda: store.ensure_pdf(other, eid),
                   lambda: store.source_bytes(other, eid), lambda: store.finalize(other, eid)]:
        with pytest.raises(PermissionError): action()
    assert store.history(other) == []
    claims['is_logged_in'] = False
    with pytest.raises(PermissionError): store.history(other)


@pytest.mark.parametrize('defect', ['identifier', 'date', 'name', 'comment', 'csv_name'])
def test_personal_metadata_is_rejected_before_processing(defect):
    content, _ = anonymous_txt()
    if defect == 'identifier': content = content.replace(b'"ANON"', b'"AA:BB:CC:DD:EE:FF"')
    if defect in ('date', 'name'):
        content = content.replace(b'"device":', ('"%s": "private", "device":' % defect).encode())
    if defect == 'comment': content = content.replace(b'# EndOfHeader', b'# patient private\n# EndOfHeader')
    if defect == 'csv_name': content = b'Patient Fullname\n' + b'1\n'*6000
    with pytest.raises(ValueError): validate_anonymous_source(content)


def test_anonymous_source_retains_exact_samples_and_sha(secured):
    import numpy as np
    from ecg_import import load_ecg_file
    store, token, _, _ = secured
    content, expected = anonymous_txt()
    before = hashlib.sha256(content).hexdigest()
    info = store.validate_source(token, content)
    raw, fs, _ = load_ecg_file(content, full_record=True)
    assert info['unit'] == 'ADC' and fs == 1000
    np.testing.assert_array_equal(raw, expected)
    assert hashlib.sha256(content).hexdigest() == before


def test_model_permission_is_scoped_to_authorized_processing_not_global(secured, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from bitalino_integration import local_research_enabled, acquisition_profile
    from test_bitalino_xgboost import profile
    store, token, _, config = secured
    content, _ = anonymous_txt()
    sha = hashlib.sha256(content).hexdigest()
    config['bitalino_profiles'] = {'schema_version': 1, 'records': {sha: asdict(profile())}}
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY', 'true')
    monkeypatch.setenv('IMPULSO_HEALTHYPI_ENABLED', 'true')
    assert not local_research_enabled() and not authorized_processing()
    with store.processing_access(token):
        from app_features import healthypi_enabled
        assert not healthypi_enabled({'healthypi_enabled':True})
        assert local_research_enabled()
        assert acquisition_profile(sha).source_origin == 'synthetic_fixture'
        with ThreadPoolExecutor(1) as pool:
            assert not pool.submit(authorized_processing).result()
        with pytest.raises(ValueError, match='huella'): acquisition_profile('0'*64)
    assert not local_research_enabled() and not authorized_processing()


def test_nested_secret_mappings_are_supported_without_relaxing_profile_validation(secured, monkeypatch):
    from types import MappingProxyType
    from bitalino_integration import acquisition_profile, research_revision
    from test_bitalino_xgboost import profile
    store, token, _, config = secured
    content, _ = anonymous_txt()
    sha = hashlib.sha256(content).hexdigest()
    config['bitalino_profiles'] = MappingProxyType({'schema_version':1,
        'records':MappingProxyType({sha:MappingProxyType(asdict(profile()))})})
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY', 'true')
    with store.processing_access(token):
        assert acquisition_profile(sha).sensor_confirmed
        assert len(research_revision()) == 64
    config.pop('bitalino_profiles')
    with store.processing_access(token):
        with pytest.raises(ValueError, match='Secrets'): acquisition_profile(sha)


def test_expired_research_history_is_purged_on_repository_access(secured):
    store, token, claims, config = secured
    eid = store.create(token, FICTIONAL_PERSON, True)
    with store.db() as db:
        db.execute("UPDATE evaluations SET created=datetime('now','-2 days') WHERE id=?", (eid,))
    reopened = ResearchEvaluationStore(store.path, store.key, claims=lambda:claims, config=config)
    assert reopened.history(token) == []
    with pytest.raises(PermissionError): reopened.get(token, eid)


def test_web_runtime_never_opens_local_private_history(tmp_path, monkeypatch):
    from workflow_runtime import runtime
    claims = dict(is_logged_in=True, email='owner@example.com', email_verified=True,
                  iss='https://accounts.google.com', sub='runtime-fixture')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY', 'true')
    monkeypatch.setenv('IMPULSO_MODE', 'oidc')
    monkeypatch.setenv('IMPULSO_DATA_KEY', Fernet.generate_key().decode())
    private = tmp_path/'must-not-open'
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR', str(private))
    _, store, transport = runtime({'professional_emails':['owner@example.com']}, user_claims=lambda:claims)
    assert store.research_only and not store.synthetic_only
    assert not private.exists() and not store.path.is_relative_to(private)
    from mail_service import DisabledTransport
    assert isinstance(transport, DisabledTransport)

