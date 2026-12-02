"""Shared ECG orchestration and immutable reports; ML uses a separate service."""
from dataclasses import dataclass, asdict
import hashlib
import json
from time import perf_counter
from uuid import uuid4
import numpy as np
import pandas as pd

from ecg_import import load_ecg_file, acquisition_source
from filters import preprocess_ecg, filter_morphology
from xgboost_integration import classifier_status
from qrs_integration import run_detector, detector_info, DEFAULT_DETECTOR
from classification import classify_beats, summarize_classification
from ecg_quality import assess_quality, QualityReport
from quality_inputs import quality_inputs

ANALYSIS_VERSION='impulso_retrospective_v5_bitalino_research'


@dataclass(frozen=True)
class AnalysisConfig:
    fs_csv: float = 1000
    channel: str = "auto"
    start_s: float = 0
    duration_s: float | None = None
    mains_hz: int = 60
    invert: bool = False
    max_bpm: int = 200
    rr_deviation: float = .20
    scope: str = "full_record"
    source_kind: str = "uploaded"
    detector: str = DEFAULT_DETECTOR


@dataclass
class AnalysisResult:
    raw: np.ndarray
    filtered: np.ndarray
    peaks: np.ndarray
    fs: float
    acquisition: dict
    config: AnalysisConfig
    metrics: dict
    rr_table: pd.DataFrame
    summary: dict
    warnings: list[str]
    source_sha256: str
    # Future P2/P3 boundary: one VERIFIED label per detected/reviewed beat,
    # same sample axis, model provenance and explicit quality mask required.
    # No producer is wired in P4-A; interval labels must never populate this.
    aami_labels: tuple[str, ...] | None = None
    aami_provenance: dict | None = None
    detector_info: dict | None = None
    detection_elapsed_s: float = 0
    processing_elapsed_s: float = 0
    quality: QualityReport | None = None  # full overlay is session-only; report retains summary/warnings, not AAMI
    analysis_version: str = 'legacy_unversioned'
    analysis_id: str | None = None
    morphology: np.ndarray | None = None
    morphology_plan: dict | None = None
    classification_info: dict | None = None


def analyze_file(content: bytes, config: AnalysisConfig) -> AnalysisResult:
    started=perf_counter()
    if not 40 <= config.max_bpm <= 300 or not np.isfinite(config.rr_deviation) or not 0 < config.rr_deviation < 1:
        raise ValueError("Parametros del detector o de la regla RR invalidos.")
    if config.scope not in ('full_record','segment') or config.source_kind not in ('uploaded','synthetic'):
        raise ValueError("Alcance o procedencia del análisis no válidos.")
    if config.scope == 'full_record':
        if config.start_s != 0 or config.duration_s is not None:
            raise ValueError("El análisis completo no admite inicio/duración de recorte. Usa la ventana de visualización.")
        raw, fs, meta = load_ecg_file(content, config.fs_csv, config.channel, full_record=True)
    else:
        raw, fs, meta = load_ecg_file(content, config.fs_csv, config.channel, config.start_s,
                                     config.duration_s or 30, windowed=True)
        meta['analysis_scope'] = 'segment'
    quality_meta,counters=quality_inputs(content,meta)
    return _analyze_signal(raw,fs,meta,config,hashlib.sha256(content).hexdigest(),
                           quality_meta=quality_meta,counters=counters,started=started)


