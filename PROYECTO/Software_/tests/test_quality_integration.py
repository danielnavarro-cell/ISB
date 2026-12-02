"""Quality-only additions preserve existing acquisition/processing/report contracts."""
from copy import deepcopy
from pathlib import Path
import json
import numpy as np
import pytest
from streamlit.testing.v1 import AppTest
from ecg_import import load_ecg_file
from ecg_quality import assess_quality
from quality_inputs import quality_inputs
from p4_pipeline import analyze_file,AnalysisConfig,report_dict
from filters import preprocess_ecg
from peak_detection import detect_r_peaks
from ecg_replay import ECGReplay
from workflow_runtime import runtime


def signal(seconds=10):
    t=np.arange(1000*seconds)/1000
    x=.02*np.sin(2*np.pi*.3*t)
    for p in np.arange(.6,seconds,.8):x+=np.exp(-.5*((t-p)/.012)**2)
    return x


def opensignals(*,device='bitalino_rev',counter_bits=4,gap=False):
    x=512+100*signal();seq=np.arange(len(x))%16
    if gap:seq[5000:]=(seq[5000:]+1)%16
    header={'PRIVATE_DEVICE_TOKEN':dict(device=device,convertedValues=0,column=['nSeq','I1','I2','O1','O2','A2'],
                 channels=[2],sensor=['ECGBIT'],resolution=[counter_bits,1,1,1,1,10],**{'sampling rate':1000})}
    rows='\n'.join(f'{s} 0 0 0 0 {v:.5f}' for s,v in zip(seq,x))
    return ('# OpenSignals Text File Format\n# '+json.dumps(header)+'\n# EndOfHeader\n'+rows).encode()


def test_scoped_adc_and_counter_metadata_are_sanitized_and_unsupported_is_unassessed():
    data=opensignals();raw,fs,meta=load_ecg_file(data,full_record=True)
    metadata,counters=quality_inputs(data,meta)
    assert metadata['adc_resolution_bits']==10 and metadata['adc_max']==1023 and metadata['counter_modulus']==16
    assert len(counters)==len(raw) and counters.dtype.kind=='i'
    report=assess_quality(raw,fs,'ADC',metadata=metadata,counters=counters)
    assert report.summary['continuity_assessed'] and report.summary['adc_saturation_assessed']
    assert 'PRIVATE_DEVICE_TOKEN' not in json.dumps(report.to_dict())
    data=opensignals(device='unsupported')
    raw,fs,meta=load_ecg_file(data,full_record=True)
    metadata,counters=quality_inputs(data,meta)
    report=assess_quality(raw,fs,'ADC',metadata=metadata,counters=counters)
    assert not report.summary['adc_saturation_assessed'] and not report.summary['continuity_assessed']
    data=opensignals(counter_bits=5);_,_,meta=load_ecg_file(data,full_record=True)
    assert quality_inputs(data,meta)[1] is None


def test_retrospective_metrics_and_report_schema_preserved_with_quality_overlay():
    data=opensignals(gap=True)
    raw,fs,_=load_ecg_file(data,full_record=True)
    expected=preprocess_ecg(raw,fs)
    peaks=detect_r_peaks(expected,fs,max_bpm=200)[0]
    result=analyze_file(data,AnalysisConfig(detector='find_peaks'))
    np.testing.assert_array_equal(result.raw,raw)
    np.testing.assert_array_equal(result.filtered,expected)
    np.testing.assert_array_equal(result.peaks,peaks)
    assert result.quality.windows[1].metrics['counter_discontinuity_samples']==[5000]
    assert result.metrics['n_peaks']==len(peaks) and result.aami_labels is None
    report=report_dict(result)
    assert 'quality' not in report and 'rhythm_events' not in report
    assert report['aami_status']=='no_disponible'
    json.dumps(report,allow_nan=False)


def test_original_importer_rejections_are_not_relaxed():
    for x in (np.zeros(6000),np.r_[signal(5),np.nan]):
        content=('amplitude\n'+'\n'.join(map(str,x))).encode()
        with pytest.raises(ValueError):analyze_file(content,AnalysisConfig())


