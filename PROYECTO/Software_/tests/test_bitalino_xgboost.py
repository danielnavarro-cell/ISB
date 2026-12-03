"""Local research adapter; nominal fixture parameters are not sensor evidence."""
import hashlib
import numpy as np
import pytest

from bitalino_integration import AcquisitionProfile, adapt_for_model


def profile():
    return AcquisitionProfile(sensor_reference='ECG 011020',revision='B',vcc=3.3,
        sensor_confirmed=True,vcc_confirmed=True,lead='II',
        electrode_placement='IN+ LL; IN- RA; REF LA (synthetic test only)',
        polarity='native',evidence='Synthetic unit-test profile, not a physical acquisition',source_origin='synthetic_fixture')


def test_nominal_transfer_reuses_p1_and_preserves_input():
    x=np.tile([0,256,512,768,1023],1000);before=x.copy()
    out=adapt_for_model(x,1000,'ADC',profile(),adc_bits=10,channel='A2')
    np.testing.assert_array_equal(x,before)
    np.testing.assert_allclose(out.nominal_mv,(x/1024-.5)*3.3/1100*1000)
    assert out.mv_360.shape==(1800,) and np.isfinite(out.mv_360).all()
    assert not out.provenance['experimental_calibration']


def test_unconfirmed_sensor_cannot_convert():
    from dataclasses import replace
    with pytest.raises(ValueError,match='sensor'):
        adapt_for_model(np.full(6000,512),1000,'ADC',replace(profile(),sensor_confirmed=False),adc_bits=10,channel='A2')


def test_no_double_conversion():
    with pytest.raises(ValueError,match='ADC'):
        adapt_for_model(np.ones(6000),1000,'mV',profile(),adc_bits=10,channel='A2')


def test_declared_polarity_is_applied_once():
    from dataclasses import replace
    x=np.full(6000,768)
    a=adapt_for_model(x,1000,'ADC',profile(),adc_bits=10,channel='A2')
    b=adapt_for_model(x,1000,'ADC',replace(profile(),polarity='reversed'),adc_bits=10,channel='A2')
    np.testing.assert_array_equal(a.nominal_mv,-b.nominal_mv)
    np.testing.assert_allclose(a.mv_360,-b.mv_360,rtol=0,atol=0)


def test_polyphase_time_mapping_is_bounded():
    x=np.full(10000,512)
    out=adapt_for_model(x,1000,'ADC',profile(),adc_bits=10,channel='A2')
    indices=np.array([0,1,180,719,3599])
    original,error_ms=out.original_indices(indices)
    np.testing.assert_array_equal(original,np.floor(indices*25/9+.5).astype(int))
    assert np.max(np.abs(error_ms))<=.5
    assert len(out.mv_360)/360==len(x)/1000


@pytest.mark.parametrize('changes',[dict(revision='unknown'),dict(vcc=5),dict(vcc_confirmed=False),
    dict(lead='MLII'),dict(electrode_placement=''),dict(polarity='unknown'),dict(evidence='')])
def test_profile_fields_fail_closed(changes):
    from dataclasses import replace
    with pytest.raises(ValueError):replace(profile(),**changes).validate()


@pytest.mark.parametrize('fs,bits,channel',[(128,10,'A2'),(360,10,'A2'),(1000,6,'A2'),(1000,10,'A1')])
def test_acquisition_contract_is_not_forced(fs,bits,channel):
    with pytest.raises(ValueError):adapt_for_model(np.ones(6000),fs,'ADC',profile(),adc_bits=bits,channel=channel)


@pytest.mark.parametrize('defect',['nan','inf','negative','overflow','fraction','complex'])
def test_bad_adc_is_rejected(defect):
    x=np.full(6000,512.)
    if defect=='nan':x[0]=np.nan
    if defect=='inf':x[0]=np.inf
    if defect=='negative':x[0]=-1
    if defect=='overflow':x[0]=1024
    if defect=='fraction':x[0]=512.5
    if defect=='complex':x=x.astype(complex)
    with pytest.raises(ValueError):adapt_for_model(x,1000,'ADC',profile(),adc_bits=10,channel='A2')


