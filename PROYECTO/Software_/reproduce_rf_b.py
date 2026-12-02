"""P4-RF-INTEGRATION-03: reproduce frozen DS2 labels, no training/evaluation.

Run explicitly with .venv. No Streamlit, metrics selection or alternative models.
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from data_loader import get_patient_id
from model_metadata import sha256_file
from rf_integration import ExperimentalModelB, IntegrationError, MODEL_B_PATH

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'resultados_bitalino/rf_reconstruccion_01'
FROZEN_SHA256='7e41cfa130c552fb47aa0a931da38dd2cb9c82bba623283cf8792c3d0026c97c'
PROTECTED=[
    'resultados_bitalino/rf_reconstruccion_01/model/model.joblib',
    'resultados_bitalino/rf_reconstruccion_01/model/model.joblib.json',
    'resultados_bitalino/rf_reconstruccion_01/dataset/features_mitbih.csv',
    'resultados_bitalino/rf_reconstruccion_01/dataset_manifest.json',
    'resultados_bitalino/rf_reconstruccion_01/predictions_ds2.csv',
    'resultados_bitalino/rf_reconstruccion_01/metrics_ds2.json',
    'Software_/features.py','Software_/filters.py','Software_/peak_detection.py','Software_/qrs_integration.py',
    'Software_/app.py','Software_/workflow_ui.py','Software_/evaluation_store.py','Software_/pdf_report.py',
    'Software_/mail_service.py','Software_/report_qr.py','Software_/build_cloud_bundle.py',
    'RandomForest/classifier (1).py',
]


def write_json(path,value):
    with path.open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2,allow_nan=False)
        stream.write('\n')


def reproduce(output):
    output=output.resolve()
    if not output.is_relative_to(ROOT/'resultados_bitalino'):
        raise IntegrationError('Los resultados deben permanecer en el directorio local de resultados.')
    output.mkdir(parents=True,exist_ok=True)
    if (output/'reproduccion.json').exists():
        raise FileExistsError('La reproduccion ya existe; no se sobrescribe.')
    before={name:sha256_file(ROOT/name) for name in PROTECTED}
    frozen_path=RUN/'predictions_ds2.csv'
    if sha256_file(frozen_path)!=FROZEN_SHA256:
        raise IntegrationError('Predicciones de referencia congeladas modificadas.')
    frozen=pd.read_csv(frozen_path,dtype={'record':str,'patient_id':str})
    frozen=frozen.rename(columns={'r_sample':'r_sample_original','prediction':'frozen_prediction'})
    session=ExperimentalModelB()
    output_rows=[];excluded=[];records=[]
    for record in session.metadata['p2_manifest']['internal_evaluation']['records']:
        patient=get_patient_id('mitbih',record)
        batch=session.make_batch(record,evaluation_id='P4-RF-INTEGRATION-03:'+record)
        result=session.infer(batch,record_id=record,patient_id=patient,expected_context=batch.context)
        for beat in result.classification.beats:
            identity=dict(record=record,patient_id=patient,r_sample_original=beat.original_r_sample,
                          original_time_s=beat.original_time_s,model_id=beat.model_id,model_version=beat.model_version)
            if beat.processable:
                probabilities=result.probabilities.loc[beat.original_r_sample]
                output_rows.append(dict(identity,label=beat.label,
                    **{'p_'+name:float(probabilities[name]) for name in result.probabilities.columns}))
            else:
                excluded.append(dict(identity,label=None,reason=beat.exclusion_reason))
        records.append(dict(record=record,patient_id=patient,total_peaks=len(batch.r_peaks),
                            predictions=len(result.probabilities),excluded=int((~batch.processable).sum()),
                            context_sha256=result.classification.provenance['context_sha256'],
                            features_sha256=batch.provenance['features_sha256'],
                            all_R_context_sha256=batch.provenance['rr_context_sha256']))
        print(f'{record}: {len(result.probabilities)} etiquetas reproducidas; {(~batch.processable).sum()} exclusiones',flush=True)
    predictions=pd.DataFrame(output_rows)
    keys=['record','patient_id','r_sample_original']
    compared=predictions.merge(frozen[keys+['frozen_prediction']],on=keys,how='outer',
                               validate='one_to_one',indicator=True,sort=False)
    missing=int((compared['_merge']!='both').sum())
    differences=int(((compared['_merge']=='both') & (compared.label!=compared.frozen_prediction)).sum())
    if missing or differences:
        compared[compared['_merge'].ne('both') | compared.label.ne(compared.frozen_prediction)].to_csv(output/'discrepancias.csv',index=False)
        raise IntegrationError(f'No se reproduce el resultado congelado: claves={missing}, etiquetas={differences}.')
    after={name:sha256_file(ROOT/name) for name in PROTECTED}
    if before!=after:raise IntegrationError('Se alteraron entradas o modulos protegidos.')
    predictions.to_csv(output/'predicciones_reproducidas.csv',index=False,float_format='%.17g')
    pd.DataFrame(excluded).to_csv(output/'latidos_excluidos.csv',index=False)
    write_json(output/'contrato_rf_b_experimental.json',session.metadata)
    summary=dict(stage='P4-RF-INTEGRATION-03',purpose='technical reproduction of frozen results',
        status='exact_match',records=len(records),predictions=len(predictions),frozen_predictions=len(frozen),
        missing_or_extra_identity_keys=missing,label_discrepancies=differences,
        excluded_beats=len(excluded),probability_class_order=['F','N','S','V'],
        probabilities_checked='finite, range, sum and argmax; no frozen probability reference exists',
        quality_scope='eligibility of finite frozen features; no new raw ECG SQI assessment',
        clinical_approved=False,app_inference_enabled=False,patterns_enabled=False,
        training_performed=False,new_model_selection=False,DS2_already_observed=True,
        model_path=str(MODEL_B_PATH.relative_to(ROOT)),model_sha256=after[PROTECTED[0]],
        frozen_predictions_sha256=FROZEN_SHA256,record_results=records)
    write_json(output/'integridad.json',dict(before=before,after=after,all_unchanged=True))
    write_json(output/'reproduccion.json',summary)
    print(json.dumps({key:summary[key] for key in ('status','records','predictions','excluded_beats','label_discrepancies')},indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'resultados_bitalino/p4_rf_integration_03')
    reproduce(parser.parse_args().output)
