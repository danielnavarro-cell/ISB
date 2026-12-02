"""Bounded asynchronous original-ADC recorder, independent of the display ring."""
import hashlib
import json
import os
from pathlib import Path
from queue import Queue, Empty, Full
from threading import Event, Thread
import time
from typing import Any
from uuid import uuid4
import numpy as np
from healthypi_protocol import PROTOCOL_VERSION


class ECGRecording:
    def __init__(self, directory, fs, first_index=0, *, max_samples=460800, queue_blocks=256):
        if fs not in (125,128) or isinstance(fs,bool):raise ValueError('fs provisional: 125 o 128 Hz.')
        if max_samples<1 or queue_blocks<1:raise ValueError('Límites inválidos.')
        self.capture_id=uuid4().hex
        self.directory=Path(directory)/self.capture_id
        self.directory.mkdir(parents=True,mode=0o700)
        self.csv=self.directory/'ecg_original.csv'
        self.fs=fs;self.first_index=first_index;self.max_samples=max_samples
        self.submitted=0;self.written=0;self.error='';self.reason=''
        self.epochs=[];self.rejected=0
        self.metadata: dict[str,Any]={}
        self.started=time.monotonic();self.stopped=None
        self._queue=Queue(maxsize=queue_blocks);self._end=Event();self.done=Event()
        self._thread=Thread(target=self._write,daemon=True,name='IMPULSO-ECG-writer')
        self._thread.start()

    def append(self,samples,index,epoch=0):
        """Single acquisition producer; no filesystem operations or blocking put."""
        if self._end.is_set() or self.error:return False
        x=np.asarray(samples)
        if x.ndim!=1 or x.dtype.kind not in 'iu' or (len(x) and (x.min()<-(2**31) or x.max()>=2**31)):
            raise ValueError('Se requieren cuentas ADC int32 originales.')
        if not len(x):return True
        if index!=self.first_index+self.submitted:
            self.error='Discontinuidad de índices recibidos';self.rejected+=len(x);self.finish('partial');return False
        if self.submitted+len(x)>self.max_samples:
            self.error='Límite de muestras alcanzado; bloque no guardado';self.rejected+=len(x);self.finish('partial');return False
        try:self._queue.put_nowait((x.astype(np.int32,copy=True),int(epoch),self.submitted))
        except Full:
            self.error='Cola de escritura llena; adquisición detenida';self.rejected+=len(x);self.finish('partial');return False
        self.submitted+=len(x)
        return True

    def finish(self,reason='complete',*,wait=False):
        if not self._end.is_set():self.stopped=time.monotonic();self.reason=reason;self._end.set()
        if wait:self._thread.join(5)

    def _write(self):
        good=0
        try:
            fd=os.open(self.csv,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as f:
                f.write(b'ecg_adc\n');f.flush();good=f.tell()
                while not self._end.is_set() or not self._queue.empty():
                    try:x,epoch,index=self._queue.get(timeout=.05)
                    except Empty:continue
                    payload=(''.join(str(int(v))+'\n' for v in x)).encode('ascii')
                    try:
                        f.write(payload);f.flush();good=f.tell()
                    except OSError:
                        f.seek(good);f.truncate();raise
                    if not self.epochs or self.epochs[-1]['epoch']!=epoch:
                        self.epochs.append(dict(first_recorded_index=index,epoch=epoch))
                    self.written+=len(x)
                os.fsync(f.fileno())
        except Exception as exc:
            self.error='Error de almacenamiento: '+type(exc).__name__
            self._end.set()
        finally:
            if self.stopped is None:self.stopped=time.monotonic()
            try:
                content=self.csv.read_bytes()
                self.metadata=dict(capture_id=self.capture_id,source='HealthyPi 5',
                    sampling_rate_hz=self.fs,frequency_status='manual_provisional_not_certified',
                    unit='ADC',sample_count=self.written,submitted_samples=self.submitted,
                    first_received_index=self.first_index,last_received_index=self.first_index+self.written-1,
                    nominal_duration_s=self.written/self.fs,host_duration_s=self.stopped-self.started,
                    protocol_version=PROTOCOL_VERSION,status='partial' if self.error or self.reason!='complete' else 'complete',
                    stop_reason=self.reason,error=self.error,rejected_samples=self.rejected,
                    continuity_epochs=self.epochs,csv_sha256=hashlib.sha256(content).hexdigest(),
                    warnings=['Sin contador de adquisición ni CRC: no puede demostrarse ausencia de pérdidas físicas.',
                              'CSV sin tiempos: confirmar fs provisional y unidades ADC al importar.',
                              'El filtrado retrospectivo difiere del causal en vivo.'])
                if len(self.epochs)>1:self.metadata['warnings']=[*self.metadata['warnings'],'Cambios de época: revisar discontinuidades antes de analizar el CSV sin marcas temporales.']
                (self.directory/'metadata.json').write_text(json.dumps(self.metadata,indent=2),encoding='utf-8')
            except Exception as exc:self.error='No se pudo finalizar la captura: '+type(exc).__name__
            self.done.set()

    def export(self):
        if not self.done.is_set():raise ValueError('Detén y espera la finalización de escritura.')
        csv=self.csv.read_bytes();meta=(self.directory/'metadata.json').read_bytes()
        if hashlib.sha256(csv).hexdigest()!=json.loads(meta)['csv_sha256']:raise ValueError('Hash CSV incompatible.')
        if len(csv.splitlines())!=self.written+1 or not csv.startswith(b'ecg_adc\n'):raise ValueError('CSV parcial no recuperable; conserva archivos para revisión.')
        return csv,meta
