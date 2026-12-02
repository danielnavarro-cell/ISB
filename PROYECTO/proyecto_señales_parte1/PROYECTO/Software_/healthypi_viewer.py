"""Bounded, thread-safe ECG view. No Streamlit calls, storage, HR or labels.

Reuses the causal processor and its independent display branch. Detection
outputs are discarded, never displayed or accumulated in the bounded view.
"""
from collections import deque
import csv
from dataclasses import dataclass
import math
import os
from pathlib import Path
from threading import Event, Lock, Thread
import time
from uuid import uuid4

import numpy as np

from ecg_replay import CausalProcessor, ReplayConfig
from healthypi_protocol import HealthyPiFramer, decode_ecg
from healthypi_reader import SerialConnection, verify_capture

LATEST_CAPTURE = Path(__file__).resolve().parents[1]/'resultados_bitalino/p4_live_01b/live_60s_01/wire_capture'
_PORT_LOCK = Lock()
_PORT_OWNERS = {}


def hardware_allowed():
    public = os.getenv('IMPULSO_PUBLIC_DEMO_ONLY','').lower() in ('true','1','yes')
    cloud = bool(os.getenv('STREAMLIT_SHARING_MODE'))
    return not (public or cloud or Path(__file__).with_name('cloud_demo.flag').exists())


@dataclass(frozen=True)
class Snapshot:
    indices: np.ndarray
    raw: np.ndarray
    filtered: np.ndarray
    epochs: np.ndarray
    total: int
    fs: float
    state: str
    error: str
    connected: bool
    displaying: bool
    capacity: int


class ViewBuffer:
    """One producer; snapshots take short locked copies, never expose live state."""
    def __init__(self,fs):
        if isinstance(fs,bool) or fs not in (125,128):
            raise ValueError('Choose explicitly 125 or 128 Hz (provisional).')
        self.fs=float(fs)
        self.capacity=round(10*fs)
        self.rows=deque(maxlen=self.capacity)
        self.lock=Lock()
        self.total=0
        self.base=0
        self.epoch=None
        self.processor=None
        self.filter_initializations=0

    def push(self,samples,epoch=0):
        x=np.asarray(samples)
        if x.ndim!=1 or x.dtype.kind not in 'iu' or (len(x) and (int(x.min())<-(2**31) or int(x.max())>=2**31)):
            raise ValueError('Expected original signed-int32-compatible ADC counts.')
        if not len(x):return
        if self.epoch is not None and epoch<self.epoch:
            raise ValueError('Epochs must not go backwards.')
        if self.processor is None or epoch!=self.epoch:
            self.base=self.total
            self.epoch=epoch
            self.processor=CausalProcessor(self.fs,ReplayConfig(mains_hz=0),source='healthypi5')
            self.filter_initializations+=1
        y,_=self.processor.process(x,self.total-self.base)
        y=self.processor.last_display
        with self.lock:
            self.rows.extend((self.total+i,int(v),float(w),int(epoch)) for i,(v,w) in enumerate(zip(x,y)))
            self.total+=len(x)

    def arrays(self):
        with self.lock:
            rows=list(self.rows)
            total=self.total
        if not rows:
            return np.array([],dtype=np.int64),np.array([],dtype=np.int32),np.array([]),np.array([],dtype=np.int64),total
        columns=list(zip(*rows))
        return (np.array(columns[0],dtype=np.int64),np.array(columns[1],dtype=np.int32),
                np.array(columns[2],dtype=float),np.array(columns[3],dtype=np.int64),total)


