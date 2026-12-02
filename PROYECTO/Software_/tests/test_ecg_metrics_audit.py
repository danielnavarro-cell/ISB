import numpy as np
import pytest
from types import SimpleNamespace
from ecg_metrics_audit import triples,rr_review
from qrs_evaluation import score_events


def test_only_expert_qrs_triples_not_p_t_boundaries():
    a=SimpleNamespace(sample=np.array([1,2,3,5,6,7,9,10,11]),
        symbol=['(','p',')','(','N',')','(','t',')'],num=[0,0,0,1,0,1,2,0,2])
    np.testing.assert_array_equal(triples(a),[[5,6,7]])


def test_duplicates_missing_and_insufficient_beats_are_not_repaired():
    with pytest.raises(ValueError):rr_review([1,1,100],128)
    assert rr_review([0,128],128)['experimental_bpm'] is None
    r=rr_review([0,128,256,512,640],128)
    assert r['rr_ms']==[1000,1000,2000,1000]
    assert r['valid_intervals']==[True,True,False,True]
    assert r['bpm'] is None and r['experimental_bpm']==60


def test_frequency_quality_and_matching():
    p=np.arange(6)*128
    assert rr_review(p,128,quality=[True]*6,frequency_verified=True)['bpm']==60
    assert rr_review(p,125,quality=[True]*6,frequency_verified=True)['bpm']==pytest.approx(60*125/128)
    assert rr_review(p,128,quality=[False]*6)['experimental_bpm'] is None
    score=score_events([100,100,300],[100,200,300],1000,0)
    assert (score['TP'],score['FP'],score['FN'])==(2,1,1)
    assert score['F1']==pytest.approx(2/3)
