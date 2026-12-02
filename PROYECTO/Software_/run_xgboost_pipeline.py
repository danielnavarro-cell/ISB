"""Trusted MIT-BIH retrospective XQRS→P2 features→XGBoost, no Streamlit/RF.

--verify-and-evaluate reproduces frozen predictions/features before evaluating
the already-observed DS2 once. It never trains or changes any reference.
"""
from pathlib import Path
import argparse,json,time,sys
import numpy as np
import pandas as pd
from xgboost_integration import XGBoostService,FEATURE_NAMES,CLASSES,DEFAULT_OUTPUT,LOCAL_RUNTIME,model_representation


def write_json(path,value):path.write_text(json.dumps(value,indent=2,ensure_ascii=False,allow_nan=False),encoding='utf-8')


def metrics(truth,predicted):
    """Four-class confusion, fixed F,N,S,V; undefined denominators score zero."""
    cm=np.zeros((4,4),dtype=np.int64);index={c:i for i,c in enumerate(CLASSES)}
    for y,p in zip(truth,predicted):cm[index[y],index[p]]+=1
    support=cm.sum(axis=1);tp=cm.diagonal();count=int(support.sum())
    precision=np.divide(tp,cm.sum(axis=0),out=np.zeros(4,float),where=cm.sum(axis=0)>0)
    recall=np.divide(tp,support,out=np.zeros(4,float),where=support>0)
    f1=np.divide(2*precision*recall,precision+recall,out=np.zeros(4,float),where=precision+recall>0)
    return dict(n=count,accuracy=float(tp.sum()/count) if count else None,
        macro_f1=float(f1.mean()),weighted_f1=float(np.dot(f1,support)/count) if count else None,
        confusion_matrix=cm.tolist(),class_order=list(CLASSES),
        per_class={c:dict(precision=float(precision[i]),recall=float(recall[i]),f1=float(f1[i]),support=int(support[i])) for i,c in enumerate(CLASSES)})


def verify_examples(service):
    directory=service.bundle/'prueba'
    x=pd.read_csv(directory/'entrada_29_features.csv',dtype=np.float32)
    ref=pd.read_csv(directory/'predicciones_esperadas.csv',dtype={'record':str,'patient_id':str})
    labels,timing=service.predict_features(x,already_serialized=True)
    if labels.tolist()!=ref.clase_predicha.tolist():raise ValueError('No se reprodujeron las 20 predicciones congeladas.')
    output=ref.copy();output['reproduced_class']=labels;output['exact_match']=True
    output.to_csv(service.output_dir/'PRUEBA_20_PREDICCIONES.csv',index=False)
    write_json(service.output_dir/'PRUEBA_20.json',dict(matched=20,total=20,**timing))
    print('A: 20/20 predicciones reproducidas',flush=True)
    fresh=np.empty((len(x),29),dtype=np.float32);cache={};feature_rows=[];mismatches=[]
    for _,group in ref.groupby(['record','origen_pico'],sort=False):
        record=str(group['record'].iat[0]);source=str(group['origen_pico'].iat[0])
        raw,meta,anchors,truth,hashes=service.load_mitbih(record)
        prepared=service.prepare(raw,meta,r_samples=anchors if source=='anotados' else None,
                                  peak_source='gt' if source=='anotados' else 'xqrs')
        if source=='xqrs':cache[record]=(prepared,anchors,truth,hashes)
        for row in group.to_dict(orient='records'):
            sample=int(row['r_sample']);positions=np.flatnonzero(prepared.r_samples==sample)
            if len(positions)!=1:raise ValueError(f'Pico del fixture ausente/duplicado: {record} {sample}')
            position=int(positions[0]);new=model_representation(prepared.features.iloc[[position]])[0]
            i=int(row['fila_datos'])-1;fresh[i]=new
            if position!=int(row['beat_idx']):raise ValueError('La identidad beat_idx no coincide con el contexto original.')
            same=new==x.iloc[i].to_numpy(dtype=np.float32)
            for k in np.flatnonzero(~same):mismatches.append(dict(fila_datos=i+1,record=record,feature=FEATURE_NAMES[k],expected=float(x.iloc[i,k]),actual=float(new[k])))
            feature_rows.append(dict(fila_datos=i+1,record=record,peak_source=prepared.peak_source,
                r_sample_original=sample,feature_row_original=position,
                exact_columns=int(same.sum()),total_columns=29,source_sha256=meta.source_sha256))
        print('B: ECG completo',record,source,'features verificados',flush=True)
    pd.DataFrame(feature_rows).to_csv(service.output_dir/'TRAZABILIDAD_20_FEATURES.csv',index=False)
    pd.DataFrame(mismatches,columns=['fila_datos','record','feature','expected','actual']).to_csv(service.output_dir/'DISCREPANCIAS_20_FEATURES.csv',index=False)
    pd.DataFrame(fresh,columns=FEATURE_NAMES).to_csv(service.output_dir/'FEATURES_20_RECONSTRUIDAS.csv',index=False,float_format='%.9g')
    if mismatches:raise ValueError(f'{len(mismatches)} características difieren después de %.6g/float32; detener evaluación DS2.')
    y,repeat=service.predict_features(pd.DataFrame(fresh,columns=FEATURE_NAMES),already_serialized=True)
    if y.tolist()!=ref.clase_predicha.tolist():raise ValueError('Las features reconstruidas no reproducen las predicciones.')
    write_json(service.output_dir/'PRUEBA_ECG_20.json',dict(rows=20,components=580,exact_components=580,
        predictions_reproduced=20,full_record_context=True,rounding='%.6g then float32',**repeat))
    print('B: 580/580 valores y 20/20 predicciones desde ECG',flush=True)
    return cache