def test_polyphase_gain_alias_rejection_and_boundary_duration():
    ratios=[]
    for frequency in (10,220):
        t=np.arange(20000)/1000
        adc=np.rint(512+100*np.sin(2*np.pi*frequency*t))
        out=adapt_for_model(adc,1000,'ADC',profile(),adc_bits=10,channel='A2')
        ratios.append(np.std(out.mv_360[360:-360])/np.std(out.nominal_mv[1000:-1000]))
    assert ratios[0]==pytest.approx(1,abs=.005)
    assert ratios[1]<.02  # Synthetic 220 Hz input tests digital antialias, not BITalino bandwidth.
    for n in (5000,5001,5017):
        out=adapt_for_model(np.full(n,768),1000,'ADC',profile(),adc_bits=10,channel='A2')
        np.testing.assert_allclose(out.mv_360,.75,atol=.002)
        assert 0<=out.provenance['duration_difference_s']<1/360


def synthetic_opensignals(seconds=15):
    import json
    t=np.arange(seconds*1000)/1000
    adc=np.rint(512+4*np.sin(2*np.pi*.7*t)+sum(
        110*np.exp(-.5*((t-p)/.015)**2)+20*np.exp(-.5*((t-p-.25)/.06)**2)
        for p in np.arange(.6,seconds-.4,.8))).astype(int)
    device=dict(device='bitalino_rev',channels=[2],sensor=['ECGBIT'],resolution=[4,1,1,1,1,10],
                column=['nSeq','I1','I2','O1','O2','A2'],convertedValues=0)
    device['sampling rate']=1000
    content=('# OpenSignals Text File Format\n# '+json.dumps({'synthetic_fixture':device})+
        '\n# EndOfHeader\n'+'\n'.join(f'{i%16}\t0\t0\t0\t0\t{v}' for i,v in enumerate(adc))+'\n').encode()
    return content,adc


@pytest.fixture
def local_profile(monkeypatch,tmp_path):
    import json
    from dataclasses import asdict
    content,adc=synthetic_opensignals()
    sha=hashlib.sha256(content).hexdigest()
    path=tmp_path/'synthetic_profiles.json'
    path.write_text(json.dumps({'schema_version':1,'records':{sha:asdict(profile())}}),encoding='utf-8')
    monkeypatch.setenv('IMPULSO_BITALINO_RESEARCH','true')
    monkeypatch.setenv('IMPULSO_BITALINO_PROFILES',str(path))
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    monkeypatch.delenv('STREAMLIT_SHARING_MODE',raising=False)
    return content,adc


@pytest.fixture(scope='module')
def service(tmp_path_factory):
    from xgboost_integration import XGBoostService
    return XGBoostService(output_dir=tmp_path_factory.mktemp('bitalino_synthetic_xgb'))


