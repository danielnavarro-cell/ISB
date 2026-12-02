"""Contract fixtures/test doubles ONLY. No model files, training or patient ECG."""
from copy import deepcopy
from dataclasses import replace, asdict
from importlib.metadata import version
import hashlib
from unittest.mock import patch
import numpy as np
import pandas as pd
import pytest

import rf_integration as api
from features import FEATURE_COLUMNS,extract_beat_features,PRE_S,POST_S,N_WINDOW
from filters import preprocess_ecg
from model_metadata import SCHEMA_VERSION,schema_hash
from data_loader import RR_POLICY,get_split,get_patient_id
from rhythm_patterns import detect_rhythm_patterns


class PredictDouble:
    """Fixed expected responses, not a classifier or trained estimator."""
    n_features_in_=109
    feature_names_in_=np.array(FEATURE_COLUMNS)
    classes_=np.array(['F','N','S','V'])
    def __init__(self,labels=('N','V','N','V','N','V')):
        self.labels=np.asarray(labels);self.calls=[]
    def predict(self,X):
        self.calls.append(X.copy(deep=True))
        return self.labels.copy()


def _model():
    train,test=get_split('mitbih')  # static partition lists, never reads records
    def part(record):return dict(db='mitbih',records=[record],patients=[get_patient_id('mitbih',record)])
    prep=dict(bandpass_hz=[.5,40],notch_hz=60,zero_phase=True,butterworth_order=4,notch_quality=30,invert=False)
    source=api.feature_extractor_sha256()
    artifact=hashlib.sha256(b'NOT A TRAINED MODEL - synthetic fixture').hexdigest()
    manifest=dict(schema_version=SCHEMA_VERSION,feature_columns=FEATURE_COLUMNS.copy(),feature_schema_sha256=schema_hash(),
                  rr_policy=RR_POLICY,classes=['F','N','S','V'],params={},parameter_selection='fixed',
                  training=part(train[0]),internal_evaluation=part(test[0]),external_data_used_for_fit=False,
                  feature_csv_sha256='synthetic-no-csv',peak_source='gt',
                  versions={p:version(p) for p in ('numpy','scikit-learn','joblib')},
                  preprocessing=dict(fs=360,signal_unit='mV',bandpass_hz=[.5,40],notch_hz=60,zero_phase=True,
                                     pre_s=PRE_S,post_s=POST_S,window_points=N_WINDOW,causal=False),
                  source_sha256={'Software_/features.py':source,'Software_/filters.py':api.preprocessor_sha256()},model_sha256=artifact)
    return dict(contract_version=api.CONTRACT_VERSION,model_id='SYNTHETIC-CONTRACT-FIXTURE',version='test-v1',
                artifact_sha256=artifact,purpose='synthetic_test',p2_manifest=manifest,
                input_spec=dict(fs=360,unit='mV',leads=['MLII'],preprocessing=prep),
                extractor_sha256=source,preprocessor_sha256=api.preprocessor_sha256(),
                permitted_transformations=[],supported_peak_sources=['detected'])


def _bind(batch,peak_source='detected'):
    provenance=api.bind_feature_provenance(batch.context,batch.r_peaks,batch.features,batch.representation_r_peaks,
             batch.representation,batch.quality_valid,batch.processable,batch.exclusion_reasons,peak_source=peak_source)
    return replace(batch,provenance=provenance)


@pytest.fixture
def fixture():
    model=_model();r=np.arange(6,dtype=int)*288+360;n=2600;fs=360
    t=np.arange(n)/fs
    raw=sum(np.exp(-.5*((t-p/fs)/.015)**2) for p in r)  # explicitly synthetic mV
    X=extract_beat_features(preprocess_ecg(raw,fs),r,fs)
    X.index=pd.Index(r,name='r_sample_original')
    context=api.OriginalContext('synthetic-eval-A',hashlib.sha256(raw.tobytes()).hexdigest(),fs,'mV','MLII',n,
                                api.r_peaks_fingerprint(r),'synthetic')
    representation=dict(fs=fs,unit='mV',lead='MLII',n_samples=n,
                        preprocessing=deepcopy(model['input_spec']['preprocessing']),transformations=[])
    batch=api.FeatureBatch(context,r,X,r.copy(),representation,np.ones(6,dtype=bool),np.ones(6,dtype=bool),
                            (None,)*6,{})
    return _bind(batch),model


