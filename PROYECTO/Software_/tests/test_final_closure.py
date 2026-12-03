"""Final product scope and fixed public examples; no physical acquisition."""
from unittest.mock import patch
from pathlib import Path
from io import BytesIO
import json
import numpy as np
from pypdf import PdfReader
import pytest
from app_features import healthypi_enabled
from test_professional_ui import local,login
from test_public_demo import anonymous


def test_healthypi_default_off_without_enumerating_ports(local,monkeypatch):
    monkeypatch.delenv('IMPULSO_ENABLE_HEALTHYPI',raising=False)
    assert healthypi_enabled() is False
    app=login()
    assert 'HealthyPi 5' not in app.segmented_control(key='route').options
    app.session_state['route']='HealthyPi 5'
    app.run()
    assert not app.exception and app.session_state['route']=='Inicio'
    assert '_hp5_controller' not in app.session_state
    assert not any('HealthyPi' in m.value for m in app.caption)
    assert not app.warning


def test_server_flag_can_reactivate_but_not_in_cloud(monkeypatch):
    monkeypatch.delenv('IMPULSO_ENABLE_HEALTHYPI',raising=False)
    with patch('app_features.public_demo_only',return_value=False):
        assert healthypi_enabled({'features':{'healthypi_enabled':True}})
        monkeypatch.setenv('IMPULSO_ENABLE_HEALTHYPI','true')
        assert healthypi_enabled()
        monkeypatch.setenv('STREAMLIT_SHARING_MODE','streamlit')
        assert not healthypi_enabled()
    monkeypatch.delenv('STREAMLIT_SHARING_MODE',raising=False)
    with patch('app_features.public_demo_only',return_value=True):
        assert not healthypi_enabled({'features':{'healthypi_enabled':True}})


@pytest.fixture(scope='module')
def archived():
    from ecg_system import analyze_public_reference
    with patch('ecg_system.XGBoostService',side_effect=AssertionError('No nueva inferencia DS2')), \
         patch('p4_pipeline.run_detector',side_effect=AssertionError('No nueva detección DS2')):
        return {record:analyze_public_reference(record_id=record) for record in ('100','200')}


@pytest.mark.parametrize('record,detected,classified',[('100',2273,2266),('200',2600,2593)])
def test_archived_ds2_keeps_original_indices_strict_mask_and_provenance(archived,record,detected,classified):
    from ecg_system import ASSETS
    result,_=archived[record]
    original=json.loads((ASSETS/f'mitbih_{record}_archived.json').read_text(encoding='utf-8'))
    ml=result.classification_info
    assert ml['archived_result'] and ml['quality_policy']=='strict'
    assert ml['patterns']['available'] and ml['patterns']['validated'] is False
    assert ml['detected']==detected and ml['classified']==classified and ml['excluded']==7
    assert ml['beats']==original['beats']
    np.testing.assert_array_equal(result.peaks,[b['r_sample_original'] for b in original['beats']])
    np.testing.assert_allclose(result.rr_table.rr_ms,np.diff(result.peaks)/360*1000)
    assert all(b['predicted_class']=='' for b in ml['beats'] if not b['classified'])
    assert result.acquisition['public_record']==record and 'DS2' in result.acquisition['public_split']
    assert result.detector_info['archived'] and ml['provenance']['source_predictions_sha256']


def test_professional_switch_archived_references_preserves_history_and_pdf(local,archived):
    app=login();app.button(key='new').click().run()
    app.text_input(key='person_first').set_value('Persona')
    app.text_input(key='person_last').set_value('Ficticia')
    app.checkbox(key='person_consent').check();app.button(key='register_submit').click().run()
    app.segmented_control(key='source').set_value('MIT-BIH · XGBoost experimental').run()
    with patch('ecg_system.analyze_public_reference',side_effect=lambda **kwargs:archived[kwargs['record_id']]):
        for record in ('100','200'):
            app.selectbox(key='public_record').set_value(record).run()
            assert app.session_state['analysis'] is None
            app.button(key='analyze_public_reference').click().run()
            assert not app.exception
            result=app.session_state['analysis']
            assert result.acquisition['public_record']==record
            token=app.session_state['auth_token'];eid=app.session_state['evaluation_id']
            stored=local.get(token,eid)
            assert stored['report']['classification']['beats']==result.classification_info['beats']
            pdf=local.ensure_pdf(token,eid)
            reader=PdfReader(BytesIO(pdf))
            # New reports retain all episode times; record 200 has 112 archived
            # candidates and a legible multipage episode table.
            assert len(reader.pages)>2 if record=='200' else len(reader.pages)==2
            text=''.join(p.extract_text() for p in reader.pages)
            assert f'MIT-BIH {record}' in text and 'HealthyPi' not in text and 'XGBoost' in text
            from pdf_checks import technical_report
            frozen=technical_report(reader)
            assert frozen['classification']['archived_result'] is True
            assert frozen['classification']['patterns']==stored['report']['classification']['patterns']


def test_unknown_public_record_does_not_accept_a_path():
    from ecg_system import public_reference
    with pytest.raises(ValueError):public_reference('../Data/BASAL/BASALD1.txt')


def test_public_record_switch_clears_previous_pdf_and_never_opens_private_history(anonymous,archived):
    app=anonymous
    app.button(key='enter_particular').click().run()
    app.segmented_control(key='public_demo_source').set_value('MIT-BIH · XGBoost').run()
    with patch('ecg_system.analyze_public_reference',side_effect=lambda **kwargs:archived[kwargs['record_id']]):
        for record in ('100','200'):
            app.selectbox(key='public_demo_mit_record').set_value(record).run()
            assert 'public_demo_mit_pdf_bytes' not in app.session_state
            app.button(key='public_demo_mit_run').click().run()
            app.button(key='public_demo_mit_pdf').click().run()
            assert not app.exception and not app.get('file_uploader')
            assert 'auth_token' not in app.session_state
            pages=PdfReader(BytesIO(app.session_state['public_demo_mit_pdf_bytes'])).pages
            assert len(pages)>2 if record=='200' else len(pages)==2
            assert f'MIT-BIH {record}' in ''.join(p.extract_text() for p in pages)


def test_public_asset_tampering_is_rejected_without_loading_a_model(monkeypatch,tmp_path):
    import ecg_system
    (tmp_path/'mitbih_200.npz').write_bytes(b'not a public ECG')
    monkeypatch.setattr(ecg_system,'ASSETS',tmp_path)
    with pytest.raises(ValueError,match='modificada'):ecg_system.public_reference('200')
