"""Traceable OFFLINE ECG feature production; inspection only, no classifier.

Uses the protected filter/extractor unchanged. No annotations/labels are inputs
to predictive columns. All R events stay in RR context before eligibility masks.
An absent QualityReport means raw ECG quality is UNASSESSED, not acceptable or
physiologically normal. Legacy FeatureBatch.quality_valid then denotes numeric
eligibility only; the separate row metadata makes this limitation explicit.
"""
from dataclasses import dataclass
import hashlib
import json
from numbers import Real
from pathlib import Path

import numpy as np
import pandas as pd

from ecg_import import validate_signal, MAX_RECORD_SAMPLES
from ecg_quality import QualityReport, beat_validity_mask
from features import FEATURE_COLUMNS, PRE_S, POST_S, N_WINDOW, LOCAL_RR_BEATS
from features import extract_beat_features, validate_feature_frame
from filters import preprocess_ecg
from model_metadata import read_verified_manifest, sha256_file
from rf_integration import OriginalContext, FeatureBatch, bind_feature_provenance
from rf_integration import feature_extractor_sha256, preprocessor_sha256, MODEL_B_PATH, MODEL_B_SHA256
from rhythm_adapter import r_peaks_fingerprint
from rhythm_patterns import validate_r_indices

PRODUCER_VERSION='impulso_feature_producer_v1'
SCOPE='feature_inspection_only'


class FeatureProductionError(ValueError):
    """Explicit unsupported input/provenance; no silent conversion or repair."""


def _need(condition,message):
    if not condition:raise FeatureProductionError(message)


def _json(value):
    try:return json.loads(json.dumps(value,sort_keys=True,allow_nan=False))
    except (TypeError,ValueError) as exc:
        raise FeatureProductionError('La procedencia debe ser JSON finito.') from exc


