"""Bounded producer/display checks. Tests never open a real serial port."""
import csv
import json
from pathlib import Path
from threading import Event, Thread
import time

import numpy as np
import pytest

from healthypi_viewer import ViewBuffer, ViewSession, LATEST_CAPTURE
from healthypi_view_charts import signal_figures


@pytest.mark.parametrize('fs',[125,128])
def test_last_real_capture_same_01b_detection_and_new_display_in_bounded_window(fs):
    if not LATEST_CAPTURE.exists():pytest.skip('Private local capture unavailable.')
    result=LATEST_CAPTURE.parent/f'fs_{fs}_{0 if fs==125 else 1}'/'senal.csv'
    with result.open() as f:rows=list(csv.DictReader(f))
    raw=np.array([int(r['original_adc']) for r in rows],dtype=np.int32)
    expected=np.array([float(r['filtered_adc_derived']) for r in rows])
    from ecg_replay import CausalProcessor,ReplayConfig
    reference=CausalProcessor(fs,ReplayConfig(mains_hz=0),source='healthypi5')
    old,_=reference.process(raw,0)
    # Keep the historical numerical assertion; only the displayed branch changes.
    np.testing.assert_allclose(old,expected,rtol=0,atol=1e-10)
    expected=reference.last_display
    b=ViewBuffer(fs)
    for start in range(0,len(raw),29):b.push(raw[start:start+29])
    indices,x,y,epochs,total=b.arrays()
    assert total==len(raw) and len(x)==10*fs and b.filter_initializations==1
    np.testing.assert_array_equal(x,raw[-10*fs:])
    np.testing.assert_allclose(y,expected[-10*fs:],rtol=0,atol=1e-10)
    np.testing.assert_array_equal(indices,np.arange(total-10*fs,total))
    x[0]=999999
    assert b.arrays()[1][0]!=999999


def test_ring_memory_bounded_and_snapshots_consistent_during_production():
    b=ViewBuffer(128);done=Event();errors=[]
    def produce():
        try:
            for i in range(200):b.push(np.arange(128,dtype=np.int32))
        except Exception as exc:errors.append(exc)
        finally:done.set()
    t=Thread(target=produce);t.start()
    while not done.wait(.001):
        idx,raw,filtered,epochs,total=b.arrays()
        assert len(idx)==len(raw)==len(filtered)==len(epochs)<=1280
        if len(idx):assert idx[-1]==total-1 and np.all(np.diff(idx)==1)
    t.join()
    assert not errors and b.total==25600 and len(b.rows)==1280
    assert b.filter_initializations==1


def test_known_gap_resets_only_once_and_graphs_do_not_change_data():
    from healthypi_viewer import Snapshot
    b=ViewBuffer(128)
    b.push(np.arange(600,dtype=np.int32));b.push(np.arange(600,dtype=np.int32),epoch=1)
    idx,raw,y,epochs,total=b.arrays()
    snap=Snapshot(idx,raw,y,epochs,total,128,'detenido','',False,True,b.capacity)
    figs=signal_figures(snap)
    assert len(figs)==2 and all(len(f.data)==1 for f in figs)
    assert None in figs[0].data[0].y
    assert b.filter_initializations==2
    np.testing.assert_array_equal(raw,b.arrays()[1])


class Source:
    def __init__(self):self.closed=False;self.reads=0
    def read(self,size):
        time.sleep(.005);self.reads+=1
        return b'\x0a\xfa\x16\0\x02'+(self.reads%200).to_bytes(4,'little',signed=True)+b'\0'*18+b'\0\x0b'


class Factory:
    def __init__(self):self.opens=0;self.closes=0;self.source=Source();self.ready=Event()
    def __call__(self,*args,**kwargs):return self
    def __enter__(self):self.opens+=1;self.ready.set();return self.source
    def __exit__(self,*args):self.closes+=1;self.source.closed=True


def test_serial_independent_of_screen_unique_reader_stop_releases_port(monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    f=Factory();v=ViewSession(serial_factory=f)
    try:
        assert v.connect('COM8',128,openview_closed=True)
        assert f.ready.wait(1)
        assert v.connect('COM8',128,openview_closed=True) is False
        other=ViewSession(serial_factory=Factory())
        with pytest.raises(PermissionError):other.connect('COM8',128,openview_closed=True)
        # No heartbeat/screen snapshots during this delay: reception still advances.
        time.sleep(.08);before=v.snapshot().total
        assert before>0 and not v.snapshot().displaying
        v.start_display();time.sleep(.04)
        assert v.snapshot().total>before and f.opens==1
        assert v.stop()
        stopped=v.snapshot();time.sleep(.02)
        np.testing.assert_array_equal(stopped.raw,v.snapshot().raw)
        assert f.closes==1 and stopped.connected is False
        assert other.connect('COM8',128,openview_closed=True)
        other.stop()
    finally:v.stop()


def test_public_and_cloud_disable_backend_before_serial_open(monkeypatch):
    f=Factory();v=ViewSession(serial_factory=f)
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','true')
    with pytest.raises(PermissionError):v.connect('COM8',128,openview_closed=True)
    assert f.opens==0
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    monkeypatch.setenv('STREAMLIT_SHARING_MODE','cloud')
    with pytest.raises(PermissionError):v.connect('COM8',128,openview_closed=True)
    assert f.opens==0


def test_cloud_marker_blocks_usb_even_if_environment_flag_is_false(tmp_path,monkeypatch):
    import healthypi_viewer
    monkeypatch.setattr(healthypi_viewer,'__file__',str(tmp_path/'healthypi_viewer.py'))
    (tmp_path/'cloud_demo.flag').touch()
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    f=Factory();v=ViewSession(serial_factory=f)
    with pytest.raises(PermissionError):v.connect('COM8',128,openview_closed=True)
    assert f.opens==0


def test_session_lease_and_disconnection_release_resource(monkeypatch):
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    f=Factory();v=ViewSession(serial_factory=f,lease_s=.04)
    v.connect('COM8',128,openview_closed=True)
    v._thread.join(1)
    assert not v.running and f.closes==1
    class BadSource:
        def read(self,size):raise OSError('synthetic disconnect')
    f=Factory();f.source=BadSource()
    v=ViewSession(serial_factory=f)
    v.connect('COM8',128,openview_closed=True);v._thread.join(1)
    assert v.snapshot().error and f.closes==1 and not v.running
