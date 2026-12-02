"""Verified P2 retrospective Python service with a fail-closed generic entry gate.

Original extraction is encapsulated; native inference runs only in a separate
worker. No RF fallback, hardware classification or training. The UI only
authorizes its fixed, hash-verified MIT-BIH reference through ecg_system.
"""

FEATURE_NAMES=('rr_prev','rr_next','rr_local','rr_prev_ratio','rr_next_ratio',
               'r_amp','qrs_width','borde','rr_corto')+tuple(
    f'wv_{level}_{stat}' for level in ('cA4','cD4','cD3','cD2','cD1')
    for stat in ('energy','mean','std','entropy'))
CLASSES=('F','N','S','V')
P2_REQUIRED=('model_id','model_version','model_sha256','model_format','versions',
             'feature_columns','classes','sampling_rate_hz','units','lead',
             'preprocessing','r_peak_policy','rr_policy','wavelet','segmentation',
             'extractor_sha256','training_provenance','validation_provenance',
             'quality_policy','exclusion_policy')


class ClassifierUnavailable(RuntimeError):
    pass


def classifier_status():
    return dict(family='xgboost',feature_count=29,available=False,
                reason='XGBoost experimental solo para referencia MIT-BIH acreditada; otras entradas no habilitadas.',
                predictions=None,clinical_validation=False)


def validate_delivery_contract(metadata):
    """Structural preflight only; authenticity/semantic compatibility are pending."""
    if not isinstance(metadata,dict):raise ValueError('Se requiere un manifiesto de P2.')
    missing=[key for key in P2_REQUIRED if metadata.get(key) is None
             or isinstance(metadata.get(key),str) and not metadata[key].strip()]
    if missing:raise ValueError('Entrega P2 incompleta: '+', '.join(missing))
    if list(metadata['feature_columns'])!=list(FEATURE_NAMES):
        raise ValueError('No coincide el orden documentado de las 29 características.')
    if tuple(metadata['classes'])!=CLASSES:raise ValueError('Orden de clases incompatible con F,N,S,V.')
    for key in ('model_sha256','extractor_sha256'):
        value=metadata[key]
        if not isinstance(value,str) or len(value)!=64 or any(c not in '0123456789abcdef' for c in value):
            raise ValueError('SHA-256 inválido: '+key)
    return dict(structural_fields_present=True,compatible=False,inference_enabled=False,
                reason='Aún requiere verificar artefactos, definiciones, entorno y pruebas de reproducción.')


def predict_beats(*args,**kwargs):
    raise ClassifierUnavailable(classifier_status()['reason'])


# Explicit retrospective service; the UI only invokes the fixed accredited reference route.
from dataclasses import dataclass,field
from pathlib import Path
import hashlib,importlib.util,io,json,os,subprocess,sys,tempfile,time,zipfile
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT=ROOT/'resultados_bitalino/p4_ml_final_integration'
LOCAL_RUNTIME=ROOT/'.impulso_runtime/xgboost313'
P2_ZIP_SHA256='c715335d2ef3c368ebd9b05c279d4240ff5abf42f4c088d58566682f2fc7f224'
P2_MODEL_SHA256='7eae52759e29562090259bc215af807487e2fdd5852cdd81ba7451a54bf2f171'


def _require(condition,message):
    if not condition:raise ValueError(message)


def _sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _original_module(name,path):
    name='_impulso_verified_p2_'+name+'_'+_sha(path)[:12]
    if name in sys.modules:return sys.modules[name]
    spec=importlib.util.spec_from_file_location(name,path)
    if spec is None or spec.loader is None:raise ValueError('No se puede resolver el módulo original P2.')
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module
    spec.loader.exec_module(module)
    return module


