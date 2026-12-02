"""Controlled original-MIT-BIH/annotated-R equivalence check; NO RF execution.

No downloads or archived-table edits. Fresh features stay float64; comparison
accounts for build_features.to_csv(float_format='%.6g') without rounding the
producer or changing filter/window/RR parameters to obtain agreement.
"""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import wfdb

import data_loader as dl
from feature_producer import SignalMetadata, produce_feature_batch, producer_contract, signal_fingerprint
from features import FEATURE_COLUMNS, FLAG_COLUMNS, read_feature_csv
from model_metadata import sha256_file
from rhythm_adapter import r_peaks_fingerprint

ROOT=Path(__file__).resolve().parents[1]
RUN=ROOT/'resultados_bitalino/rf_reconstruccion_01'
DEFAULT_OUTPUT=ROOT/'resultados_bitalino/p4_rf_integration_04'


def write_json(path,value):
    with path.open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2,allow_nan=False)
        stream.write('\n')


def feature_unit(column):
    if column in FLAG_COLUMNS:return 'integer_flag'
    if column.startswith('w_') or column=='r_amp':return 'mV'
    if column.endswith('_ratio'):return 'dimensionless'
    return 's'


def compare_archived_features(fresh,archived):
    """Align original R keys; report per-column errors with six-digit bounds.

    Half a final decimal unit is the theoretical nearest-rounding error.
    A small binary-ULP allowance covers decimal CSV parsing, and matching %.6g
    strings verifies the actual serialization rather than only a loose rtol.
    Flags require exact equality. No comparison value replaces producer data.
    """
    if list(fresh.columns)!=FEATURE_COLUMNS or list(archived.columns)!=FEATURE_COLUMNS:
        raise ValueError('Columnas fuera del orden autorizado.')
    if not fresh.index.is_unique or not archived.index.is_unique:
        raise ValueError('Identidades R duplicadas.')
    missing=archived.index.difference(fresh.index)
    extra=fresh.index.difference(archived.index)
    keys=fresh.index[fresh.index.isin(archived.index)]
    a=fresh.loc[keys].to_numpy(dtype=float)
    b=archived.loc[keys].to_numpy(dtype=float)
    columns=[]
    for j,name in enumerate(FEATURE_COLUMNS):
        left,right=a[:,j],b[:,j]
        finite=np.isfinite(left)&np.isfinite(right)
        x,y=left[finite],right[finite]
        error=np.abs(x-y)
        positive=np.abs(x)>0
        tolerance=np.zeros(len(x),dtype=float)
        tolerance[positive]=.5*10.**(np.floor(np.log10(np.abs(x[positive])))-5)
        tolerance+=8*np.finfo(float).eps*np.maximum.reduce([np.ones(len(x)),np.abs(x),np.abs(y)])
        if name in FLAG_COLUMNS:tolerance[:]=0
        serialized=np.array([('%.6g'%v)==('%.6g'%w) or v==w for v,w in zip(x,y)],dtype=bool)
        failed=(error>tolerance)|~serialized
        columns.append(dict(feature=name,unit=feature_unit(name),matched_rows=len(keys),
            fresh_nan=int(np.isnan(left).sum()),fresh_inf=int(np.isinf(left).sum()),
            archived_nan=int(np.isnan(right).sum()),archived_inf=int(np.isinf(right).sum()),
            raw_different_values=int(np.count_nonzero(x!=y)),
            max_absolute_error=float(error.max()) if len(error) else None,
            maximum_numeric_tolerance=float(tolerance.max()) if len(tolerance) else None,
            out_of_tolerance_values=int(failed.sum()),
            serialization_mismatches=int((~serialized).sum())))
    nonfinite=sum(c['fresh_nan']+c['fresh_inf']+c['archived_nan']+c['archived_inf'] for c in columns)
    differences=sum(c['out_of_tolerance_values'] for c in columns)
    summary=dict(fresh_rows=len(fresh),archived_rows=len(archived),matched_rows=len(keys),
        missing_original_R=missing.astype(int).tolist(),additional_original_R=extra.astype(int).tolist(),
        feature_count=109,nonfinite_values=nonfinite,out_of_tolerance_values=differences,
        raw_different_values=sum(c['raw_different_values'] for c in columns),
        maximum_absolute_error=max((c['max_absolute_error'] or 0) for c in columns),
        equivalent=not(len(missing) or len(extra) or nonfinite or differences))
    return columns,summary