def test_valid_contract_exact_features_and_original_alignment(fixture):
    batch,model=fixture;stub=PredictDouble()
    with patch('joblib.load',side_effect=AssertionError('No deserialization')):
        result=api.infer_synthetic_contract(batch,model,stub,expected_context=batch.context)
    assert len(stub.calls)==1 and list(stub.calls[0].columns)==FEATURE_COLUMNS
    pd.testing.assert_frame_equal(stub.calls[0],batch.features)
    assert [beat.original_r_sample for beat in result.beats]==batch.r_peaks.tolist()
    assert [beat.original_time_s for beat in result.beats]==(batch.r_peaks/360).tolist()
    assert ''.join(beat.label for beat in result.beats)=='NVNVNV'
    assert result.provenance['kind']=='synthetic' and result.provenance['validated'] is False
    assert all(beat.model_id==model['model_id'] and beat.model_version=='test-v1' for beat in result.beats)


@pytest.mark.parametrize('bad', ['missing','extra','duplicate','order','nan','inf','complex','text','bool','row_order','row_name','row_missing'])
def test_feature_shape_type_order_finiteness_and_row_alignment_rejected(fixture,bad):
    batch,model=fixture;X=batch.features.copy(deep=True)
    if bad=='missing':X=X.drop(columns=FEATURE_COLUMNS[0])
    elif bad=='extra':X['extra']=1
    elif bad=='duplicate':X.columns=[FEATURE_COLUMNS[1],*FEATURE_COLUMNS[1:]]
    elif bad=='order':X=X.loc[:,FEATURE_COLUMNS[::-1]]
    elif bad=='nan':X.iloc[0,0]=np.nan
    elif bad=='inf':X.iloc[0,0]=np.inf
    elif bad=='complex':X[FEATURE_COLUMNS[0]]=np.ones(6,dtype=complex)
    elif bad=='text':X[FEATURE_COLUMNS[0]]=['1']*6
    elif bad=='bool':X[FEATURE_COLUMNS[0]]=True
    elif bad=='row_order':X=X.iloc[::-1]
    elif bad=='row_name':X.index.name='unbound_row'
    else:X=X.iloc[:-1]
    stub=PredictDouble()
    with pytest.raises(ValueError):
        api.infer_synthetic_contract(replace(batch,features=X),model,stub,expected_context=batch.context)
    assert stub.calls==[]


@pytest.mark.parametrize('bad',['schema','classes','version','units','fs','lead','preprocessing','extractor','preprocessor','artifact','manifest','partition','peak_source','model_id','spec_type'])
def test_incompatible_or_unknown_model_metadata_rejected_before_predict(fixture,bad):
    batch,model=fixture;m=deepcopy(model)
    if bad=='schema':m['p2_manifest']['feature_columns']=FEATURE_COLUMNS[::-1]
    elif bad=='classes':m['p2_manifest']['classes']=['N','S','V','Q']
    elif bad=='version':m['p2_manifest']['versions']['numpy']='not-installed-version'
    elif bad=='units':m['input_spec']['unit']='ADC'
    elif bad=='fs':m['input_spec']['fs']=1000
    elif bad=='lead':m['input_spec']['leads']=[]
    elif bad=='preprocessing':m['input_spec']['preprocessing']['zero_phase']=False
    elif bad=='extractor':m['extractor_sha256']='0'*64
    elif bad=='preprocessor':m['preprocessor_sha256']='0'*64
    elif bad=='artifact':m['artifact_sha256']='0'*64
    elif bad=='manifest':m.pop('p2_manifest')
    elif bad=='partition':m['p2_manifest']['training']=deepcopy(m['p2_manifest']['internal_evaluation'])
    elif bad=='peak_source':m['supported_peak_sources']=['annotated']
    elif bad=='model_id':m['model_id']=''
    else:m['input_spec']=None
    stub=PredictDouble()
    with pytest.raises(ValueError):api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    assert not stub.calls