class ViewSession:
    """One worker per session. Serial reads run even when no chart reruns.

    Lease expires on an abandoned page (30 s default). Stop waits at most 1 s;
    serial's 100 ms timeout normally frees the port well before that. A worker
    still opening remains reserved until its finally block actually releases it.
    """
    def __init__(self,*,allow_usb=True,lease_s=30,serial_factory=SerialConnection):
        self.allow_usb=allow_usb
        self.lease_s=lease_s
        self.serial_factory=serial_factory
        self.buffer=ViewBuffer(128)
        self._lock=Lock()
        self._stop=Event()
        self._start=Event()
        self._thread=None
        self._state='sin conexión'
        self._error=''
        self._connected=False
        self._displaying=False
        self._heartbeat=time.monotonic()
        self._token=uuid4().hex
        self._port=None
        self.recording=None
        self._record_lock=Lock()
        self._received_total=0
        self._recording_count=0

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def heartbeat(self):
        with self._lock:self._heartbeat=time.monotonic()

    def _expired(self):
        with self._lock:return time.monotonic()-self._heartbeat>self.lease_s

    def _prepare(self,fs):
        if self.running:raise ValueError('A receiver is already active; stop it before changing source/fs.')
        if self.recording is not None and not self.recording.done.is_set():raise ValueError('La grabación todavía está cerrándose.')
        self.buffer=ViewBuffer(fs)
        self._received_total=0
        self._stop=Event();self._start=Event()
        with self._lock:
            self._state='conectando';self._error='';self._connected=False;self._displaying=False
            self._heartbeat=time.monotonic()

    def connect(self,port,fs,*,openview_closed=False):
        if not self.allow_usb or not hardware_allowed():
            raise PermissionError('Local USB is disabled in public/cloud demonstration.')
        port=port.strip().upper()
        if not port:raise ValueError('Select a port explicitly.')
        if openview_closed is not True:raise PermissionError('Close OpenView and confirm before connecting.')
        if self.running:
            if port==self._port and self.buffer.fs==fs:return False
            raise ValueError('Disconnect the current receiver first.')
        with _PORT_LOCK:
            if port in _PORT_OWNERS:raise PermissionError('Port reserved by another IMPULSO view.')
            _PORT_OWNERS[port]=self._token
        try:
            self._prepare(fs)
            self._port=port
            self._thread=Thread(target=self._serial_loop,args=(port,openview_closed),daemon=True,name='IMPULSO-HealthyPi-USB')
            self._thread.start()
        except BaseException:
            self._release(port)
            raise
        return True

    def _release(self,port):
        with _PORT_LOCK:
            if _PORT_OWNERS.get(port)==self._token:del _PORT_OWNERS[port]

    def _serial_loop(self,port,confirmed):
        parser=HealthyPiFramer();capture_id=uuid4().hex;received=0
        began=time.monotonic()
        try:
            with self.serial_factory(port,openview_closed=confirmed) as source:
                with self._lock:self._connected=True;self._state='conectado'
                while not self._stop.is_set() and not self._expired():
                    data=source.read(4096)
                    if self._stop.is_set():break
                    for frame in parser.feed(data,time.monotonic()-began):
                        batch=decode_ecg(frame,received,capture_id)
                        if batch:
                            self._accept(batch.samples,batch.continuity_epoch)
                            received=batch.received_end_index
        except Exception as exc:
            # No raw provider text or device identifiers go into the screen.
            with self._lock:self._error=f'No se pudo continuar la recepción ({type(exc).__name__}). Revisa el puerto y cierra OpenView.'
        finally:
            self._release(port)
            with self._lock:
                self._connected=False
                self._state='error de conexión' if self._error else 'detenido'
            parser.finish()
            self._finish_recording('partial' if self._error or self._expired() else 'complete')

    def load_replay(self,directory,fs):
        """Read-only finite source, no port access. Starts only on Start click."""
        self._prepare(fs)
        try:
            verify_capture(directory)
            with (Path(directory)/'ecg.csv').open(encoding='utf-8') as f:rows=list(csv.DictReader(f))
            raw=np.array([int(r['adc_count']) for r in rows],dtype=np.int32)
            epochs=np.array([int(r['continuity_epoch']) for r in rows],dtype=np.int64)
        except Exception:
            with self._lock:self._state='error de captura'
            raise
        self._port=None
        with self._lock:self._state='captura lista'
        self._thread=Thread(target=self._replay_loop,args=(raw,epochs),daemon=True,name='IMPULSO-HealthyPi-replay')
        self._thread.start()

    def _replay_loop(self,raw,epochs):
        while not self._start.wait(.05):
            if self._stop.is_set() or self._expired():return
        began=time.monotonic();cursor=0
        with self._lock:self._state='reproduciendo'
        try:
            while cursor<len(raw) and not self._stop.is_set() and not self._expired():
                due=min(len(raw),int((time.monotonic()-began)*self.buffer.fs))
                if due>cursor:
                    cuts=np.r_[cursor,np.flatnonzero(np.diff(epochs[cursor:due]))+cursor+1,due]
                    for start,end in zip(cuts[:-1],cuts[1:]):
                        self._accept(raw[start:end],int(epochs[start]))
                    cursor=due
                self._stop.wait(.02)
        except Exception as exc:
            with self._lock:self._error='No se pudo continuar la reproducción ('+type(exc).__name__+').'
        finally:
            with self._lock:self._state='captura finalizada' if cursor==len(raw) else 'detenido'
            self._finish_recording('partial' if self._error or self._expired() else 'complete')

    def _accept(self,samples,epoch):
        with self._record_lock:
            if self.recording is not None and self.recording.error:self._stop.set()
            if self.recording is not None and not self.recording.done.is_set():
                if not self.recording.append(samples,self._received_total,epoch):self._stop.set()
            self._received_total+=len(samples)
        self.buffer.push(samples,epoch)

    def start_acquisition(self,directory=None):
        """Atomically begin full recording at the next decoded batch, not the ring."""
        from healthypi_recording import ECGRecording
        import shutil
        with self._record_lock:
            if self.recording is not None and not self.recording.done.is_set():return False
            if not self.running:raise ValueError('Conecta primero el equipo.')
            if self._recording_count>=4:raise ValueError('Límite de cuatro capturas por sesión; conserva tus exportaciones.')
            base=Path(directory) if directory else Path(os.getenv('IMPULSO_PRIVATE_DIR',str(Path(__file__).resolve().parents[1]/'.impulso_private')))/'healthypi'/self._token
            base.mkdir(parents=True,exist_ok=True,mode=0o700)
            if shutil.disk_usage(base).free<50*1024**2:raise ValueError('Espacio libre insuficiente (mínimo 50 MiB).')
            self.recording=ECGRecording(base,self.buffer.fs,self._received_total)
            self._recording_count+=1
        self.start_display()
        return True

    def _finish_recording(self,reason):
        with self._record_lock:
            if self.recording is not None:self.recording.finish(reason)

    def start_display(self):
        with self._lock:
            self._displaying=True
        self._start.set()

    def stop(self,timeout=1.):
        self._stop.set()
        self._start.set()
        if self._thread is not None:self._thread.join(timeout)
        with self._lock:
            if self.running:self._state='desconectando'
            elif not self._error:self._state='detenido'
        return not self.running

    def snapshot(self):
        indices,raw,filtered,epochs,total=self.buffer.arrays()
        with self._lock:
            return Snapshot(indices,raw,filtered,epochs,total,self.buffer.fs,self._state,self._error,
                            self._connected,self._displaying,self.buffer.capacity)