def verify(records,output):
    output=output.resolve()
    if not output.is_relative_to(ROOT/'resultados_bitalino'):
        raise ValueError('Destino fuera de resultados locales.')
    baseline_path=output/'integridad_antes.json'
    if not baseline_path.is_file():raise ValueError('Registrar hashes protegidos ANTES de ejecutar la verificacion.')
    if (output/'resumen_discrepancias.json').exists():raise FileExistsError('No se sobrescriben evidencias anteriores.')
    baseline=json.loads(baseline_path.read_text(encoding='utf-8'))
    for path,digest in baseline['immutable'].items():
        if sha256_file(ROOT/path)!=digest:raise ValueError('Archivo protegido modificado: '+path)
    contract=producer_contract()
    dataset=json.loads((RUN/'dataset_manifest.json').read_text(encoding='utf-8'))
    if sha256_file(RUN/'dataset/features_mitbih.csv')!=dataset['csv_sha256']:
        raise ValueError('CSV congelado modificado.')
    archived=read_feature_csv(RUN/'dataset/features_mitbih.csv',dl.TABLE_METADATA)
    stats=[];summaries=[];traces=[];provenance={}
    # Fail immediately on accidental training/model loading/inference.
    with ExitStack() as guards:
        for target in ('joblib.load','pickle.load','pickle.loads','sklearn.ensemble.RandomForestClassifier.fit',
                       'sklearn.ensemble.RandomForestClassifier.predict','sklearn.ensemble.RandomForestClassifier.predict_proba'):
            guards.enter_context(patch(target,side_effect=AssertionError('RF is forbidden during producer equivalence')))
        for record_id in records:
            info=dataset['records'][record_id]
            base=(ROOT/Path(info['path'])).resolve()
            if not base.is_relative_to(ROOT):raise ValueError('Ruta de fuente fuera del proyecto.')
            for ext,digest in info['files'].items():
                if sha256_file(base.with_suffix(ext))!=digest:raise ValueError('Fuente MIT-BIH alterada.')
            original=wfdb.rdrecord(str(base))
            if original.fs!=360 or 'MLII' not in original.sig_name:raise ValueError('Encabezado incompatible.')
            channel=original.sig_name.index('MLII')
            if original.units[channel]!='mV' or channel!=info['channel_index']:
                raise ValueError('Unidades o seleccion de derivacion incompatibles.')
            raw=original.p_signal[:,channel].astype(np.float64)
            raw_sha=signal_fingerprint(raw)
            if raw_sha!=info['physical_signal_sha256']:raise ValueError('La senal fisica no coincide con su procedencia.')
            annotation=wfdb.rdann(str(base),'atr')
            r,_,labels=dl._beats_only(annotation.sample,annotation.symbol)
            inside=(r>=0)&(r<len(raw));r,labels=r[inside],labels[inside]
            patient=dl.get_patient_id('mitbih',record_id)
            source=dict(source=dataset['source'],version=dataset['database_version'],signal_stage='original',
                signal_sha256=raw_sha,record_id=record_id,patient_id=patient,fs=360,unit='mV',lead='MLII',
                transformations=[],source_files_sha256=info['files'])
            metadata=SignalMetadata('P4-RF-INTEGRATION-04:'+record_id,record_id,360,'mV','MLII',source,patient)
            peaks=dict(method='WFDB atr beat annotations',version=dataset['database_version'],
                signal_sha256=raw_sha,r_peaks_sha256=r_peaks_fingerprint(r),annotation_sha256=info['files']['.atr'])
            allowed=np.isin(labels,['N','S','V','F'])
            reasons=tuple(None if ok else 'Q_reference_excluded_target' for ok in allowed)
            produced=produce_feature_batch(raw,r,metadata,peak_source='annotated',peak_provenance=peaks,
                                            eligibility_mask=allowed,exclusion_reasons=reasons)
            reference=archived[archived.record==record_id].copy()
            if set(reference.patient_id)!={patient}:raise ValueError('Identidad archivada incoherente.')
            reference.index=pd.Index(reference.r_sample.to_numpy(dtype=np.int64),name='r_sample_original')
            columns,summary=compare_archived_features(produced.all_features,reference[FEATURE_COLUMNS])
            stats.extend(dict(record=record_id,patient_id=patient,**row) for row in columns)
            summary.update(record=record_id,patient_id=patient,channel_index=channel,
                excluded_events=int((~produced.batch.processable).sum()),Q_context_events=int((~allowed).sum()),
                incomplete_windows=int((~produced.row_metadata.window_complete).sum()),
                rr_insufficient_events=int((~produced.row_metadata.rr_context_sufficient).sum()),
                eligible_inspection_rows=len(produced.batch.features),quality_assessed=produced.provenance['quality_assessed'])
            summaries.append(summary);traces.append(produced.row_metadata.reset_index())
            provenance[record_id]=produced.provenance
            print(f"{record_id}: {summary['matched_rows']} x 109; max_abs={summary['maximum_absolute_error']:.9g}; "
                  f"fuera_tol={summary['out_of_tolerance_values']}; Q={summary['Q_context_events']}",flush=True)
    after={path:sha256_file(ROOT/path) for path in baseline['immutable']}
    if after!=baseline['immutable']:raise ValueError('Integridad de archivos protegidos no conforme.')
    report=dict(stage='P4-RF-INTEGRATION-04',status='equivalent' if all(r['equivalent'] for r in summaries) else 'discrepancies',
        selected_records=records,records=len(records),feature_count=109,total_rows=sum(r['fresh_rows'] for r in summaries),
        eligible_inspection_rows=sum(r['eligible_inspection_rows'] for r in summaries),
        excluded_events=sum(r['excluded_events'] for r in summaries),
        out_of_tolerance_values=sum(r['out_of_tolerance_values'] for r in summaries),
        nonfinite_values=sum(r['nonfinite_values'] for r in summaries),
        missing_rows=sum(len(r['missing_original_R']) for r in summaries),
        extra_rows=sum(len(r['additional_original_R']) for r in summaries),
        maximum_absolute_error=max(r['maximum_absolute_error'] for r in summaries),
        tolerance='half-unit of the last %.6g decimal place + 8 binary eps scale; flags exact; six-digit roundtrip also required',
        inference_authorized=False,model_loaded=False,RF_predict_calls=0,RF_fit_calls=0,
        quality_scope='numeric eligibility only; raw quality not assessed in this equivalence check',
        protected_files_unchanged=len(after),record_results=summaries)
    pd.DataFrame(stats).to_csv(output/'diferencias_por_caracteristica.csv',index=False,float_format='%.17g')
    pd.DataFrame(summaries).to_csv(output/'comparacion_por_registro.csv',index=False,float_format='%.17g')
    pd.concat(traces,ignore_index=True).to_csv(output/'trazabilidad_filas.csv',index=False,float_format='%.17g')
    write_json(output/'contrato_productor.json',contract)
    write_json(output/'procedencia_productor.json',provenance)
    write_json(output/'integridad.json',dict(before=baseline['immutable'],after=after,all_immutable_unchanged=True,
        permitted_change=dict(path='Software_/rf_integration.py',before=baseline['rf_integration_before'],
            after=sha256_file(ROOT/'Software_/rf_integration.py'),reason='stricter inspection-only batch rejection; prior gates retained')))
    write_json(output/'resumen_discrepancias.json',report)
    print(json.dumps({k:report[k] for k in ('status','records','total_rows','excluded_events','out_of_tolerance_values','nonfinite_values')},indent=2))
    if report['status']!='equivalent':raise ValueError('Discrepancias conservadas: no modificar el dataset ni habilitar inferencia.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument('--records',nargs='+',default=['100','105','114','214'])
    args=parser.parse_args();verify(args.records,args.output)