def test_real_extractor_and_worker_on_synthetic_profile_only(local_profile,service):
    from p4_pipeline import analyze_file,AnalysisConfig,report_dict
    from bitalino_integration import classify_adapted
    from xgboost_integration import FEATURE_NAMES,model_representation
    content,adc=local_profile
    result=analyze_file(content,AnalysisConfig())
    raw=result.raw.copy();peaks=result.peaks.copy();metrics=result.metrics.copy()
    info,adapted,prepared=classify_adapted(result,profile(),service=service)
    assert prepared.features.shape==(len(prepared.r_samples),29)
    assert tuple(prepared.features.columns)==FEATURE_NAMES
    expected=service.extractor.extract_beat_features(service.filters.preprocess_ecg(adapted.mv_360,360),prepared.r_samples,360)
    np.testing.assert_allclose(expected,prepared.features,rtol=0,atol=0,equal_nan=True)
    finite=np.isfinite(expected).all(axis=1)
    assert model_representation(expected.loc[finite]).dtype==np.float32
    np.testing.assert_array_equal(result.raw,raw)
    np.testing.assert_array_equal(result.peaks,peaks)
    assert result.metrics==metrics and info['classified']>0
    assert info['model']['sha256'].startswith('7eae5275') and not info['clinical_validation']
    assert sum(info['class_counts'].values())==info['classified']
    assert info['patterns']['available'] and not info['patterns']['validated']
    rows=info['beats']
    assert all(abs(row['mapping_error_ms'])<=.5 for row in rows)
    np.testing.assert_allclose([r['rr_previous_ms'] for r in rows[1:]],np.diff(prepared.r_samples)/360*1000)
    assert all(not r['predicted_class'] for r in rows if not r['classified'])
    result.classification_info=info
    assert report_dict(result)['rhythm_patterns_status']=='secuencias_experimentales_de_predicciones'


def test_local_gate_profile_binding_and_cloud_prevent_inference(local_profile,monkeypatch):
    from unittest.mock import patch
    from ecg_system import analyze_uploaded_ecg
    from p4_pipeline import AnalysisConfig
    from bitalino_integration import research_revision
    revision=research_revision()
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    with patch('bitalino_integration.XGBoostService',side_effect=AssertionError('No model in Cloud')):
        result=analyze_uploaded_ecg(local_profile[0],AnalysisConfig())
    assert not result.classification_info['available'] and 'deshabilitada' in result.classification_info['reason']
    assert research_revision()!=revision and result.metrics['n_peaks']>0
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    other,_=synthetic_opensignals(16)
    with patch('bitalino_integration.XGBoostService',side_effect=AssertionError('No model for wrong file')):
        result=analyze_uploaded_ecg(other,AnalysisConfig())
    assert not result.classification_info['available'] and 'huella' in result.classification_info['reason']


def test_model_failure_keeps_ecg_and_one_reason(local_profile):
    from unittest.mock import patch
    from ecg_system import analyze_uploaded_ecg
    from p4_pipeline import AnalysisConfig
    with patch('bitalino_integration.XGBoostService',side_effect=RuntimeError('worker unavailable')):
        result=analyze_uploaded_ecg(local_profile[0],AnalysisConfig())
    assert result.metrics['n_peaks']>0 and not result.classification_info['available']
    assert result.classification_info['reason']=='worker unavailable'


def test_original_quality_excludes_context_without_deleting_peaks(local_profile,service):
    from ecg_quality import assess_quality
    from p4_pipeline import analyze_file,AnalysisConfig
    from bitalino_integration import classify_adapted
    result=analyze_file(local_profile[0],AnalysisConfig())
    controlled=result.raw.copy();controlled[5000:10000]=512
    result.quality=assess_quality(controlled,1000,'ADC')
    info,adapted,prepared=classify_adapted(result,profile(),service=service)
    assert len(info['beats'])==len(prepared.r_samples) and not info['available']
    assert info['classified']==0 and info['excluded']==len(prepared.r_samples)
    assert not info['patterns']['available']
    assert all(not r['predicted_class'] for r in info['beats'])
    from p4_pipeline import report_dict
    from p4_charts import plot_snapshot
    from pdf_report import build_pdf
    from pypdf import PdfReader
    from io import BytesIO
    result.classification_info=info
    evaluation=dict(evaluation_id='synthetic_quality_test',synthetic=True,
        person=dict(first_name='Prueba',last_name='Sintética',age=30),
        operator=dict(display='Operador ficticio'),created='2026-12-01T12:00:00-05:00',
        report=report_dict(result),plot=plot_snapshot(result,0,10))
    text=''.join(page.extract_text() for page in PdfReader(BytesIO(build_pdf(evaluation))).pages)
    assert '360 Hz' in text and 'Adaptación nominal realizada' in text and 'XGBoost no ejecutado' in text