def _analyze_signal(raw,fs,meta,config,source_sha256,*,quality_meta=None,counters=None,started=None,frozen_peaks=None):
    """Shared orchestration; callers must validate their own import provenance."""
    started=perf_counter() if started is None else started
    oriented=raw * (-1 if config.invert else 1)
    filtered = preprocess_ecg(oriented, fs, mains=config.mains_hz)
    morphology,plan=filter_morphology(oriented,fs,mains=config.mains_hz,
                                     source=acquisition_source(meta),unit=meta['unit'],analog_band=meta.get('analog_band_hz'))
    if frozen_peaks is None:
        detection=run_detector(config.detector,oriented,filtered,fs,config.max_bpm)
    else:
        # Only the hash-verified public catalog supplies archived detector output.
        # Uploads never take this branch. No new QRS detection or ML evaluation.
        from qrs_integration import DetectionRun
        from features import compute_all_features
        peaks=np.asarray(frozen_peaks)
        if (config.source_kind!='public_reference' or config.detector!='xqrs' or peaks.ndim!=1
                or peaks.dtype.kind not in 'iu' or np.any(np.diff(peaks)<=0)
                or np.any(peaks<0) or np.any(peaks>=len(raw))):
            raise ValueError('Índices públicos archivados incompatibles.')
        info=detector_info('xqrs')
        info.update(archived=True,processing='Picos XQRS archivados sobre el original; sin nueva detección ni inferencia.')
        detection=DetectionRun('xqrs',peaks,compute_all_features(peaks,fs),0.,info)
    peaks,features=detection.peaks,detection.features
    rr = features["rr_intervals_ms"]
    labels = classify_beats(rr, deviation_threshold=config.rr_deviation)
    summary = summarize_classification(labels)
    neutral = ["Dentro del umbral RR" if label == "Normal" else "Fuera del umbral RR" for label in labels]
    table = pd.DataFrame(dict(intervalo=np.arange(1, len(rr)+1),
                              inicio_s=meta["start_s"]+peaks[:-1]/fs,
                              fin_s=meta["start_s"]+peaks[1:]/fs, rr_ms=rr,
                              desviacion_relativa=np.abs(rr-np.mean(rr))/np.mean(rr) if len(rr) else [],
                              regla_rr=neutral))
    metrics = dict(bpm=float(features["bpm"]) if len(rr) else None,
                   sdnn_rr_ms=float(features["hrv_sdnn_ms"]) if len(rr)>1 else None,
                   n_peaks=int(features["n_latidos"]), n_rr=len(rr),
                   mean_rr_ms=float(np.mean(rr)) if len(rr) else None)
    warnings = ["Los picos son detecciones automaticas sin verificacion manual; la regla RR no confirma arritmias."]
    warnings.extend(detection.info['limitations'])
    if config.detector!='find_peaks':
        warnings.append('El detector procesa el original con su filtrado interno; BPM máximo no se aplica a este método.')
    warnings.extend(plan.limitations)
    if not len(rr):warnings.append('FC y RR medio no disponibles: se requieren al menos dos picos válidos.')
    elif len(rr)==1:warnings.append('FC estimada con un solo intervalo RR; evidencia insuficiente para caracterizar el ritmo.')
    if len(rr)<2: warnings.append("Intervalos RR insuficientes para estimar su dispersion.")
    if meta['source']=='CSV':
        warnings.append('CSV: frecuencia introducida manualmente; RR y FC son nominales bajo esa configuración. Las unidades originales no implican calibración en mV.')
    if config.duration_s is not None and meta["duration_s"] + 1/fs < config.duration_s:
        warnings.append("El tramo llega al final del archivo; se informa la duracion disponible.")
    if config.mains_hz and config.mains_hz >= fs/2:
        warnings.append("El notch se omite por estar en o sobre Nyquist; no corrige aliasing previo.")
    quality=assess_quality(raw,fs,meta['unit'],metadata=quality_meta,counters=counters,
                           start_sample=round(meta['start_s']*fs))
    counts=quality.summary['window_counts']
    affected=counts['invalid']+counts['compromised']
    if affected:
        warnings.append(f'Calidad técnica experimental: {affected} ventana(s) con indicadores; revisar candidatos e intervalos. No confirma alteración clínica.')
    if counts['invalid']:
        for name in ('bpm','mean_rr_ms','sdnn_rr_ms'):metrics[name]=None
        warnings.append('Mediciones agregadas no disponibles: existen ventanas técnicamente inválidas. Los candidatos y RR se conservan solo para revisión.')
    return AnalysisResult(raw, filtered, peaks, fs, meta, config, metrics, table, summary,
                          warnings, source_sha256,
                          detector_info=detection.info,detection_elapsed_s=detection.elapsed_s,
                          processing_elapsed_s=perf_counter()-started,quality=quality,
                          analysis_version=ANALYSIS_VERSION,analysis_id=uuid4().hex,
                          morphology=morphology,morphology_plan=plan.as_dict())


def display_signal(result):
    """New visual representation; historical objects retain their saved signal."""
    y=getattr(result,'morphology',None)
    return result.filtered if y is None else y


