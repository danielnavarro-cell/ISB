"""Local P4 routing only: reuse P1 detectors with their existing input contract."""
from dataclasses import dataclass
from importlib.util import find_spec
from importlib.metadata import version, PackageNotFoundError
from time import perf_counter
import numpy as np
import peak_detection
from features import compute_all_features

METHODS=('find_peaks','pantompkins','xqrs')
DEFAULT_DETECTOR='xqrs'  # Retrospective only; never the causal USB detector.
NAMES={'find_peaks':'find_peaks','pantompkins':'Pan-Tompkins','xqrs':'XQRS'}
FUNCTIONS={'find_peaks':'detect_r_peaks','pantompkins':'detect_r_peaks_pantompkins','xqrs':'detect_r_peaks_xqrs'}
PACKAGES={'find_peaks':('scipy','scipy'),'pantompkins':('py-ecg-detectors','ecgdetectors'),'xqrs':('wfdb','wfdb')}


class DetectorUnavailable(ValueError):
    pass


def detector_catalog():
    result={}
    for key in METHODS:
        package,module=PACKAGES[key]
        present=callable(getattr(peak_detection,FUNCTIONS[key],None)) and find_spec(module) is not None
        try:
            installed=version(package)
        except PackageNotFoundError:
            installed=None
        result[key]=dict(name=NAMES[key],available=present,package=package,version=installed,
                         reason='' if present else f'{NAMES[key]} no disponible: requiere {package} y {FUNCTIONS[key]} en la versión local.')
    return result


def detector_info(method):
    if method not in METHODS:
        raise ValueError('Detector QRS desconocido.')
    item=detector_catalog()[method]
    descriptions={
        'find_peaks':('filtered','ECG filtrado una vez (notch opcional + 0.5–40 Hz); umbral media + 0.5 SD y distancia por BPM máximo.',
                      ['Umbral global y picos positivos: sensible a ondas T, artefactos y cambios de amplitud.']),
        'pantompkins':('raw','Original con polaridad seleccionada; normalización numérica y procesamiento interno de py-ecg-detectors. Localización existente del extremo QRS en [-200,+50] ms del candidato energético.',
                       ['Variante py-ecg-detectors, no réplica exacta de 1985; sin prueba explícita de pendiente de T.',
                        'La localización existente en ECG original puede elegir un artefacto o deflexión distinta de R.']),
        'xqrs':('raw','Original con polaridad seleccionada; normalización numérica y filtrado interno XQRS de WFDB; sin notch/pasa-banda externo en su entrada.',
                ['Configuración existente de WFDB con inspección de T desactivada; requiere revisión ante artefactos o morfología atípica.']),
    }
    role,processing,limitations=descriptions[method]
    return dict(key=method,name=item['name'],package=item['package'],version=item['version'],
                function='peak_detection.'+FUNCTIONS[method],input_role=role,processing=processing,
                resampled=False,limitations=limitations)


@dataclass
class DetectionRun:
    method: str
    peaks: np.ndarray
    features: dict
    elapsed_s: float
    info: dict


def run_detector(method, raw, filtered, fs, max_bpm=200):
    """raw is orientation-adjusted, never pre-bandpassed; no downsampling."""
    info=detector_info(method)
    availability=detector_catalog()[method]
    if not availability['available']:
        raise DetectorUnavailable(availability['reason'])
    started=perf_counter()
    try:
        function=getattr(peak_detection,FUNCTIONS[method])
        peaks=function(filtered,fs,max_bpm=max_bpm)[0] if method=='find_peaks' else function(raw,fs)
    except ImportError as exc:
        raise DetectorUnavailable(f"{NAMES[method]} no se pudo importar. Revisa {availability['package']} y sus dependencias en .venv.") from exc
    elapsed=perf_counter()-started
    peaks=np.asarray(peaks)
    if (peaks.ndim!=1 or peaks.dtype.kind not in 'iu' or np.any(peaks<0)
            or np.any(peaks>=len(raw)) or np.any(np.diff(peaks.astype(np.int64))<=0)):
        raise ValueError(f'{NAMES[method]} devolvió índices incompatibles con el registro original.')
    peaks=peaks.astype(np.int64,copy=False)
    return DetectionRun(method,peaks,compute_all_features(peaks,fs),elapsed,info)


def compare_result(result):
    """Explicit request only. Reuse selected run; isolate other detector failures."""
    info=result.detector_info or detector_info(result.config.detector)
    selected=DetectionRun(result.config.detector,result.peaks,compute_all_features(result.peaks,result.fs),
                          result.detection_elapsed_s,info)
    runs={selected.method:selected}
    errors={}
    oriented=result.raw*(-1 if result.config.invert else 1)
    for method in METHODS:
        if method in runs:
            continue
        try:
            runs[method]=run_detector(method,oriented,result.filtered,result.fs,result.config.max_bpm)
        except Exception as exc:
            errors[method]=str(exc)
    return dict(runs=runs,errors=errors,source_sha256=result.source_sha256,
                analysis_id=getattr(result,'analysis_id',None))


def positional_agreement(runs, fs, tolerance_ms=50):
    """Pairwise coincidence, NOT accuracy; neither method is a reference."""
    from itertools import combinations
    from qrs_evaluation import match_events
    rows=[]
    for left,right in combinations(runs,2):
        a,b=runs[left].peaks,runs[right].peaks
        mapping=match_events(a,b,round(tolerance_ms*fs/1000))
        paired=mapping>=0
        delta=(b[mapping[paired]]-a[paired])/fs*1000
        n=int(paired.sum())
        rows.append(dict(detector_a=NAMES[left],detector_b=NAMES[right],coincidencias=n,
                         sin_pareja_a=len(a)-n,sin_pareja_b=len(b)-n,tolerancia_ms=tolerance_ms,
                         desfase_b_menos_a_ms=float(np.median(delta)) if n else None,
                         desfase_absoluto_mediano_ms=float(np.median(abs(delta))) if n else None))
    return rows
