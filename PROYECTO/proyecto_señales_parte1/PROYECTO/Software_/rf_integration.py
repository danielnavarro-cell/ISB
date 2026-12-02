"""P4 RF validation and explicit OFFLINE experimental execution.

Synthetic entrypoints remain test-only. ExperimentalModelB authorizes only the
pinned local B artefact and frozen annotated MIT-BIH DS2 feature rows. It never
activates Streamlit, patient classification or rhythm patterns. No extraction,
calibration, resampling or training is performed here; loading is lazy through
P2's existing loader, after all input/identity/provenance checks.
"""
from dataclasses import dataclass, asdict
from importlib.metadata import version
from numbers import Real, Integral
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import numpy as np
import pandas as pd

import features as feature_module
from features import FEATURE_COLUMNS, validate_feature_frame, PRE_S, POST_S, N_WINDOW
from model_metadata import validate_manifest, read_verified_manifest, sha256_file
from rhythm_patterns import validate_r_indices
from rhythm_adapter import r_peaks_fingerprint, label_binding, analyze_result_patterns

CONTRACT_VERSION='impulso_p4_rf_contract_v1'
RF_UNAVAILABLE='Clasificación RF no disponible: requiere un modelo real, compatible y verificado.'
CLASSES=frozenset({'N','S','V','F'})
ADC_CHANNELS=frozenset(f'A{i}' for i in range(1,7))


class IntegrationError(ValueError):
    """Technical blocking reason, safe to display instead of a prediction."""


@dataclass(frozen=True)
class OriginalContext:
    evaluation_id: str
    signal_sha256: str
    fs: float
    unit: str
    lead: str | None
    n_samples: int
    r_peaks_sha256: str
    source_kind: str  # synthetic or uploaded; not the operator's demo/login mode


@dataclass(frozen=True)
class FeatureBatch:
    context: OriginalContext
    r_peaks: np.ndarray                  # ALL original samples, including excluded beats
    features: pd.DataFrame               # processable rows only; 109 columns
    representation_r_peaks: np.ndarray   # ALL mapped peaks on classification grid
    representation: dict                # fs/unit/lead/n_samples/preprocessing/transformations
    quality_valid: np.ndarray
    processable: np.ndarray
    exclusion_reasons: tuple[str | None,...]
    provenance: dict


@dataclass(frozen=True)
class BeatPrediction:
    beat_index: int
    original_r_sample: int
    original_time_s: float
    label: str | None
    quality_valid: bool
    processable: bool
    exclusion_reason: str | None
    model_id: str
    model_version: str


@dataclass(frozen=True)
class ClassificationResult:
    context: OriginalContext
    beats: tuple[BeatPrediction,...]
    provenance: dict


def _require(condition, message):
    if not condition:
        raise IntegrationError(message)


def _json(value):
    try:
        return json.loads(json.dumps(value,allow_nan=False,sort_keys=True))
    except (TypeError,ValueError) as exc:
        raise IntegrationError('Los metadatos deben ser JSON finito y serializable.') from exc


