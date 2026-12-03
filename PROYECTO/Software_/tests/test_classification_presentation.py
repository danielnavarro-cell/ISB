"""Pure presentation: no model calls or clinical interpretation."""
import copy
import pytest
from classification_presentation import distribution_rows,coverage_metrics,episode_rows,episode_window


def info():
    return dict(available=True,detected=1868,classified=1862,excluded=6,
                class_counts=dict(F=0,N=1853,S=3,V=6))


def test_distribution_and_coverage_are_counts_not_confidence():
    data=info();before=copy.deepcopy(data)
    rows=distribution_rows(data);metrics=coverage_metrics(data)
    assert [r['code'] for r in rows]==['N','S','V','F']
    assert [r['count'] for r in rows]==[1853,3,6,0]
    assert sum(r['percent'] for r in rows)==pytest.approx(100)
    assert metrics['coverage_pct']==pytest.approx(1862/1868*100)
    assert data==before


def test_zero_denominators_do_not_create_performance_metrics():
    assert coverage_metrics(dict(detected=0,classified=0,excluded=0))['coverage_pct'] is None
    assert all(r['percent'] is None for r in distribution_rows(dict(classified=0,class_counts=dict(N=0,S=0,V=0,F=0))))


def test_episode_duration_and_label_slice_are_original_values():
    data=dict(beats=[{'predicted_class':v} for v in ['N','V','V','N']],patterns=dict(events=[dict(
        pattern_type='ventricular_couplet',start_beat=1,end_beat=2,start_time_s=4.2,end_time_s=5.1,n_beats=2)]))
    before=copy.deepcopy(data);row=episode_rows(data)[0]
    assert row['sequence']=='V V' and row['duration_s']==pytest.approx(.9)
    assert episode_window(row,0,6,margin=2)==pytest.approx((2.2,6))
    assert data==before


@pytest.fixture
def example():
    """Small artificial plotting fixture, never displayed as a real evaluation."""
    from types import SimpleNamespace
    import numpy as np
    beats=[dict(r_sample_original=(i+1)*1000,time_original_s=float(i+1),predicted_class=label,
                classified=label!='',quality_valid=label!='',exclusion_reason='' if label else 'quality')
           for i,label in enumerate(['N','S','V','F',''])]
    data=dict(available=True,detected=5,classified=4,excluded=1,class_counts=dict(N=1,S=1,V=1,F=1),beats=beats,
              model=dict(id='unit-test-only',runtime_version='fixture'),patterns=dict(available=False))
    x=np.sin(np.arange(6000)/20)
    return SimpleNamespace(raw=x,filtered=x.copy(),morphology=x.copy(),peaks=np.arange(1000,6000,1000),fs=1000.,
        acquisition=dict(start_s=0.,duration_s=6.,unit='mV'),config=SimpleNamespace(invert=False,detector='xqrs'),
        morphology_plan=None,classification_info=data,quality=None)


def test_overview_hides_dense_layers_without_removing_points(example):
    import numpy as np
    from p4_charts import ecg_figure
    before=example.raw.copy()
    general=ecg_figure(example,0,6,overview=True)
    detail=ecg_figure(example,0,6)
    for a,b in zip(general.data,detail.data):
        np.testing.assert_array_equal(a.x,b.x);np.testing.assert_array_equal(a.y,b.y)
    assert general.data[2].visible=='legendonly'
    normal=next(t for t in general.data if t.name.startswith('N ·'))
    assert normal.visible=='legendonly' and list(normal.x)==[1.]
    assert next(t for t in detail.data if t.name.startswith('N ·')).text==('N',)
    excluded=next(t for t in detail.data if t.name.startswith('Excluido'))
    assert list(excluded.x)==[5.] and list(excluded.y)==[example.morphology[5000]]
    np.testing.assert_array_equal(example.raw,before)


def test_distribution_has_identical_values_in_both_themes(monkeypatch):
    import app_theme
    from p4_charts import class_distribution_figure
    values=[]
    for mode in ('light','dark'):
        monkeypatch.setattr(app_theme,'current_mode',lambda:mode)
        fig=class_distribution_figure(info())
        values.append((list(fig.data[0].x),list(fig.data[0].y),list(fig.data[0].text)))
        assert fig.layout.paper_bgcolor==app_theme.get_palette()['panel']
    assert values[0]==values[1]


def test_detail_presets_and_navigation_do_not_change_signal(example):
    from streamlit.testing.v1 import AppTest
    def page(result):
        import streamlit as st
        from classification_ui import detail_window
        window=detail_window(result,key='unit')
        st.write(window)
    app=AppTest.from_function(page,args=(example,)).run()
    app.segmented_control(key='unit_duration').set_value(5).run()
    assert app.slider(key='unit_window').value==(0.,5.)
    app.button(key='unit_next').click().run()
    assert app.slider(key='unit_window').value==(1.,6.)
    assert not app.button(key='unit_previous').disabled
    app.button(key='unit_previous').click().run()
    assert app.slider(key='unit_window').value==(0.,5.)
    assert not app.exception
    assert not any('widget' in w.value.lower() for w in app.warning)


def test_compact_class_table_preserves_counts_and_denominator(example):
    from streamlit.testing.v1 import AppTest
    def page(data):
        from classification_ui import show_classification
        show_classification(data,key='compact_test')
    app=AppTest.from_function(page,args=(example.classification_info,)).run()
    assert not app.exception
    table=app.dataframe[0].value
    assert list(table.columns)==['Clase','Latidos','%']
    assert table['Clase'].tolist()==['N · Latidos normales y otros (AAMI N)',
        'S · Latidos ectópicos supraventriculares','V · Latidos ectópicos ventriculares','F · Latidos de fusión']
    assert table['Latidos'].tolist()==[1,1,1,1] and table['%'].tolist()==[25.,25.,25.,25.]
