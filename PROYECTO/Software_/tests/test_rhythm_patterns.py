"""Explicit synthetic labels only; no patient ECG or inferred reference labels."""
from dataclasses import asdict
import numpy as np
import pytest
from rhythm_patterns import detect_rhythm_patterns, PatternConfig

SOURCE=dict(kind='synthetic',source='unit_test',validated=False,label_schema='AAMI')


def detect(sequence, **kwargs):
    labels=list(sequence)
    return detect_rhythm_patterns(np.arange(len(labels),dtype=int)*360+180,labels,360,
                                  provenance=SOURCE,**kwargs)


@pytest.mark.parametrize('sequence,expected',[
    ('NNNN',[]),
    ('NVNVNV',[('ventricular_bigeminy',0,5,3)]),
    ('NNVNNVNNV',[('ventricular_trigeminy',0,8,3)]),
    ('NVVN',[('ventricular_couplet',1,2,2)]),
    ('NVVVN',[('ventricular_run',1,3,3)]),
    ('NVVVVVN',[('ventricular_run',1,5,5)]),
    ('',[]),('N',[]),('V',[]),('NV',[]),('NNV',[]),
])
def test_operational_patterns_and_absolute_times(sequence,expected):
    events=detect(sequence)
    assert [(e.pattern_type,e.start_beat,e.end_beat,e.ventricular_beats) for e in events]==expected
    for e in events:
        assert e.start_time_s==e.start_beat+.5 and e.end_time_s==e.end_beat+.5
        assert e.n_beats==e.end_beat-e.start_beat+1
        assert e.source==SOURCE and e.quality_status=='not_assessed'
        assert set(asdict(e))=={'pattern_type','start_beat','end_beat','start_time_s','end_time_s',
                               'n_beats','ventricular_beats','source','quality_status'}


@pytest.mark.parametrize('barrier',['S','F','Q'])
def test_s_f_q_are_barriers_never_remapped(barrier):
    assert detect('NVNV'+barrier+'NVNV')==[]
    assert detect('NV'+barrier+'VNVNV')==[]
    events=detect('VV'+barrier+'VV')
    assert [(e.start_beat,e.end_beat) for e in events]==[(0,1),(3,4)]
    assert all(e.quality_status==('uncertain_boundary' if barrier=='Q' else 'not_assessed') for e in events)


@pytest.mark.parametrize('labels',[['N','X','V'],['N',None,'V'],['Normal','Anomalo'],['n','V'],['N ','V']])
def test_unknown_or_rr_labels_rejected(labels):
    with pytest.raises(ValueError,match='etiquetas'):
        detect_rhythm_patterns(np.arange(len(labels)),labels,1000,provenance=SOURCE)


@pytest.mark.parametrize('peaks,labels,fs',[
    ([2,1],['N','V'],1000),([1,1],['N','V'],1000),([-1,3],['N','V'],1000),
    ([1.,3.],['N','V'],1000),([True,False],['N','V'],1000),
    ([[1,3]],['N','V'],1000),([1,3],['N'],1000),([1,3],[['N','V']],1000),
    ([1,3],['N','V'],0),([1,3],['N','V'],np.nan),([1,3],['N','V'],True),
    ([1,3],['N','V'],'1000'),([1,3],['N','V'],np.inf),
])
def test_invalid_dimensions_indices_and_sampling_rate(peaks,labels,fs):
    with pytest.raises(ValueError):
        detect_rhythm_patterns(peaks,labels,fs,provenance=SOURCE)


def test_upper_bound_and_large_indices_are_checked():
    with pytest.raises(ValueError):
        detect_rhythm_patterns([0,100],['N','V'],1000,n_samples=100,provenance=SOURCE)
    with pytest.raises(ValueError):
        detect_rhythm_patterns(np.array([2**63],dtype=np.uint64),['V'],1000,provenance=SOURCE)
    assert detect_rhythm_patterns([],[],1000,n_samples=0,provenance=SOURCE)==[]
    with pytest.raises(ValueError,match='tiempos finitos'):
        detect_rhythm_patterns([1000],['V'],1e-309,provenance=SOURCE)


def test_priority_maximal_runs_and_no_overlapping_windows():
    events=detect('NVVVVN')
    assert len(events)==1 and events[0].pattern_type=='ventricular_run'
    events=detect('NVNVNVNVNV')
    assert len(events)==1 and events[0].ventricular_beats==5
    # The third V belongs to a maximal run; it cannot also complete bigeminy.
    events=detect('NVNVNVVVN')
    assert [(e.pattern_type,e.start_beat,e.end_beat) for e in events]==[('ventricular_run',5,7)]
    # Trigeminy has priority: the overlapping bigeminy tail has only two cycles.
    events=detect('NNVNNVNNVNVNV')
    assert [(e.pattern_type,e.start_beat,e.end_beat) for e in events]==[('ventricular_trigeminy',0,8)]
    # A longer remaining tail is still detected, using complete cycles only.
    events=detect('NNVNNVNNVNVNVNV')
    assert [e.pattern_type for e in events]==['ventricular_trigeminy','ventricular_bigeminy']
    assert events[0].end_beat<events[1].start_beat


