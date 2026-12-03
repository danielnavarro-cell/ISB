"""Prepare/check local acquisition configuration; reuse the existing adapter.

No filtering, extraction, classification, database access or sensor guessing.
Declared D1/D2/D3 -> I/II/III and 3.3 V are operator statements, not instrument
calibration. The commercial sensor identity and electrode wiring remain unknown.
"""
from pathlib import Path
import argparse,hashlib,json,os,re,subprocess,tomllib
from dataclasses import asdict
from typing import Any
from bitalino_integration import AcquisitionProfile,acquisition_profile,local_research_enabled,DATASHEET
from ecg_import import inspect_ecg_file,acquisition_metadata

ROOT=Path(__file__).resolve().parents[1]
DEFAULT_PROFILES=ROOT/'config_local/bitalino_profiles.json'


def _sources(data_dir):
    directory=Path(data_dir)
    for path in sorted(directory.rglob('*.txt')):
        content=path.read_bytes();info=inspect_ecg_file(content)
        if info['format']=='OpenSignals':
            header=json.loads(next(line[1:].strip() for line in info['headers']
                                   if line[1:].strip().startswith('{')))
            device=next(iter(header.values()))
            facts=acquisition_metadata(device,info['suggested_channel'])
            info.update(adc_bits=facts['adc_bits'],device_family=facts['device'])
        yield path,hashlib.sha256(content).hexdigest(),info


