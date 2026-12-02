"""Versioned RF provenance for FUTURE training; never retrofit old models."""
from pathlib import Path
import hashlib
import importlib.metadata
import json
import platform

from data_loader import RR_POLICY, TABLE_METADATA, validate_partition_frame
from features import FEATURE_COLUMNS, PRE_S, POST_S, validate_feature_frame

SCHEMA_VERSION = "impulso_rf_v2"
ROOT = Path(__file__).resolve().parents[1]


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def schema_hash():
    return hashlib.sha256(json.dumps(FEATURE_COLUMNS).encode()).hexdigest()


def versions():
    return {**{name: importlib.metadata.version(name) for name in
               ('numpy', 'scipy', 'pandas', 'scikit-learn', 'joblib', 'wfdb')},
            'python': platform.python_version()}


def make_manifest(df, params, *, classes, data_hash, selection):
    """Record exactly the validated input and code used by a future fit."""
    validate_feature_frame(df, TABLE_METADATA)
    validate_partition_frame(df)
    if selection not in ('fixed', 'cv_ds1') or not data_hash:
        raise ValueError('Procedencia de seleccion/datos incompleta.')
    def partition(split):
        part = df[df.split == split]
        return dict(db='mitbih', records=sorted(part.record.unique()),
                    patients=sorted(part.patient_id.unique()), rows=len(part),
                    class_counts={str(k): int(v) for k,v in part.clase_aami.value_counts().items()})
    sources = ['Software_/data_loader.py', 'Software_/build_features.py',
               'Software_/features.py', 'Software_/filters.py', 'Software_/validation.py',
               'Software_/model_metadata.py', 'Software_/peak_detection.py',
               'RandomForest/train (1).py', 'RandomForest/classifier (1).py']
    return dict(schema_version=SCHEMA_VERSION, feature_columns=list(FEATURE_COLUMNS),
                feature_schema_sha256=schema_hash(), rr_policy=RR_POLICY,
                classes=list(classes), params=dict(params), parameter_selection=selection,
                training=partition('DS1'), internal_evaluation=partition('DS2'),
                external_data_used_for_fit=False, feature_csv_sha256=data_hash,
                peak_source=str(df.peak_source.iloc[0]), versions=versions(),
                preprocessing=dict(fs=360, signal_unit='mV', bandpass_hz=[0.5,40],
                                   notch_hz=60, zero_phase=True, pre_s=PRE_S, post_s=POST_S,
                                   window_points=100, causal=False),
                source_sha256={name: sha256_file(ROOT/name) for name in sources})


def validate_manifest(manifest):
    required = {'schema_version','feature_columns','feature_schema_sha256','rr_policy',
                'classes','params','parameter_selection','training','internal_evaluation',
                'external_data_used_for_fit','feature_csv_sha256','peak_source','versions',
                'preprocessing','source_sha256'}
    if not required <= set(manifest):
        raise ValueError('Manifiesto de modelo incompleto; procedencia no verificable.')
    if (manifest['schema_version'] != SCHEMA_VERSION or
        manifest['feature_columns'] != FEATURE_COLUMNS or
        manifest['feature_schema_sha256'] != schema_hash() or manifest['rr_policy'] != RR_POLICY):
        raise ValueError('Esquema/orden de caracteristicas o politica RR incompatible.')
    if (len(manifest['classes']) != 4 or set(manifest['classes']) != {'N','S','V','F'} or
        manifest['external_data_used_for_fit'] is not False):
        raise ValueError('Clases o procedencia de entrenamiento incorrectas.')
    from data_loader import get_split, get_patient_id
    expected_train,expected_test = get_split('mitbih')
    for key,allowed in [('training',expected_train),('internal_evaluation',expected_test)]:
        part = manifest[key]
        if (part.get('db') != 'mitbih' or not part.get('records') or
            not set(part['records']) <= set(allowed) or
            set(part.get('patients', [])) != {get_patient_id('mitbih',r) for r in part['records']}):
            raise ValueError('Particion del manifiesto incompatible con MIT-BIH estricto.')
    if set(manifest['training']['patients']) & set(manifest['internal_evaluation']['patients']):
        raise ValueError('Pacientes compartidos en el manifiesto.')


def save_manifest(model_path, manifest):
    """Called only after a newly authorized fit/save; never on legacy artefacts."""
    validate_manifest(manifest)
    manifest = {**manifest, 'model_sha256': sha256_file(model_path)}
    Path(str(model_path)+'.json').write_text(json.dumps(manifest,indent=2,allow_nan=False),encoding='utf-8')


def read_verified_manifest(model_path):
    sidecar = Path(str(model_path)+'.json')
    if not sidecar.exists():
        raise ValueError('Modelo sin manifiesto verificable; no se declara compatible. No regenerar metadatos retrospectivos.')
    manifest = json.loads(sidecar.read_text(encoding='utf-8'))
    validate_manifest(manifest)
    if manifest.get('model_sha256') != sha256_file(model_path):
        raise ValueError('El hash del modelo no coincide con su manifiesto.')
    current = versions()
    if any(manifest['versions'].get(k) != current[k] for k in ('numpy','scikit-learn','joblib')):
        raise ValueError('Versiones de serializacion incompatibles; usar el entorno registrado.')
    return manifest
