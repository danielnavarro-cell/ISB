"""Frozen QRS experiment. Offline; no RF, no Flask, no silent downloads."""
from pathlib import Path
import argparse
import csv
import hashlib
import inspect
import json
import os
import platform
import statistics
from time import perf_counter
import importlib.metadata

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'resultados_bitalino/tarea_03'
os.environ.setdefault('MPLCONFIGDIR',str(OUT/'.matplotlib'))
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
import wfdb
from ecgdetectors import Detectors,panPeakDetect
from wfdb.processing import XQRS
import peak_detection as pd
from build_features import DETECTORS,get_detector
from data_loader import get_split
from qrs_evaluation import score_events,match_events,load_independent_reference

METHODS=('find_peaks','pantompkins','xqrs')
LEADS={'D1':'I','D2':'II','D3':'III'}
PROTOCOL=dict(version='qrs_experiment_v1',mitdb_records=get_split('mitbih')[1],
              mitdb_scope='MLII, [0,60) seconds per strict DS2 record',
              bitalino_scope='complete separate BASAL files, native sampling',
              bitalino_leads=LEADS,lead_provenance='latest user confirmation; not encoded in TXT',
              primary_tolerance_ms=50,secondary_tolerances_ms=[20,100],
              pairing='chronological earliest feasible, one-to-one, maximum cardinality; not minimum timing error',
              boundaries='include all events including start/end; additional interior 2s-to-end-2s analysis',
              timing='one untimed warmup per input/method then three full adapter runs; no IO/plots',
              pan_variant='py-ecg-detectors 1.3.5; raw localization [-200,+50] ms; absolute deviation from local median',
              xqrs='WFDB 4.3.1 defaults; t_inspect_period=0; median/std normalization',
              baseline='unchanged detect_r_peaks, original preprocess_ecg once',
              manual_reference='independent human required; AI references are not loaded',
              tuning='none; no score-derived offset correction; no classifier training')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_csv(path,rows,fields=None):
    if not rows and fields is None:return
    with Path(path).open('w',newline='',encoding='utf-8') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields or list(rows[0]))
        writer.writeheader();writer.writerows(rows)


def records(cache,manual):
    for record in get_split('mitbih')[1]:
        path=cache/f'{record}.npz'
        if not path.exists():
            yield dict(db='mitbih',record=record,status='missing_cache')
            continue
        z=np.load(path,allow_pickle=False)
        meta=json.loads(path.with_suffix('.json').read_text())
        signal=z['signal'];ref=z['reference']
        if (meta['signal_sha256']!=hashlib.sha256(signal.astype('<f8').tobytes()).hexdigest() or
            meta['annotation_sha256']!=hashlib.sha256(ref.astype('<i8').tobytes()+','.join(z['symbols']).encode()).hexdigest()):
            raise ValueError(f'Corrupt signal/reference cache: {record}')
        yield dict(db='mitbih',record=record,fs=int(z['fs']),signal=signal,reference=ref,
                   status='public_annotations',lead='MLII',unit=meta['unit'],sha256=digest(path))
    for path in sorted((ROOT/'Data/BASAL').glob('*.txt')):
        record='D'+path.stem[-1]
        head=next(iter(json.loads(path.read_text().splitlines()[1][2:]).values()))
        data=np.loadtxt(path);fs=head['sampling rate'];x=data[:,head['column'].index('A2')]
        sha=digest(path);refpath=manual/f'{record}_R.csv'
        reference=load_independent_reference(refpath,sha,fs,len(x)) if refpath.exists() else None
        yield dict(db='bitalino',record=record,fs=fs,signal=x,reference=reference,
                   status='human_manual_independent' if reference is not None else 'pending_independent_manual',
                   lead=LEADS[record],unit='ADC',sha256=sha,
                   sequence_errors=int(np.sum(np.diff(data[:,0])%16!=1)),
                   manual_sha256=digest(refpath) if refpath.exists() else None,
                   manual_metadata_sha256=digest(refpath.with_suffix('.json')) if refpath.exists() else None)