def _digest(value):
    return hashlib.sha256(json.dumps(_json(value),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _real_signal(signal):
    x=np.asarray(signal)
    _need(x.ndim==1 and x.dtype.kind in 'iuf','La senal debe ser un vector numerico real, no booleanos/texto/complejos.')
    _need(np.isfinite(x).all(),'La senal contiene NaN o infinitos; no se imputa.')
    return np.array(x,dtype='<f8',copy=True)


def signal_fingerprint(signal):
    """Canonical float64-LE physical sample values, no amplitude transformation."""
    return hashlib.sha256(_real_signal(signal).tobytes()).hexdigest()


@dataclass(frozen=True)
class SignalMetadata:
    evaluation_id: str
    record_id: str
    fs: float
    unit: str
    lead: str
    source_provenance: dict
    patient_id: str | None = None


@dataclass(frozen=True)
class ProducedFeatures:
    batch: FeatureBatch                     # eligible rows only; original R index
    all_features: pd.DataFrame               # all events, including excluded/nonfinite rows
    row_metadata: pd.DataFrame               # identities/times/eligibility; never predictors
    provenance: dict
    inference_authorized: bool = False


def producer_contract():
    """Read/hash/validate the existing B sidecar; never deserialize its model."""
    manifest=read_verified_manifest(MODEL_B_PATH)
    _need(manifest['model_sha256']==MODEL_B_SHA256,'El manifiesto no corresponde al modelo B autorizado.')
    prep=manifest['preprocessing']
    expected=dict(fs=360,signal_unit='mV',lead='MLII',bandpass_hz=[.5,40],notch_hz=60,
                  zero_phase=True,butterworth_order=4,notch_Q=30,invert=False,
                  pre_s=PRE_S,post_s=POST_S,window_points=N_WINDOW,causal=False,amplitude_normalization=None)
    _need(all(prep.get(k)==v for k,v in expected.items()),'La receta B no coincide con el DSP documentado.')
    _need(manifest['source_sha256']['Software_/features.py']==feature_extractor_sha256()
          and manifest['source_sha256']['Software_/filters.py']==preprocessor_sha256(),
          'Filtro o extractor protegidos distintos de los del modelo.')
    return dict(producer_version=PRODUCER_VERSION,scope=SCOPE,inference_authorized=False,
        feature_columns=FEATURE_COLUMNS.copy(),feature_count=109,fs=360,unit='mV',lead='MLII',
        preprocessing=dict(bandpass_hz=[.5,40],notch_hz=60,zero_phase=True,
                           butterworth_order=4,notch_quality=30,invert=False),
        causal=False,requires_future_context=['rr_next','centred_rr_local','post_R_window'],
        pre_s=PRE_S,post_s=POST_S,window_points=N_WINDOW,rr_policy='all_beat_events_v2',
        rr_local_intervals=LOCAL_RR_BEATS,transformation_policy='none; native polarity; original physical mV',
        minimum_signal_s=5,maximum_samples=MAX_RECORD_SAMPLES,
        window_edge_policy='protected extractor edge padding; incomplete windows flagged; optional eligibility exclusion',
        rr_edge_policy='protected extractor copies available RR; fewer than two events are ineligible',
        quality_policy='numeric eligibility is separate from optional technical QualityReport; no physiological assurance',
        extractor_sha256=feature_extractor_sha256(),preprocessor_sha256=preprocessor_sha256(),
        producer_sha256=sha256_file(Path(__file__)),model_recipe_sha256=sha256_file(Path(str(MODEL_B_PATH)+'.json')))


def produce_feature_batch(signal,r_peaks,metadata,*,peak_source,peak_provenance,
                          eligibility_mask=None,exclusion_reasons=None,
                          quality_report=None,quality_signal_sha256=None,require_complete_windows=False):
    """Return inspectable features; NEVER authorize inference on generated rows.

    Labels are deliberately absent. Upstream may supply a boolean exclusion
    mask (e.g. Q in public reference data); it is applied AFTER full extraction.
    Default border padding/RR copying matches training, without erasing warnings.
    Optional quality masks reuse ecg_quality's whole-window/centred-RR support.
    """
    contract=producer_contract()
    _need(isinstance(metadata,SignalMetadata),'Se requiere SignalMetadata.')
    _need(all(isinstance(v,str) and bool(v.strip()) for v in (metadata.evaluation_id,metadata.record_id)),
          'Identidad de registro/evaluacion incompleta.')
    _need(metadata.patient_id is None or isinstance(metadata.patient_id,str) and bool(metadata.patient_id.strip()),
          'Identidad de paciente invalida; puede omitirse solo conservando evaluacion/registro.')
    _need(isinstance(metadata.fs,Real) and not isinstance(metadata.fs,bool)
          and np.isfinite(metadata.fs) and metadata.fs==contract['fs'],'Se requieren 360 Hz documentados; no se remuestrea.')
    _need(metadata.unit==contract['unit'],'Se requieren mV documentados; no se convierte ADC.')
    _need(metadata.lead==contract['lead'],'Se requiere MLII documentada; no se deduce de un canal.')
    _need(peak_source in ('annotated','detected'),'El origen R debe ser annotated o detected, explicitamente.')
    _need(isinstance(require_complete_windows,bool),'Politica de ventanas no valida.')
    raw=_real_signal(signal)
    validate_signal(raw,metadata.fs,max_samples=MAX_RECORD_SAMPLES)  # existing five-second/constant limits
    raw_sha=hashlib.sha256(raw.tobytes()).hexdigest()
    source=_json(metadata.source_provenance)
    _need(isinstance(source,dict) and all(isinstance(source.get(k),str) and source[k].strip() for k in ('source','version')),
          'Faltan fuente/version de adquisicion.')
    _need(source.get('signal_stage')=='original' and source.get('signal_sha256')==raw_sha,
          'Se requiere la senal original con su hash; no se vuelve a filtrar una representacion declarada filtrada.')
    _need(all(source.get(k)==v for k,v in dict(record_id=metadata.record_id,patient_id=metadata.patient_id,
              fs=metadata.fs,unit=metadata.unit,lead=metadata.lead).items()),'Metadatos originales y procedencia no corresponden.')
    _need(not source.get('transformations'), 'Esta etapa no admite calibraciones/remuestreos nuevos.')
    r=validate_r_indices(r_peaks,len(raw))
    _need(len(r)>0,'No hay eventos R para producir caracteristicas.')
    rp=_json(peak_provenance)
    _need(isinstance(rp,dict) and all(isinstance(rp.get(k),str) and rp[k].strip() for k in ('method','version')),
          'Faltan metodo/version de los indices R.')
    _need(rp.get('signal_sha256')==raw_sha and rp.get('r_peaks_sha256')==r_peaks_fingerprint(r),
          'Los picos R no estan vinculados a la senal original.')
    n=len(r)
    keep=np.ones(n,dtype=bool) if eligibility_mask is None else np.asarray(eligibility_mask)
    _need(keep.shape==(n,) and keep.dtype.kind=='b','La elegibilidad requiere una mascara booleana por evento R.')
    supplied=(None,)*n if exclusion_reasons is None else tuple(exclusion_reasons)
    _need(len(supplied)==n and all((reason is None if ok else isinstance(reason,str) and bool(reason.strip()))
          for ok,reason in zip(keep,supplied)),'Cada exclusion previa requiere motivo y los eventos retenidos no deben tenerlo.')

    filtered=preprocess_ecg(raw,metadata.fs,mains=contract['preprocessing']['notch_hz'])
    _need(np.isfinite(filtered).all(),'El filtrado produjo valores no finitos; no se imputa.')
    all_features=extract_beat_features(filtered,r,metadata.fs)  # ALL events before every eligibility mask
    all_features.index=pd.Index(r,name='r_sample_original')
    _need(list(all_features.columns)==FEATURE_COLUMNS and all_features.shape==(n,109),'El extractor no produjo el esquema autorizado.')
    numeric=np.isfinite(all_features.to_numpy(dtype=float)).all(axis=1)
    complete=(r>=round(PRE_S*metadata.fs)) & (r+round(POST_S*metadata.fs)<len(raw))
    rr_available=np.full(n,n>=2,dtype=bool)
    quality_assessed=quality_report is not None
    technical_quality=np.ones(n,dtype=bool)
    quality_detail=None
    if quality_assessed:
        _need(isinstance(quality_report,QualityReport) and quality_signal_sha256==raw_sha,
              'El informe de calidad debe estar vinculado a esta senal.')
        _need(quality_report.fs==metadata.fs and quality_report.unit==metadata.unit
              and quality_report.start_sample==0 and quality_report.observed_samples==len(raw)
              and quality_report.pending_samples==0,'El informe de calidad no cubre la adquisicion original completa.')
        technical_quality=beat_validity_mask(quality_report,r)
        quality_detail=_json(quality_report.to_dict())
    quality_valid=numeric & technical_quality
    processable=keep & quality_valid & rr_available
    if require_complete_windows:processable &= complete
    reasons=[];warnings=[]
    for i in range(n):
        why=[];warn=[]
        if not keep[i]:why.append(supplied[i])
        if not rr_available[i]:why.append('insufficient_rr_context')
        if not numeric[i]:why.append('nonfinite_generated_features')
        if quality_assessed and not technical_quality[i]:why.append('technical_quality_support_not_eligible')
        if not complete[i]:
            warn.append('incomplete_window_padded_by_original_recipe')
            if require_complete_windows:why.append('incomplete_window_excluded_by_policy')
        if i==0 or i==n-1:warn.append('rr_edge_copy_or_unavailable_original_recipe')
        if not quality_assessed:warn.append('raw_signal_quality_not_assessed')
        reasons.append(None if processable[i] else '; '.join(why))
        warnings.append('; '.join(warn))
    X=all_features.loc[processable].copy(deep=True)
    validate_feature_frame(X)
    identity=dict(evaluation_id=metadata.evaluation_id,record_id=metadata.record_id,patient_id=metadata.patient_id)
    context=OriginalContext(metadata.evaluation_id,raw_sha,metadata.fs,metadata.unit,metadata.lead,len(raw),r_peaks_fingerprint(r),'uploaded')
    representation=dict(fs=metadata.fs,unit=metadata.unit,lead=metadata.lead,n_samples=len(raw),
        preprocessing=contract['preprocessing'],transformations=[],producer_scope=SCOPE,
        inference_authorized=False,producer_version=PRODUCER_VERSION,source_identity=identity,
        quality_scope='technical_quality_report' if quality_assessed else 'numerical_eligibility_only; raw_SQI_unassessed')
    bound=bind_feature_provenance(context,r,X,r.copy(),representation,quality_valid,processable,tuple(reasons),peak_source=peak_source)
    batch=FeatureBatch(context,r,X,r.copy(),representation,quality_valid,processable,tuple(reasons),bound)
    rows=pd.DataFrame(dict(evaluation_id=metadata.evaluation_id,record_id=metadata.record_id,
        patient_id=metadata.patient_id,original_time_s=r/metadata.fs,numerically_valid=numeric,
        window_complete=complete,rr_context_sufficient=rr_available,
        signal_quality_assessed=quality_assessed,
        signal_quality_eligible=pd.array(technical_quality if quality_assessed else [None]*n,dtype='boolean'),
        eligible_for_inspection_batch=processable,exclusion_reason=reasons,warnings=warnings),index=all_features.index)
    provenance=dict(producer_version=PRODUCER_VERSION,producer_contract_sha256=_digest(contract),
        identity=identity,signal_sha256=raw_sha,filtered_signal_sha256=signal_fingerprint(filtered),
        all_features_sha256=hashlib.sha256(json.dumps(FEATURE_COLUMNS).encode()
            +r.astype('<i8').tobytes()+all_features.to_numpy(dtype='<f8').tobytes()).hexdigest(),
        source_provenance=source,peak_source=peak_source,peak_provenance=rp,
        all_R_context_sha256=r_peaks_fingerprint(r),rr_policy='all_beat_events_v2',
        quality_assessed=quality_assessed,quality_report=quality_detail,
        numerical_valid_rows=int(numeric.sum()),generated_nonfinite_values=int((~np.isfinite(all_features.to_numpy(dtype=float))).sum()),
        require_complete_windows=require_complete_windows,inference_authorized=False)
    return ProducedFeatures(batch,all_features,rows,provenance)