def display_indices(result, start_s, end_s, max_points=6000):
    """Min/max envelopes for display only; markers use exact peaks separately.

    Recomputed for the selected viewport; no reduced arrays enter analysis.
    Not a resampling filter and not a replacement for detailed original data.
    """
    if max_points < 16 or end_s <= start_s:
        raise ValueError("Ventana visible o limite de puntos invalido.")
    origin = result.acquisition["start_s"]
    a = max(0, int(np.floor((start_s-origin)*result.fs)))
    b = min(len(result.raw), int(np.ceil((end_s-origin)*result.fs))+1)
    if b <= a: return np.array([], dtype=int)
    if b-a <= max_points: return np.arange(a,b)
    peaks = result.peaks[(result.peaks>=a)&(result.peaks<b)]
    # Markers are drawn independently at exact indices. A long overview must
    # not expand its line envelope indefinitely to include every marker.
    if len(peaks) > max_points//3:
        peaks = np.array([],dtype=int)
    buckets = max(1,(max_points-len(peaks)-2)//4)
    bounds = np.linspace(a,b,buckets+1,dtype=int)
    chosen = [a,b-1,*peaks.tolist()]
    for lo,hi in zip(bounds[:-1],bounds[1:]):
        if hi>lo:
            for signal in (result.raw,display_signal(result)):
                chosen.extend([lo+int(np.argmin(signal[lo:hi])),lo+int(np.argmax(signal[lo:hi]))])
    return np.unique(np.asarray(chosen,dtype=int))


def report_dict(result, alias="Registro ECG"):
    info=result.detector_info or detector_info(result.config.detector)
    return dict(application="IMPULSO P4-A",record_alias=alias,source_sha256=result.source_sha256,
                analysis_version=getattr(result,'analysis_version','legacy_unversioned'),
                analysis_id=getattr(result,'analysis_id',None),r_peaks_samples=result.peaks.tolist(),
                acquisition={**result.acquisition, "sampling_rate_hz": result.fs},
                parameters=asdict(result.config),metrics=result.metrics,
                quality_summary=result.quality.summary if result.quality is not None else None,
                analysis_scope=result.acquisition.get('analysis_scope','segment'),
                source_kind=result.config.source_kind,
                filtering=dict(bandpass_hz=[0.5, 40], butterworth_order=4,
                               notch_hz=result.config.mains_hz, notch_quality=30,
                               zero_phase=True, scope=result.acquisition.get('analysis_scope','segment'),
                               morphology_display=getattr(result,'morphology_plan',None),
                               role='find_peaks_detection' if result.config.detector=='find_peaks' else 'reference_only',
                               display_signal='morphology'),
                classification=getattr(result,'classification_info',None) or dict(classifier_status(),
                    reason='Clasificación no disponible: entrada sin compatibilidad MLII/mV/360 Hz acreditada; se conserva análisis ECG.'),
                detector=info['name'],detector_info=info,
                timing=dict(detection_s=result.detection_elapsed_s,processing_s=result.processing_elapsed_s),
                rr_rule=dict(kind="preliminar por intervalo, no AAMI",reference="media global del registro" if result.acquisition.get('analysis_scope')=='full_record' else "media global del tramo",
                             deviation_threshold=result.config.rr_deviation,
                             outside_threshold_count=int((result.rr_table.regla_rr=="Fuera del umbral RR").sum())),
                aami_status='experimental_xgboost' if (getattr(result,'classification_info',None) or {}).get('available') else 'no_disponible',
                rhythm_patterns_status=("secuencias_experimentales_de_predicciones" if
                    ((getattr(result,'classification_info',None) or {}).get('patterns') or {}).get('available')
                    else "no_evaluados_sin_etiquetas_AAMI_verificadas"),
                cautions=result.warnings+[
                    "SDNN calculada sobre RR sin depuracion de artefactos; no equivale a HRV clinica.",
                    "Filtrado de fase cero fuera de línea; no es monitorizacion continua.",
                    "Apoyo experimental a revision; no sustituye triaje ni ECG diagnostico de 12 derivaciones."],
                rr_intervals=result.rr_table.to_dict(orient="records"))


def matches_stored_analysis(result, report):
    """Only a matching immutable snapshot may back the Results page.

    Missing legacy identity means show the stored report, never recompute it.
    """
    return (bool(getattr(result,'analysis_id',None))
            and result.analysis_id==report.get('analysis_id')
            and result.analysis_version==report.get('analysis_version')
            and result.source_sha256==report.get('source_sha256')
            and asdict(result.config)==report.get('parameters')
            and result.fs==report.get('acquisition',{}).get('sampling_rate_hz')
            and result.peaks.tolist()==report.get('r_peaks_samples')
            and result.metrics==report.get('metrics')
            and (getattr(result,'classification_info',None)==report.get('classification')
                 if getattr(result,'classification_info',None) is not None or report.get('classification',{}).get('available') else True))


def report_json(result, alias="Registro ECG"):
    return json.dumps(report_dict(result,alias),ensure_ascii=False,indent=2,allow_nan=False).encode("utf-8")


def report_text(result, alias="Registro ECG"):
    report = report_dict(result,alias)
    lines = ["IMPULSO / Resumen experimental",alias,
             f"Detector: {report['detector']} | versión: {report['detector_info']['version']}",
             f"Análisis: {report['analysis_version']} | ID: {report['analysis_id'] or 'no registrado'}",
             f"Fuente: {result.acquisition['source']} | canal: {result.acquisition['channel'] or 'columna unica'}",
             f"Muestreo: {result.fs:g} Hz | unidades: {result.acquisition['unit']}",
             f"Inicio: {result.acquisition['start_s']:g} s | duracion: {result.acquisition['duration_s']:g} s",
             "Configuracion: "+json.dumps(report['parameters'],ensure_ascii=False),
             "Metricas: "+json.dumps(result.metrics,ensure_ascii=False),
             "Regla RR preliminar: "+json.dumps(report['rr_rule'],ensure_ascii=False),
             ('XGBoost experimental: '+json.dumps({k:report['classification'][k]
                 for k in ('classified','excluded','class_counts','model')},ensure_ascii=False)
              if report['classification'].get('available') else 'AAMI: no disponible. '+report['classification']['reason']),
             "Patrones: no evaluados sin etiquetas verificadas.",*report['cautions'],
             "SHA-256 del archivo: "+result.source_sha256]
    return "\n".join(lines).encode("utf-8")
