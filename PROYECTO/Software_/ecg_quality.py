"""Experimental technical ECG quality, raw samples only; no diagnosis/ML/UI.

Non-overlapping windows, original record coordinates [start_sample,end_sample).
Streaming only evaluates closed windows; finish() assesses a labelled tail.
No interpolation, filtering, guessed ADC rails or waveform-based loss counts.
"""
from dataclasses import dataclass,asdict
from numbers import Real,Integral
import numpy as np
from scipy.signal import welch

QUALITY_VERSION='impulso_quality_v1'
INVALID_FLAGS={'non_finite','constant','adc_out_of_range'}
HEURISTIC_FLAGS={'near_constant','flat_run','abrupt_change','possible_hf_noise'}


@dataclass(frozen=True)
class QualityConfig:
    window_s: float = 5.
    flat_run_s: float = .5
    near_constant_adc_span: float = 2.
    near_constant_mv_span: float = .005
    rail_fraction: float = .01
    abrupt_span_fraction: float = .8
    abrupt_mad_multiplier: float = 12.
    hf_low_hz: float = 40.
    hf_ratio: float = .35
    noise_min_s: float = 2.

    def __post_init__(self):
        for name,value in asdict(self).items():
            if isinstance(value,bool) or not isinstance(value,Real) or not np.isfinite(value) or value<=0:
                raise ValueError(f'Umbral de calidad inválido: {name}.')
        if self.rail_fraction>1 or self.hf_ratio>1:
            raise ValueError('Las fracciones de calidad deben estar en (0,1].')


@dataclass(frozen=True)
class QualityWindow:
    start_sample: int
    end_sample: int  # exclusive; last observed sample = end_sample - 1
    start_time_s: float
    end_time_s: float
    complete: bool
    flags: tuple[str,...]
    status: str
    reasons: tuple[str,...]
    metrics: dict


@dataclass(frozen=True)
class QualityReport:
    fs: float
    unit: str
    start_sample: int
    observed_samples: int
    pending_samples: int
    windows: tuple[QualityWindow,...]
    config: QualityConfig
    metadata: dict

    @property
    def summary(self):
        counts={s:sum(w.status==s for w in self.windows) for s in ('no_flags','compromised','invalid','insufficient')}
        flagged=sum(w.end_sample-w.start_sample for w in self.windows if w.status in ('compromised','invalid'))
        state=next((s for s in ('invalid','compromised','insufficient') if counts[s]),'no_flags')
        if self.pending_samples or not self.windows:
            if state=='no_flags':state='insufficient'
        return dict(status=state,windows=len(self.windows),window_counts=counts,
                    flagged_samples=flagged,flagged_duration_s=flagged/self.fs,
                    observed_samples=self.observed_samples,pending_samples=self.pending_samples,
                    pending_duration_s=self.pending_samples/self.fs,
                    continuity_assessed=any(w.metrics['counter_discontinuities'] is not None for w in self.windows),
                    adc_saturation_assessed=any(w.metrics['adc_rail_fraction'] is not None for w in self.windows))

    def to_dict(self):
        return {**asdict(self),'version':QUALITY_VERSION,'summary':self.summary}


