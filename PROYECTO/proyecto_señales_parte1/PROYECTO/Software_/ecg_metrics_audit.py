"""Independent offline benchmark. Never imported by the app or RF pipeline."""
from pathlib import Path
import os,sys,json,csv,hashlib,time,inspect
from urllib.request import urlopen
from concurrent.futures import ThreadPoolExecutor
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'resultados_bitalino/p4_ecg_metrics_01'
OUT.mkdir(exist_ok=True,parents=True)
os.environ['MPLCONFIGDIR']=str(OUT/'mpl')
import numpy as np
import pandas as pd
import wfdb
import neurokit2 as nk
from scipy.signal import butter,sosfiltfilt
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from qrs_evaluation import score_events,match_events
from qrs_integration import METHODS,run_detector
from filters import preprocess_ecg
from data_loader import get_split,AAMI_MAP
MITBIH_DS2=get_split('mitbih')[1]


def triples(ann):
    """Expert QRS onset/peak/end only; never P/T markers or machine .pu."""
    result=[]
    for i in range(1,len(ann.sample)-1):
        if (ann.symbol[i] in AAMI_MAP and ann.symbol[i-1]=='(' and ann.num[i-1]==1
            and ann.symbol[i+1]==')' and ann.num[i+1]==1):
            a,r,b=map(int,ann.sample[i-1:i+2])
            if a<r<b:result.append((a,r,b))
    return np.array(result,dtype=int).reshape(-1,3)


def rr_review(peaks,fs,quality=None,frequency_verified=False):
    """Audit proposal, not app replacement. No interpolated/deleted beats."""
    p=np.asarray(peaks)
    if p.ndim!=1 or not np.isfinite(p).all() or np.any(p<0) or np.any(p!=np.floor(p)) or np.any(np.diff(p)<=0):
        raise ValueError('Picos duplicados, desordenados o incompatibles.')
    if not np.isfinite(fs) or fs<=0:raise ValueError('fs inválida')
    rr=np.diff(p)/fs*1000
    valid=np.ones(len(rr),dtype=bool)
    if quality is not None:
        q=np.asarray(quality,dtype=bool)
        if len(q)!=len(p):raise ValueError('Calidad sin alineación')
        valid &= q[:-1]&q[1:]
    # Engineering review bounds only, never arrhythmia labels or deletion.
    valid &= (rr>=200)&(rr<=2500)
    if len(rr):valid &= (rr>=.5*np.median(rr))&(rr<=1.8*np.median(rr))
    provisional=60000/np.mean(rr[valid]) if valid.sum()>=3 else None
    return dict(rr_ms=rr.tolist(),valid_intervals=valid.tolist(),
                bpm=provisional if frequency_verified and quality is not None else None,
                experimental_bpm=provisional,
                frequency_verified=frequency_verified,clinical_validated=False)


def download(record,db,exts):
    directory=OUT/db;directory.mkdir(exist_ok=True)
    for ext in exts:
        p=directory/(record+'.'+ext)
        if not p.exists():
            data=urlopen(f'https://physionet.org/files/{db}/1.0.0/{record}.{ext}',timeout=40).read()
            p.write_bytes(data)
    return directory/record


def mit_experiment():
    rows=[];events=[];fail=[]
    for record in MITBIH_DS2:
        z=np.load(ROOT/f'resultados_bitalino/tarea_03/cache_mitdb/{record}.npz')
        x=z['signal'];ref=z['reference'];fs=int(z['fs'])
        for condition in ['original','inverted','white_6db','white_0db','baseline_wander']:
            rng=np.random.default_rng(int(record))
            v=x.copy()
            if condition=='inverted':v=-v
            if condition.startswith('white'):
                snr=6 if condition=='white_6db' else 0
                v+=rng.normal(0,np.std(x)/10**(snr/20),len(x))
            if condition=='baseline_wander':v+=2*np.std(x)*np.sin(2*np.pi*.25*np.arange(len(x))/fs)
            filtered=preprocess_ecg(v,fs,mains=0)
            preds={}
            for method in METHODS:
                try:
                    run=run_detector(method,v,filtered,fs);p=run.peaks;preds[method]=p
                    for tol in (20,50,100):
                        s=score_events(p,ref,fs,tol);mapping=match_events(p,ref,round(fs*tol/1000));m=mapping>=0
                        error=(p[m]-ref[mapping[m]])/fs*1000
                        rows.append(dict(record=record,condition=condition,method=method,tolerance_ms=tol,
                            **s,mae_ms=float(np.mean(abs(error))) if len(error) else None,
                            p95_abs_ms=float(np.quantile(abs(error),.95)) if len(error) else None,elapsed_s=run.elapsed_s))
                        if tol==50:
                            events.extend(dict(record=record,condition=condition,method=method,predicted=int(a),
                                reference=int(ref[b]) if b>=0 else None,error_ms=float((a-ref[b])/fs*1000) if b>=0 else None)
                                for a,b in zip(p,mapping))
                except Exception as exc:fail.append(dict(record=record,condition=condition,method=method,error=str(exc)))
            if condition in ('original','white_0db') and record in ('105','108','200','232'):
                fig,ax=plt.subplots(figsize=(13,4));a,b=10*fs,20*fs
                ax.plot(np.arange(a,b)/fs,v[a:b],lw=.6,label='mV original/perturbado')
                for j,(name,p) in enumerate(preds.items()):
                    q=p[(p>=a)&(p<b)];ax.scatter(q/fs,v[q],marker=['o','x','+'][j],label=name)
                q=ref[(ref>=a)&(ref<b)];ax.vlines(q/fs,*ax.get_ylim(),color='black',alpha=.2,label='Referencia atr')
                ax.legend();ax.set_title(record+' '+condition);fig.savefig(OUT/f'mit_{record}_{condition}.png');plt.close(fig)
        print('MIT',record,flush=True)
    df=pd.DataFrame(rows);df.to_csv(OUT/'mit_por_registro.csv',index=False)
    pd.DataFrame(events).to_csv(OUT/'mit_eventos.csv',index=False)
    (OUT/'mit_fallos.json').write_text(json.dumps(fail,indent=2))
    sums=df.groupby(['condition','method','tolerance_ms'])[['TP','FP','FN']].sum().reset_index()
    sums['Se']=sums.TP/(sums.TP+sums.FN);sums['VPP']=sums.TP/(sums.TP+sums.FP)
    sums['F1']=2*sums.TP/(2*sums.TP+sums.FP+sums.FN);sums.to_csv(OUT/'mit_global.csv',index=False)


