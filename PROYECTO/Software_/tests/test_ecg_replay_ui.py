"""Local replay integration with existing evaluations/analysis/PDF; fictitious UI data."""
from pathlib import Path
from unittest.mock import patch
import numpy as np
import pytest
from streamlit.testing.v1 import AppTest
import ecg_replay
from ecg_import import load_ecg_file
from workflow_runtime import runtime
from replay_ui import REPLAY_MODE,ANALYSIS_MODE

APP=Path(__file__).resolve().parents[1]/'app.py'


class Clock:
    now=0.
    def __call__(self):return self.now
    def add(self,seconds):self.now+=seconds


@pytest.fixture
def local(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    clock=Clock()
    monkeypatch.setattr(ecg_replay,'monotonic',clock)
    _,store,_=runtime()
    store.create_demo_account('replay','test-password-1234','Operador ficticio')
    token=store.login('replay','test-password-1234')
    eid=store.create(token,dict(first_name='Persona',last_name='Ficticia',age=30,email=''),True,True)
    def session():
        app=AppTest.from_file(str(APP),default_timeout=40)
        app.session_state['auth_token']=token
        app.session_state['evaluation_id']=eid
        app.session_state['route']='Análisis'
        app.run()
        from workflow_runtime import synthetic_ecg
        if app.file_uploader:
            app.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
        assert not app.exception
        return app
    return session,store,token,eid,clock


def press(app,label):
    next(b for b in app.button if b.label==label).click().run()
    assert not app.exception


def test_monitor_clock_controls_same_loader_and_full_pdf_bridge(local):
    session,store,token,eid,clock=local
    app=session()
    press(app,'Analizar registro completo')
    before=store.get(token,eid)['report']
    before_pdf=store.ensure_pdf(token,eid)
    app.segmented_control(key='work_mode').set_value(REPLAY_MODE).run()
    with patch('ecg_replay.load_ecg_file',wraps=load_ecg_file) as load:
        app.segmented_control(key='notch').set_value(0)
        press(app,'Cargar para reproducción')
        replay=app.session_state['ecg_replay']
        assert replay.cursor==0 and replay.state=='listo'
        assert len(app.get('plotly_chart'))==1
        app.button(key='replay_start').click().run()
        clock.add(.25);app.run()
        assert replay.cursor==250
        app.run()  # same clock: no repeated filtering, QRS or writes
        press(app,'Cargar para reproducción')
        assert replay.cursor==250 and app.session_state['ecg_replay'] is replay
        assert load.call_count==1
        app.button(key='replay_pause').click().run()
        clock.add(120);app.run()
        assert replay.cursor==250 and replay.state=='pausado'
        app.button(key='replay_resume').click().run()
        clock.add(.5);app.run()
        assert replay.cursor==750
        app.button(key='replay_stop').click().run()
        assert replay.state=='detenido' and replay.cursor==750
        assert any('exclusivamente a la parte' in w.value for w in app.warning)
        assert not any(b.key=='replay_analyze_full' for b in app.button)
        assert store.get(token,eid)['report']==before
        assert store.ensure_pdf(token,eid)==before_pdf
        app.button(key='replay_restart').click().run()
        assert replay.cursor==0 and replay.state=='listo' and np.isnan(replay.filtered).all()
        app.button(key='replay_start').click().run()
        clock.add(30);app.run()
        assert replay.state=='finalizado' and replay.cursor==30000
        assert load.call_count==1
    app.selectbox(key='qrs_method').select('xqrs').run()
    app.button(key='replay_analyze_full').click().run()
    assert not app.exception and app.session_state['work_mode']==ANALYSIS_MODE
    result=app.session_state['analysis']
    assert result.config.detector=='xqrs' and result.config.mains_hz==0
    assert result.acquisition['samples']==30000 and result.acquisition['analysis_scope']=='full_record'
    record=store.get(token,eid)
    assert record['report']['metrics']==result.metrics and record['report']['detector']=='XQRS'
    assert not record['has_pdf']  # existing invalidation path, not a stale replay PDF
    assert store.ensure_pdf(token,eid).startswith(b'%PDF')
    assert store.ensure_pdf(token,eid)!=before_pdf


def test_replay_isolation_navigation_and_evaluation_cleanup(local):
    session,store,token,eid,clock=local
    left,right=session(),session()
    for app in (left,right):
        app.segmented_control(key='work_mode').set_value(REPLAY_MODE).run()
        press(app,'Cargar para reproducción')
    a,b=left.session_state['ecg_replay'],right.session_state['ecg_replay']
    assert a is not b and a.raw is not b.raw
    left.button(key='replay_start').click().run()
    clock.add(1);left.run()
    assert a.cursor==1000 and b.cursor==0 and b.state=='listo'
    left.segmented_control(key='route').set_value('Resultados').run()
    assert not left.exception and a.state=='pausado'
    clock.add(30);a.advance()
    assert a.cursor==1000
    left.session_state['cleanup_request']=True
    left.run()
    assert not left.exception and 'ecg_replay' not in left.session_state
    assert 'ecg_replay' in right.session_state and b.cursor==0
    assert store.get(token,eid).get('report') is None


def test_replay_choice_hidden_in_protected_public_mode(local,monkeypatch):
    session,_,_,_,_=local
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    app=session()
    app.session_state['work_mode']=REPLAY_MODE  # no effect on permitted branch
    app.run()
    assert not app.exception
    assert not any(w.key=='work_mode' for w in app.segmented_control)
    assert not any(b.key in ('replay_start','replay_analyze_full') for b in app.button)
    # Existing public policy rejects local-account professional access before
    # analysis; its anonymous demonstration still processes only fiction.
    assert not app.exception and not app.get('file_uploader')
    assert not any(b.key=='public_demo_run' for b in app.button)
    assert not any(b.key=='replay_start' for b in app.button)