def test_two_separate_episodes_and_reproducibility():
    sequence='NVNVNVNNNVNVNV'
    a,b=detect(sequence),detect(sequence)
    assert a==b and [(e.start_beat,e.end_beat) for e in a]==[(0,5),(8,13)]
    assert all(a[i].end_beat<a[i+1].start_beat for i in range(len(a)-1))


def test_quality_false_splits_events_and_marks_uncertain_boundary():
    mask=np.ones(8,dtype=bool)
    mask[3]=False
    assert detect('NVNVNVNV',valid_mask=mask)==[]
    mask=np.ones(7,dtype=bool);mask[3]=False
    events=detect('VVVVVVN',valid_mask=mask)
    assert [(e.pattern_type,e.start_beat,e.end_beat) for e in events]==[
        ('ventricular_run',0,2),('ventricular_couplet',4,5)]
    assert all(e.quality_status=='uncertain_boundary' for e in events)
    assert detect('NVNVNV',valid_mask=np.zeros(6,dtype=bool))==[]
    assert detect('NVNVNV',valid_mask=np.ones(6,dtype=bool))[0].quality_status=='valid_mask'
    for bad in ([True],[1]*6,[[True]*6]):
        with pytest.raises(ValueError):detect('NVNVNV',valid_mask=bad)


def test_irregular_rr_changes_times_not_sequence_rules():
    peaks=np.array([0,101,500,590,1210,4000],dtype=int)
    event=detect_rhythm_patterns(peaks,list('NVNVNV'),500,provenance=SOURCE)[0]
    assert event.start_time_s==0 and event.end_time_s==8
    assert event.n_beats==6 and event.ventricular_beats==3
    # A ventricular run is emitted even at slow rates; it is never labelled VT.
    event=detect_rhythm_patterns([0,5000,10000],list('VVV'),1000,provenance=SOURCE)[0]
    assert event.pattern_type=='ventricular_run' and event.end_time_s==10


def test_threshold_configuration_and_observed_complete_cycle_boundaries():
    assert detect('NVNVNV',config=PatternConfig(min_bigeminy_cycles=4))==[]
    assert len(detect('NVNV',config=PatternConfig(min_bigeminy_cycles=2)))==1
    assert len(detect('NNVNNV',config=PatternConfig(min_trigeminy_cycles=2)))==1
    assert detect('VVV',config=PatternConfig(min_run_beats=4))==[]
    assert detect('VV',config=PatternConfig(min_run_beats=4))[0].pattern_type=='ventricular_couplet'
    event=detect('VNVNVNVN')[0]
    assert (event.start_beat,event.end_beat,event.ventricular_beats)==(1,6,3)
    for kwargs in ({'min_bigeminy_cycles':1},{'min_trigeminy_cycles':0},{'min_run_beats':2},
                   {'min_run_beats':3.0},{'min_run_beats':True}):
        with pytest.raises(ValueError):PatternConfig(**kwargs)


def test_provenance_is_required_serializable_and_copied():
    for bad in ({},{**SOURCE,'kind':'rr_rule'},{**SOURCE,'source':''},
                {**SOURCE,'validated':'yes'},{**SOURCE,'label_schema':'binary'},
                {**SOURCE,'extra':np.nan}):
        with pytest.raises(ValueError):
            detect_rhythm_patterns([1,2],list('VV'),1000,provenance=bad)
    source={**SOURCE,'details':{'example':'two episodes'}}
    events=detect_rhythm_patterns(np.arange(5),list('VVNVV'),1000,provenance=source)
    events[0].source['details']['example']='changed result only'
    assert source['details']['example']=='two episodes'
    assert events[1].source['details']['example']=='two episodes'


def test_reproducible_synthetic_combinations_keep_event_invariants():
    rng=np.random.default_rng(407)
    for _ in range(200):
        count=int(rng.integers(1,90))
        seq=rng.choice(list('NV SFQ'.replace(' ','')),count,p=[.4,.4,.06,.06,.08])
        valid=rng.random(count)>.1
        peaks=np.cumsum(rng.integers(1,800,count))
        events=detect_rhythm_patterns(peaks,seq,360,provenance=SOURCE,valid_mask=valid)
        assert events==detect_rhythm_patterns(peaks,seq,360,provenance=SOURCE,valid_mask=valid)
        assert all(a.end_beat<b.start_beat for a,b in zip(events,events[1:]))
        for event in events:
            start,stop=event.start_beat,event.end_beat+1
            observed=seq[start:stop].tolist()
            assert valid[start:stop].all() and set(observed)<={'N','V'}
            assert event.n_beats==len(observed) and event.ventricular_beats==observed.count('V')
            assert event.start_time_s==peaks[start]/360 and event.end_time_s==peaks[stop-1]/360
            if event.pattern_type=='ventricular_run':assert observed==['V']*len(observed) and len(observed)>=3
            if event.pattern_type=='ventricular_couplet':assert observed==['V','V']
            if event.pattern_type=='ventricular_bigeminy':assert observed==['N','V']*event.ventricular_beats and event.ventricular_beats>=3
            if event.pattern_type=='ventricular_trigeminy':assert observed==['N','N','V']*event.ventricular_beats and event.ventricular_beats>=3
