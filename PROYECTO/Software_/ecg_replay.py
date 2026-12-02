"""Recorded ECG replay at 1x; a separate, causal experimental processing path.

No Streamlit, database, retrospective detector, future beat features or hardware.
Only advance() consumes samples; controls never process samples as a side effect.
"""
from dataclasses import dataclass
from typing import Callable
from time import monotonic, perf_counter
import hashlib
import numpy as np
from scipy.signal import butter, iirnotch, tf2sos, sosfilt, sosfilt_zi

from ecg_import import load_ecg_file, validate_signal, MAX_RECORD_SAMPLES, acquisition_source
from ecg_quality import StreamingQuality, QualityConfig
from quality_inputs import quality_inputs
from filters import causal_display_sos

DETECTOR_NAME='Máximos causales con umbral EWMA · provisional'


@dataclass(frozen=True)
class ReplayConfig:
    fs_csv: float = 1000
    channel: str = 'auto'
    mains_hz: int = 60
    invert: bool = False
    max_bpm: int = 200
    source_kind: str = 'uploaded'


@dataclass(frozen=True)
class ReplayBlock:
    start: int
    stop: int  # exclusive absolute index, including the final shorter block
    samples: np.ndarray


@dataclass(frozen=True)
class ReplayEvent:
    sample: int  # maximum of the causal filtered signal, not corrected to raw R
    confirmed_sample: int
    delivered_at_s: float
    latency_ms: float  # relative to filtered maximum; not total physiological delay


class OnlinePeakDetector:
    """Positive local maxima, past-only EWMA threshold, 1 s warmup/refractory.

    A maximum at n-1 is confirmed by observed sample n. No final extrapolation,
    retrospective reclassification or replacement of accepted peaks. This is
    deliberately NOT the P1 Pan-Tompkins/XQRS or an accuracy-validated QRS method.
    """
    def __init__(self, fs, max_bpm=200):
        self.fs=fs
        self.refractory=max(1,int(np.ceil(60*fs/max_bpm)))
        self.warmup=int(np.ceil(fs))
        self.alpha=-np.expm1(-1/(2*fs))  # 2 s exponential time constant
        self.processed=0
        self.mean=0.
        self.variance=0.
        self.previous=None
        self.before_previous=None
        self.previous_threshold=0.
        self.last_peak=-self.refractory

    def feed(self, values, start):
        if start!=self.processed:
            raise ValueError('Las muestras del detector deben llegar en orden, sin repetición.')
        events=[]
        for n,value in enumerate(values,start):
            threshold=max(0.,self.mean+np.sqrt(max(0.,self.variance)))
            if (self.before_previous is not None and self.previous is not None
                    and n-1>=self.warmup and self.previous>self.before_previous
                    and self.previous>=value and self.previous>self.previous_threshold
                    and n-1-self.last_peak>=self.refractory):
                self.last_peak=n-1
                events.append((n-1,n))
            delta=value-self.mean
            self.mean+=self.alpha*delta
            self.variance=(1-self.alpha)*(self.variance+self.alpha*delta*delta)
            self.before_previous,self.previous=self.previous,float(value)
            self.previous_threshold=threshold
        self.processed+=len(values)
        return events


class CausalProcessor:
    """Two independent persistent SOS states; return the unchanged detection path.

    last_display exposes the .05 Hz/Bessel representation. Returning detection
    preserves existing readers/01B contracts; only visual consumers opt in.
    """
    def __init__(self, fs, config: ReplayConfig, *, source=None, analog_band=None):
        if not np.isfinite(fs) or not 100<=fs<=10000:
            raise ValueError('Frecuencia no compatible con la ruta causal (100–10 000 Hz).')
        if config.mains_hz not in (0,50,60) or not 40<=config.max_bpm<=300:
            raise ValueError('Notch o BPM máximo no válidos para reproducción.')
        self.config=config
        bandpass=butter(4,[.5,40],btype='bandpass',fs=fs,output='sos')
        self.sos=bandpass
        self.warnings=[]
        if config.mains_hz:
            if config.mains_hz<fs/2:
                b,a=iirnotch(config.mains_hz,30,fs=fs)
                self.sos=np.vstack([tf2sos(b,a),bandpass])
            else:
                self.warnings.append('Notch omitido por estar en o sobre Nyquist.')
        self.zi=None
        self.display_sos,self.display_plan=causal_display_sos(fs,config.mains_hz,source,analog_band)
        self.display_zi=None
        self.last_display=np.array([],dtype=float)
        self.processed=0
        self.detector=OnlinePeakDetector(fs,config.max_bpm)

    def process(self, samples, start):
        values=np.asarray(samples,dtype=float)
        if start!=self.processed:
            raise ValueError('Los bloques deben llegar en orden, sin repetición.')
        if values.ndim!=1 or not np.isfinite(values).all():
            raise ValueError('Bloque ECG inválido: se requieren muestras finitas.')
        if not len(values):
            self.last_display=values.copy()
            return values.copy(),[]
        values=values*(-1 if self.config.invert else 1)
        if self.zi is None:
            # Initial state uses the FIRST OBSERVED sample, never the full mean.
            self.zi=sosfilt_zi(self.sos)*values[0]
            self.display_zi=sosfilt_zi(self.display_sos)*values[0]
        filtered,self.zi=sosfilt(self.sos,values,zi=self.zi)
        display,self.display_zi=sosfilt(self.display_sos,values,zi=self.display_zi)
        if not (np.isfinite(filtered).all() and np.isfinite(display).all()):
            raise ValueError('Salida no finita del filtro causal; reinicia o revisa la señal.')
        events=self.detector.feed(filtered,start)
        self.last_display=display
        self.processed+=len(values)
        return filtered,events


