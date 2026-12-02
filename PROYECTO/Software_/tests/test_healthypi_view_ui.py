"""Headless UI acceptance; fictional local operator and isolated test database."""
from pathlib import Path
import time
import pytest
from streamlit.testing.v1 import AppTest
from workflow_runtime import runtime

APP=Path(__file__).resolve().parents[1]/'app.py'


@pytest.fixture
def local(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_ENABLE_HEALTHYPI','true')
    monkeypatch.setenv('IMPULSO_HP5_TEST_REPLAY','1')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    _,store,_=runtime()
    store.create_demo_account('view-test','test-password-1234','Operador ficticio')
    app=AppTest.from_file(str(APP),default_timeout=30)
    app.session_state['auth_token']=store.login('view-test','test-password-1234')
    app.session_state['route']='HealthyPi 5'
    app.run()
    assert not app.exception
    return app,store


def test_saved_capture_two_charts_no_vitals_and_navigation_preserves_history(local):
    app,store=local
    token=app.session_state['auth_token']
    before=store.history(token)
    assert not app.get('plotly_chart')
    app.button(key='hp5_load').click().run()
    controller=app.session_state['_hp5_controller']
    try:
        app.button(key='hp5_start').click().run()
        time.sleep(.1);app.run()
        assert not app.exception and [e.key for e in app.get('bidi_component')]==['impulso_appearance','hp5_ecg_canvas']
        assert next(e for e in app.get('bidi_component') if e.key=='hp5_ecg_canvas').proto.html_content.count('<canvas ')==2
        assert [m.label for m in app.metric]==['Muestras recibidas']
        assert controller.snapshot().total>0
        app.button(key='hp5_stop').click().run()
        assert not controller.running and not app.exception
        assert [e.key for e in app.get('bidi_component')]==['impulso_appearance','hp5_ecg_canvas']
        assert store.history(token)==before
        app.segmented_control(key='route').set_value('Inicio').run()
        assert not app.exception and not controller.running
        assert app.button(key='new')
    finally:controller.stop()


def test_no_receiver_created_on_rerun_and_switch_is_disabled_while_active(local):
    app,_=local
    app.button(key='hp5_load').click().run()
    controller=app.session_state['_hp5_controller'];thread=controller._thread
    try:
        app.run();app.run()
        assert app.session_state['_hp5_controller'] is controller
        assert controller._thread is thread
        assert app.segmented_control(key='hp5_source').disabled
        app.segmented_control(key='route').set_value('Inicio').run()
        assert not controller.running
    finally:controller.stop()


def test_public_demo_has_no_hardware_view(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path/'must_not_exist'))
    app=AppTest.from_file(str(APP),default_timeout=30).run()
    assert app.button(key='enter_particular')
    app.button(key='enter_particular').click().run()
    app.button(key='public_demo_run').click().run()
    assert not app.exception and not app.get('selectbox')
    assert not any(b.key in ('hp5_connect','hp5_load') for b in app.button)
    assert not (tmp_path/'must_not_exist').exists()


def test_other_operator_session_has_distinct_source_and_empty_buffer(local):
    app,store=local
    app.button(key='hp5_load').click().run()
    controller=app.session_state['_hp5_controller']
    try:
        app.button(key='hp5_start').click().run()
        time.sleep(.1);app.run()
        store.create_demo_account('other-view','test-password-5678','Otro operador ficticio')
        other=AppTest.from_file(str(APP),default_timeout=30)
        other.session_state['auth_token']=store.login('other-view','test-password-5678')
        other.session_state['route']='HealthyPi 5'
        other.run()
        assert not other.exception
        assert other.session_state['_hp5_controller'] is not controller
        assert other.session_state['_hp5_controller'].snapshot().total==0
        assert app.session_state['_hp5_display_source'][1]!=other.session_state['_hp5_display_source'][1]
    finally:controller.stop()


def test_receiving_samples_does_not_start_display_implicitly(local):
    import json
    import numpy as np
    app,_=local
    controller=app.session_state['_hp5_controller']
    controller.buffer.push(np.arange(100,dtype=np.int32))
    app.run()
    assert json.loads(next(e for e in app.get('bidi_component') if e.key=='hp5_ecg_canvas').proto.json)['rows']==[]
    controller.start_display();app.run()
    assert len(json.loads(next(e for e in app.get('bidi_component') if e.key=='hp5_ecg_canvas').proto.json)['rows'])==100


def test_professional_default_is_usb_without_replay_selector(local,monkeypatch):
    app,_=local
    monkeypatch.delenv('IMPULSO_HP5_TEST_REPLAY')
    app.run()
    assert not app.exception
    assert not any(b.key=='hp5_load' for b in app.button)
    assert not any(w.key=='hp5_source' for w in app.segmented_control)
    assert app.button(key='hp5_connect')