@pytest.mark.parametrize('bad',['n_features','columns','classes','none_attributes'])
def test_predictor_protocol_rejected(fixture,bad):
    batch,m=fixture;stub=PredictDouble()
    if bad=='n_features':stub.n_features_in_=108
    elif bad=='columns':stub.feature_names_in_=FEATURE_COLUMNS[::-1]
    elif bad=='classes':stub.classes_=['N','S','V','F']  # same set, different registered order
    else:stub.feature_names_in_=None
    with pytest.raises(ValueError):api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    assert not stub.calls


@pytest.mark.parametrize('labels',[['N']*5,[['N']]*6,['Q']*6,['X']*6,[None]*6,['Normal']*6])
def test_prediction_shape_or_unknown_classes_never_default_to_normal(fixture,labels):
    batch,m=fixture
    with pytest.raises(ValueError):api.infer_synthetic_contract(batch,m,PredictDouble(labels),expected_context=batch.context)


def test_exclusions_keep_full_rr_context_and_pattern_barriers(fixture):
    batch,m=fixture;quality=batch.quality_valid.copy();mask=batch.processable.copy()
    quality[2]=False;mask[2]=False
    batch=_bind(replace(batch,features=batch.features.iloc[[0,1,3,4,5]].copy(),quality_valid=quality,
                        processable=mask,exclusion_reasons=(None,None,'invalid_quality_or_Q',None,None,None)))
    stub=PredictDouble(['N','V','V','N','V'])
    result=api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    assert len(stub.calls[0])==5 and len(result.beats)==6 and result.beats[2].label is None
    assert result.beats[2].original_r_sample==batch.r_peaks[2] and not result.beats[2].processable
    assert batch.provenance['rr_context_sha256']==api.r_peaks_fingerprint(batch.r_peaks)
    # Features were extracted BEFORE the mask; exclusion does not recalculate RR.
    assert batch.features['rr_prev'].iloc[2]==pytest.approx(.8)
    with patch.object(api,'analyze_result_patterns',wraps=api.analyze_result_patterns) as adapter:
        patterns=api.patterns_from_classification(result,expected_context=batch.context)
    view=adapter.call_args.args[0]
    assert view.aami_labels[2]=='Q' and not adapter.call_args.kwargs['valid_mask'][2]
    assert not patterns.available and patterns.events==()  # synthetic outputs never enter evaluations
    assert detect_rhythm_patterns(batch.r_peaks,view.aami_labels,360,provenance=result.provenance,
                                  valid_mask=mask)==[]


def test_synthetic_bigeminy_can_be_exercised_only_in_standalone_engine(fixture):
    batch,m=fixture
    result=api.infer_synthetic_contract(batch,m,PredictDouble(),expected_context=batch.context)
    assert not api.patterns_from_classification(result,expected_context=batch.context).available
    events=detect_rhythm_patterns(batch.r_peaks,[b.label for b in result.beats],360,
                                  provenance=result.provenance,valid_mask=batch.quality_valid)
    assert len(events)==1 and events[0].pattern_type=='ventricular_bigeminy'
    assert events[0].source['kind']=='synthetic'


@pytest.mark.parametrize('bad',['quality_shape','numeric_quality','processable_invalid','reason','features_changed','rr_policy','row_binding','mapping'])
def test_quality_provenance_and_time_map_corruption_blocked(fixture,bad):
    batch,m=fixture
    if bad=='quality_shape':batch=replace(batch,quality_valid=np.ones(5,dtype=bool))
    elif bad=='numeric_quality':batch=replace(batch,quality_valid=np.ones(6))
    elif bad=='processable_invalid':batch=replace(batch,quality_valid=np.zeros(6,dtype=bool))
    elif bad=='reason':batch=replace(batch,exclusion_reasons=('excluded',)*6)
    elif bad=='features_changed':batch.features.iloc[0,0]+=1
    elif bad=='rr_policy':batch.provenance['rr_policy']='filtered_events_only'
    elif bad=='row_binding':batch.provenance['context']['evaluation_id']='another-evaluation'
    else:batch=replace(batch,representation_r_peaks=batch.representation_r_peaks+2)
    stub=PredictDouble()
    with pytest.raises(ValueError):api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    assert not stub.calls