def mit_full():
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths=list(pool.map(lambda r:download(r,'mitdb',['hea','dat','atr']),MITBIH_DS2))
    rows=[]
    for path in paths:
        rec=wfdb.rdrecord(str(path));ann=wfdb.rdann(str(path),'atr')
        x=rec.p_signal[:,rec.sig_name.index('MLII')];fs=rec.fs
        ref=ann.sample[np.array([s in AAMI_MAP for s in ann.symbol])]
        filtered=preprocess_ecg(x,fs,mains=0)
        for method in METHODS:
            run=run_detector(method,x,filtered,fs)
            for tol in (20,50,100):
                s=score_events(run.peaks,ref,fs,tol)
                m=match_events(run.peaks,ref,round(fs*tol/1000));used=m>=0
                err=(run.peaks[used]-ref[m[used]])/fs*1000
                rows.append(dict(record=path.name,method=method,tolerance_ms=tol,n_samples=len(x),**s,
                    mae_ms=float(np.mean(abs(err))),p95_ms=float(np.quantile(abs(err),.95)),elapsed_s=run.elapsed_s))
        print('FULL',path.name,flush=True)
    df=pd.DataFrame(rows);df.to_csv(OUT/'mit_completo_por_registro.csv',index=False)
    g=df.groupby(['method','tolerance_ms'])[['TP','FP','FN']].sum().reset_index()
    g['Se']=g.TP/(g.TP+g.FN);g['VPP']=g.TP/(g.TP+g.FP);g['F1']=2*g.TP/(2*g.TP+g.FP+g.FN)
    g.to_csv(OUT/'mit_completo_global.csv',index=False)