def test_replay_quality_uses_only_received_blocks_and_does_not_block_ecg():
    class Clock:
        now=0.
        def __call__(self):return self.now
    clock=Clock();raw=512+100*signal();raw[5000:]=2000
    metadata=dict(adc_resolution_bits=10,adc_min=0,adc_max=1023,adc_range_source='synthetic')
    acquisition=dict(unit='ADC',channel='A2',start_s=0,samples=len(raw),duration_s=10)
    replay=ECGReplay(raw,1000,clock=clock,acquisition=acquisition,quality_metadata=metadata)
    replay.start();clock.now=4.99;replay.advance()
    assert replay.quality.snapshot().windows==()
    clock.now=5;replay.advance()
    first=replay.quality.snapshot().windows[0]
    assert first.end_sample==5000 and 'adc_out_of_range' not in first.flags
    replay.pause();clock.now=100;replay.advance()
    assert replay.quality.snapshot().windows==(first,)
    replay.resume();clock.now=105;replay.advance()
    assert replay.state=='finalizado' and replay.cursor==len(raw)
    assert 'adc_out_of_range' in replay.quality.snapshot().windows[1].flags
    assert replay.quality.snapshot().windows[0]==first
    replay.restart()
    assert replay.quality.snapshot().windows==() and replay.quality.snapshot().observed_samples==0


def test_bad_counter_quality_does_not_change_playback_processing():
    class Clock:
        now=0.
        def __call__(self):return self.now
    clock=Clock()
    replay=ECGReplay(signal(),1000,clock=clock,quality_metadata={'counter_modulus':16},
                     quality_counters=np.full(10000,99,dtype=int))
    replay.start();clock.now=20;replay.advance()
    assert replay.state=='finalizado' and replay.cursor==10000 and replay.quality_error
    assert not replay.quality.snapshot().windows


def test_ui_warns_and_shades_noisy_file_without_changing_history_or_classification(tmp_path,monkeypatch):
    monkeypatch.setenv('IMPULSO_MODE','demo');monkeypatch.setenv('IMPULSO_MAIL_MODE','mock')
    monkeypatch.setenv('IMPULSO_PRIVATE_DIR',str(tmp_path));monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    _,store,_=runtime();store.create_demo_account('quality','test-password-1234','Operador ficticio')
    token=store.login('quality','test-password-1234')
    eid=store.create(token,dict(first_name='Persona',last_name='Ficticia',age=30,email=''),True,True)
    app=AppTest.from_file(str(Path(__file__).resolve().parents[1]/'app.py'),default_timeout=40)
    app.session_state['auth_token']=token;app.session_state['evaluation_id']=eid;app.session_state['route']='Análisis'
    app.run();app.segmented_control(key='source').set_value('Subir archivo').run()
    t=np.arange(5000)/1000;raw=signal(5)+.6*np.sin(2*np.pi*100*t)
    content=('amplitude\n'+'\n'.join(map(str,raw))).encode()
    app.file_uploader[0].upload('synthetic_noise.csv',content).run()
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    assert not app.exception
    assert any('Calidad técnica' in w.value for w in app.warning)
    assert app.session_state['analysis'].aami_labels is None
    report=deepcopy(store.get(token,eid)['report'])
    chart=json.loads(app.get('plotly_chart')[0].proto.spec)
    assert chart['layout']['shapes'][0]['x0']==0 and chart['layout']['shapes'][0]['x1']==5
    app.session_state['quality_record']=True;app.run()
    assert not app.exception and len(app.dataframe)==1
    assert 'possible_hf_noise' in app.dataframe[0].value.iloc[0]['indicadores']
    assert store.get(token,eid)['report']==report and 'quality' not in report
    app.session_state['cleanup_request']=True;app.run()
    assert app.session_state['analysis'] is None and 'quality_record' not in app.session_state