def prepare_profiles(data_dir,destination):
    """Idempotent synchronization; never overwrite an existing profile/fact."""
    destination=Path(destination)
    sources=list(_sources(data_dir))
    fresh=not destination.exists()
    document: dict[str,Any]=json.loads(destination.read_text(encoding='utf-8-sig')) if not fresh else {
        'schema_version':1,'records':{},'acquisitions':{},
        'operator_declarations':{
            'voltage_v':3.3,'voltage_evidence':'Declaración del operador; no medición independiente.',
            'lead_labels':{'D1':'I','D2':'II','D3':'III'},
            'scope_sha256':[sha for _,sha,_ in sources],
            'lead_evidence':'Declaración del equipo; no inferida del canal A2.',
            'conventional_DII_hypothesis':{'IN+':'pierna izquierda','IN-':'brazo derecho','REF':'pierna derecha',
                                         'actual_placement_confirmed':False}},
        'supported_nominal_hypothesis':{'sensor_reference':'ECG 011020','revision':'B',
            'nominal_gain':1100,'nominal_vcc_v':3.3,'nominal_band_hz':[.5,40],
            'datasheet':DATASHEET,'verified_for_acquisitions':False,
            'reason':'Sensor comercial BITalino del laboratorio, sin identificación física exacta.'}}
    if (not isinstance(document,dict) or document.get('schema_version')!=1
            or not isinstance(document.get('records'),dict)
            or not isinstance(document.get('acquisitions',{}),dict)):
        raise ValueError('Estructura de perfiles inválida: no se sobrescribió el archivo.')
    acquisitions=document.setdefault('acquisitions',{})
    declarations=document.get('operator_declarations',{})
    if isinstance(declarations,dict):
        # For pre-existing templates without scope, freeze their existing IDs.
        # Newly added files never inherit facts based on a D2 filename alone.
        declarations.setdefault('scope_sha256',list(document['records']))
    declared=set(declarations.get('scope_sha256',[])) if isinstance(declarations,dict) else set()
    explicit_DII={'basal d2.txt','hipoventilación d2 (1).txt','hiperventilacion d2 (1).txt'}
    count=0;added=0
    for path,sha,info in sources:
        count+=1
        match=re.search(r'D([123])(?=\D|$)',path.stem,re.I)
        lead={'1':'I','2':'II','3':'III'}[match[1]] if match and sha in declared else ''
        if sha not in document['records']:
            # The unknown model/revision and physical wiring are deliberately
            # blank. A2/fs/ADC facts cannot supply those confirmations.
            profile=AcquisitionProfile('', '',3.3,False,sha in declared,lead,'','',
                '3,3 V y etiquetas DI/DII/DIII declarados por el equipo; sensor/revisión, montaje y polaridad pendientes.'
                if sha in declared else 'Registro añadido fuera del alcance de las declaraciones del equipo; completar sus datos físicos.')
            profile_data=asdict(profile)
            if sha not in declared:profile_data['vcc']=None
            document['records'][sha]=profile_data;added+=1
        acquisitions.setdefault(sha,dict(relative_file=str(path.relative_to(data_dir)),
            declared_lead=lead,prioritize_DII=lead=='II',format=info['format'],sampling_rate_hz=info['fs'],
            channel=info['suggested_channel'],adc_bits=info.get('adc_bits'),
            samples=info['total_samples'],unit=info['unit']))
        acquisitions[sha].setdefault('explicit_DII_identification_by_team',
                                    sha in declared and path.name.casefold() in explicit_DII)
    destination.parent.mkdir(parents=True,exist_ok=True)
    # Atomic replacement avoids leaving half a JSON if interrupted. A prior
    # valid profile document is kept intact until the complete write succeeds.
    temporary=destination.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(document,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    temporary.replace(destination)
    return dict(files=count,new_profiles=added,profile_count=len(document['records']),path=str(destination))


def configuration_status(data_dir,profiles_path):
    """Use exactly the productive gate/validator; no model or signal processing."""
    path=Path(profiles_path)
    document: dict[str,Any]=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(document,dict) or not isinstance(document.get('records'),dict):
        raise ValueError('Estructura de perfiles inválida.')
    records: list[dict[str,Any]]=[]
    for file,sha,info in _sources(data_dir):
        compatible=False
        try:
            configured=os.getenv('IMPULSO_BITALINO_PROFILES')
            if configured and Path(configured).resolve()!=path.resolve():
                raise ValueError('IMPULSO_BITALINO_PROFILES apunta a otro archivo; revisar la ruta del servidor.')
            acquisition_profile(sha)
            if (info['format']!='OpenSignals' or info['fs']!=1000 or info['suggested_channel']!='A2'
                    or info.get('adc_bits')!=10 or 'bitalino' not in info.get('device_family','').lower()):
                raise ValueError('El encabezado no coincide con BITalino TXT/A2/10 bits/1000 Hz admitido por el adaptador.')
            compatible=True;reason='Perfil aceptado por el adaptador; inferencia todavía no ejecutada.'
        except (ValueError,TypeError,KeyError,OSError) as exc:reason=str(exc)
        raw=document['records'].get(sha,{})
        missing=[]
        if not raw.get('sensor_confirmed') or not raw.get('sensor_reference') or not raw.get('revision'):
            missing.append('identificación/aplicabilidad del sensor ECG 011020 revisión B')
        if not raw.get('vcc_confirmed'):missing.append('alimentación aplicable al registro')
        if raw.get('lead') not in ('I','II','III'):missing.append('derivación')
        if not raw.get('electrode_placement'):missing.append('montaje IN+/IN-/REF realmente utilizado')
        if raw.get('polarity') not in ('native','reversed'):missing.append('polaridad real del montaje')
        records.append(dict(relative_file=str(file.relative_to(data_dir)),source_sha256=sha,
            lead_declared=raw.get('lead'),priority_DII=raw.get('lead')=='II',ready=compatible,
            fs_hz=info['fs'],channel=info['suggested_channel'],adc_bits=info.get('adc_bits'),
            reason=reason,missing_facts=missing))
    return dict(gate_enabled=local_research_enabled(),
        environment={key:os.getenv(key) for key in ('IMPULSO_BITALINO_RESEARCH','IMPULSO_BITALINO_PROFILES')},
        records=records,ready=sum(1 for r in records if r['ready']),blocked=sum(1 for r in records if not r['ready']),
        real_inference_performed=False,model_loaded=False)


def launch_command(root=ROOT):
    root=Path(root)
    return [str(root/'.venv/Scripts/python.exe'),'-B','-m','streamlit','run',
            str(root/'Software_/app.py'),'--server.address=127.0.0.1']


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profiles',type=Path,default=DEFAULT_PROFILES)
    parser.add_argument('--data',type=Path,default=ROOT/'Data')
    parser.add_argument('--check',action='store_true',help='Preparar y comprobar; no iniciar la interfaz.')
    parser.add_argument('--launch',action='store_true',help='Iniciar la app local después de comprobar perfiles.')
    parser.add_argument('--output',type=Path,help='Guardar estado de comprobación local.')
    args=parser.parse_args()
    try:
        initial={key:os.getenv(key) for key in ('IMPULSO_BITALINO_RESEARCH','IMPULSO_BITALINO_PROFILES')}
        prepared=prepare_profiles(args.data,args.profiles)
        # These changes apply only to this process and its Streamlit child.
        # No registry/User/Machine variables or global execution policy changes.
        os.environ['IMPULSO_BITALINO_RESEARCH']='true'
        os.environ['IMPULSO_BITALINO_PROFILES']=str(args.profiles.resolve())
        os.environ['IMPULSO_ENABLE_HEALTHYPI']='false'
        status=configuration_status(args.data,args.profiles)
        status.update(initial_environment=initial,preparation=prepared,healthypi_enabled=False)
        # Inspect the SAME transport configuration as the app without opening
        # SQLite, connecting to SMTP or serializing credentials into status.
        from workflow_runtime import mail_transport,public_demo_only
        secrets_file=ROOT/'.streamlit/secrets.toml'
        settings=tomllib.loads(secrets_file.read_text(encoding='utf-8')).get('impulso',{}) if secrets_file.is_file() else {}
        mail=mail_transport(settings,mode=os.getenv('IMPULSO_MODE',settings.get('mode','demo')),
                            demo_only=public_demo_only(settings))
        status['mail']=dict(transport='suspendido' if getattr(mail,'disabled',False) else 'simulado' if mail.simulated else 'smtp',
                            ready=not bool(getattr(mail,'configuration_error',None)),
                            fictitious_only=bool(getattr(mail,'fictitious_only',False)),
                            error=getattr(mail,'configuration_error',None))
        print(json.dumps(status,indent=2,ensure_ascii=True),flush=True)
        if args.output:
            args.output.parent.mkdir(parents=True,exist_ok=True)
            args.output.write_text(json.dumps(status,indent=2,ensure_ascii=False),encoding='utf-8')
        if args.launch:
            print('Inicio local. Los perfiles pendientes conservan ECG pero bloquean XGBoost.',flush=True)
            return subprocess.call(launch_command(),cwd=ROOT)
        return 0
    except (ValueError,TypeError,OSError,KeyError) as exc:
        print('Configuracion no iniciada: '+str(exc),flush=True)
        return 1


if __name__=='__main__':raise SystemExit(main())
