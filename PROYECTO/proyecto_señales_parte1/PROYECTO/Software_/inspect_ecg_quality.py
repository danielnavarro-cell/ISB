"""Local quality exploration of exactly the three authorized BASAL files."""
from pathlib import Path
from dataclasses import asdict
import argparse
import csv
import hashlib
import json
import os
import numpy as np
from ecg_import import load_ecg_file
from ecg_quality import assess_quality,QualityConfig,beat_validity_mask
from quality_inputs import quality_inputs
from filters import preprocess_ecg

ROOT=Path(__file__).resolve().parents[1]
FILES={'BASAL_D1':'BASALD1.txt','BASAL_D2':'BASAL D2.txt','BASAL_D3':'BASAL D3.txt'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--window-s',type=float,default=5.)
    args=parser.parse_args()
    config=QualityConfig(window_s=args.window_s)
    base=ROOT/'resultados_bitalino/p4_quality_01'
    out=base if config.window_s==5 else base/f'ventanas_{config.window_s:g}s'
    out.mkdir(exist_ok=True,parents=True)  # keep the 5 s baseline when trying other windows
    os.environ.setdefault('MPLCONFIGDIR',str(out/'.mpl_cache'))
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    rows=[]
    for name,filename in FILES.items():
        path=ROOT/'Data/BASAL'/filename
        if not path.exists():
            print(f'{name}: no disponible; no se reemplaza con otro registro.')
            continue
        data=path.read_bytes();before=hashlib.sha256(data).hexdigest()
        raw,fs,meta=load_ecg_file(data,full_record=True)
        technical,counters=quality_inputs(data,meta)
        report=assess_quality(raw,fs,meta['unit'],metadata=technical,counters=counters,config=config)
        payload=dict(record=name,source_sha256=before,acquisition=meta,quality=report.to_dict())
        (out/f'{name}_quality.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
        window_rows=[dict(start_sample=w.start_sample,end_sample_exclusive=w.end_sample,start_time_s=w.start_time_s,
                          end_time_s=w.end_time_s,complete=w.complete,status=w.status,flags=';'.join(w.flags),
                          reasons=' '.join(w.reasons),**w.metrics) for w in report.windows]
        columns=list(dict.fromkeys(k for row in window_rows for k in row))
        with (out/f'{name}_windows.csv').open('w',newline='',encoding='utf-8') as handle:
            writer=csv.DictWriter(handle,fieldnames=columns);writer.writeheader();writer.writerows(window_rows)
        summary=report.summary
        counts=summary['window_counts']
        rows.append(dict(record=name,samples=len(raw),duration_s=len(raw)/fs,fs=fs,unit=meta['unit'],
                         windows=len(report.windows),no_flags=counts['no_flags'],compromised=counts['compromised'],
                         invalid=counts['invalid'],insufficient=counts['insufficient'],
                         adc_saturation_assessed=summary['adc_saturation_assessed'],
                         counter_assessed=summary['continuity_assessed'],
                         counter_discontinuities=sum(w.metrics.get('counter_discontinuities') or 0 for w in report.windows),
                         rail_samples=sum(round((w.metrics['adc_rail_fraction'] or 0)*(w.end_sample-w.start_sample)) for w in report.windows),
                         maximum_hf_ratio=max((w.metrics['hf_ratio'] for w in report.windows if w.metrics['hf_ratio'] is not None),default=None),
                         flagged_duration_s=summary['flagged_duration_s']))
        filtered=preprocess_ecg(raw,fs)  # drawing only; quality used the original
        flagged=[w for w in report.windows if w.status in ('invalid','compromised')]
        view_start=flagged[0].start_time_s if flagged else 0.
        for label,start,end in [('global',0.,len(raw)/fs),('detail',view_start,min(len(raw)/fs,view_start+config.window_s))]:
            # Reduction ONLY for lines; quality has already used all samples.
            lo,hi=round(start*fs),min(len(raw),round(end*fs))
            stride=max(1,(hi-lo)//18000)
            idx=np.arange(lo,hi,stride)
            fig,axes=plt.subplots(2,1,figsize=(14,6),sharex=True)
            for axis,signal,title in zip(axes,(raw,filtered),('Original ADC','Filtrado solo para dibujo')):
                axis.plot(idx/fs,signal[idx],lw=.6)
                for w in report.windows:
                    if w.status in ('compromised','invalid') and w.start_time_s<end and w.end_time_s>start:
                        axis.axvspan(max(start,w.start_time_s),min(end,w.end_time_s),color='orange',alpha=.2)
                axis.set_ylabel(meta['unit']);axis.set_title(title);axis.grid(alpha=.25)
            axes[-1].set_xlim(start,end);axes[-1].set_xlabel('Tiempo original del registro (s)')
            fig.suptitle(f'{name}: calidad técnica experimental · sombra = indicadores, no diagnóstico')
            fig.tight_layout();fig.savefig(out/f'{name}_{label}.png',dpi=130);plt.close(fig)
        assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    if rows:
        with (out/'resumen_basales.csv').open('w',newline='',encoding='utf-8') as handle:
            writer=csv.DictWriter(handle,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    print(json.dumps(rows,ensure_ascii=False,indent=2,allow_nan=False))


if __name__=='__main__':
    main()
