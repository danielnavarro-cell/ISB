"""Configuration only: no new signal processing, hardware or model evaluation."""
from dataclasses import asdict
import hashlib,json
from pathlib import Path
import pytest
from test_bitalino_xgboost import synthetic_opensignals,profile
from bitalino_local_config import prepare_profiles,configuration_status,launch_command


@pytest.fixture
def files(tmp_path):
    data=tmp_path/'Data';data.mkdir()
    for i in (1,2,3):
        content,_=synthetic_opensignals(5+i)
        (data/f'BASAL D{i}.txt').write_bytes(content)
    return data,tmp_path/'config_local/bitalino_profiles.json'


def test_declared_lead_is_not_confirmed_hardware_or_polarity(files):
    data,path=files
    result=prepare_profiles(data,path)
    assert result['files']==3
    doc=json.loads(path.read_text(encoding='utf-8'))
    assert len(doc['records'])==3
    assert {p['lead'] for p in doc['records'].values()}=={'I','II','III'}
    for record in doc['records'].values():
        assert record['sensor_confirmed'] is False
        assert record['sensor_reference']=='' and record['revision']==''
        assert record['electrode_placement']=='' and record['polarity']==''
        assert record['vcc']==3.3 and record['vcc_confirmed'] is True
        assert 'declarados' in record['evidence']
    assert doc['supported_nominal_hypothesis']['verified_for_acquisitions'] is False


def test_existing_profile_is_preserved_and_unknown_keys_are_not_erased(files):
    data,path=files;prepare_profiles(data,path)
    document=json.loads(path.read_text(encoding='utf-8'))
    key=next(iter(document['records']))
    document['records'][key]=asdict(profile())
    document['operator_notes']='Local note to retain'
    path.write_text(json.dumps(document),encoding='utf-8')
    prepare_profiles(data,path)
    updated=json.loads(path.read_text(encoding='utf-8'))
    assert updated['records'][key]==asdict(profile())
    assert updated['operator_notes']=='Local note to retain'


def test_check_reports_each_file_and_never_loads_model(files,monkeypatch):
    from unittest.mock import patch
    data,path=files;prepare_profiles(data,path)
    monkeypatch.setenv('IMPULSO_BITALINO_RESEARCH','true')
    monkeypatch.setenv('IMPULSO_BITALINO_PROFILES',str(path))
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    monkeypatch.delenv('STREAMLIT_SHARING_MODE',raising=False)
    with patch('bitalino_integration.XGBoostService',side_effect=AssertionError('No inference in preflight')):
        status=configuration_status(data,path)
    assert status['ready']==0 and status['blocked']==3
    assert status['gate_enabled'] and not status['real_inference_performed']
    assert all('sensor' in r['reason'] for r in status['records'])
    assert all(r['source_sha256']==hashlib.sha256((data/r['relative_file']).read_bytes()).hexdigest() for r in status['records'])


def test_bad_profile_json_is_not_overwritten(files):
    data,path=files;path.parent.mkdir(parents=True)
    path.write_text('[]',encoding='utf-8')
    with pytest.raises(ValueError):prepare_profiles(data,path)
    assert path.read_text()=='[]'


def test_local_launch_keeps_hardware_off_and_uses_project_venv():
    command=launch_command(Path('C:/project'))
    assert command[0].replace('\\','/').endswith('.venv/Scripts/python.exe')
    assert command[1:5]==['-B','-m','streamlit','run']
    assert '--server.address=127.0.0.1' in command


def test_wrong_environment_profile_path_reports_specific_cause(files,monkeypatch):
    data,path=files;prepare_profiles(data,path)
    monkeypatch.setenv('IMPULSO_BITALINO_PROFILES',str(path.with_name('other.json')))
    status=configuration_status(data,path)
    assert status['blocked']==3
    assert all('apunta a otro archivo' in record['reason'] for record in status['records'])


def test_profile_validity_check_does_not_execute_inference(files,monkeypatch):
    from unittest.mock import patch
    data,path=files;prepare_profiles(data,path)
    document=json.loads(path.read_text(encoding='utf-8'))
    key=next(iter(document['records']));document['records'][key]=asdict(profile())
    path.write_text(json.dumps(document),encoding='utf-8')
    monkeypatch.setenv('IMPULSO_BITALINO_RESEARCH','true')
    monkeypatch.setenv('IMPULSO_BITALINO_PROFILES',str(path))
    monkeypatch.setenv('IMPULSO_PUBLIC_DEMO_ONLY','false')
    monkeypatch.delenv('STREAMLIT_SHARING_MODE',raising=False)
    with patch('bitalino_integration.XGBoostService',side_effect=AssertionError('No ML preflight')):
        status=configuration_status(data,path)
    assert status['ready']==1 and status['blocked']==2
    assert status['model_loaded'] is False


def test_new_file_does_not_inherit_operator_statements_from_name(files):
    data,path=files;prepare_profiles(data,path)
    content,_=synthetic_opensignals(9)
    (data/'OTRO D2.txt').write_bytes(content)
    prepare_profiles(data,path)
    doc=json.loads(path.read_text(encoding='utf-8'))
    new=doc['records'][hashlib.sha256(content).hexdigest()]
    assert new['lead']=='' and new['vcc'] is None and new['vcc_confirmed'] is False