def test_bad_profile_document_preserves_ecg(local_profile,monkeypatch,tmp_path):
    from ecg_system import analyze_uploaded_ecg
    from p4_pipeline import AnalysisConfig
    path=tmp_path/'bad.json';path.write_text('[]',encoding='utf-8')
    monkeypatch.setenv('IMPULSO_BITALINO_PROFILES',str(path))
    result=analyze_uploaded_ecg(local_profile[0],AnalysisConfig())
    assert result.metrics['n_peaks']>0 and not result.classification_info['available']
    assert 'estructura' in result.classification_info['reason']


def test_excluded_labels_are_pattern_barriers_and_never_n():
    from rhythm_adapter import experimental_pattern_summary
    sequence=['N','V','N','V','','V','N','V','N','V','N','V']
    rows=[dict(r_sample_original=1000+i*800,predicted_class=label,classified=bool(label),
               quality_valid=bool(label),features_finite=True) for i,label in enumerate(sequence)]
    info=dict(available=True,beats=rows,model=dict(id='synthetic-test',runtime_version='fixture',sha256='0'*64))
    patterns=experimental_pattern_summary(info,1000,15000)
    assert not patterns['validated'] and len(patterns['events'])==1
    assert patterns['events'][0]['start_beat']==6
    assert patterns['events'][0]['source']['validated'] is False
    rows[0]['predicted_class']='unknown'
    with pytest.raises(ValueError):experimental_pattern_summary(info,1000,15000)


def test_ui_upload_history_pdf_and_isolation(local,local_profile,monkeypatch):
    from test_professional_ui import login
    from pypdf import PdfReader
    from io import BytesIO
    from p4_pipeline import matches_stored_analysis
    app=login();app.button(key='new').click().run()
    app.text_input(key='person_first').set_value('Persona')
    app.text_input(key='person_last').set_value('Ficticia')
    app.checkbox(key='person_consent').check();app.button(key='register_submit').click().run()
    app.file_uploader[0].upload('SINTETICO_PERFIL_PRUEBA.txt',local_profile[0]).run()
    next(b for b in app.button if b.label=='Analizar registro completo').click().run(timeout=60)
    assert not app.exception
    result=app.session_state['analysis'];assert result.classification_info['available']
    assert not any('revisión del sensor pendiente' in w for w in result.warnings)
    assert any('respuesta del ejemplar sin medir' in w for w in result.warnings)
    eid=app.session_state['evaluation_id'];token=app.session_state['auth_token']
    record=local.get(token,eid)
    assert matches_stored_analysis(result,record['report'])
    app.segmented_control(key='section').set_value('Clasificación y ritmo').run()
    assert not app.exception and any('Patrones candidatos de ritmo' in h.value for h in app.subheader)
    cards={m.label:m.value for m in app.metric}
    assert all(cards[name]=='0' for name in ('Bigeminismo','Trigeminismo','Parejas','Rachas'))
    assert not any('no disponible' in v.value.lower() for v in app.info)
    pdf=local.ensure_pdf(token,eid);reader=PdfReader(BytesIO(pdf));text=''.join(p.extract_text() for p in reader.pages)
    assert 'ADC' in text and 'nominal' in text and '360 Hz' in text and 'Secuencias de ritmo candidatas' in text
    assert 'HealthyPi' not in text
    # Acquisition provenance and the final disclaimer stay in the two-page
    # report; no third page containing only the closing warning.
    assert len(reader.pages)==2
    # Subsequent unrelated upload cannot inherit the previous predictions.
    monkeypatch.delenv('IMPULSO_BITALINO_PROFILES')
    app.file_uploader[0].upload('SIN_PERFIL.txt',synthetic_opensignals(16)[0]).run()
    assert app.session_state['analysis'] is None
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    assert not app.exception and not app.session_state['analysis'].classification_info['available']


from test_professional_ui import local
