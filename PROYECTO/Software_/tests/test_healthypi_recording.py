import csv,json,hashlib,time
import numpy as np
import pytest
from healthypi_recording import ECGRecording
from healthypi_viewer import LATEST_CAPTURE,ViewSession
from ecg_import import load_ecg_file
from p4_pipeline import analyze_file,AnalysisConfig


def test_real_record_export_import_full_analysis(tmp_path):
    with (LATEST_CAPTURE/'ecg.csv').open() as f:raw=np.array([int(r['adc_count']) for r in csv.DictReader(f)],dtype=np.int32)
    original=hashlib.sha256((LATEST_CAPTURE/'ecg.csv').read_bytes()).hexdigest()
    v=ViewSession();rec=ECGRecording(tmp_path,128)
    v.recording=rec
    for i in range(0,len(raw),31):v._accept(raw[i:i+31],0)
    rec.finish(wait=True)
    content,metadata=rec.export();meta=json.loads(metadata)
    signal,fs,_=load_ecg_file(content,128,full_record=True)
    np.testing.assert_array_equal(signal,raw)
    assert len(v.buffer.rows)==1280 and meta['sample_count']==7690
    assert meta['csv_sha256']==hashlib.sha256(content).hexdigest()
    assert meta['status']=='complete' and meta['nominal_duration_s']>=60
    result=analyze_file(content,AnalysisConfig(fs_csv=128,mains_hz=0))
    np.testing.assert_array_equal(result.raw,raw)
    rr=np.diff(result.peaks)/128*1000
    np.testing.assert_allclose(result.rr_table.rr_ms,rr)
    if len(rr):assert result.metrics['bpm']==pytest.approx(round(60000/np.mean(rr),1))
    assert hashlib.sha256((LATEST_CAPTURE/'ecg.csv').read_bytes()).hexdigest()==original


def test_limits_indices_partial_and_isolation(tmp_path):
    a=ECGRecording(tmp_path,125,first_index=20,max_samples=5)
    b=ECGRecording(tmp_path,125)
    assert a.append(np.array([10,11,12]),20)
    assert not a.append(np.array([13,14,15]),23)
    a.finish(wait=True);b.finish(wait=True)
    content,meta=a.export()
    assert content==b'ecg_adc\n10\n11\n12\n'
    assert json.loads(meta)['status']=='partial'
    assert json.loads(meta)['rejected_samples']==3
    assert a.capture_id!=b.capture_id and b.export()[0]==b'ecg_adc\n'
    with pytest.raises(ValueError):
        c=ECGRecording(tmp_path,128);c.append(np.array([1.2]),0)
    c.finish(wait=True)


def test_disconnection_retains_partial_capture(tmp_path,monkeypatch):
    from test_healthypi_viewer import Factory
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    f=Factory();v=ViewSession(serial_factory=f)
    try:
        v.connect('COM8',128,openview_closed=True);assert f.ready.wait(1)
        v.start_acquisition(tmp_path);rec=v.recording
        assert v.start_acquisition(tmp_path) is False
        time.sleep(.08)
        def fail(size):raise OSError('test disconnect')
        f.source.read=fail
        v._thread.join(2);assert rec.done.wait(2)
        assert json.loads(rec.export()[1])['status']=='partial'
        assert rec.written>0 and f.closes==1
    finally:v.stop()


def test_queue_pressure_and_storage_failure_are_explicit(tmp_path,monkeypatch):
    from queue import Full
    r=ECGRecording(tmp_path,128)
    def full(item):raise Full
    monkeypatch.setattr(r._queue,'put_nowait',full)
    assert not r.append(np.array([1,2]),0)
    r.finish(wait=True)
    assert json.loads(r.export()[1])['status']=='partial' and r.rejected==2
    s=ECGRecording(tmp_path,128)
    def disk_error(fd):raise OSError('test disk')
    monkeypatch.setattr('healthypi_recording.os.fsync',disk_error)
    assert s.append(np.array([3,4]),0)
    s.finish(wait=True)
    assert s.error and json.loads(s.export()[1])['status']=='partial'