class StreamingQuality:
    """Bounded pending buffer (one window), no source-file access or future data."""
    def __init__(self, fs, unit, *, metadata=None, config=None, start_sample=0):
        if isinstance(fs,bool) or not isinstance(fs,Real) or not np.isfinite(fs) or fs<=0:
            raise ValueError('Frecuencia de calidad inválida.')
        if not isinstance(unit,str) or not unit.strip():raise ValueError('Declara la unidad, aunque sea desconocida.')
        if isinstance(start_sample,bool) or not isinstance(start_sample,Integral) or start_sample<0:
            raise ValueError('Índice de inicio inválido.')
        self.fs=float(fs);self.unit=unit;self.config=config or QualityConfig()
        self.window_samples=round(self.config.window_s*self.fs)
        if self.window_samples<2:raise ValueError('La ventana debe contener al menos dos muestras.')
        # Copy only technical metadata; never preserve arbitrary device identifiers.
        allowed=('adc_resolution_bits','adc_min','adc_max','adc_range_source','counter_modulus','counter_source','note')
        self.metadata={k:(v.item() if isinstance(v,np.generic) else v) for k,v in (metadata or {}).items() if k in allowed}
        bits=self.metadata.get('adc_resolution_bits');lo=self.metadata.get('adc_min');hi=self.metadata.get('adc_max')
        self.adc_known=(unit=='ADC' and isinstance(bits,Integral) and not isinstance(bits,bool) and 1<=bits<=32
                        and isinstance(lo,Real) and isinstance(hi,Real) and np.isfinite(lo) and np.isfinite(hi)
                        and hi>lo and hi-lo+1==2**bits and bool(self.metadata.get('adc_range_source')))
        self.metadata['adc_saturation_assessed']=bool(self.adc_known)
        modulus=self.metadata.get('counter_modulus')
        if modulus is not None and (isinstance(modulus,bool) or not isinstance(modulus,Integral) or modulus<2):
            raise ValueError('Módulo de contador inválido; no debe deducirse de los datos.')
        self.metadata['continuity_assessed']=False
        self.start_sample=int(start_sample);self.observed=0;self.windows=[]
        self._pending=np.array([],dtype=float);self._counters=np.array([],dtype=np.int64)
        self._counter_mode=None;self._previous=None;self._previous_counter=None
        self._flat_value=None;self._flat_tail=0;self._finished=False

    def push(self, samples, start_sample, *, counters=None):
        if self._finished:raise ValueError('La evaluación de calidad ya finalizó.')
        if start_sample!=self.start_sample+self.observed:
            raise ValueError('Bloques de calidad fuera de orden o repetidos; no se insertan muestras.')
        values=np.asarray(samples,dtype=float)
        if values.ndim!=1:raise ValueError('La señal de calidad debe ser unidimensional.')
        if not len(values):return ()
        mode=counters is not None
        if self._counter_mode is not None and self._counter_mode!=mode:
            raise ValueError('No mezcles bloques con y sin contador en una misma evaluación.')
        seq=np.array([],dtype=np.int64)
        if mode:
            seq=np.asarray(counters)
            modulus=self.metadata.get('counter_modulus')
            if (seq.ndim!=1 or len(seq)!=len(values) or seq.dtype.kind not in 'iu' or np.any(seq<0)
                    or (len(seq) and int(seq.max())>np.iinfo(np.int64).max)
                    or (modulus is not None and np.any(seq>=modulus))):
                raise ValueError('Contador de muestras inválido o no alineado.')
            seq=seq.astype(np.int64)
        self._counter_mode=mode;self.metadata['continuity_assessed']=mode
        old=len(self.windows)
        # Consume slices in order without keeping an unbounded delayed block.
        offset=0
        while offset<len(values):
            count=min(self.window_samples-len(self._pending),len(values)-offset)
            self._pending=np.concatenate((self._pending,values[offset:offset+count]))
            if mode:self._counters=np.concatenate((self._counters,seq[offset:offset+count]))
            self.observed+=count;offset+=count
            if len(self._pending)==self.window_samples:self._close(complete=True)
        return tuple(self.windows[old:])

    def _close(self, *, complete):
        x=self._pending;n=len(x);end=self.start_sample+self.observed;start=end-n
        finite=np.isfinite(x);metrics={'non_finite_samples':int((~finite).sum()),'hf_ratio':None,
                                      'adc_rail_fraction':None,'counter_discontinuities':None}
        flags=[];reasons=[]
        def flag(code,reason):flags.append(code);reasons.append(reason)
        if not finite.all():flag('non_finite','Hay valores NaN o infinitos; no se interpolaron para evaluar calidad.')
        if self.adc_known:
            lo,hi=self.metadata['adc_min'],self.metadata['adc_max']
            outside=finite & ((x<lo)|(x>hi))
            metrics['adc_outside_samples']=int(outside.sum())
            rail=finite & ((x==lo)|(x==hi))
            metrics['adc_rail_fraction']=float(rail.sum()/n)
            if outside.any():flag('adc_out_of_range','Hay cuentas fuera del rango ADC documentado.')
            if metrics['adc_rail_fraction']>=self.config.rail_fraction:
                flag('adc_rail_occupancy','Ocupación de los límites ADC conocidos: posible recorte/saturación.')
        if self._counter_mode:
            seq=self._counters
            previous=np.concatenate(([self._previous_counter],seq[:-1])) if self._previous_counter is not None else seq[:-1]
            current=seq if self._previous_counter is not None else seq[1:]
            modulus=self.metadata.get('counter_modulus')
            expected=previous.astype(object)+1  # avoid int64 rollover becoming a fabricated mismatch
            if modulus is not None:expected%=modulus
            bad=np.flatnonzero(current!=expected)
            metrics['counter_discontinuities']=len(bad)
            metrics['counter_discontinuity_samples']=(start+bad+(0 if self._previous_counter is not None else 1)).tolist()
            if len(bad):flag('counter_discontinuity','El contador no sigue el incremento esperado; puede haber salto, reinicio o duplicación. No se estima pérdida por la forma ECG.')
            self._previous_counter=int(seq[-1])
        if finite.all():
            span=float(np.ptp(x));robust_span=float(np.percentile(x,99.5)-np.percentile(x,.5))
            metrics.update(span=span,robust_span=robust_span)
            if span==0 and n/self.fs>=self.config.flat_run_s:
                flag('constant','Señal exactamente constante durante el tramo evaluado.')
            near=self.config.near_constant_adc_span if self.unit=='ADC' else (self.config.near_constant_mv_span if self.unit=='mV' else None)
            if near is not None and span>0 and n/self.fs>=self.config.flat_run_s and robust_span<=near:
                flag('near_constant','Variación casi constante según el umbral experimental de esta unidad.')
            # Exact runs, including context from the preceding closed window.
            boundaries=np.r_[0,np.flatnonzero(np.diff(x)!=0)+1,n]
            lengths=np.diff(boundaries);longest=int(lengths.max())
            same=self._flat_value is not None and x[0]==self._flat_value
            if same:longest=max(longest,int(lengths[0])+self._flat_tail)
            self._flat_tail=int(lengths[-1])+(self._flat_tail if same and len(lengths)==1 else 0)
            self._flat_value=float(x[-1]);metrics['longest_constant_run_s']=longest/self.fs
            if span>0 and longest/self.fs>=self.config.flat_run_s:
                flag('flat_run','Meseta exactamente constante prolongada; revisar señal/cuantización, sin inferir desconexión de electrodos.')
            context=np.r_[self._previous,x] if self._previous is not None and np.isfinite(self._previous) else x
            diff=np.abs(np.diff(context));median=float(np.median(diff)) if len(diff) else 0.
            mad=float(np.median(np.abs(diff-median))) if len(diff) else 0.
            threshold=max(self.config.abrupt_span_fraction*robust_span,median+self.config.abrupt_mad_multiplier*1.4826*mad)
            abrupt=np.flatnonzero(diff>threshold)
            metrics['abrupt_changes']=len(abrupt);metrics['abrupt_threshold']=threshold
            metrics['abrupt_change_samples']=(start+abrupt+(0 if len(context)>n else 1)).tolist()
            if len(abrupt):flag('abrupt_change','Cambio adyacente de amplitud grande respecto al rango y diferencias robustas; candidato a artefacto, no confirmado.')
            if n/self.fs>=self.config.noise_min_s and self.fs/2>self.config.hf_low_hz+5 and span>0:
                f,power=welch(x,fs=self.fs,nperseg=min(n,round(2*self.fs)),detrend='constant')
                band=(f>=.5)&(f<=self.fs/2);high=band&(f>=self.config.hf_low_hz)
                total=float(power[band].sum())
                metrics['hf_ratio']=float(power[high].sum()/total) if total>0 else None
                if metrics['hf_ratio'] is not None and metrics['hf_ratio']>=self.config.hf_ratio:
                    flag('possible_hf_noise',f'Fracción espectral alta por encima de {self.config.hf_low_hz:g} Hz; posible contaminación, criterio experimental.')
        else:
            self._flat_value=None;self._flat_tail=0
        self._previous=float(x[-1])
        if not complete:flag('insufficient_window','Ventana final incompleta; no se acredita una ventana de duración configurada.')
        status='invalid' if INVALID_FLAGS.intersection(flags) else ('compromised' if set(flags)-{'insufficient_window'} else ('insufficient' if not complete else 'no_flags'))
        self.windows.append(QualityWindow(start,end,start/self.fs,end/self.fs,complete,tuple(flags),status,tuple(reasons),metrics))
        self._pending=np.array([],dtype=float);self._counters=np.array([],dtype=np.int64)

    def finish(self):
        if not self._finished:
            if len(self._pending):self._close(complete=False)
            self._finished=True
        return self.snapshot()

    def snapshot(self):
        return QualityReport(self.fs,self.unit,self.start_sample,self.observed,len(self._pending),
                             tuple(self.windows),self.config,dict(self.metadata))


