"""Presentation-only cleanup: actionable notices stay visible, details stay available."""
from pathlib import Path
import numpy as np
from streamlit.testing.v1 import AppTest
from test_professional_ui import local,login
from workflow_runtime import synthetic_ecg


def test_unknown_warnings_are_not_hidden_and_duplicates_are_removed():
    app=AppTest.from_string("""
from quality_ui import show_analysis_notices
show_analysis_notices(['Fallo de adquisición: revisar conexión.',
                      'Fallo de adquisición: revisar conexión.'],unit='ADC')
""").run()
    assert not app.exception
    values=[x.value for x in app.warning]
    assert len(values)==1
    assert len([v for v in values if 'Fallo de adquisición' in v])==1
    assert any('sin calibración' in v for v in values)


def test_synthetic_notice_cannot_be_folded_into_methodology():
    app=AppTest.from_string("""
from quality_ui import show_analysis_notices
show_analysis_notices([],unit='mV',synthetic=True)
""").run()
    assert not app.exception
    assert any('sintéticos' in w.value for w in app.info)


def test_cleanup_keeps_analysis_traceability_and_frozen_pdf(local):
    app=login();app.button(key='new').click().run()
    app.text_input(key='person_first').set_value('Persona')
    app.text_input(key='person_last').set_value('Ficticia')
    app.checkbox(key='person_consent').check()
    app.button(key='register_submit').click().run()
    app.file_uploader[0].upload('synthetic.csv',synthetic_ecg()).run()
    next(b for b in app.button if b.label=='Analizar registro completo').click().run()
    assert not app.exception
    result=app.session_state['analysis']
    original=(result.raw.copy(),result.filtered.copy(),result.peaks.copy(),result.metrics.copy())
    token,eid=app.session_state['auth_token'],app.session_state['evaluation_id']
    pdf=local.ensure_pdf(token,eid)
    information=next(e for e in app.expander if e.label=='Información técnica y alcance')
    assert information.proto.expanded is False
    assert any(result.analysis_id in x.value for x in information.caption)
    assert not any('Arrastra para desplazarte' in x.value for x in app.caption)
    app.segmented_control(key='section').set_value('Intervalos RR').run()
    assert not app.exception and app.get('dataframe')
    assert any('sin calibración' in w.value for w in [*app.warning,*app.info])
    app.segmented_control(key='section').set_value('Clasificación y ritmo').run()
    assert not app.exception and any('no disponible' in w.value.lower() for w in app.info)
    assert any('Metodología'==e.label for e in app.expander)
    for value,expected in zip((result.raw,result.filtered,result.peaks),original[:3]):
        np.testing.assert_array_equal(value,expected)
    assert result.metrics==original[3] and local.ensure_pdf(token,eid)==pdf
    app.segmented_control(key='route').set_value('Historial').run()
    assert not app.exception
    assert any(e.label=='Información técnica y alcance' for e in app.expander)
    assert local.ensure_pdf(token,eid)==pdf


def test_invalid_quality_remains_an_actionable_warning():
    app=AppTest.from_string("""
import numpy as np
from ecg_quality import assess_quality
from quality_ui import show_quality
report=assess_quality(np.zeros(5000),1000,'ADC')
show_quality(report,key='test_quality')
""").run()
    assert not app.exception and app.warning
    assert any('Calidad técnica' in w.value for w in app.warning)
    assert app.expander[0].proto.expanded is False


def test_routine_experimental_context_does_not_create_yellow_alert():
    app=AppTest.from_string("""
from quality_ui import show_analysis_notices
show_analysis_notices([],unit='mV',classification_available=True)
""").run()
    assert not app.exception and not app.warning
    assert any('sin validación clínica' in c.value for c in app.caption)
