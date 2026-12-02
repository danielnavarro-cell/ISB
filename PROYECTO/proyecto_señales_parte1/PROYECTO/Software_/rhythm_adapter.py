"""Read-only boundary for a future verified producer of per-beat AAMI labels.

No fallback to interval RR labels; no writes to AnalysisResult, history or PDF.
Binding hashes catch stale/misaligned metadata, not dishonest declarations.
"""
from dataclasses import dataclass
from numbers import Real
import hashlib
import numpy as np

from rhythm_patterns import detect_rhythm_patterns, validate_r_indices, validate_label_provenance, PatternEvent

UNAVAILABLE_MESSAGE='Análisis de patrones de ritmo no disponible: requiere clasificación AAMI validada'


@dataclass(frozen=True)
class PatternAnalysis:
    available: bool
    events: tuple[PatternEvent,...] = ()
    message: str = UNAVAILABLE_MESSAGE
    reason: str = ''


def r_peaks_fingerprint(r_peaks):
    """SHA-256 of a versioned canonical int64 little-endian sample vector."""
    peaks=validate_r_indices(r_peaks)
    return hashlib.sha256(b'IMPULSO:r-peaks:int64-le:v1\n'+peaks.astype('<i8').tobytes()).hexdigest()


def label_binding(result):
    """Producer must associate its labels with this exact signal/peak grid.

    Does not generate labels, declare them validated or attest model provenance.
    Segment-relative peaks are bound with their absolute sample origin.
    """
    if isinstance(result.fs,bool) or not isinstance(result.fs,Real) or not np.isfinite(result.fs) or result.fs<=0:
        raise ValueError('Frecuencia del resultado inválida.')
    peaks=validate_r_indices(result.peaks,result.acquisition['samples'])
    origin=result.acquisition.get('start_s',0)*result.fs
    if not np.isfinite(origin) or origin<0 or abs(origin-round(origin))>1e-6:
        raise ValueError('El inicio del segmento no coincide con el muestreo original.')
    return dict(signal_sha256=result.source_sha256,r_peaks_sha256=r_peaks_fingerprint(peaks),
                sampling_rate_hz=float(result.fs),start_sample=round(origin))


def analyze_result_patterns(result, *, valid_mask=None, config=None):
    """Opt-in adapter, ready for p4_pipeline; current pipeline has no producer.

    Caller supplies independent quality/validity if available. A synthetic
    sequence is never accepted as classification of an evaluation, even if its
    metadata says validated=True. Demonstrations call the pure engine instead.
    """
    if result.aami_labels is None or result.aami_provenance is None:
        return PatternAnalysis(False,reason='No hay etiquetas AAMI por latido con procedencia verificable.')
    try:
        source=validate_label_provenance(result.aami_provenance)
        if source['kind'] not in ('manual_annotation','model_prediction') or source['validated'] is not True:
            raise ValueError('Solo se admiten etiquetas AAMI declaradas validadas y no sintéticas.')
        if source['kind']=='model_prediction' and (not isinstance(source.get('version'),str) or not source['version'].strip()):
            raise ValueError('Las predicciones necesitan identificar la versión del modelo productor.')
        binding=label_binding(result)
        for name,value in binding.items():
            if type(source.get(name)) is bool or source.get(name)!=value:
                raise ValueError(f'Procedencia no alineada con el resultado: {name}.')
        absolute=validate_r_indices(result.peaks)+binding['start_sample']
        duration=result.acquisition['file_duration_s']*result.fs
        if not np.isfinite(duration) or duration<0 or abs(duration-round(duration))>1e-6:
            raise ValueError('La duración del archivo no coincide con su muestreo.')
        events=detect_rhythm_patterns(absolute,result.aami_labels,result.fs,provenance=source,
                                     valid_mask=valid_mask,config=config,n_samples=round(duration))
    except (ValueError,TypeError,KeyError,OverflowError) as exc:
        return PatternAnalysis(False,reason=str(exc))
    return PatternAnalysis(True,tuple(events),'Patrones secuenciales candidatos; no constituyen diagnósticos.')


def experimental_pattern_summary(info,fs,n_samples):
    """Predicted-label sequences only; never upgrades labels to validated AAMI.

    Separate from analyze_result_patterns, whose validated-label gate stays
    intact. Q/excluded/quality failures are barriers, not omitted rows.
    """
    from dataclasses import asdict
    from rhythm_patterns import PatternConfig,PATTERN_NAMES
    rows=info.get('beats',[])
    if not info.get('available'):
        return dict(available=False,reason=info.get('reason','Clasificación no disponible.'))
    _peaks=np.asarray([r['r_sample_original'] for r in rows])
    peaks=validate_r_indices(_peaks,n_samples)
    labels=[];valid=[]
    for row in rows:
        label=row.get('predicted_class','')
        if label not in ('','Q','N','S','V','F'):raise ValueError('Etiqueta predicha desconocida; no se convierte en N.')
        usable=bool(row.get('classified') and row.get('quality_valid') and row.get('features_finite') and label in ('N','S','V','F'))
        labels.append(label if usable else 'Q');valid.append(usable)
    source=dict(kind='model_prediction',source=info['model']['id'],version=info['model']['runtime_version'],
                validated=False,label_schema='AAMI',experimental_sequence_only=True,
                model_sha256=info['model']['sha256'],signal_sha256=info.get('source_sha256'))
    config=PatternConfig()
    events=detect_rhythm_patterns(peaks,labels,fs,provenance=source,
        valid_mask=np.asarray(valid,dtype=bool),config=config,n_samples=n_samples)
    return dict(available=True,experimental=True,validated=False,config=asdict(config),
        counts={key:sum(e.pattern_type==key for e in events) for key in PATTERN_NAMES},
        events=[asdict(e) for e in events],
        reason='Secuencias de etiquetas predichas; no arritmias confirmadas. Excluidos/Q interrumpen la continuidad.')