@pytest.mark.parametrize('bad',['ADC','unknown_units','unknown_lead','other_lead','channel_as_lead','causal','wrong_fs'])
def test_bitalino_incompatibilities_are_technical_blocks(fixture,bad):
    batch,m=fixture
    if bad=='ADC':batch=_bind(replace(batch,context=replace(batch.context,unit='ADC')))
    elif bad=='unknown_units':batch=_bind(replace(batch,context=replace(batch.context,unit='u. originales')))
    elif bad=='unknown_lead':batch=_bind(replace(batch,context=replace(batch.context,lead=None)))
    elif bad=='other_lead':batch.representation['lead']='II';batch=_bind(replace(batch,context=replace(batch.context,lead='II')))
    elif bad=='channel_as_lead':
        m['input_spec']['leads']=['A2'];batch.representation['lead']='A2'
        # Validate the model declaration separately; no binding helper may
        # promote an ADC channel to a lead in the context either.
        with pytest.raises(ValueError):api.validate_model_metadata(m)
        with pytest.raises(ValueError):api.bind_feature_provenance(replace(batch.context,lead='A2'),batch.r_peaks,
            batch.features,batch.representation_r_peaks,batch.representation,batch.quality_valid,
            batch.processable,batch.exclusion_reasons,peak_source='detected')
    elif bad=='causal':batch.representation['preprocessing']['zero_phase']=False;batch=_bind(batch)
    else:batch.representation['fs']=1000;batch=_bind(batch)
    stub=PredictDouble()
    with pytest.raises(ValueError) as error:api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    assert str(error.value) and not stub.calls


def test_explicit_reviewed_transform_metadata_preserves_original_time_only(fixture):
    batch,m=fixture
    # Metadata fixture only: no code calibrates or resamples any signal.
    original=np.rint(batch.r_peaks*1000/360).astype(int)
    c=replace(batch.context,fs=1000,unit='ADC',n_samples=round(2600*1000/360),
              r_peaks_sha256=api.r_peaks_fingerprint(original))
    batch=replace(batch,context=c,r_peaks=original)
    X=batch.features.copy();X.index=pd.Index(original,name='r_sample_original')
    batch=replace(batch,features=X)
    stub=PredictDouble()
    with pytest.raises(ValueError):api.infer_synthetic_contract(_bind(batch),m,stub,expected_context=c)
    base=dict(method='SYNTHETIC_METADATA_ONLY',reviewed=True,reviewed_by='TEST_FIXTURE_NOT_A_CALIBRATION',
              parameters_sha256='1'*64,evidence_sha256='2'*64)
    calibration=dict(base,id='synthetic-calibration',kind='calibration',input_unit='ADC',output_unit='mV')
    resampling=dict(base,id='synthetic-resampling',kind='resampling',input_fs=1000,output_fs=360)
    m['permitted_transformations']=[calibration,resampling]
    batch.representation['transformations']=[calibration,resampling]
    batch=_bind(batch)
    result=api.infer_synthetic_contract(batch,m,stub,expected_context=c)
    assert [b.original_r_sample for b in result.beats]==original.tolist()
    assert [b.original_time_s for b in result.beats]==(original/1000).tolist()
    assert result.provenance['validated'] is False
    assert not api.patterns_from_classification(result,expected_context=c).available
    bad=deepcopy(batch.representation);bad['transformations'][0]['parameters_sha256']='3'*64
    with pytest.raises(ValueError):api.validate_batch(_bind(replace(batch,representation=bad)),m,expected_context=c)
    bad=deepcopy(batch.representation);bad['transformations'].reverse()
    with pytest.raises(ValueError,match='Orden incompatible'):
        api.validate_batch(_bind(replace(batch,representation=bad)),m,expected_context=c)