def validate_feature_vectors(frame):
    """No implicit reordering/coercion; validate before model float32 transfer."""
    _require(isinstance(frame,pd.DataFrame),'Se requiere DataFrame de características.')
    _require(list(frame.columns)==list(FEATURE_NAMES),'Orden/columnas distinto del contrato de 29 características.')
    _require(all(pd.api.types.is_numeric_dtype(t) and not pd.api.types.is_bool_dtype(t)
                 and not pd.api.types.is_complex_dtype(t) for t in frame.dtypes),'Características deben ser números reales.')
    x=frame.to_numpy(dtype=np.float64)
    _require(np.isfinite(x).all(),'Características no finitas.')
    return x


def model_representation(frame):
    """Exact P2 CSV rounding before float32; this is not normalization."""
    x=validate_feature_vectors(frame)
    out=np.char.mod('%.6g',x).astype(np.float32)
    _require(np.isfinite(out).all(),'Desbordamiento de características float32.')
    return out


@dataclass(frozen=True)
class ECGMetadata:
    record_id: str
    patient_id: str
    source_sha256: str
    database: str='mitbih'
    fs: float=360.
    original_fs: float=360.
    unit: str='mV'
    lead: str='MLII'
    polarity: str='native'
    normalization: str='none'
    complete_record: bool=True
    start_sample_original: int=0

    def validate(self):
        _require(self.database=='mitbih','Solo MIT-BIH acreditado; BITalino/HealthyPi no habilitados.')
        _require(not isinstance(self.fs,bool) and self.fs==360 and self.original_fs==360,'Se requiere muestreo original de 360 Hz; no se remuestrea silenciosamente.')
        _require(self.unit=='mV' and self.lead=='MLII','Se requiere MLII calibrada en mV; ADC no habilitado.')
        _require(self.polarity=='native' and self.normalization=='none','Polaridad/normalización incompatibles.')
        _require(self.complete_record is True and self.start_sample_original==0,'Se requiere el contexto del registro completo desde la muestra original cero.')
        _require(all(isinstance(v,str) and v.strip() for v in (self.record_id,self.patient_id)),'Identidad de registro/paciente requerida.')
        _require(isinstance(self.source_sha256,str) and len(self.source_sha256)==64
                 and all(c in '0123456789abcdef' for c in self.source_sha256),'SHA-256 de fuente inválido.')


@dataclass
class PreparedECG:
    metadata: ECGMetadata
    raw: np.ndarray
    filtered_for_model: np.ndarray
    r_samples: np.ndarray
    features: pd.DataFrame
    quality: object
    beat_quality_valid: np.ndarray
    exclusion_reasons: tuple[str,...]
    peak_source: str
    timing: dict
    bundle_sha256: str
    binding_sha256: str=''


def prepared_binding(prepared):
    from dataclasses import asdict
    h=hashlib.sha256(json.dumps(asdict(prepared.metadata),sort_keys=True).encode())
    for a in (prepared.r_samples.astype('<i8'),prepared.features.to_numpy(dtype='<f8'),
              prepared.beat_quality_valid.astype(np.uint8)):
        h.update(a.tobytes())
    h.update(json.dumps([list(prepared.features.columns),prepared.peak_source,
                         prepared.exclusion_reasons],sort_keys=True).encode())
    return h.hexdigest()


@dataclass
class ClassificationResult:
    beats: pd.DataFrame
    rr_ms: np.ndarray
    metadata: ECGMetadata
    model: dict
    quality: dict
    timing: dict
    warnings: tuple[str,...]


