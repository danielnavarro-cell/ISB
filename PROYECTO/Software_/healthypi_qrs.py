"""Experimental causal HealthyPi QRS candidates, not validated Pan-Tompkins/XQRS.

Input is the EXISTING causal filtered ECG, unchanged. A past-only derivative
energy contrast and relative-slope gate replace blind positive maxima.
No annotation, expected heart rate, physical amplitude scale or future input.
"""
from collections import deque
from dataclasses import dataclass,asdict
import math
import numpy as np

DETECTOR_NAME='Energía de pendiente causal HealthyPi · experimental v1'


@dataclass(frozen=True)
class HealthyQRSConfig:
    integration_s: float=.08
    background_s: float=2.
    mad_multiplier: float=6.
    min_relative_slope_per_s: float=15.
    signal_fraction: float=.25
    signal_decay_s: float=5.

    def __post_init__(self):
        for name,value in asdict(self).items():
            if isinstance(value,bool) or not np.isfinite(value) or value<=0:
                raise ValueError('Parámetro de detección inválido: '+name)
        if self.background_s<=2*self.integration_s:
            raise ValueError('Contexto de detección insuficiente.')
        if self.signal_fraction>=1:raise ValueError('Fracción de señal inválida.')


class HealthyPiQRSDetector:
    """One immutable candidate per prominent energy peak, any R polarity.

    R sample is the largest absolute FILTERED deflection already observed in
    the integration lookback. Confirmation is later, after the energy maximum
    is observed. A relative-slope criterion rejects broad slow deflections;
    it is experimental and can miss wide/low-slope QRS. No target BPM fitting.
    """
    def __init__(self,fs,max_bpm=200,*,config=None):
        if isinstance(fs,bool) or not np.isfinite(fs) or not 100<=fs<=10000:
            raise ValueError('Frecuencia de detección inválida.')
        if isinstance(max_bpm,bool) or not np.isfinite(max_bpm) or not 40<=max_bpm<=300:
            raise ValueError('Límite refractario inválido.')
        self.fs=float(fs);self.config=config or HealthyQRSConfig()
        self.integration=max(2,round(self.config.integration_s*fs))
        self.warmup=math.ceil(self.config.background_s*fs)
        self.refractory=math.ceil(60*fs/max_bpm)
        self._energy_terms=deque(maxlen=self.integration)
        self._background=deque(maxlen=self.warmup)
        self._signal=deque(maxlen=self.integration+1)
        self._slopes=deque(maxlen=self.integration+1)
        self.processed=0;self._previous=None;self._sum=0.
        self._last_energy=None;self._before_energy=None;self.last_peak=-self.refractory
        self._signal_level=0.;self._signal_at=0
        self.rejected_slow_deflections=0;self.rejected_refractory=0

    def feed(self,values,start):
        x=np.asarray(values)
        if start!=self.processed or x.ndim!=1 or x.dtype.kind not in 'fiu' or not np.isfinite(x).all():
            raise ValueError('Muestras reales finitas y consecutivas requeridas por el detector.')
        events=[]
        for n,value in enumerate(x,start):
            value=float(value);self._signal.append((n,value))
            derivative=value-self._previous if self._previous is not None else 0.
            self._previous=value
            self._slopes.append(abs(derivative)*self.fs)
            if len(self._energy_terms)==self.integration:self._sum-=self._energy_terms[0]
            term=derivative*derivative;self._energy_terms.append(term);self._sum+=term
            energy=max(0.,self._sum/len(self._energy_terms))
            if (n>=self.warmup and self._before_energy is not None and self._last_energy is not None
                    and self._last_energy>self._before_energy and self._last_energy>=energy):
                history=np.asarray(self._background)
                median=float(np.median(history))
                mad=float(np.median(abs(history-median)))
                threshold=median+self.config.mad_multiplier*1.4826*mad
                # A broad T can exceed quiet background. Keep a decaying fraction
                # of accepted QRS energy, without a target RR or rate prior.
                signal_level=self._signal_level*math.exp(-(n-self._signal_at)/(self.fs*self.config.signal_decay_s))
                threshold=max(threshold,self.config.signal_fraction*signal_level)
                if self._last_energy>max(threshold,np.finfo(float).eps):
                    peak,amplitude=max(self._signal,key=lambda item:abs(item[1]))
                    relative_slope=max(self._slopes)/max(abs(amplitude),np.finfo(float).eps)
                    if relative_slope<self.config.min_relative_slope_per_s:self.rejected_slow_deflections+=1
                    elif peak-self.last_peak<self.refractory:self.rejected_refractory+=1
                    else:
                        events.append((peak,n));self.last_peak=peak
                        self._signal_level=self._last_energy if self._signal_level==0 else .125*self._last_energy+.875*signal_level
                        self._signal_at=n
            self._before_energy,self._last_energy=self._last_energy,energy
            self._background.append(energy)
        self.processed+=len(x)
        return events