def test_original_vs_model_frequency_requires_reviewed_resampling(fixture):
    batch,m=fixture
    original=np.rint(batch.r_peaks*1000/360).astype(int)
    c=replace(batch.context,fs=1000,n_samples=round(2600*1000/360),r_peaks_sha256=api.r_peaks_fingerprint(original))
    X=batch.features.copy();X.index=pd.Index(original,name='r_sample_original')
    batch=_bind(replace(batch,context=c,r_peaks=original,features=X))
    with pytest.raises(ValueError,match='remuestreo'):api.validate_batch(batch,m,expected_context=c)


def test_no_cross_evaluation_results_and_real_execution_stays_disabled(fixture):
    batch,m=fixture;stub=PredictDouble()
    other=replace(batch.context,evaluation_id='synthetic-eval-B')
    with pytest.raises(ValueError):api.infer_synthetic_contract(batch,m,stub,expected_context=other)
    result=api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    with pytest.raises(ValueError):api.patterns_from_classification(result,expected_context=other)
    with pytest.raises(ValueError):api.patterns_from_classification(replace(result,context=other),expected_context=other)
    real_context=replace(batch.context,source_kind='uploaded')
    real_batch=_bind(replace(batch,context=real_context))
    m['purpose']='candidate_real';unused=PredictDouble()
    with pytest.raises(ValueError,match='Clasificación RF no disponible'):
        api.infer_synthetic_contract(real_batch,m,unused,expected_context=real_context)
    assert not unused.calls


def test_current_retrospective_pipeline_preserved_and_csv_units_blocked():
    from p4_pipeline import analyze_file,AnalysisConfig,report_dict
    from workflow_runtime import synthetic_ecg
    result=analyze_file(synthetic_ecg(),AnalysisConfig(source_kind='synthetic'))
    before=deepcopy(report_dict(result));peaks=result.peaks.copy()
    context=api.context_from_analysis(result,'synthetic-existing-pipeline')
    assert context.fs==1000 and context.unit=='u. originales' and context.lead is None
    assert result.aami_labels is None and result.aami_provenance is None
    assert before==report_dict(result)
    np.testing.assert_array_equal(result.peaks,peaks)
    result.acquisition['analysis_scope']='segment'
    with pytest.raises(ValueError):api.context_from_analysis(result,'synthetic-existing-pipeline')


def test_all_excluded_does_not_call_predict_and_keeps_each_beat(fixture):
    batch,m=fixture
    batch=_bind(replace(batch,features=batch.features.iloc[:0].copy(),quality_valid=np.zeros(6,dtype=bool),
                        processable=np.zeros(6,dtype=bool),exclusion_reasons=('not_classifiable_Q_or_invalid',)*6))
    stub=PredictDouble([])
    result=api.infer_synthetic_contract(batch,m,stub,expected_context=batch.context)
    assert not stub.calls and len(result.beats)==6
    assert all(beat.label is None and not beat.processable for beat in result.beats)
    assert not api.patterns_from_classification(result,expected_context=batch.context).available


def test_bare_numpy_matrix_has_no_verified_column_order(fixture):
    batch,m=fixture;stub=PredictDouble()
    with pytest.raises(ValueError):
        api.infer_synthetic_contract(replace(batch,features=batch.features.to_numpy()),m,stub,expected_context=batch.context)
    assert not stub.calls


def test_only_predict_receives_a_copy_of_the_feature_frame(fixture):
    batch,m=fixture;before=batch.features.copy(deep=True)
    class MutatingDouble(PredictDouble):
        def predict(self,X):
            X.iloc[0,0]=999
            return super().predict(X)
    api.infer_synthetic_contract(batch,m,MutatingDouble(),expected_context=batch.context)
    pd.testing.assert_frame_equal(batch.features,before)


def test_no_silent_cropping_of_same_frequency_representation(fixture):
    batch,m=fixture
    batch.representation['n_samples']-=1
    with pytest.raises(ValueError,match='longitud original'):
        api.validate_batch(_bind(batch),m,expected_context=batch.context)