def assess_quality(signal, fs, unit, *, metadata=None, counters=None, config=None, start_sample=0):
    evaluator=StreamingQuality(fs,unit,metadata=metadata,config=config,start_sample=start_sample)
    evaluator.push(signal,start_sample,counters=counters)
    return evaluator.finish()


def sample_validity_mask(report, *, exclude_heuristics=True, require_continuity=False, require_adc_range=False):
    """Optional technical mask, never automatically applied to current analysis."""
    mask=np.zeros(report.observed_samples,dtype=bool)
    if require_continuity and not report.metadata.get('continuity_assessed'):return mask
    if require_adc_range and report.unit=='ADC' and not report.metadata.get('adc_saturation_assessed'):return mask
    for w in report.windows:
        excluded=set(w.flags)-({'insufficient_window'} if w.complete else set())
        if not exclude_heuristics:excluded-=HEURISTIC_FLAGS
        if w.complete and not excluded:
            mask[w.start_sample-report.start_sample:w.end_sample-report.start_sample]=True
    return mask


def beat_validity_mask(report, r_peaks, *, pre_s=.25, post_s=.40, rr_context_beats=5, exclude_heuristics=True):
    """Original absolute R indices; require feature support and RR context quality.

    Default ±5 neighbours covers current LOCAL_RR_BEATS=10 context. No beat
    removal, feature recomputation or RF activation. Unknown/pending is false.
    """
    r=np.asarray(r_peaks)
    if r.ndim!=1 or len(r) and (r.dtype.kind not in 'iu' or np.any(r<0) or np.any(np.diff(r.astype(np.int64))<=0)):
        raise ValueError('Los picos R deben ser enteros originales ordenados y únicos.')
    if not all(isinstance(v,Real) and not isinstance(v,bool) and np.isfinite(v) and v>=0 for v in (pre_s,post_s)):
        raise ValueError('Soporte temporal de características inválido.')
    if isinstance(rr_context_beats,bool) or not isinstance(rr_context_beats,Integral) or rr_context_beats<0:
        raise ValueError('Contexto RR inválido.')
    sample_mask=sample_validity_mask(report,exclude_heuristics=exclude_heuristics)
    bad=np.r_[0,np.cumsum(~sample_mask)];valid=np.zeros(len(r),dtype=bool)
    for i,p in enumerate(r):
        lo=min(int(p)-round(pre_s*report.fs),int(r[max(0,i-rr_context_beats)]))-report.start_sample
        hi=max(int(p)+round(post_s*report.fs),int(r[min(len(r)-1,i+rr_context_beats)]))+1-report.start_sample
        valid[i]=0<=lo<hi<=len(sample_mask) and bad[hi]==bad[lo]
    return valid