def event_rows(pred,ref,fs,tol):
    mapping=match_events(pred,ref,round(fs*tol/1000)) if ref is not None else np.full(len(pred),-1)
    rows=[]
    for p,j in zip(pred,mapping):
        rows.append(dict(kind='detection',sample=int(p),time_s=p/fs,
                         match='unscored' if ref is None else ('TP' if j>=0 else 'FP'),
                         reference_sample=int(ref[j]) if j>=0 else None,
                         error_ms=(p-ref[j])/fs*1000 if j>=0 else None))
    if ref is not None:
        used=set(mapping[mapping>=0])
        for j,r in enumerate(ref):
            if j not in used:rows.append(dict(kind='reference',sample=int(r),time_s=r/fs,match='FN',reference_sample=int(r),error_ms=None))
    return rows


def plot_windows(item,predictions,pdf,folder,blind=False):
    x=item['signal'];fs=item['fs'];duration=len(x)/fs
    starts=list(np.arange(0,max(0,duration-10)+.001,10))
    last=max(0,duration-10)
    if abs(starts[-1]-last)>.001:starts.append(last)
    for start in starts:
        end=min(start+10,duration);a=round(start*fs);b=round(end*fs);indices=np.arange(a,b)
        fig,axes=plt.subplots(1 if blind else 3,1,figsize=(18,4 if blind else 10),sharex=True,squeeze=False)
        for ax,method in zip(axes.flat,('blind',) if blind else METHODS):
            ax.plot(indices/fs,x[a:b],color='#304e66',lw=.6,label='Original '+item['unit'])
            if not blind:
                p=predictions[method];p=p[(p>=a)&(p<b)]
                ax.scatter(p/fs,x[p],color='#df771b',marker='x',s=28,label=method)
                if item['reference'] is not None:
                    r=item['reference'];r=r[(r>=a)&(r<b)]
                    ax.scatter(r/fs,x[r],facecolors='none',edgecolors='#00884a',s=48,label='Independent reference')
            ax.set_xlim(start,end);ax.grid(alpha=.3);ax.set_ylabel(item['unit']);ax.legend(loc='upper right')
            ax.set_title(f"{item['db']} {item['record']} lead {item['lead']} | {method} | {item['status']}")
        axes.flat[-1].set_xlabel('Absolute time (s)');fig.tight_layout()
        fig.savefig(folder/f"{item['db']}_{item['record']}_{start:.3f}.png",dpi=120)
        pdf.savefig(fig);plt.close(fig)