def _digest(value):
    return hashlib.sha256(json.dumps(_json(value),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _sha(value):
    return isinstance(value,str) and len(value)==64 and all(c in '0123456789abcdef' for c in value)


def feature_extractor_sha256():
    return hashlib.sha256(Path(feature_module.__file__).read_bytes()).hexdigest()


def preprocessor_sha256():
    return hashlib.sha256(Path(__file__).with_name('filters.py').read_bytes()).hexdigest()


def _positive(value):
    return isinstance(value,Real) and not isinstance(value,bool) and np.isfinite(value) and value>0


def _context(context):
    _require(isinstance(context,OriginalContext),'Se requiere OriginalContext.')
    _require(isinstance(context.evaluation_id,str) and bool(context.evaluation_id.strip()),'Falta el identificador de evaluación.')
    _require(_sha(context.signal_sha256) and _sha(context.r_peaks_sha256),'Huellas de señal o picos originales inválidas.')
    _require(_positive(context.fs),'Frecuencia original inválida.')
    _require(isinstance(context.n_samples,Integral) and not isinstance(context.n_samples,bool) and context.n_samples>0,'Número de muestras original inválido.')
    _require(context.unit in ('mV','ADC','u. originales'),'Unidades originales no documentadas.')
    _require(context.lead is None or isinstance(context.lead,str) and bool(context.lead.strip()),'Derivación original inválida.')
    _require(context.lead is None or context.lead.strip().upper() not in ADC_CHANNELS,
             'A1–A6 son canales ADC, no identifican una derivación ECG.')
    _require(context.source_kind in ('synthetic','uploaded'),'Procedencia de señal inválida.')


def context_from_analysis(result, evaluation_id, *, lead=None):
    """No modification of AnalysisResult. Initial RF contract: full records only.

    Channel A2 is NEVER inferred to be lead II. CSV units stay unknown.
    """
    _require(result.acquisition.get('analysis_scope')=='full_record' and result.acquisition['start_s']==0,
             'El contrato RF inicial requiere un análisis retrospectivo completo, no un segmento.')
    peaks=validate_r_indices(result.peaks,result.acquisition['samples'])
    context=OriginalContext(evaluation_id,result.source_sha256,float(result.fs),result.acquisition['unit'],
                            lead,result.acquisition['samples'],r_peaks_fingerprint(peaks),result.config.source_kind)
    _context(context)
    return context


def _frame(frame):
    try:
        validate_feature_frame(frame)  # existing TAREA 02 validator, no reorder/coercion
    except (ValueError,TypeError) as exc:
        raise IntegrationError(str(exc)) from exc
    _require(frame.shape[1]==109 and len(FEATURE_COLUMNS)==109,'Se requieren exactamente 109 características.')
    _require(not any(pd.api.types.is_bool_dtype(t) for t in frame.dtypes),'Las características deben ser numéricas reales; flags como enteros, no booleanos.')
    _require(frame.index.name=='r_sample_original' and frame.index.is_unique,'El índice de filas debe ser r_sample_original, único.')
    validate_r_indices(frame.index.to_numpy())


def _feature_hash(frame):
    _frame(frame)
    digest=hashlib.sha256(b'IMPULSO:features:float64-le:v1\n')
    digest.update(json.dumps(FEATURE_COLUMNS).encode())
    digest.update(frame.index.to_numpy(dtype='<i8').tobytes())
    digest.update(frame.to_numpy(dtype='<f8').tobytes())
    return digest.hexdigest()


def bind_feature_provenance(context, r_peaks, frame, representation_r_peaks, representation,
                            quality_valid, processable, exclusion_reasons, *, peak_source):
    """Upstream producer binds the extracted table; does not attest its truth.

    Compute RR context on ALL beat events before selecting processable rows.
    Neither this helper nor a valid hash substitutes for calibrated extraction.
    """
    _require(peak_source in ('detected','annotated'),'Distingue picos detectados de anotados.')
    _context(context)
    return dict(context=asdict(context),features_sha256=_feature_hash(frame),
                rr_policy='all_beat_events_v2',rr_context_sha256=r_peaks_fingerprint(r_peaks),
                representation_peaks_sha256=r_peaks_fingerprint(representation_r_peaks),
                representation_sha256=_digest(representation),
                quality_sha256=_digest(np.asarray(quality_valid).tolist()),
                processable_sha256=_digest(np.asarray(processable).tolist()),
                exclusion_sha256=_digest(list(exclusion_reasons)),peak_source=peak_source,
                extractor_sha256=feature_extractor_sha256(),preprocessor_sha256=preprocessor_sha256())


def validate_model_metadata(metadata):
    """Validate P2's existing v2 manifest plus a separate deployment contract.

    No sidecar retrofitting, filesystem model discovery or joblib imports.
    Successful metadata checks do NOT activate production execution.
    """
    m=_json(metadata)
    required={'contract_version','model_id','version','artifact_sha256','purpose','p2_manifest',
              'input_spec','extractor_sha256','preprocessor_sha256','permitted_transformations','supported_peak_sources'}
    _require(isinstance(m,dict) and required<=set(m),'Contrato de modelo incompleto.')
    _require(m['contract_version']==CONTRACT_VERSION,'Versión de contrato RF incompatible.')
    _require(all(isinstance(m[k],str) and m[k].strip() for k in ('model_id','version')),'Identificador/versión de modelo ausentes.')
    _require(m['purpose'] in ('synthetic_test','candidate_real'),'Finalidad del artefacto desconocida.')
    _require(_sha(m['artifact_sha256']) and m['extractor_sha256']==feature_extractor_sha256(),'Hash del artefacto o versión del extractor incompatible.')
    manifest=m['p2_manifest']
    _require(isinstance(manifest,dict),'Manifiesto P2 inválido.')
    try:
        validate_manifest(manifest)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise IntegrationError(f'Manifiesto P2 incompatible: {exc}') from exc
    _require(all(isinstance(manifest.get(k),dict) for k in ('source_sha256','versions','preprocessing')),
             'Procedencia/versiones/preprocesamiento P2 incompletos.')
    _require(manifest.get('model_sha256')==m['artifact_sha256'],'El hash del modelo no coincide entre contratos.')
    _require(manifest['source_sha256'].get('Software_/features.py')==m['extractor_sha256'],'El extractor no coincide con la procedencia del entrenamiento.')
    _require(m['preprocessor_sha256']==preprocessor_sha256()
             and manifest['source_sha256'].get('Software_/filters.py')==m['preprocessor_sha256'],
             'La implementación del preprocesamiento no coincide con el entrenamiento.')
    _require(all(manifest['versions'].get(p)==version(p) for p in ('numpy','scikit-learn','joblib')),'Versiones del artefacto incompatibles con el entorno.')
    spec=m['input_spec']
    _require(isinstance(spec,dict),'Especificación de entrada inválida.')
    prep=spec.get('preprocessing',{})
    _require(_positive(spec.get('fs')) and spec.get('unit')=='mV','El modelo debe declarar fs y unidades calibradas mV.')
    _require(isinstance(spec.get('leads'),list) and bool(spec['leads']) and all(isinstance(s,str) and s.strip() for s in spec['leads']),'Faltan derivaciones admitidas explícitamente; canal no equivale a derivación.')
    _require(len(spec['leads'])==len(set(spec['leads'])),'Derivaciones duplicadas en el contrato.')
    _require(not any(s.strip().upper() in ADC_CHANNELS for s in spec['leads']),
             'El modelo debe declarar derivaciones ECG, no canales A1–A6.')
    expected=dict(bandpass_hz=[.5,40],notch_hz=60,zero_phase=True,butterworth_order=4,notch_quality=30,invert=False)
    _require(prep==expected,'Preprocesamiento del modelo no soportado por este contrato inicial.')
    trained=manifest['preprocessing']
    _require(trained.get('fs')==spec['fs'] and trained.get('signal_unit')==spec['unit']
             and all(trained.get(k)==prep[k] for k in ('bandpass_hz','notch_hz','zero_phase'))
             and trained.get('pre_s')==PRE_S and trained.get('post_s')==POST_S
             and trained.get('window_points')==N_WINDOW and trained.get('causal') is False,
             'Especificación de entrada distinta de la usada al entrenar/extractar.')
    _require(isinstance(m['supported_peak_sources'],list) and bool(m['supported_peak_sources'])
             and set(m['supported_peak_sources'])<={'detected','annotated'},'Falta política explícita para picos anotados/detectados.')
    _require(isinstance(m['permitted_transformations'],list),'Falta lista de transformaciones revisadas (vacía si ninguna).')
    for t in m['permitted_transformations']:
        _require(isinstance(t,dict) and t.get('kind') in ('calibration','resampling') and t.get('reviewed') is True
                 and isinstance(t.get('id'),str) and bool(t['id'].strip())
                 and isinstance(t.get('method'),str) and bool(t['method'].strip())
                 and isinstance(t.get('reviewed_by'),str) and bool(t['reviewed_by'].strip())
                 and _sha(t.get('parameters_sha256')) and _sha(t.get('evidence_sha256')),
                 'Transformación sin parámetros/procedencia/revisión explícita.')
    return m


def validate_batch(batch: FeatureBatch, metadata, *, expected_context: OriginalContext):
    """Validate every array/binding BEFORE the predictor can receive a row."""
    _context(expected_context);_context(batch.context)
    _require(batch.context==expected_context,'Evaluación/señal distinta de la solicitud actual; se bloquea mezcla de resultados.')
    m=validate_model_metadata(metadata)
    c=batch.context;r=validate_r_indices(batch.r_peaks,c.n_samples);n=len(r)
    _require(r_peaks_fingerprint(r)==c.r_peaks_sha256,'Los picos no corresponden al contexto original.')
    quality=np.asarray(batch.quality_valid);processable=np.asarray(batch.processable)
    _require(all(v.ndim==1 and len(v)==n and v.dtype.kind=='b' for v in (quality,processable)),'Calidad/procesabilidad requieren máscaras booleanas alineadas.')
    _require(not np.any(processable & ~quality),'Un latido de calidad inválida no puede ser procesable.')
    reasons=batch.exclusion_reasons
    _require(isinstance(reasons,(tuple,list)) and len(reasons)==n and all((reason is None if ok else isinstance(reason,str) and bool(reason.strip()))
                                    for ok,reason in zip(processable,reasons)),'Cada exclusión necesita motivo; una fila procesable no debe estar excluida.')
    _frame(batch.features)
    _require(np.array_equal(batch.features.index.to_numpy(),r[processable]),'Las filas de características no coinciden exactamente con los picos procesables originales.')
    rep=_json(batch.representation);spec=m['input_spec']
    _require(isinstance(rep,dict),'La representación de clasificación debe ser un objeto de metadatos.')
    _require(rep.get('unit')==spec['unit'],'Unidades de clasificación incompatibles: se requieren mV, no ADC/unidades desconocidas.')
    _require(rep.get('fs')==spec['fs'],'Frecuencia de clasificación incompatible con el modelo.')
    _require(c.lead is not None and rep.get('lead')==c.lead and c.lead in spec['leads'],'Derivación desconocida/incompatible; no se deduce de A2 ni se cambia por software.')
    _require(rep.get('preprocessing')==spec['preprocessing'],'Preprocesamiento incompatible; la ruta causal no sustituye la retrospectiva.')
    _require(isinstance(rep.get('n_samples'),int) and not isinstance(rep['n_samples'],bool) and rep['n_samples']>0,'Número de muestras de clasificación inválido.')
    mapped=validate_r_indices(batch.representation_r_peaks,rep['n_samples'])
    _require(len(mapped)==n,'Debe conservarse el mapa de TODOS los picos, incluidos los excluidos.')
    _require(np.all(np.abs(r/c.fs-mapped/rep['fs'])<=.5/rep['fs']+1e-9),'Mapa temporal original/clasificación desalineado.')
    _require(abs(c.n_samples/c.fs-rep['n_samples']/rep['fs'])<=1/c.fs+1/rep['fs'],'La representación no cubre la duración original completa.')
    transforms=rep.get('transformations')
    _require(isinstance(transforms,list),'Debe declararse la cadena de transformaciones, aun vacía.')
    _require(all(t in m['permitted_transformations'] for t in transforms),'Transformación no revisada/autorizada por el contrato.')
    kinds=[t['kind'] for t in transforms]
    _require(len(kinds)==len(set(kinds)),'Transformaciones repetidas o cadena ambigua.')
    _require(kinds==sorted(kinds,key=('calibration','resampling').index),
             'Orden incompatible: calibración, remuestreo y después preprocesamiento/extracción.')
    if c.unit!='mV':
        _require(c.unit=='ADC' and 'calibration' in kinds,'Falta calibración ADC→mV revisada; no se aplican factores arbitrarios.')
        t=next(t for t in transforms if t['kind']=='calibration')
        _require(t.get('input_unit')==c.unit and t.get('output_unit')=='mV','Transferencia de calibración incompatible con las unidades.')
    else:
        _require('calibration' not in kinds,'No debe recalibrarse una señal ya declarada mV.')
    if c.fs!=rep['fs']:
        _require('resampling' in kinds,'Frecuencias distintas sin remuestreo revisado ni trazabilidad.')
        t=next(t for t in transforms if t['kind']=='resampling')
        _require(t.get('input_fs')==c.fs and t.get('output_fs')==rep['fs'],'Remuestreo declarado incompatible con las frecuencias.')
    else:
        _require('resampling' not in kinds,'Remuestreo redundante/no justificado.')
        _require(rep['n_samples']==c.n_samples,'A igual frecuencia debe conservarse exactamente la longitud original.')
        _require(np.array_equal(r,mapped),'A igual frecuencia, los índices originales deben permanecer idénticos.')
    provenance=_json(batch.provenance)
    _require(isinstance(provenance,dict),'Procedencia de características inválida.')
    _require(provenance.get('peak_source') in m['supported_peak_sources'],'Origen de picos anotados/detectados no admitido por el modelo.')
    expected=bind_feature_provenance(c,r,batch.features,mapped,rep,quality,processable,reasons,peak_source=provenance['peak_source'])
    _require(provenance==expected,'Características/calidad/contexto alterados o procedencia RR/extractor no alineada.')
    return m


def infer_synthetic_contract(batch, metadata, predictor, *, expected_context):
    """Exercise only the protocol with an INJECTED TEST DOUBLE, never a loader.

    There is deliberately no production-enable switch in this release.
    P2's predict_beats API can be wrapped only in a future authorized activation.
    """
    m=validate_batch(batch,metadata,expected_context=expected_context)
    _require(batch.context.source_kind=='synthetic' and m['purpose']=='synthetic_test',RF_UNAVAILABLE)
    try:
        compatible=(getattr(predictor,'n_features_in_',None)==109
                    and list(getattr(predictor,'feature_names_in_',[]))==FEATURE_COLUMNS
                    and list(getattr(predictor,'classes_',[]))==m['p2_manifest']['classes']
                    and callable(getattr(predictor,'predict',None)))
    except TypeError:
        compatible=False
    _require(compatible,'El objeto de inferencia no coincide con esquema/clases del contrato.')
    X=batch.features.copy(deep=True)
    labels=np.asarray(predictor.predict(X)) if len(X) else np.array([],dtype=str)
    _require(labels.ndim==1 and len(labels)==len(X),'Se requiere una predicción por fila procesable.')
    _require(all(isinstance(label,str) and label in CLASSES for label in labels),'Predicción no admitida: solo N/S/V/F; Q/desconocidos nunca se convierten en N.')
    current=iter(labels.tolist());beats=[]
    for i,(sample,ok,quality,reason) in enumerate(zip(batch.r_peaks,batch.processable,batch.quality_valid,batch.exclusion_reasons)):
        beats.append(BeatPrediction(i,int(sample),float(sample/batch.context.fs),next(current) if ok else None,
                                     bool(quality),bool(ok),reason,m['model_id'],m['version']))
    provenance=dict(kind='synthetic',source='P4 RF contract test double',validated=False,label_schema='AAMI',
                    model_id=m['model_id'],version=m['version'],model_sha256=m['artifact_sha256'],
                    evaluation_id=batch.context.evaluation_id,features_sha256=batch.provenance['features_sha256'],
                    peak_source=batch.provenance['peak_source'],contract_version=CONTRACT_VERSION,
                    context_sha256=_digest(asdict(batch.context)),model_contract_sha256=_digest(m),
                    feature_provenance=_json(batch.provenance),representation=_json(batch.representation))
    return ClassificationResult(batch.context,tuple(beats),provenance)


def patterns_from_classification(result: ClassificationResult, *, expected_context, config=None):
    """Prepared bridge: synthetic predictions remain blocked by rhythm_adapter.

    Exclusions become Q ONLY as a pattern barrier, never a predicted RF class.
    Original beat entries retain label=None and the explicit exclusion reason.
    """
    _context(expected_context)
    _require(result.context==expected_context,'Resultado de otra evaluación/señal: patrones bloqueados.')
    _require(result.provenance.get('context_sha256')==_digest(asdict(expected_context))
             and result.provenance.get('evaluation_id')==expected_context.evaluation_id,'Procedencia de resultados de otra evaluación/señal.')
    peaks=validate_r_indices([beat.original_r_sample for beat in result.beats],expected_context.n_samples)
    _require(r_peaks_fingerprint(peaks)==expected_context.r_peaks_sha256,'Resultados no alineados con los picos originales.')
    _require(result.provenance.get('kind')=='synthetic' and result.provenance.get('validated') is False,
             'Esta entrega solo admite resultados explícitamente sintéticos; falta activación real revisada.')
    mask=[];labels=[]
    for i,beat in enumerate(result.beats):
        _require(beat.beat_index==i and beat.original_time_s==beat.original_r_sample/expected_context.fs,'Índice/tiempo original de resultado incompatible.')
        _require(beat.model_id==result.provenance['model_id'] and beat.model_version==result.provenance['version'],'Versiones mezcladas entre latidos.')
        ok=beat.processable and beat.quality_valid
        _require((beat.label in CLASSES and beat.exclusion_reason is None) if ok else
                 (beat.label is None and isinstance(beat.exclusion_reason,str) and bool(beat.exclusion_reason)),
                 'Etiquetas/exclusiones inconsistentes en el resultado.')
        labels.append(beat.label if ok else 'Q');mask.append(ok)
    view=SimpleNamespace(peaks=peaks,fs=expected_context.fs,source_sha256=expected_context.signal_sha256,
                         acquisition=dict(samples=expected_context.n_samples,start_s=0,
                                          file_duration_s=expected_context.n_samples/expected_context.fs),
                         aami_labels=tuple(labels),aami_provenance={})
    view.aami_provenance={**_json(result.provenance),**label_binding(view)}
    return analyze_result_patterns(view,valid_mask=np.array(mask,dtype=bool),config=config)


# Explicit allowlist for P4-RF-INTEGRATION-03. No discovery or environment fallback.
_ROOT=Path(__file__).resolve().parents[1]
_B_RUN=_ROOT/'resultados_bitalino/rf_reconstruccion_01'
MODEL_B_PATH=_B_RUN/'model/model.joblib'
MODEL_B_SHA256='0eda328141ade67d11732919ac234bc4350f591d25f42e2c0f7651289ad593ef'
_B_SIDECAR_SHA256='7e05c2bade951397a5358638d30b0fe244987a3792e16ac9a43996842dd8cb6a'
_B_DATA_SHA256='16de117df2651b256be1c67ec6d4d846aed6ad264c98f3e477c52d44b40d6897'
_B_CLASSES=['F','N','S','V']


@dataclass(frozen=True)
class ExperimentalRecordResult:
    record_id: str
    patient_id: str
    classification: ClassificationResult  # ALL original R entries, including Q exclusions
    probabilities: pd.DataFrame           # processable rows only; F,N,S,V; original index


def _verified_model_b_manifest(path):
    path=Path(path).resolve()
    _require(path==MODEL_B_PATH.resolve(),'Modelo no autorizado: solo el artefacto local B fijado.')
    _require(path.is_file() and sha256_file(path)==MODEL_B_SHA256,'SHA-256 del modelo B incorrecto o archivo ausente.')
    sidecar=Path(str(path)+'.json')
    _require(sidecar.is_file() and sha256_file(sidecar)==_B_SIDECAR_SHA256,'Hash del manifiesto B incorrecto o ausente.')
    manifest=read_verified_manifest(path)  # existing version/schema/hash gate; no unpickling
    _require(manifest['classes']==_B_CLASSES and manifest['peak_source']=='gt',
             'Clases u origen de R incompatibles con B anotado.')
    _require(manifest['feature_csv_sha256']==_B_DATA_SHA256,'Dataset de origen B distinto del autorizado.')
    for name,digest in manifest['source_sha256'].items():
        _require(sha256_file(_ROOT/name)==digest,f'Codigo de procedencia modificado: {name}.')
    return manifest


def _model_b_reference(manifest):
    from data_loader import TABLE_METADATA, validate_partition_frame
    from features import read_feature_csv
    source=_B_RUN/'dataset_manifest.json'
    _require(sha256_file(source)==manifest['dataset_manifest_sha256'],'Manifiesto del dataset B modificado.')
    dataset=json.loads(source.read_text(encoding='utf-8'))
    path=_B_RUN/'dataset/features_mitbih.csv'
    _require(dataset['csv_sha256']==_B_DATA_SHA256 and sha256_file(path)==_B_DATA_SHA256,'Hash del CSV B incorrecto.')
    frame=read_feature_csv(path,TABLE_METADATA)
    validate_partition_frame(frame)
    _require(list(frame.columns)==TABLE_METADATA+FEATURE_COLUMNS,'Esquema canonico del dataset B incompatible.')
    _require(set(frame.peak_source)=={'gt'},'Esta etapa solo admite caracteristicas con R anotados.')
    return frame,dataset


def _model_b_classifier(manifest):
    # Import only P2's verified code, only after a valid request; never the training script.
    import importlib.util
    path=_ROOT/'RandomForest/classifier (1).py'
    _require(sha256_file(path)==manifest['source_sha256']['RandomForest/classifier (1).py'],
             'Cargador P2 distinto del documentado.')
    spec=importlib.util.spec_from_file_location('impulso_experimental_b_loader',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ExperimentalModelB:
    """Explicit, non-UI reproduction session for the approved artefact only.

    Construction validates immutable inputs but does not deserialize a model.
    Features must equal the frozen table for the stated record/patient/R keys.
    The eligibility mask checks finite archived feature rows, NOT raw ECG SQI.
    """
    def __init__(self,model_path=None):
        self.model_path=Path(model_path) if model_path is not None else MODEL_B_PATH
        manifest=_verified_model_b_manifest(self.model_path)
        prep=dict(bandpass_hz=[.5,40],notch_hz=60,zero_phase=True,
                  butterworth_order=4,notch_quality=30,invert=False)
        self.metadata=dict(contract_version=CONTRACT_VERSION,model_id=manifest['model_id'],
            version=manifest['model_version'],artifact_sha256=MODEL_B_SHA256,purpose='candidate_real',
            p2_manifest=manifest,input_spec=dict(fs=360,unit='mV',leads=['MLII'],preprocessing=prep),
            extractor_sha256=feature_extractor_sha256(),preprocessor_sha256=preprocessor_sha256(),
            permitted_transformations=[],supported_peak_sources=['annotated'],
            scope='frozen_MITBIH_DS2_technical_reproduction_only',clinical_approved=False)
        validate_model_metadata(self.metadata)
        self._contract_sha256=_digest(self.metadata)
        frame,self._dataset=_model_b_reference(manifest)
        self._reference={str(record):part.copy(deep=True) for record,part in
                         frame[frame.split=='DS2'].groupby('record',sort=False)}
        self._provider=None

    def _record(self,record_id,patient_id=None):
        _require(isinstance(record_id,str) and record_id in self._reference,'Registro fuera del DS2 congelado.')
        record=self._dataset['records'][record_id]
        _require(record['split']=='DS2' and (patient_id is None or patient_id==record['patient_id']),
                 'Registro/paciente no corresponde a la identidad original.')
        return self._reference[record_id],record

    def make_batch(self,record_id,*,evaluation_id):
        """Produce bound rows from the frozen CSV, not a new feature extraction."""
        frame,record=self._record(record_id)
        r=frame.r_sample.to_numpy(dtype=np.int64)
        quality=np.isfinite(frame[FEATURE_COLUMNS].to_numpy(dtype=float)).all(axis=1)
        processable=quality & frame.clase_aami.isin(CLASSES).to_numpy(dtype=bool)
        reasons=tuple(None if ok else 'Q fuera del objetivo; contexto RR conservado' for ok in processable)
        X=frame.loc[processable,FEATURE_COLUMNS].copy(deep=True)
        X.index=pd.Index(r[processable],name='r_sample_original')
        context=OriginalContext(evaluation_id,record['physical_signal_sha256'],record['fs'],
            record['unit'],record['lead'],record['n_samples'],r_peaks_fingerprint(r),'uploaded')
        representation=dict(fs=360,unit='mV',lead='MLII',n_samples=record['n_samples'],
            preprocessing=_json(self.metadata['input_spec']['preprocessing']),transformations=[],
            quality_scope='finite_frozen_features_only; raw_ECG_SQI_not_assessed')
        provenance=bind_feature_provenance(context,r,X,r.copy(),representation,quality,processable,reasons,
                                           peak_source='annotated')
        return FeatureBatch(context,r,X,r.copy(),representation,quality,processable,reasons,provenance)

    def infer(self,batch,*,record_id,patient_id,expected_context):
        """Validate BEFORE load/predict; return experimental results, never app labels."""
        _require(batch.representation.get('producer_scope')!='feature_inspection_only'
                 and batch.representation.get('inference_authorized') is not False,
                 'Lote nuevo de productor: solo inspeccion, inferencia RF no autorizada.')
        frame,record=self._record(record_id,patient_id)
        _require(_digest(self.metadata)==self._contract_sha256,'Contrato B alterado durante la sesion.')
        metadata=validate_batch(batch,self.metadata,expected_context=expected_context)
        c=batch.context
        _require(c.source_kind=='uploaded' and c.signal_sha256==record['physical_signal_sha256']
                 and c.fs==record['fs'] and c.unit==record['unit'] and c.lead==record['lead']
                 and c.n_samples==record['n_samples'],'Contexto distinto del registro publico original.')
        original=frame.r_sample.to_numpy(dtype=np.int64)
        _require(np.array_equal(batch.r_peaks,original),'Indices R distintos del registro congelado.')
        _require(not np.any(batch.processable & ~frame.clase_aami.isin(CLASSES).to_numpy(dtype=bool)),
                 'Q no puede convertirse en una fila RF procesable.')
        expected=frame.loc[batch.processable,FEATURE_COLUMNS].copy(deep=True)
        expected.index=pd.Index(original[batch.processable],name='r_sample_original')
        _require(_feature_hash(batch.features)==_feature_hash(expected),
                 'Las caracteristicas no corresponden a las filas congeladas de este registro/paciente.')
        current=_verified_model_b_manifest(self.model_path)
        _require(current==metadata['p2_manifest'],'Manifiesto B distinto del contrato de la sesion.')
        X=batch.features.copy(deep=True)
        if len(X):
            if self._provider is None:
                provider=_model_b_classifier(current)
                estimator=provider.load_model(str(self.model_path))  # Existing P2 hash/schema/class checks.
                _require(list(estimator.classes_)==_B_CLASSES,'Orden de clases B incompatible.')
                self._provider=provider
            labels=np.asarray(self._provider.predict_beats(X,model_path=str(self.model_path)))
            probabilities=self._provider.predict_proba(X,model_path=str(self.model_path))
        else:
            labels=np.array([],dtype=str)
            probabilities=pd.DataFrame(index=X.index,columns=_B_CLASSES,dtype=float)
        _require(labels.ndim==1 and len(labels)==len(X) and all(isinstance(v,str) and v in CLASSES for v in labels),
                 'Salida RF incompatible; desconocidos/Q nunca se sustituyen por N.')
        _require(isinstance(probabilities,pd.DataFrame) and list(probabilities.columns)==_B_CLASSES
                 and probabilities.index.equals(X.index),'Probabilidades desalineadas o clases fuera de F,N,S,V.')
        values=probabilities.to_numpy(dtype=float)
        _require(values.shape==(len(X),4) and np.isfinite(values).all()
                 and np.all(values>=-1e-12) and np.all(values<=1+1e-12)
                 and np.allclose(values.sum(axis=1),1,atol=1e-12,rtol=0),'Probabilidades no finitas o invalidas.')
        if len(X):
            _require(np.array_equal(labels,np.asarray(_B_CLASSES)[values.argmax(axis=1)]),
                     'Etiquetas y columnas de probabilidad inconsistentes.')
        selected=iter(labels.tolist());beats=[]
        for i,(sample,ok,quality,reason) in enumerate(zip(original,batch.processable,batch.quality_valid,batch.exclusion_reasons)):
            beats.append(BeatPrediction(i,int(sample),float(sample/c.fs),next(selected) if ok else None,
                         bool(quality),bool(ok),reason,metadata['model_id'],metadata['version']))
        provenance=dict(kind='experimental_reproduction',validated=False,clinical_approved=False,
            source='MIT-BIH DS2 frozen annotated feature rows',record_id=record_id,patient_id=patient_id,
            evaluation_id=c.evaluation_id,model_id=metadata['model_id'],version=metadata['version'],
            model_sha256=MODEL_B_SHA256,dataset_sha256=self._dataset['csv_sha256'],
            context_sha256=_digest(asdict(c)),peak_source='annotated',probability_class_order=_B_CLASSES.copy(),
            probability_semantics='uncalibrated RF class proportions',contract_version=CONTRACT_VERSION,
            feature_provenance=_json(batch.provenance),representation=_json(batch.representation))
        classification=ClassificationResult(c,tuple(beats),provenance)
        return ExperimentalRecordResult(record_id,patient_id,classification,probabilities.copy(deep=True))
