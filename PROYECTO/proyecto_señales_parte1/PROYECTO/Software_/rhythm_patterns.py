"""Deterministic candidate patterns from aligned AAMI labels; no ECG/ML/UI.

Zero-based inclusive beat boundaries. All times are original R samples / fs.
Priority: maximal V runs/couplets, then trigeminy, then bigeminy. Lower-priority
rules see reserved beats as barriers, so no beat belongs to two events.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from numbers import Integral, Real
import json
import numpy as np

ALLOWED_LABELS=frozenset({'N','S','V','F','Q'})
PATTERN_NAMES={
    'ventricular_bigeminy':'Bigeminismo ventricular candidato',
    'ventricular_trigeminy':'Trigeminismo ventricular candidato',
    'ventricular_couplet':'Pareja ventricular candidata',
    'ventricular_run':'Racha ventricular candidata',
}


@dataclass(frozen=True)
class PatternConfig:
    min_bigeminy_cycles: int = 3
    min_trigeminy_cycles: int = 3
    min_run_beats: int = 3

    def __post_init__(self):
        for name,minimum in (('min_bigeminy_cycles',2),('min_trigeminy_cycles',2),('min_run_beats',3)):
            value=getattr(self,name)
            if isinstance(value,bool) or not isinstance(value,Integral) or value<minimum:
                raise ValueError(f'{name} debe ser un entero >= {minimum}.')
            object.__setattr__(self,name,int(value))


@dataclass(frozen=True)
class PatternEvent:
    pattern_type: str
    start_beat: int
    end_beat: int
    start_time_s: float
    end_time_s: float
    n_beats: int
    ventricular_beats: int
    source: dict
    quality_status: str


def validate_r_indices(r_peaks, n_samples=None):
    """Strict integer original-sample grid; upper bound requires record length."""
    indices=np.asarray(r_peaks)
    if indices.ndim!=1:
        raise ValueError('Los índices R deben ser un array unidimensional.')
    if len(indices):
        if indices.dtype.kind not in 'iu' or np.any(indices<0) or int(indices.max())>np.iinfo(np.int64).max:
            raise ValueError('Los índices R deben ser enteros no negativos representables en int64.')
    indices=indices.astype(np.int64,copy=True)
    if np.any(np.diff(indices)<=0):
        raise ValueError('Los índices R deben estar ordenados estrictamente, sin duplicados.')
    if n_samples is not None:
        if isinstance(n_samples,bool) or not isinstance(n_samples,Integral) or n_samples<0:
            raise ValueError('n_samples debe ser un entero no negativo.')
        if len(indices) and indices[-1]>=n_samples:
            raise ValueError('Hay índices R fuera del registro.')
    return indices


def validate_label_provenance(provenance):
    """Retain declarations, never claim independent verification of their truth."""
    if not isinstance(provenance,Mapping):
        raise ValueError('Se requieren metadatos de procedencia de las etiquetas.')
    if (provenance.get('kind') not in ('synthetic','manual_annotation','model_prediction')
            or not isinstance(provenance.get('source'),str) or not provenance['source'].strip()
            or type(provenance.get('validated')) is not bool or provenance.get('label_schema')!='AAMI'):
        raise ValueError('Procedencia inválida: kind/source/validated/label_schema AAMI requeridos.')
    try:
        return json.loads(json.dumps(dict(provenance),allow_nan=False))
    except (TypeError,ValueError,OverflowError) as exc:
        raise ValueError('La procedencia debe contener metadatos JSON finitos y serializables.') from exc


def detect_rhythm_patterns(r_peaks, labels, fs, *, provenance, valid_mask=None,
                          config=None, n_samples=None):
    """Return maximal non-overlapping candidate episodes; never diagnoses.

    N/V alone can form these patterns. S/F are known barriers, Q is an unknown
    barrier. Invalid-quality beats are barriers; never remove and concatenate
    them. Unknown labels reject the input instead of silently making them N.
    RR regularity/rate is NOT a criterion: irregular RR only changes timestamps.
    """
    if isinstance(fs,bool) or not isinstance(fs,Real) or not np.isfinite(fs) or fs<=0:
        raise ValueError('fs debe ser una frecuencia numérica positiva y finita.')
    indices=validate_r_indices(r_peaks,n_samples)
    with np.errstate(over='ignore',divide='ignore',invalid='ignore'):
        times=indices/float(fs)
    if not np.isfinite(times).all():
        raise ValueError('fs y los índices R deben producir tiempos finitos.')
    seq=np.asarray(labels,dtype=object)
    if seq.ndim!=1 or len(seq)!=len(indices):
        raise ValueError('Las dimensiones de picos R y etiquetas deben coincidir uno a uno.')
    if any(not isinstance(label,str) or label not in ALLOWED_LABELS for label in seq):
        raise ValueError('Las etiquetas deben pertenecer exactamente a N/S/V/F/Q.')
    source=validate_label_provenance(provenance)
    if config is None:
        config=PatternConfig()
    if not isinstance(config,PatternConfig):
        raise ValueError('config debe ser PatternConfig.')
    supplied=valid_mask is not None
    valid=np.asarray(valid_mask) if supplied else np.ones(len(seq),dtype=bool)
    if valid.ndim!=1 or len(valid)!=len(seq) or valid.dtype.kind!='b':
        raise ValueError('La calidad debe ser una máscara booleana por latido, alineada con R.')
    reserved=np.zeros(len(seq),dtype=bool)
    events=[]

    def emit(kind,start,stop):
        # stop exclusive internally; output beat/time boundaries are inclusive.
        uncertain=any(0<=j<len(seq) and (not valid[j] or seq[j]=='Q') for j in (start-1,stop))
        quality='uncertain_boundary' if uncertain else ('valid_mask' if supplied else 'not_assessed')
        events.append(PatternEvent(kind,start,stop-1,float(times[start]),float(times[stop-1]),
                                   stop-start,int(np.count_nonzero(seq[start:stop]=='V')),
                                   json.loads(json.dumps(source)),quality))

    i=0
    while i<len(seq):
        if not valid[i] or seq[i]!='V':
            i+=1
            continue
        end=i+1
        while end<len(seq) and valid[end] and seq[end]=='V':
            end+=1
        count=end-i
        if count>=2:
            # Reserve ALL multi-V groups, including runs below a raised minimum.
            # A long run is never decomposed into overlapping couplets.
            reserved[i:end]=True
            if count>=config.min_run_beats:
                emit('ventricular_run',i,end)
            elif count==2:
                emit('ventricular_couplet',i,end)
        i=end

    def repeated(unit, minimum, kind):
        usable=valid & np.isin(seq,['N','V']) & ~reserved
        width=len(unit)
        def matches(start):
            return start+width<=len(seq) and bool(np.all(usable[start:start+width])) and tuple(seq[start:start+width])==unit
        start=0
        while start+width<=len(seq):
            if not matches(start):
                start+=1
                continue
            end=start+width
            while matches(end):
                end+=width
            if (end-start)//width>=minimum:
                emit(kind,start,end)
                reserved[start:end]=True
            start=end

    # Operational priority for ambiguous transitions, not a clinical hierarchy.
    repeated(('N','N','V'),config.min_trigeminy_cycles,'ventricular_trigeminy')
    repeated(('N','V'),config.min_bigeminy_cycles,'ventricular_bigeminy')
    return sorted(events,key=lambda event:(event.start_beat,event.end_beat,event.pattern_type))