class XGBoostService:
    """Trusted P2 originals + isolated XGBoost worker. No RF or UI imports."""
    def __init__(self,*,output_dir=None,runtime_dir=None):
        self.output_dir=Path(output_dir or Path(tempfile.gettempdir())/'impulso_xgb_work')
        self.output_dir.mkdir(parents=True,exist_ok=True)
        configured=runtime_dir or os.getenv('IMPULSO_XGB_RUNTIME')
        self.runtime_dir=Path(configured).resolve() if configured else (LOCAL_RUNTIME if LOCAL_RUNTIME.is_dir() else None)
        archive=Path(__file__).with_name('ml_assets')/'IMPULSO_XGBoost29_Entrega.zip'
        _require(_sha(archive)==P2_ZIP_SHA256,'El ZIP P2 no es el artefacto autorizado.')
        extracted=self.output_dir/'p2_original';self.hashes={}
        with zipfile.ZipFile(archive) as z:
            _require(len(z.namelist())==len(set(z.namelist())),'Entradas ZIP duplicadas.')
            for entry in z.infolist():
                dest=(extracted/entry.filename).resolve()
                _require(dest.is_relative_to(extracted.resolve()) and entry.file_size<10_000_000
                         and not entry.is_dir() and (entry.external_attr>>16)&0o170000!=0o120000,'Entrada ZIP no permitida.')
                content=z.read(entry);self.hashes[str(dest)]=hashlib.sha256(content).hexdigest()
                if dest.exists():_require(_sha(dest)==self.hashes[str(dest)],'La copia original P2 fue modificada.')
                else:dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(content)
        self.bundle=extracted/'IMPULSO_XGBoost29'
        self.contract=json.loads((self.bundle/'contrato_modelo.json').read_text(encoding='utf-8'))
        spec=self.contract['modelo']
        _require(spec['sha256']==P2_MODEL_SHA256 and _sha(self.bundle/'model.json')==P2_MODEL_SHA256,'Hash del modelo incorrecto.')
        _require(spec['orden_caracteristicas']==list(FEATURE_NAMES) and spec['clases_por_indice']==list(CLASSES),'Contrato de entradas/clases incompatible.')
        self.extractor=_original_module('features',self.bundle/'extraccion/features_modificado.py')
        self.filters=_original_module('filters',self.bundle/'extraccion/filters.py')
        self.detector=_original_module('peaks',self.bundle/'extraccion/peak_detection.py')
        self.loader=_original_module('loader',self.bundle/'extraccion/data_loader.py')
        self.matching=_original_module('matching',self.bundle/'extraccion/validation.py')
        _require(self.extractor.FEATURE_COLUMNS==list(FEATURE_NAMES),'Extractor no coincide con contrato.')
        self.last_worker_metadata={}

    def verify_originals(self):
        for file,expected in self.hashes.items():_require(_sha(file)==expected,'Original P2 alterado: '+file)

    def predict_features(self,frame,*,already_serialized=False):
        self.verify_originals()
        x=validate_feature_vectors(frame)
        if already_serialized:
            _require(all(t==np.dtype('float32') for t in frame.dtypes),'El fixture serializado debe ser float32.')
            x=x.astype(np.float32)
        else:x=model_representation(frame)
        if not len(x):return np.array([],dtype=str),dict(inference_s=0.,worker_wall_s=0.)
        if self.runtime_dir is not None:
            _require((self.runtime_dir/'xgboost').is_dir(),'Falta runtime aislado XGBoost 3.1.3; consultar requirements-xgb-runtime.txt.')
        else:
            _require(importlib.util.find_spec('xgboost') is not None,'Falta XGBoost 3.1.3 en el entorno de despliegue.')
        with tempfile.TemporaryDirectory(dir=self.output_dir,prefix='worker_') as temp:
            temp=Path(temp);np.save(temp/'input.npy',x,allow_pickle=False)
            began=time.perf_counter()
            run=subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('xgboost_worker.py')),
                *(['--runtime',str(self.runtime_dir)] if self.runtime_dir is not None else []),'--model',str(self.bundle/'model.json'),
                '--input',str(temp/'input.npy'),'--output',str(temp/'result.json')],
                capture_output=True,text=True,timeout=180)
            _require(run.returncode==0,'El worker XGBoost rechazó inferencia: '+run.stderr[-2000:])
            result=json.loads((temp/'result.json').read_text())
            result['worker_wall_s']=time.perf_counter()-began
        labels=np.asarray(result.pop('labels'))
        _require(labels.shape==(len(x),) and np.isin(labels,CLASSES).all(),'Salida del modelo incompatible.')
        self.last_worker_metadata=result
        return labels,result

    def prepare(self,signal,metadata,*,r_samples=None,peak_source='xqrs'):
        from ecg_quality import assess_quality, sample_validity_mask
        metadata.validate();self.verify_originals();began=time.perf_counter()
        x=np.asarray(signal)
        _require(x.ndim==1 and x.dtype.kind in 'fiu' and len(x)>=1800
                 and np.isfinite(x).all() and np.ptp(x)>0,'ECG inválido: 1D real, finito, no constante, al menos 5 s.')
        x=x.astype(np.float64,copy=True)
        detection_started=time.perf_counter()
        if r_samples is None:
            _require(peak_source=='xqrs','La detección automática utiliza exclusivamente XQRS P2.')
            peaks=self.detector.detect_r_peaks_xqrs(x,360)
        else:
            _require(peak_source in ('gt','xqrs'),'Procedencia de picos no autorizada.')
            peaks=np.asarray(r_samples)
        _require(peaks.ndim==1 and peaks.dtype.kind in 'iu' and np.all(np.diff(peaks)>0)
                 and np.all((peaks>=0)&(peaks<len(x))),'Picos duplicados, fraccionarios, desordenados o fuera del registro.')
        peaks=peaks.astype(np.int64,copy=True);detection_s=time.perf_counter()-detection_started
        filtering_started=time.perf_counter();filtered=self.filters.preprocess_ecg(x,360)
        filtering_s=time.perf_counter()-filtering_started
        extraction_started=time.perf_counter()
        # Original warning about level4/100 points is deliberately not silenced.
        frame=self.extractor.extract_beat_features(filtered,peaks,360)
        _require(list(frame.columns)==list(FEATURE_NAMES) and len(frame)==len(peaks),'Extractor perdió la alineación de filas.')
        extraction_s=time.perf_counter()-extraction_started
        report=assess_quality(x,360,'mV')
        bad=(~sample_validity_mask(report,exclude_heuristics=True)).astype(np.int64)
        c=np.r_[0,np.cumsum(bad)];lo=np.maximum(0,peaks-90);hi=np.minimum(len(x),peaks+145)
        valid=(c[hi]-c[lo])==0
        # Context is computed first; then quality exclusions propagate over the
        # neighboring beat/centered RR context, without deleting those peaks.
        reasons=[];context_valid=valid.copy()
        for i in range(len(peaks)):
            if not np.all(valid[max(0,i-5):min(len(peaks),i+6)]):
                context_valid[i]=False
                reasons.append('quality_window_or_RR_context')
            else:reasons.append('')
        finite=np.isfinite(frame.to_numpy(dtype=float)).all(axis=1)
        for i in np.flatnonzero(~finite):reasons[i]='nonfinite_features'
        timing=dict(detection_s=detection_s,model_filter_s=filtering_s,extraction_s=extraction_s,
                    preparation_s=time.perf_counter()-began)
        prepared=PreparedECG(metadata,x,filtered,peaks,frame,report,context_valid,tuple(reasons),peak_source,timing,P2_ZIP_SHA256)
        prepared.binding_sha256=prepared_binding(prepared)
        return prepared

    def classify(self,prepared,*,quality_policy='strict'):
        _require(quality_policy in ('strict','p2_reference'),'Política de calidad desconocida.')
        prepared.metadata.validate()
        _require(prepared.bundle_sha256==P2_ZIP_SHA256,'Procedencia del productor incompatible.')
        _require(prepared.binding_sha256==prepared_binding(prepared),'Filas/picos/calidad/identidad modificados después de la extracción.')
        frame=prepared.features
        _require(list(frame.columns)==list(FEATURE_NAMES) and len(frame)==len(prepared.r_samples),'Filas/picos no alineados.')
        finite=np.isfinite(frame.to_numpy(dtype=float)).all(axis=1)
        valid=finite & (prepared.beat_quality_valid if quality_policy=='strict' else True)
        labels=np.full(len(frame),'',dtype=object)
        predicted,timing=self.predict_features(frame.loc[valid].reset_index(drop=True))
        labels[valid]=predicted
        meta=prepared.metadata;peaks=prepared.r_samples
        rr=np.r_[np.nan,np.diff(peaks)/360*1000] if len(peaks) else np.array([])
        reasons=['' if valid[i] else prepared.exclusion_reasons[i] or 'quality_policy' for i in range(len(frame))]
        table=pd.DataFrame(dict(record=meta.record_id,patient_id=meta.patient_id,
            beat_idx=np.arange(len(peaks)),r_sample_original=peaks,time_original_s=peaks/360,
            rr_previous_ms=rr,peak_source=prepared.peak_source,feature_row=np.arange(len(peaks)),
            features_finite=finite,quality_valid=prepared.beat_quality_valid,classified=valid,
            exclusion_reason=reasons,predicted_class=labels))
        model=dict(id='IMPULSO_XGBoost29_model5',sha256=P2_MODEL_SHA256,source_version='1.7.6',
                   runtime_version=timing.get('xgboost_version'),classes=list(CLASSES),quality_policy=quality_policy,
                   feature_count=29,extractor_sha256=_sha(self.bundle/'extraccion/features_modificado.py'),
                   preprocessor_sha256=_sha(self.bundle/'extraccion/filters.py'),
                   recipe='P2 MLII 360Hz mV native; notch60 Q30 + Butterworth .5-40 order4 zero-phase; no normalization')
        return ClassificationResult(table,np.diff(peaks)/360*1000,meta,model,prepared.quality.to_dict(),
            {**prepared.timing,**timing},('Experimental retrospectivo, no validado clínicamente; rendimiento limitado en S y F.',
            'No se generan probabilidades. RR/DWT y fase cero necesitan contexto futuro.',
            'p2_reference conserva indicadores de calidad para reproducir el protocolo P2; no es autorización clínica.'
            if quality_policy=='p2_reference' else 'Máscara técnica experimental aplicada después de calcular todo el contexto.'))

    def analyze_ecg(self,signal,metadata,*,quality_policy='strict'):
        return self.classify(self.prepare(signal,metadata),quality_policy=quality_policy)

    def load_mitbih(self,record):
        """Existing verified public files only; never downloads or uses CSV datasets."""
        import wfdb
        record=str(record);ds1,ds2=self.loader.get_split('mitbih')
        _require(record in (*ds1,*ds2),'Registro fuera de particiones MIT-BIH acreditadas.')
        manifest=json.loads((ROOT/'resultados_bitalino/rf_reconstruccion_01/dataset_manifest.json').read_text())
        entry=manifest['records'][record];path=ROOT/entry['path']
        hashes={}
        for ext,expected in entry['files'].items():
            file=Path(str(path)+ext);actual=_sha(file)
            _require(actual==expected,'Fuente MIT-BIH alterada: '+str(file));hashes[ext]=actual
        h=wfdb.rdheader(str(path));channel=h.sig_name.index('MLII')
        rec=wfdb.rdrecord(str(path),channels=[channel]);ann=wfdb.rdann(str(path),'atr')
        _require(rec.fs==360 and rec.units==['mV'],'Adquisición no coincide con el contrato.')
        keep=np.array([s in self.loader.AAMI_MAP for s in ann.symbol])
        refs=ann.sample[keep];truth=np.array([self.loader.AAMI_MAP[s] for s in np.asarray(ann.symbol)[keep]])
        metadata=ECGMetadata(record,self.loader.get_patient_id('mitbih',record),
            hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest())
        return rec.p_signal[:,0],metadata,refs,truth,hashes