def run(cache,manual):
    OUT.mkdir(exist_ok=True,parents=True)
    protocol=OUT/'protocolo.json'
    if protocol.exists() and json.loads(protocol.read_text())!=PROTOCOL:
        raise ValueError('Protocol already frozen with different settings; use a new experiment version.')
    protocol.write_text(json.dumps(PROTOCOL,indent=2),encoding='utf-8')
    for folder in ('predicciones','figuras','revision_ciega','fuentes_implementaciones'):
        (OUT/folder).mkdir(exist_ok=True)
    # Snapshot the exact installed source, including native PT thresholds and XQRS.
    sources={'pan_method':inspect.getsource(Detectors.pan_tompkins_detector),
             'pan_threshold':inspect.getsource(panPeakDetect),'XQRS':inspect.getsource(XQRS)}
    for name,source in sources.items():
        (OUT/'fuentes_implementaciones'/f'{name}.txt').write_text(source,encoding='utf-8')
    versions={n:importlib.metadata.version(n) for n in ['numpy','scipy','wfdb','matplotlib','py-ecg-detectors']}
    versions['python']=platform.python_version()
    (OUT/'versiones.json').write_text(json.dumps(versions,indent=2))
    metrics=[];timings=[];inventory=[];tolrows=[];interior=[]
    with PdfPages(OUT/'comparacion_QRS.pdf') as pdf,PdfPages(OUT/'BITalino_revision_ciega.pdf') as blindpdf:
        for item in records(cache,manual):
            inventory.append({k:v for k,v in item.items() if k not in ('signal','reference')})
            if item['status']=='missing_cache':continue
            print(item['db'],item['record'],flush=True)
            x=item['signal'];fs=item['fs'];ref=item['reference'];predictions={}
            for method in METHODS:
                fn=get_detector(method);fn(x,fs)  # warm imports and native routines
                times=[];pred=None
                for repeat in range(3):
                    start=perf_counter();p=fn(x,fs);elapsed=perf_counter()-start
                    if pred is not None and not np.array_equal(p,pred):raise ValueError('Nondeterministic detector')
                    pred=p;times.append(elapsed)
                    timings.append(dict(db=item['db'],record=item['record'],method=method,repeat=repeat,seconds=elapsed))
                predictions[method]=pred
                result=score_events(pred,ref,fs)
                row=dict(db=item['db'],record=item['record'],lead=item['lead'],method=method,
                         fs=fs,start_s=0,end_s=len(x)/fs,n_pred=len(pred),n_ref=len(ref) if ref is not None else None,
                         reference_status=item['status'],runtime_median_s=statistics.median(times),
                         runtime_factor=statistics.median(times)/(len(x)/fs))
                row.update(result or {k:None for k in ('TP','FP','FN','sensibilidad','VPP','F1','error_mediano_ms','error_absoluto_mediano_ms')})
                metrics.append(row)
                ev=event_rows(pred,ref,fs,50)
                write_csv(OUT/'predicciones'/f"{item['db']}_{item['record']}_{method}.csv",ev,
                          ['kind','sample','time_s','match','reference_sample','error_ms'])
                if method=='pantompkins':
                    native,_=pd.pan_tompkins_details(x,fs)
                    write_csv(OUT/'predicciones'/f"{item['db']}_{item['record']}_pan_native.csv",
                              [dict(sample=int(p),time_s=p/fs) for p in native],['sample','time_s'])
                if ref is not None:
                    for tol in (20,50,100):
                        tolrows.append(dict(db=item['db'],record=item['record'],method=method,tolerance_ms=tol,**score_events(pred,ref,fs,tol)))
                    a,b=2*fs,len(x)-2*fs
                    interior.append(dict(db=item['db'],record=item['record'],method=method,start_s=2,end_s=b/fs,
                                         **score_events(pred[(pred>=a)&(pred<b)],ref[(ref>=a)&(ref<b)],fs)))
            plot_windows(item,predictions,pdf,OUT/'figuras')
            if item['db']=='bitalino':plot_windows(item,{},blindpdf,OUT/'revision_ciega',blind=True)
    write_csv(OUT/'metricas.csv',metrics)
    write_csv(OUT/'tiempos.csv',timings)
    write_csv(OUT/'tolerancias.csv',tolrows)
    write_csv(OUT/'interior_sin_bordes.csv',interior)
    (OUT/'inventario.json').write_text(json.dumps(inventory,indent=2),encoding='utf-8')
    aggregate=[]
    for method in METHODS:
        subset=[r for r in metrics if r['db']=='mitbih' and r['method']==method]
        if not subset:continue
        tp=sum(r['TP'] for r in subset);fp=sum(r['FP'] for r in subset);fn=sum(r['FN'] for r in subset)
        aggregate.append(dict(method=method,records=len(subset),TP=tp,FP=fp,FN=fn,
                              sensibilidad=tp/(tp+fn) if tp+fn else None,VPP=tp/(tp+fp) if tp+fp else None,
                              F1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,
                              sum_median_runtime_s=sum(r['runtime_median_s'] for r in subset)))
    write_csv(OUT/'resumen_mitbih.csv',aggregate)
    print(json.dumps(aggregate,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache',type=Path,default=OUT/'cache_mitdb')
    parser.add_argument('--manual',type=Path,default=OUT/'referencia_manual')
    args=parser.parse_args();run(args.cache,args.manual)
