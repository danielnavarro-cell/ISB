"""Authorized BITalino research adaptation; never identifies hardware by waveform.

The supported transfer is nominal PLUX ECG 011020 revision B. A server profile
must bind its applicability and electrode placement to the original file hash.
Raw ADC/P1 morphology and native XQRS measurements are never replaced.
"""
from dataclasses import dataclass,asdict
from pathlib import Path
import hashlib,json,os,tempfile
from time import perf_counter
import numpy as np
from scipy.signal import resample_poly
from filters import bitalino_adc_to_mv
from xgboost_integration import ECGMetadata,XGBoostService,CLASSES,prepared_binding

DATASHEET='https://support.pluxbiosignals.com/wp-content/uploads/2021/11/revolution-ecg-sensor-datasheet-revb-1.pdf'
ADAPTER_VERSION='bitalino_research_v1'


def _check(condition,message):
    if not condition:raise ValueError(message)


def local_research_enabled():
    from workflow_runtime import public_demo_only
    from web_research import authorized_processing
    if authorized_processing():return True
    return (not public_demo_only() and not os.getenv('STREAMLIT_SHARING_MODE')
            and os.getenv('IMPULSO_BITALINO_RESEARCH','').lower()=='true')


def research_revision():
    """Server settings enter the session-scoped analysis cache identity."""
    path=os.getenv('IMPULSO_BITALINO_PROFILES','')
    try:content=Path(path).read_bytes() if path and Path(path).is_file() else b''
    except OSError:content=b'unreadable_profile'
    from web_research import processing_profiles
    profiles=processing_profiles()
    if profiles is not None:content=json.dumps(profiles,sort_keys=True).encode()
    return hashlib.sha256(str(local_research_enabled()).encode()+content).hexdigest()


@dataclass(frozen=True)
class AcquisitionProfile:
    sensor_reference: str
    revision: str
    vcc: float
    sensor_confirmed: bool
    vcc_confirmed: bool
    lead: str
    electrode_placement: str
    polarity: str
    evidence: str
    source_origin: str='recorded_ecg'

    def validate(self):
        _check(self.sensor_confirmed is True and self.sensor_reference=='ECG 011020' and self.revision=='B',
               'Identificar y confirmar el sensor ECG 011020 revisión B; no basta la placa BITalino.')
        _check(self.vcc_confirmed is True and type(self.vcc) in (int,float) and self.vcc==3.3,
               'Confirmar alimentación de 3,3 V para la transferencia nominal documentada.')
        _check(self.lead in ('I','II','III') and isinstance(self.electrode_placement,str)
               and bool(self.electrode_placement.strip()),'Documentar derivación e IN+/IN−/REF por registro; A2 no identifica derivación.')
        _check(self.polarity in ('native','reversed'),'Documentar polaridad native/reversed; no se infiere del ECG.')
        _check(isinstance(self.evidence,str) and bool(self.evidence.strip()),'Falta procedencia de la identificación física del sensor y montaje.')
        _check(self.source_origin in ('recorded_ecg','synthetic_fixture'),'Procedencia de señal desconocida.')


def acquisition_profile(source_sha256):
    _check(local_research_enabled(),'Investigación BITalino deshabilitada para este acceso; se conserva análisis ECG.')
    from web_research import authorized_processing,processing_profiles
    if authorized_processing():
        data=processing_profiles()
        _check(isinstance(data,dict),'Falta impulso.bitalino_profiles en Secrets: perfil acreditado para el SHA-256 del TXT anonimizado.')
    else:
        path=os.getenv('IMPULSO_BITALINO_PROFILES','')
        _check(bool(path),'Falta perfil de adquisición: confirmar sensor/revisión, Vcc y montaje de electrodos del registro.')
        data=json.loads(Path(path).read_text(encoding='utf-8'))
    _check(isinstance(data,dict) and data.get('schema_version')==1 and isinstance(data.get('records'),dict),
           'Versión o estructura de perfiles de adquisición incompatible.')
    record=data.get('records',{}).get(source_sha256)
    _check(isinstance(record,dict),'Sin perfil acreditado para la huella de este TXT; confirmar sensor, Vcc y montaje.')
    profile=AcquisitionProfile(**record);profile.validate()
    return profile


@dataclass
class AdaptedECG:
    nominal_mv: np.ndarray
    mv_360: np.ndarray
    original_length: int
    provenance: dict

    def original_indices(self,indices):
        a=np.asarray(indices)
        _check(a.ndim==1 and a.dtype.kind in 'iu'
               and np.all((a>=0)&(a<len(self.mv_360))),'Índices ML inválidos o duplicados.')
        a=a.astype(np.int64)
        _check(np.all(np.diff(a)>0),'Índices ML desordenados o duplicados.')
        original=np.floor(a.astype(float)*25/9+.5).astype(np.int64)
        _check(np.all(original<self.original_length),'Pico ML sin muestra original asociable; no se recorta ni desplaza.')
        return original,(original/1000-a/360)*1000


