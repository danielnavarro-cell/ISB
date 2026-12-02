"""Fixed, accredited public-reference route; uploads/hardware never impersonate MIT-BIH."""
from pathlib import Path
import hashlib,io,json,tempfile
from time import perf_counter
import numpy as np
import pandas as pd
from p4_pipeline import AnalysisConfig,_analyze_signal
from xgboost_integration import XGBoostService,ECGMetadata,CLASSES

ASSETS=Path(__file__).with_name('ml_assets')
PUBLIC_SHA='44734e86bcac958657798509db4315151b77d07937e96ef2919c4150c7e22fe4'
PUBLIC_REFERENCES={
    '101':dict(raw_sha=PUBLIC_SHA,split='DS1 · entrenamiento',archive_sha=None),
    '100':dict(raw_sha='a5ea01b9fc6f474beb6177bfc9406260750fa7e3619650e416e371e26789d447',
               split='DS2 · resultados archivados',archive_sha='b5a0ae02b1426ca1751e94d816056d72000518b0bee53f1dd9b2485e6b7e6b7a'),
    '200':dict(raw_sha='fcef3f3e7c262c2d226d9da73796f47c9e2cf3e6a78672bf16dafb5b847a25f0',
               split='DS2 · resultados archivados',archive_sha='df78d6d909a8af14cc9bb62ee7cd059fb40889acb27aa23ad16963eab72b521f'),
}


def reference_label(record_id):
    record_id=str(record_id)
    if record_id not in PUBLIC_REFERENCES:raise ValueError('Referencia pública no autorizada.')
    return record_id+' · '+str(PUBLIC_REFERENCES[record_id]['split'])


def reference_sha(record_id):
    reference_label(record_id)
    return PUBLIC_REFERENCES[str(record_id)]['raw_sha']


def public_reference(record_id='101'):
    record_id=str(record_id);expected=reference_sha(record_id)
    content=(ASSETS/f'mitbih_{record_id}.npz').read_bytes()
    if hashlib.sha256(content).hexdigest()!=expected:raise ValueError('Referencia pública modificada.')
    with np.load(io.BytesIO(content),allow_pickle=False) as file:raw=file['raw'].copy()
    if raw.shape!=(650000,) or not np.isfinite(raw).all():raise ValueError('Referencia pública inválida.')
    meta=dict(source=f'MIT-BIH {record_id} · referencia pública',device='MIT-BIH Holter (base pública)',channel='MLII',
        unit='mV',start_s=0.,duration_s=len(raw)/360,samples=len(raw),file_duration_s=len(raw)/360,
        analysis_scope='full_record',sampling_rate_source='WFDB dataset specification',
        amplitude_calibration_verified=True,analog_band_hz=[.1,100],public_reference=True,
        public_source='https://physionet.org/content/mitdb/1.0.0/',
        license='Open Data Commons Attribution License v1.0',public_record=record_id,
        public_split=PUBLIC_REFERENCES[record_id]['split'])
    return raw,meta,content