def qt_experiment():
    names=urlopen('https://physionet.org/files/qtdb/1.0.0/RECORDS',timeout=30).read().decode().split()
    def get(name):
        try:return name,download(name,'qtdb',['hea','dat','q1c']),None
        except Exception as e:return name,None,str(e)
    with ThreadPoolExecutor(max_workers=4) as pool:inputs=list(pool.map(get,names))
    rows=[];fail=[]
    for name,path,error in inputs:
        if error:fail.append(dict(record=name,error=error));continue
        ann=wfdb.rdann(str(path),'q1c');truth=triples(ann)
        if not len(truth):fail.append(dict(record=name,error='No valid expert triples'));continue
        rec=wfdb.rdrecord(str(path));fs=rec.fs
        # Every annotated beat, split disconnected annotated clusters. Padding
        # is context only; never scored as if fully annotated QTDB.
        groups=np.split(truth,np.where(np.diff(truth[:,1])>2*fs)[0]+1)
        for group in groups:
            if len(group)<3:fail.append(dict(record=name,error='cluster <3 expert beats'));continue
            a=max(0,group[0,0]-round(10*fs));b=min(len(rec.p_signal),group[-1,2]+round(10*fs))
            r=group[:,1]-a
            for lead in range(rec.n_sig):
                raw=rec.p_signal[a:b,lead]
                anchors=run_detector('xqrs',raw,raw,fs).peaks
                mapping=match_events(r,anchors,round(.05*fs))
                for filtering in ['highpass_0_5','app_0_5_40']:
                    v=sosfiltfilt(butter(2,.5,btype='highpass',fs=fs,output='sos'),raw) if filtering=='highpass_0_5' else preprocess_ecg(raw,fs,mains=0)
                    for mode in ['expert_anchors','detected_anchors']:
                        seed=r if mode=='expert_anchors' else anchors
                        try:_,waves=nk.ecg_delineate(v,seed,sampling_rate=fs,method='dwt',check=False)
                        except Exception as exc:fail.append(dict(record=name,lead=lead,mode=mode,error=str(exc)));waves={}
                        for i,(on,peak,off) in enumerate(group):
                            k=i if mode=='expert_anchors' else mapping[i]
                            onset=waves.get('ECG_R_Onsets',[]);offset=waves.get('ECG_R_Offsets',[])
                            predicted_on=onset[k] if k>=0 and k<len(onset) else np.nan
                            predicted_off=offset[k] if k>=0 and k<len(offset) else np.nan
                            valid=np.isfinite(predicted_on) and np.isfinite(predicted_off) and predicted_on<seed[k]<predicted_off
                            rows.append(dict(record=name,lead=lead,filtering=filtering,mode=mode,expert_peak=int(peak),
                                onset_error_ms=(predicted_on+a-on)/fs*1000 if valid else None,
                                offset_error_ms=(predicted_off+a-off)/fs*1000 if valid else None,
                                width_error_ms=((predicted_off-predicted_on)-(off-on))/fs*1000 if valid else None,
                                width_ms=(predicted_off-predicted_on)/fs*1000 if valid else None,
                                r_error_ms=(seed[k]+a-peak)/fs*1000 if mode=='detected_anchors' and k>=0 else None,
                                failed=not valid))
                        if name=='sel100' and lead==0 and mode=='expert_anchors':
                            fig,ax=plt.subplots(figsize=(12,4));lo,hi=max(0,r[3]-fs),r[3]+fs
                            ax.plot((np.arange(lo,hi)+a)/fs,v[lo:hi],label=filtering)
                            ax.axvspan(group[3,0]/fs,group[3,2]/fs,alpha=.2,label='QRS experto')
                            if len(onset)>3 and np.isfinite(onset[3]) and np.isfinite(offset[3]):ax.axvspan((onset[3]+a)/fs,(offset[3]+a)/fs,alpha=.2,color='red',label='DWT')
                            ax.legend();fig.savefig(OUT/f'QT_sel100_{filtering}.png');plt.close(fig)
        print('QT',name,flush=True)
    pd.DataFrame(rows).to_csv(OUT/'qt_eventos.csv',index=False)
    (OUT/'qt_fallos.json').write_text(json.dumps(fail,indent=2))
    summaries=[]
    for keys,d in pd.DataFrame(rows).groupby(['lead','filtering','mode']):
        assert isinstance(keys,tuple)
        s=dict(zip(['lead','filtering','mode'],keys));s.update(n=len(d),failed=int(d.failed.sum()),failure_rate=float(d.failed.mean()))
        for col in ['onset_error_ms','offset_error_ms','width_error_ms','r_error_ms']:
            vals=d[col].dropna().to_numpy();s[col+'_bias']=float(np.mean(vals)) if len(vals) else None
            s[col+'_mae']=float(np.mean(abs(vals))) if len(vals) else None
            s[col+'_sd']=float(np.std(vals,ddof=1)) if len(vals)>1 else None
        summaries.append(s)
    pd.DataFrame(summaries).to_csv(OUT/'qt_resumen.csv',index=False)


def main():
    from importlib.metadata import version
    paths=[ROOT/'Software_'/p for p in ['peak_detection.py','qrs_integration.py','filters.py','p4_pipeline.py','healthypi_processing.py','features.py','rf_integration.py']]
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    (OUT/'protocolo.json').write_text(json.dumps(dict(mit_records=list(MITBIH_DS2),mit_scope='native MLII first 60 s, original polarity; inversion is stress only',notch=0,tolerances_ms=[20,50,100],primary_ms=50,noise='seed=int(record); white amplitude std(original)/10**(SNR/20); baseline=2*std*sin(.25Hz)',qt='all available q1c expert triples; both leads separately, no best lead selection; >=3-beat clusters split by 2s gaps; 10s context padding',qt_filters=['2nd order 0.5Hz highpass zero phase','existing app 0.5-40 no notch'],qt_modes=['expert_anchors conditional','xqrs anchors end-to-end'],packages={k:version(k) for k in ['numpy','scipy','wfdb','py-ecg-detectors','neurokit2']},hashes=hashes),indent=2))
    manifest=json.loads((OUT/'protocolo.json').read_text())
    manifest.update(full_mit_scope='all available samples, strict DS2, native MLII 360 Hz',
                    dwt_analysis_rate_hz=2000,executed_command=sys.argv,
                    optional_dependency_install='neurokit2==0.3.0 --no-deps')
    manifest['packages'].update({k:version(k) for k in ['pandas','matplotlib','PyWavelets']})
    (OUT/'protocolo.json').write_text(json.dumps(manifest,indent=2))
    if sys.argv[-1]=='full':mit_full()
    elif sys.argv[-1]=='qt':qt_experiment()
    elif sys.argv[-1]=='mit':mit_experiment()
    else:mit_experiment();qt_experiment()
    assert hashes=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}

if __name__=='__main__':main()
