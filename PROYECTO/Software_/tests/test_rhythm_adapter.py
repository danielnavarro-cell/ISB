"""Future boundary simulated with explicit fictitious per-beat metadata only."""
from types import SimpleNamespace
import numpy as np
import pytest
from rhythm_adapter import analyze_result_patterns, label_binding, r_peaks_fingerprint, UNAVAILABLE_MESSAGE


def result():
    return SimpleNamespace(peaks=np.arange(6,dtype=int)*100,fs=100,
                           acquisition=dict(samples=700,start_s=0,file_duration_s=7),
                           source_sha256='fictitious-test-source-not-a-patient',
                           aami_labels=None,aami_provenance=None,
                           rr_table=SimpleNamespace(regla_rr=['Normal','Anomalo']*3))


def verified_fixture():
    r=result()
    r.aami_labels=tuple('NVNVNV')
    r.aami_provenance=dict(kind='manual_annotation',source='fictitious_test_fixture',validated=True,
                           label_schema='AAMI',**label_binding(r))
    return r


def test_current_pipeline_unavailable_never_uses_rr_labels():
    r=result()
    analysis=analyze_result_patterns(r)
    assert not analysis.available and analysis.message==UNAVAILABLE_MESSAGE and analysis.events==()
    assert r.aami_labels is None and r.aami_provenance is None


def test_opt_in_adapter_aligned_fixture_is_read_only():
    r=verified_fixture()
    original=r.peaks.copy();labels=r.aami_labels;metadata=r.aami_provenance.copy()
    analysis=analyze_result_patterns(r)
    assert analysis.available and len(analysis.events)==1
    assert analysis.events[0].start_time_s==0 and analysis.events[0].end_time_s==5
    assert analysis.events[0].source['kind']=='manual_annotation'
    np.testing.assert_array_equal(r.peaks,original)
    assert r.aami_labels==labels and r.aami_provenance==metadata
    assert 'rhythm_events' not in vars(r)


@pytest.mark.parametrize('changes',[
    {'kind':'synthetic'},{'kind':'rr_rule'},{'validated':False},{'label_schema':'RR'},
    {'signal_sha256':'different-file'},{'r_peaks_sha256':'different-peaks'},
    {'sampling_rate_hz':360},{'start_sample':100},{'start_sample':False},
])
def test_unvalidated_synthetic_or_stale_input_is_unavailable(changes):
    r=verified_fixture();r.aami_provenance.update(changes)
    a=analyze_result_patterns(r)
    assert not a.available and not a.events and a.message==UNAVAILABLE_MESSAGE and a.reason


def test_misaligned_labels_missing_metadata_or_bad_quality_are_not_scored():
    r=verified_fixture();r.aami_labels=tuple('NVNVN')
    assert not analyze_result_patterns(r).available
    r=verified_fixture();r.aami_labels=tuple('NVXNVN')
    assert not analyze_result_patterns(r).available
    r=verified_fixture();r.aami_provenance.pop('r_peaks_sha256')
    assert not analyze_result_patterns(r).available
    r=verified_fixture()
    assert not analyze_result_patterns(r,valid_mask=[1]*6).available
    quality=np.ones(6,dtype=bool);quality[3]=False
    a=analyze_result_patterns(r,valid_mask=quality)
    assert a.available and a.events==()  # valid input, no qualifying complete pattern


def test_model_source_version_required_but_no_model_loaded():
    r=verified_fixture();r.aami_provenance['kind']='model_prediction'
    assert not analyze_result_patterns(r).available
    r.aami_provenance['version']='fictitious-producer-v1'
    assert analyze_result_patterns(r).available


def test_historical_segment_times_use_original_sample_origin():
    r=verified_fixture()
    r.acquisition.update(start_s=5,file_duration_s=20)
    r.aami_provenance.update(label_binding(r))
    event=analyze_result_patterns(r).events[0]
    assert event.start_time_s==5 and event.end_time_s==10
    r.acquisition['start_s']=6
    assert not analyze_result_patterns(r).available


def test_canonical_fingerprint_checks_order_and_ignores_endian_storage():
    assert r_peaks_fingerprint(np.array([1,2],dtype='<i8'))==r_peaks_fingerprint(np.array([1,2],dtype='>i8'))
    assert r_peaks_fingerprint([1,2])!=r_peaks_fingerprint([1,3])
    with pytest.raises(ValueError):r_peaks_fingerprint([2,1])


def test_demo_uses_synthetic_labels_only_and_builds_offline_html():
    from demo_rhythm_patterns import build_cases, build_demo_html, DEMO_TITLE
    from rhythm_patterns import PatternConfig
    cases=build_cases()
    assert len(cases)==8
    assert all(case['provenance']['kind']=='synthetic' and not case['provenance']['validated'] for case in cases)
    assert all(event['source']['kind']=='synthetic' for case in cases for event in case['events'])
    assert [len(case['events']) for case in cases]==[0,1,1,1,1,4,2,1]
    html=build_demo_html(cases,PatternConfig())
    assert DEMO_TITLE in html and html.count('<svg ')==8
    assert '<script' not in html and 'src="http' not in html
    assert len(build_cases(selected='pareja'))==1


def test_app_message_and_rr_report_remain_unclassified(tmp_path,monkeypatch):
    from pathlib import Path
    from streamlit.testing.v1 import AppTest
    from workflow_runtime import runtime
    monkeypatch.setenv('IMPULSO_MODE','demo')
    monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path))
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    _,store,_=runtime()
    store.create_demo_account('patterns','test-password-1234','Operador ficticio')
    token=store.login('patterns','test-password-1234')
    eid=store.create(token,dict(first_name='Persona',last_name='Ficticia',age=30,email=''),True,True)
    app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'app.py'),default_timeout=40)
    app.session_state['auth_token']=token
    app.session_state['evaluation_id']=eid
    app.session_state['route']='Análisis'
    app.run()
    from workflow_runtime import synthetic_ecg
    app.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    before=store.get(token,eid)['report']
    app.segmented_control(key='section').set_value('Clasificación y ritmo').run()
    assert not app.exception
    # One actionable classification reason replaces duplicate unavailable banners.
    assert any(info.value==before['classification']['reason'] for info in app.info)
    assert not any(info.value==UNAVAILABLE_MESSAGE for info in app.info)
    assert app.session_state['analysis'].aami_labels is None
    assert before==store.get(token,eid)['report']
    assert before['aami_status']=='no_disponible' and 'rhythm_events' not in before