def analyze_public_reference(*,enable_classification=True,record_id='101'):
    started=perf_counter()
    record_id=str(record_id)
    raw,meta,content=public_reference(record_id)
    config=AnalysisConfig(fs_csv=360,mains_hz=60,detector='xqrs',source_kind='public_reference')
    archive=None
    if PUBLIC_REFERENCES[record_id]['archive_sha']:
        encoded=(ASSETS/f'mitbih_{record_id}_archived.json').read_bytes()
        if hashlib.sha256(encoded).hexdigest()!=PUBLIC_REFERENCES[record_id]['archive_sha']:
            raise ValueError('Resultado público archivado modificado.')
        archive=json.loads(encoded)
        if archive['record']!=record_id or archive['raw_asset_sha256']!=reference_sha(record_id):
            raise ValueError('Resultado archivado de otra adquisición.')
    peaks=np.array([r['r_sample_original'] for r in archive['beats']],dtype=np.int64) if archive else None
    result=_analyze_signal(raw,360,meta,config,reference_sha(record_id),frozen_peaks=peaks)
    scope='DS1: demostración de entrenamiento' if record_id=='101' else 'DS2: resultado archivado, sin nueva inferencia'
    result.warnings.insert(0,f'REFERENCIA PÚBLICA MIT-BIH {record_id}: {scope}. No es el ECG de la persona evaluada; sin diagnóstico.')
    if not enable_classification:return result,content
    if archive:
        table=pd.DataFrame(archive['beats']);classified=table.classified.to_numpy(dtype=bool)
        result.classification_info=dict(family='xgboost',available=True,experimental=True,
            clinical_validation=False,quality_policy='strict',archived_result=True,
            classified=int(classified.sum()),excluded=int((~classified).sum()),detected=len(table),
            class_counts={c:int(table.loc[classified,'predicted_class'].eq(c).sum()) for c in CLASSES},
            model=archive['model'],beats=archive['beats'],timing={},
            provenance=dict(kind=archive['origin'],source_predictions_sha256=archive['source_predictions_sha256'],
                            archive_sha256=PUBLIC_REFERENCES[record_id]['archive_sha']),
            reason='DS2 ya evaluado: resultados archivados con su máscara estricta original; no nueva evaluación.')
        _attach_predicted_sequences(result)
        result.processing_elapsed_s=perf_counter()-started
        return result,content
    try:
        with tempfile.TemporaryDirectory(prefix='impulso_public_xgb_') as work:
            service=XGBoostService(output_dir=work)
            metadata=ECGMetadata(record_id,record_id,reference_sha(record_id))
            prepared=service.prepare(raw,metadata,r_samples=result.peaks,peak_source='xqrs')
            classified=service.classify(prepared,quality_policy='strict')
        table=classified.beats
        records=table.astype(object).where(table.notna(),None).to_dict(orient='records')
        counts={c:int(table.loc[table.classified,'predicted_class'].eq(c).sum()) for c in CLASSES}
        result.classification_info=dict(family='xgboost',available=True,experimental=True,
            clinical_validation=False,quality_policy='strict',classified=int(table.classified.sum()),
            excluded=int((~table.classified).sum()),detected=len(table),class_counts=counts,
            model=classified.model,beats=records,timing=classified.timing,
            reason='Referencia pública MIT-BIH MLII/mV/360 Hz acreditada; no autoriza otros dispositivos.')
        _attach_predicted_sequences(result)
    except (ValueError,OSError,RuntimeError,TimeoutError,ImportError) as exc:
        result.classification_info=dict(family='xgboost',available=False,experimental=True,
            reason='XGBoost no disponible: '+str(exc),error=True)
        result.warnings.append('Falló la clasificación experimental; se conservan ECG, picos R y RR. '+str(exc))
    result.processing_elapsed_s=perf_counter()-started
    return result,content


def _attach_predicted_sequences(result):
    """Sequence arithmetic on existing predictions, never reference validation."""
    from rhythm_adapter import experimental_pattern_summary
    info=result.classification_info
    info['source_sha256']=result.source_sha256
    info['patterns']=experimental_pattern_summary(info,result.fs,len(result.raw))


def summarize_compatibility(meta):
    """No source-name, resampling or amplitude normalization can authorize hardware."""
    if meta.get('public_reference') is True:
        return dict(policy='experimental_public_only',classification_candidate=True)
    reasons=[]
    if meta.get('unit')!='mV':reasons.append('calibración ADC→mV no acreditada')
    if meta.get('channel')!='MLII':reasons.append('equivalencia de derivación MLII no acreditada')
    if not meta.get('analog_band_hz'):reasons.append('banda analógica no acreditada')
    reasons.append('cambio de dominio sin validar')
    return dict(policy='ecg_only',classification_candidate=False,reasons=reasons)


def analyze_uploaded_ecg(content,config):
    """Local research extension; generic ECG importer and public routes unchanged."""
    from p4_pipeline import analyze_file
    from bitalino_integration import attach_bitalino_classification
    result=analyze_file(content,config)
    return attach_bitalino_classification(result)