def adapt_for_model(signal,fs,unit,profile,*,adc_bits,channel):
    profile.validate()
    _check(unit=='ADC','La conversión requiere ADC original; se rechaza conversión doble desde mV.')
    _check(type(fs) in (int,float) and fs==1000 and adc_bits==10 and channel=='A2',
           'Perfil implementado para TXT A2, 10 bits y 1000 Hz; no se fuerza otra adquisición.')
    x=np.asarray(signal)
    _check(x.ndim==1 and x.dtype.kind in 'fiu' and len(x)>=5000,'ECG ADC debe ser real, 1D y de al menos cinco segundos.')
    # verified refers to applicability of documented nominal parameters, NOT
    # metrological calibration. Keep the unchanged P1 conversion implementation.
    mv=bitalino_adc_to_mv(x,n_bits=10,vcc=profile.vcc,gain=1100,
                         verified=True,evidence='Conversión nominal: '+DATASHEET+'; '+profile.evidence)
    if profile.polarity=='reversed':mv=-mv
    # Explicit anti-alias FIR, linear phase/delay compensation by resample_poly.
    # Line padding reduces boundary steps; edge beats remain subject to P2 masks.
    target=resample_poly(mv,9,25,window=('kaiser',5.0),padtype='line')
    _check(len(target)==(len(x)*9+24)//25 and np.isfinite(target).all(),'Remuestreo inválido.')
    provenance=dict(adapter_version=ADAPTER_VERSION,conversion='nominal_manufacturer',
        experimental_calibration=False,source_origin=profile.source_origin,datasheet=DATASHEET,sensor_reference=profile.sensor_reference,
        sensor_revision=profile.revision,vcc_v=profile.vcc,gain=1100,offset_fraction=.5,adc_bits=10,
        formula_mV='(ADC / 1024 - 0.5) * 3.3 / 1100 * 1000',polarity=profile.polarity,
        lead=profile.lead,electrode_placement=profile.electrode_placement,evidence=profile.evidence,
        analog_band_hz=[.5,40],original_fs=1000,ml_fs=360,original_unit='ADC',ml_unit='mV',
        original_samples=len(x),ml_samples=len(target),up=9,down=25,padtype='line',
        fir_window=['kaiser',5.0],duration_difference_s=len(target)/360-len(x)/1000,
        sample_mapping='round_half_up(r_sample_ml * 25 / 9); no peak refinement',
        max_mapping_rounding_ms=.5,normalization='none',domain_validated=False,
        profile_sha256=hashlib.sha256(json.dumps(asdict(profile),sort_keys=True).encode()).hexdigest(),
        adapted_signal_sha256=hashlib.sha256(target.astype('<f8').tobytes()).hexdigest())
    return AdaptedECG(mv,target,len(x),provenance)


@dataclass(frozen=True)
class BitalinoResearchMetadata(ECGMetadata):
    """Explicit research domain; never masquerades as native MIT-BIH/MLII."""
    database: str='bitalino_research'
    original_fs: float=1000.
    lead: str='II'
    adaptation_json: str=''

    def validate(self):
        _check(local_research_enabled(),'Inferencia BITalino permitida exclusivamente en investigación autorizada.')
        _check(self.database=='bitalino_research' and self.fs==360 and self.original_fs==1000
               and self.unit=='mV' and self.lead in ('I','II','III') and self.polarity=='native'
               and self.normalization=='none' and self.complete_record is True
               and self.start_sample_original==0,'Metadatos de investigación BITalino incompatibles.')
        _check(all(isinstance(s,str) and s.strip() for s in (self.record_id,self.patient_id)), 'Falta identidad de adquisición.')
        _check(len(self.source_sha256)==64 and all(c in '0123456789abcdef' for c in self.source_sha256),'Huella original inválida.')
        data=json.loads(self.adaptation_json)
        _check(data['adapter_version']==ADAPTER_VERSION and data['conversion']=='nominal_manufacturer'
               and data['lead']==self.lead and data['original_fs']==1000 and data['ml_fs']==360
               and data['domain_validated'] is False,'Falta procedencia de adaptación nominal.')
        profile=acquisition_profile(self.source_sha256)
        expected=hashlib.sha256(json.dumps(asdict(profile),sort_keys=True).encode()).hexdigest()
        _check(data['profile_sha256']==expected and profile.lead==self.lead,'Perfil servidor no alineado con esta adquisición.')


def classify_adapted(result,profile,*,service=None):
    """Retain every ML peak/context, apply native quality, then classify strict."""
    from ecg_quality import sample_validity_mask
    profile.validate()
    _check(asdict(acquisition_profile(result.source_sha256))==asdict(profile),
           'Perfil no autorizado para este archivo por el servidor local.')
    if service is None:
        with tempfile.TemporaryDirectory(prefix='impulso_bitalino_xgb_') as work:
            return classify_adapted(result,profile,service=XGBoostService(output_dir=work))
    adapted=adapt_for_model(result.raw,result.fs,result.acquisition['unit'],profile,
                            adc_bits=result.acquisition.get('adc_bits'),channel=result.acquisition.get('channel'))
    meta=BitalinoResearchMetadata('acquisition_'+result.source_sha256[:16],'not_provided',
        result.source_sha256,lead=profile.lead,adaptation_json=json.dumps(adapted.provenance,sort_keys=True))
    meta.validate()
    prepared=service.prepare(adapted.mv_360,meta)
    original,errors=adapted.original_indices(prepared.r_samples)
    if result.quality is not None:
        native=sample_validity_mask(result.quality,exclude_heuristics=True)
        bad=np.r_[0,np.cumsum(~native)]
        lo=np.maximum(0,original-250);hi=np.minimum(len(native),original+401)
        base=(bad[hi]-bad[lo])==0
        # Original P2 context is retained before exclusions; gaps are barriers.
        valid=np.array([np.all(base[max(0,i-5):min(len(base),i+6)]) for i in range(len(base))],dtype=bool)
        prepared.beat_quality_valid &= valid
        prepared.exclusion_reasons=tuple(reason or ('' if valid[i] else 'original_ADC_quality_or_RR_context')
                                        for i,reason in enumerate(prepared.exclusion_reasons))
        prepared.binding_sha256=prepared_binding(prepared)
    output=service.classify(prepared,quality_policy='strict')
    table=output.beats.rename(columns={'r_sample_original':'r_sample_ml','time_original_s':'time_ml_s'}).copy()
    table['r_sample_original']=original
    table['time_original_s']=original/1000
    table['mapping_error_ms']=errors
    records=table.astype(object).where(table.notna(),None).to_dict(orient='records')
    info=dict(family='xgboost',available=bool(table.classified.any()),experimental=True,clinical_validation=False,
        research_domain='bitalino',quality_policy='strict',detected=len(table),
        classified=int(table.classified.sum()),excluded=int((~table.classified).sum()),
        feature_vectors_finite=int(table.features_finite.sum()),
        class_counts={c:int(table.loc[table.classified,'predicted_class'].eq(c).sum()) for c in CLASSES},
        model=output.model,beats=records,timing=output.timing,adaptation=adapted.provenance,source_sha256=result.source_sha256,
        reason='Investigación local BITalino: conversión nominal; rendimiento externo no acreditado; DII no equivale a MLII.')
    if not info['available']:
        info['reason']='Calidad/características insuficientes: ningún latido clasificable; no se ejecutó inferencia.'
    from rhythm_adapter import experimental_pattern_summary
    info['patterns']=experimental_pattern_summary(info,result.fs,len(result.raw))
    return info,adapted,prepared


def attach_bitalino_classification(result):
    """Productive upload hook. Fail closed, preserving every ECG measurement."""
    started=perf_counter()
    try:
        _check(result.config.source_kind=='uploaded' and result.acquisition.get('analysis_scope')=='full_record',
               'XGBoost BITalino requiere un TXT original completo, no segmentos ni señales sintéticas.')
        _check('bitalino' in result.acquisition.get('device','').lower(),
               'XGBoost no disponible: la fuente no acredita un TXT BITalino original.')
        profile=acquisition_profile(result.source_sha256)
        result.classification_info,_,_=classify_adapted(result,profile)
        # P1 was computed in ADC before the ML profile was applied. Preserve its
        # filter/output, but do not report the now-identified revision as unknown.
        replacements={
            'Banda analógica no acreditada para esta adquisición.':
                'Banda nominal 0,5–40 Hz según fabricante; respuesta del ejemplar sin medir.',
            'Límite conservador de 40 Hz por familia BITalino; revisión del sensor pendiente.':
                'P1 conserva su corte ADC de 40 Hz; la transferencia nominal se aplica solo a ML.'}
        result.warnings=[replacements.get(w,w) for w in result.warnings]
        result.warnings.append('BITalino XGBoost: conversión nominal y cambio de dominio no validado; solo investigación, sin interpretación clínica.')
    except (ValueError,TypeError,KeyError,OSError,RuntimeError,TimeoutError,ImportError,OverflowError) as exc:
        result.classification_info=dict(family='xgboost',available=False,experimental=True,
            reason=str(exc),clinical_validation=False)
    result.processing_elapsed_s+=perf_counter()-started
    return result