def evaluate_ds2(service,cache):
    target=service.output_dir/'METRICAS_DS2.json'
    if target.exists():raise FileExistsError('DS2 ya evaluado; se conservan los resultados, sin repetirlo.')
    began=time.perf_counter();_,records=service.loader.get_split('mitbih')
    if len(records)!=21 or '202' in records:raise ValueError('DS2 incorrecto.')
    all_rows=[];truth_all=[];pred_all=[];strict_truth=[];strict_pred=[];summaries=[];sources={}
    detection_totals=np.zeros(3,dtype=np.int64)
    total_eligible=0;e2e_correct=np.zeros(4,dtype=np.int64);e2e_ref=np.zeros(4,dtype=np.int64);e2e_pred=np.zeros(4,dtype=np.int64)
    for record in records:
        if record in cache:prepared,anchors,truth,hashes=cache.pop(record)
        else:
            raw,meta,anchors,truth,hashes=service.load_mitbih(record)
            prepared=service.prepare(raw,meta)
        sources[record]=hashes
        result=service.classify(prepared,quality_policy='p2_reference')
        table=result.beats.copy();peaks=prepared.r_samples
        mapping=service.matching.match_indices(peaks,anchors,18)
        matched=mapping>=0;target_labels=np.full(len(peaks),'',dtype=object)
        target_labels[matched]=truth[mapping[matched]]
        eligible=np.isin(target_labels,CLASSES);classified=table.classified.to_numpy()
        paired=matched & eligible & classified
        strict=paired & table.quality_valid.to_numpy()
        y=target_labels[paired].tolist();p=table.predicted_class.to_numpy()[paired].tolist()
        truth_all.extend(y);pred_all.extend(p)
        strict_truth.extend(target_labels[strict]);strict_pred.extend(table.predicted_class.to_numpy()[strict])
        table['reference_sample']=pd.array([int(anchors[v]) if v>=0 else None for v in mapping],dtype='Int64')
        table['reference_class']=target_labels;table['matched_50ms']=matched
        table['paired_evaluation_eligible']=paired;table['strict_policy_classified']=classified & table.quality_valid.to_numpy()
        table['quality_policy']='p2_reference';table['model_id']=result.model['id'];table['model_sha256']=result.model['sha256']
        table['runtime_version']=result.model['runtime_version'];all_rows.append(table)
        tp=int(matched.sum());fp=int((~matched).sum());fn=len(anchors)-tp
        detection_totals+=np.array([tp,fp,fn]);total_eligible+=int(np.isin(truth,CLASSES).sum())
        predicted=table.predicted_class.to_numpy()
        for i,c in enumerate(CLASSES):
            e2e_ref[i]+=int((truth==c).sum())
            # Q is outside four-class scoring; unmatched automatic labels count
            # as wrong positives. Missed/quality-excluded references remain FN.
            e2e_pred[i]+=int(((predicted==c)&(~matched | np.isin(target_labels,CLASSES))).sum())
            e2e_correct[i]+=int(((predicted==c)&(target_labels==c)&matched).sum())
        per=metrics(y,p)
        summaries.append(dict(record=record,annotated_events=len(anchors),detected=len(peaks),
            detection_TP=tp,detection_FP=fp,detection_FN=fn,finite_vectors=int(table.features_finite.sum()),
            classified=int(classified.sum()),strict_classifiable=int(table.strict_policy_classified.sum()),
            matched_classified=int(paired.sum()),accuracy=per['accuracy'],macro_f1=per['macro_f1'],
            quality_compromised_windows=prepared.quality.summary['window_counts']['compromised'],**result.timing))
        print('D: DS2',record,'detectados',len(peaks),'pareados',int(paired.sum()),flush=True)
    combined=pd.concat(all_rows,ignore_index=True)
    combined.to_csv(service.output_dir/'PREDICCIONES_DS2.csv',index=False)
    pd.DataFrame(summaries).to_csv(service.output_dir/'METRICAS_POR_REGISTRO.csv',index=False)
    paired_metrics=metrics(truth_all,pred_all);strict_metrics=metrics(strict_truth,strict_pred)
    cm=pd.DataFrame(paired_metrics['confusion_matrix'],index=CLASSES,columns=CLASSES)
    cm.to_csv(service.output_dir/'MATRIZ_CONFUSION_DS2.csv',index_label='real_predicha')
    tp,fp,fn=map(int,detection_totals)
    detection=dict(TP=tp,FP=fp,FN=fn,sensitivity=tp/(tp+fn),VPP=tp/(tp+fp),F1=2*tp/(2*tp+fp+fn),tolerance_ms=50)
    precision=np.divide(e2e_correct,e2e_pred,out=np.zeros(4,float),where=e2e_pred>0)
    recall=np.divide(e2e_correct,e2e_ref,out=np.zeros(4,float),where=e2e_ref>0)
    f1=np.divide(2*precision*recall,precision+recall,out=np.zeros(4,float),where=precision+recall>0)
    e2e=dict(correctly_detected_and_classified=int(e2e_correct.sum()),eligible_references=total_eligible,
        reference_success_rate=float(e2e_correct.sum()/total_eligible),macro_f1=float(f1.mean()),
        per_class={c:dict(TP=int(e2e_correct[i]),FP=int(e2e_pred[i]-e2e_correct[i]),
            FN=int(e2e_ref[i]-e2e_correct[i]),precision=float(precision[i]),recall=float(recall[i]),f1=float(f1[i])) for i,c in enumerate(CLASSES)},
        definition='Missed and excluded references are FN; unmatched detections are FP. Matched Q outside NSVF scoring.')
    reference=json.loads((Path(__file__).resolve().parents[1]/'entregas_integracion/Persona2/IMPULSO_XGBoost29_DS2_resultados.json').read_text())['clasificacion_pareada_ds2']['xqrs']
    differences=dict(matched_count=paired_metrics['n']-reference['latidos'],
        accuracy=paired_metrics['accuracy']-reference['exactitud'],macro_f1=paired_metrics['macro_f1']-reference['f1_macro'],
        weighted_f1=paired_metrics['weighted_f1']-reference['f1_ponderado'],
        confusion_exact=paired_metrics['confusion_matrix']==reference['matriz_confusion'])
    output=dict(records=list(records),DS2_already_observed=True,model_frozen=True,paired=paired_metrics,
        strict_quality_paired=strict_metrics,detection=detection,end_to_end=e2e,
        coverage=dict(reference_matched_classified=paired_metrics['n']/total_eligible,
            strict_reference_matched_classified=strict_metrics['n']/total_eligible,
            detected_classified=float(combined.classified.mean()),detected_strict=float(combined.strict_policy_classified.mean())),
        differences_from_P2=differences,source_hashes=sources,model=service.last_worker_metadata,
        elapsed_evaluation_s=time.perf_counter()-began)
    write_json(target,output)
    print(json.dumps(dict(paired=paired_metrics,detection=detection,differences=differences),indent=2),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    parser.add_argument('--runtime',type=Path,default=LOCAL_RUNTIME if LOCAL_RUNTIME.is_dir() else None)
    parser.add_argument('--record')
    parser.add_argument('--verify-and-evaluate',action='store_true')
    parser.add_argument('--quality-policy',choices=['strict','p2_reference'],default='strict')
    args=parser.parse_args();service=XGBoostService(output_dir=args.output,runtime_dir=args.runtime)
    if args.verify_and_evaluate:
        if (args.output/'METRICAS_DS2.json').exists():raise FileExistsError('No repetir evaluación DS2 existente.')
        cache=verify_examples(service);evaluate_ds2(service,cache)
    elif args.record:
        from dataclasses import asdict
        raw,metadata,_,_,_=service.load_mitbih(args.record)
        result=service.analyze_ecg(raw,metadata,quality_policy=args.quality_policy)
        result.beats.to_csv(args.output/f'PREDICCIONES_{args.record}_{args.quality_policy}.csv',index=False)
        write_json(args.output/f'RESUMEN_{args.record}_{args.quality_policy}.json',dict(metadata=asdict(result.metadata),
                   model=result.model,timing=result.timing,quality_summary=result.quality['summary'],warnings=result.warnings))
        print('Latidos:',len(result.beats),'Clasificados:',int(result.beats.classified.sum()))
    else:parser.error('Indica --record o --verify-and-evaluate.')


if __name__=='__main__':main()
