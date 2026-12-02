"""P4 local BITalino experiment: disagreement, timing, and reviewable figures.

Only the three explicitly named BASAL files are read. No reference labels,
accuracy scoring, RF, original-file writes or public-package updates.
"""
from pathlib import Path
import hashlib
import json
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from p4_pipeline import AnalysisConfig,analyze_file,display_indices
from qrs_integration import NAMES,compare_result,positional_agreement,detector_catalog
from qrs_evaluation import match_events
from app_theme import PALETTE,QRS_STYLES
from workflow_runtime import synthetic_ecg

ROOT=Path(__file__).resolve().parents[1]
FILES={'BASAL_D1':'BASALD1.txt','BASAL_D2':'BASAL D2.txt','BASAL_D3':'BASAL D3.txt'}


def figure(result,comparison,start,end,path):
    methods=list(comparison['runs'])
    fig,axes=plt.subplots(len(methods),1,figsize=(14,2.8*len(methods)),sharex=True,squeeze=False)
    indices=display_indices(result,start,end,max_points=6000)
    times=indices/result.fs
    # Drawing only: remove median from raw to align the two curves vertically.
    centered=result.raw[indices]-np.median(result.raw[indices])
    for axis,method in zip(axes[:,0],methods):
        run=comparison['runs'][method]
        peaks=run.peaks[(run.peaks/result.fs>=start)&(run.peaks/result.fs<=end)]
        axis.plot(times,centered,color=PALETTE['raw'],lw=.6,label='Original centrado (solo dibujo)')
        axis.plot(times,result.filtered[indices],color=PALETTE['accent'],lw=.8,label='Filtrado de visualización')
        axis.scatter(peaks/result.fs,result.filtered[peaks],s=32,color=QRS_STYLES[method]['color'],
                     edgecolors='black',linewidths=.4,zorder=5,label=NAMES[method]+' · candidatos')
        axis.set_title(f"{NAMES[method]} | registro completo: {len(run.peaks)} picos, {run.features['bpm']:.1f} BPM")
        axis.set_ylabel('ADC (base visual centrada)')
        axis.grid(alpha=.25)
        axis.legend(loc='upper right',fontsize=8)
    axes[-1,0].set_xlabel('Tiempo desde inicio del archivo (s)')
    axes[-1,0].set_xlim(start,end)
    fig.suptitle(f'Comparación sobre el mismo fragmento [{start:g}, {end:g}] s · sin referencia QRS verificada',fontsize=12)
    fig.tight_layout()
    fig.savefig(path,dpi=150)
    plt.close(fig)


