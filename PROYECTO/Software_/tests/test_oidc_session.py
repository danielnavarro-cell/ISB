"""OIDC app transitions with native AppTest claims; no Google/token requests."""
from pathlib import Path
from unittest.mock import patch
import pytest
from cryptography.fernet import Fernet
from streamlit.testing.v1 import AppTest
from workflow_runtime import runtime

APP=Path(__file__).resolve().parents[1]/'app.py'


@pytest.fixture
def oidc(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_MODE','oidc')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_DATA_KEY',Fernet.generate_key().decode())
    app=AppTest.from_file(str(APP),default_timeout=30)
    app.secrets['impulso']={'professional_emails':['owner@example.com']}
    _,store,_=runtime(dict(app.secrets['impulso']),user_claims=lambda:dict(app.user))
    app.secrets['auth']={'client_id':'fixture-only','client_secret':'fixture-not-a-real-secret',
        'cookie_secret':'fixture-only-not-a-production-cookie-secret',
        'server_metadata_url':'https://accounts.google.com/.well-known/openid-configuration',
        'redirect_uri':'https://impulso-ecg-v2.streamlit.app/oauth2callback'}
    return app,store


def claims(app,*,email='owner@example.com',verified=True,logged_in=True):
    app.user.clear()
    app.user.update(is_logged_in=logged_in,email=email,email_verified=verified,
                    iss='https://accounts.google.com',sub='fixture-subject',name='Operador ficticio')


def test_return_from_callback_enters_professional_without_session_state(oidc):
    app,store=oidc;claims(app)
    with patch('streamlit.login') as login,patch('streamlit.logout') as logout:
        app.run()
        assert not app.exception and 'auth_token' in app.session_state
        token=app.session_state['auth_token'];owner=store.identity(token)['id']
        for _ in range(3):
            app.run()
            assert not app.exception and app.session_state['auth_token']==token
            assert store.identity(token)['id']==owner
            assert not any(b.key in ('oidc_login','login_submit') for b in app.button)
        login.assert_not_called();logout.assert_not_called()
        assert not app.button(key='new').disabled
        assert not app.get('file_uploader')


def test_callback_authenticated_identity_wins_over_stale_demo_route(oidc):
    app,store=oidc;claims(app)
    app.session_state['access_journey']='particular'
    app.session_state['public_demo_result']='stale'
    app.run()
    assert not app.exception and 'auth_token' in app.session_state
    assert 'public_demo_result' not in app.session_state
    assert not any(b.key=='public_demo_run' for b in app.button)


def test_cleanup_does_not_change_provider_login_or_owner(oidc):
    app,store=oidc;claims(app);app.run()
    token=app.session_state['auth_token'];owner=store.identity(token)['id']
    app.session_state['cleanup_request']=True
    app.run()
    assert not app.exception and app.user['is_logged_in'] is True
    assert store.identity(app.session_state['auth_token'])['id']==owner
    assert not any(b.key in ('oidc_login','login_submit') for b in app.button)


@pytest.mark.parametrize('email,verified',[
    ('other@example.com',True),('owner@example.com',False)])
def test_unauthorized_or_unverified_identity_is_still_denied(oidc,email,verified):
    app,_=oidc;claims(app,email=email,verified=verified)
    with patch('streamlit.login') as login:
        app.run()
        assert not app.exception and app.error
        assert 'auth_token' not in app.session_state
        assert not app.get('file_uploader')
        assert not any(b.key=='oidc_login' for b in app.button)
        login.assert_not_called()


def test_logged_out_user_never_reuses_previous_internal_token(oidc):
    app,store=oidc;claims(app);app.run()
    previous=app.session_state['auth_token']
    claims(app,logged_in=False)
    app.run()
    assert not app.exception and app.button(key='oidc_login')
    assert 'auth_token' not in app.session_state
    with pytest.raises(PermissionError):store.identity(previous)


def test_login_requires_explicit_click_and_does_not_loop_on_rerun(oidc):
    app,_=oidc;claims(app,logged_in=False)
    app.session_state['access_journey']='professional'
    with patch('streamlit.login') as login:
        app.run();app.run()
        login.assert_not_called()
        app.button(key='oidc_login').click().run()
        login.assert_called_once_with()
        app.run()
        assert login.call_count==1 and 'auth_token' not in app.session_state