class ECGReplay:
    """One source per session/evaluation; lazy processing tied to monotonic time.

    Fixed blocks ~=250 ms, 250 samples at 1000 Hz. Late UI ticks consume ALL
    pending blocks sequentially; a partial final block is due at N/fs. Pause
    freezes virtual clock without changing cursor; resume excludes paused time.
    """
    def __init__(self, raw, fs, *, config=None, acquisition=None, evaluation_id='',
                 source_sha256='', clock: Callable[[],float] | None=None,
                 quality_metadata=None,quality_counters=None,quality_config=None):
        self.config=config or ReplayConfig()
        self.raw=validate_signal(raw,fs,max_samples=MAX_RECORD_SAMPLES).copy()
        self.raw.setflags(write=False)
        self.fs=float(fs)
        self.acquisition=acquisition or dict(start_s=0,unit='u. originales',channel=None,
                                             samples=len(self.raw),duration_s=len(self.raw)/fs)
        self.evaluation_id=evaluation_id
        self.source_sha256=source_sha256 or hashlib.sha256(self.raw.tobytes()).hexdigest()
        self.clock=clock or monotonic
        self.block_size=max(1,round(.25*fs))
        self.filtered=np.full(len(self.raw),np.nan)
        self.morphology=np.full(len(self.raw),np.nan)
        self.quality_metadata=dict(quality_metadata or {})
        self.quality_counters=quality_counters
        self.quality_config=quality_config or QualityConfig()
        self.generation=0
        self.restart()

    @classmethod
    def from_file(cls, content, config, *, evaluation_id='', clock=None):
        raw,fs,meta=load_ecg_file(content,config.fs_csv,config.channel,full_record=True)
        quality_meta,counters=quality_inputs(content,meta)
        return cls(raw,fs,config=config,acquisition=meta,evaluation_id=evaluation_id,
                   source_sha256=hashlib.sha256(content).hexdigest(),clock=clock,
                   quality_metadata=quality_meta,quality_counters=counters)

    @property
    def duration_s(self):
        return len(self.raw)/self.fs

    @property
    def elapsed_s(self):
        return self._elapsed+(max(0.,self.clock()-self._anchor) if self._anchor is not None else 0.)

    @property
    def peaks(self):
        return np.array([event.sample for event in self.events],dtype=np.int64)

    @property
    def rr_ms(self):
        return np.diff(self.peaks)/self.fs*1000

    @property
    def metrics(self):
        rr=self.rr_ms
        return dict(processed_samples=self.cursor,n_peaks=len(self.events),n_rr=len(rr),
                    bpm=float(60000/np.mean(rr)) if len(rr) else None,
                    mean_rr_ms=float(np.mean(rr)) if len(rr) else None,
                    sd_rr_ms=float(np.std(rr)) if len(rr)>1 else None)

    def restart(self):
        self.state='listo'
        self.cursor=0
        self.events=[]
        self.filtered.fill(np.nan)
        self.morphology.fill(np.nan)
        self._elapsed=0.
        self._anchor=None
        self.processor=CausalProcessor(self.fs,self.config,source=acquisition_source(self.acquisition),
                                       analog_band=self.acquisition.get('analog_band_hz'))
        self.quality=StreamingQuality(self.fs,self.acquisition['unit'],metadata=self.quality_metadata,
                                      config=self.quality_config)
        self.quality_error=None
        self.processing_s=0.
        self.block_count=0
        self.last_blocks=0
        self.last_error=None
        self.generation+=1

    def start(self):
        if self.state=='listo':
            self._anchor=self.clock()
            self.state='reproduciendo'

    def _freeze(self, state):
        self._elapsed=self.elapsed_s
        self._anchor=None
        self.state=state

    def pause(self):
        if self.state=='reproduciendo':
            self._freeze('pausado')

    def resume(self):
        if self.state=='pausado':
            self._anchor=self.clock()
            self.state='reproduciendo'

    def stop(self):
        if self.state!='finalizado':
            self._freeze('detenido')

    def advance(self):
        self.last_blocks=0
        if self.state!='reproduciendo':
            return []
        due=min(len(self.raw),int(np.floor(self.elapsed_s*self.fs+1e-7)))
        target=due if due==len(self.raw) else due//self.block_size*self.block_size
        blocks=[]
        # Finite backlog only: never waits/sleeps or loops until a wall-clock tick.
        for start in range(self.cursor,target,self.block_size):
            stop=min(start+self.block_size,target)
            began=perf_counter()
            try:
                filtered,events=self.processor.process(self.raw[start:stop],start)
            except ValueError as exc:
                self.last_error=str(exc)
                self.stop()
                break  # cursor remains at the last completely processed block
            self.processing_s+=perf_counter()-began
            if self.quality_error is None:
                try:
                    counters=self.quality_counters[start:stop] if self.quality_counters is not None else None
                    self.quality.push(self.raw[start:stop],start,counters=counters)
                except ValueError as exc:
                    self.quality_error=str(exc)  # quality failure must not change ECG/replay processing
            self.filtered[start:stop]=filtered
            self.morphology[start:stop]=self.processor.last_display
            delivered=self.elapsed_s
            self.events.extend(ReplayEvent(p,c,delivered,max(0.,delivered-p/self.fs)*1000)
                               for p,c in events)
            self.cursor=stop
            self.block_count+=1
            blocks.append(ReplayBlock(start,stop,self.raw[start:stop]))
        self.last_blocks=len(blocks)
        if self.cursor==len(self.raw):
            if self.quality_error is None:self.quality.finish()
            self._freeze('finalizado')
        return blocks