def main():
    out=ROOT/'resultados_bitalino/p4_ecg_02'
    out.mkdir(exist_ok=True)
    warm=analyze_file(synthetic_ecg(),AnalysisConfig())
    compare_result(warm)  # import warm-up only; no labels or offsets fitted
    summary,pairs,event_rows=[],[],[]
    info={'dependencies':detector_catalog(),'reference':'No hay anotaciones QRS verificadas. No se calcula precisión.',
          'timing':'perf_counter, tres ejecuciones completas por método tras calentamiento. Se informa mediana/mínimo/máximo del pipeline (lectura, filtro visual, detector, RR; sin persistencia/gráficas/PDF) y del detector (incluye sus filtros internos, excluye filtro visual). Comparar tiempos totales para considerar el filtrado externo de find_peaks.',
          'matching':'Uno a uno, máxima cardinalidad temporal, ordenado, tolerancia inclusiva ±50 ms. No minimiza el desfase entre soluciones empatadas.',
          'records':{}}
    for name,filename in FILES.items():
        path=ROOT/'Data/BASAL'/filename
        data=path.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        result=analyze_file(data,AnalysisConfig())
        comparison=compare_result(result)
        peaks_rows=[]
        for method,run in comparison['runs'].items():
            durations=[]
            pipeline_durations=[]
            for _ in range(3):
                repeated=analyze_file(data,AnalysisConfig(detector=method))
                if not np.array_equal(repeated.peaks,run.peaks):
                    raise ValueError('El detector no fue determinista en las repeticiones.')
                durations.append(repeated.detection_elapsed_s)
                pipeline_durations.append(repeated.processing_elapsed_s)
            summary.append(dict(record=name,detector=NAMES[method],fs=result.fs,n_samples=len(result.raw),
                                duration_s=result.acquisition['duration_s'],unit=result.acquisition['unit'],
                                n_peaks=len(run.peaks),bpm=run.features['bpm'] if len(run.peaks)>1 else None,
                                rr_mean_ms=float(np.mean(run.features['rr_intervals_ms'])) if len(run.peaks)>1 else None,
                                sd_rr_ms=run.features['hrv_sdnn_ms'],
                                detection_s_median=float(np.median(durations)),detection_s_min=min(durations),
                                detection_s_max=max(durations),processing_s_median=float(np.median(pipeline_durations)),
                                processing_s_min=min(pipeline_durations),processing_s_max=max(pipeline_durations)))
            peaks_rows.extend(dict(detector=NAMES[method],sample=int(p),time_s=float(p/result.fs)) for p in run.peaks)
        pd.DataFrame(peaks_rows).to_csv(out/(name+'_picos.csv'),index=False)
        disagreements=[]
        from itertools import combinations
        for a,b in combinations(comparison['runs'],2):
            left,right=comparison['runs'][a].peaks,comparison['runs'][b].peaks
            mapping=match_events(left,right,round(.05*result.fs))
            used=set(mapping[mapping>=0].tolist())
            for i,p in enumerate(left):
                j=mapping[i]
                q=int(right[j]) if j>=0 else None
                event_rows.append(dict(record=name,detector_a=NAMES[a],detector_b=NAMES[b],sample_a=int(p),
                                       sample_b=q,time_a_s=p/result.fs,time_b_s=q/result.fs if q is not None else None,
                                       delta_b_menos_a_ms=(q-p)/result.fs*1000 if q is not None else None))
                if j<0:disagreements.append(p/result.fs)
            for j,q in enumerate(right):
                if j not in used:
                    disagreements.append(q/result.fs)
                    event_rows.append(dict(record=name,detector_a=NAMES[a],detector_b=NAMES[b],sample_a=None,
                                           sample_b=int(q),time_a_s=None,time_b_s=q/result.fs,delta_b_menos_a_ms=None))
        pairs.extend(dict(record=name,**row) for row in positional_agreement(comparison['runs'],result.fs))
        duration=result.acquisition['duration_s']
        windows=[(0.,duration),(5.,min(10.,duration))]
        if disagreements:
            bins=np.arange(0,duration+5,5)
            counts,_=np.histogram(disagreements,bins=bins)
            start=float(bins[np.argmax(counts)])
            if duration-start<5:start=max(0,duration-5)
            windows.append((start,min(duration,start+5)))
        for start,end in dict.fromkeys(windows):
            figure(result,comparison,start,end,out/f'{name}_{start:.2f}_{end:.2f}s.png')
        info['records'][name]=dict(sha256=digest,fs=result.fs,samples=len(result.raw),duration_s=duration,
                                   parameters=dict(notch_hz=60,invert=False,max_bpm_find_peaks=200),
                                   windows=windows,errors=comparison['errors'])
        assert hashlib.sha256(path.read_bytes()).hexdigest()==digest
    pd.DataFrame(summary).to_csv(out/'resumen_detectores.csv',index=False)
    pd.DataFrame(pairs).to_csv(out/'coincidencias_50ms.csv',index=False)
    pd.DataFrame(event_rows).to_csv(out/'posiciones_emparejadas.csv',index=False)
    (out/'procedimiento.json').write_text(json.dumps(info,ensure_ascii=False,indent=2),encoding='utf-8')
    print(pd.DataFrame(summary)[['record','detector','n_peaks','bpm','detection_s_median','processing_s_median']].to_string(index=False))
    print(pd.DataFrame(pairs).to_string(index=False))


if __name__=='__main__':
    main()
