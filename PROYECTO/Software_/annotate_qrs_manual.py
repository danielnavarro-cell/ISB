"""Independent human-only BASAL annotation, separate from Flask and predictions.

Run with --record D1 --annotator reviewer01 --independent.
Click R/QRS event positions; right-click removes nearest within 100 ms.
Left/right arrows browse 10s windows. S saves only after visiting all windows.
No candidates, prior AI marks or detector outputs are loaded. No automatic snap.
"""
from pathlib import Path
import argparse
import csv
import hashlib
import json
import os

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'resultados_bitalino/tarea_03'
os.environ.setdefault('MPLCONFIGDIR',str(OUT/'.matplotlib'))
import numpy as np
import matplotlib.pyplot as plt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record',choices=['D1','D2','D3'],required=True)
    parser.add_argument('--annotator',required=True,help='Pseudonym, not personal clinical information')
    parser.add_argument('--independent',action='store_true',help='Declare independent blind human review')
    args=parser.parse_args()
    if not args.independent:parser.error('Independent blind review declaration is required.')
    path=next(p for p in (ROOT/'Data/BASAL').glob('*.txt') if p.stem.endswith(args.record[-1]))
    header=next(iter(json.loads(path.read_text().splitlines()[1][2:]).values()))
    fs=header['sampling rate'];data=np.loadtxt(path);x=data[:,header['column'].index('A2')]
    duration=len(x)/fs;starts=list(np.arange(0,max(0,duration-10)+.001,10))
    if abs(starts[-1]-max(0,duration-10))>.001:starts.append(max(0,duration-10))
    marks=set();visited=set();position=[0]
    fig,ax=plt.subplots(figsize=(18,6));fig.subplots_adjust(bottom=.18)
    def draw():
        start=starts[position[0]];end=min(start+10,duration);a=round(start*fs);b=round(end*fs)
        visited.add(position[0]);ax.clear();ax.plot(np.arange(a,b)/fs,x[a:b],lw=.8)
        p=np.array(sorted(v for v in marks if a<=v<b),dtype=int)
        if len(p):ax.scatter(p/fs,x[p],color='green')
        ax.set_xlim(start,end);ax.grid(alpha=.3);ax.set_xlabel('Absolute seconds');ax.set_ylabel('ADC')
        ax.set_title(f'{args.record} blind human annotation | window {position[0]+1}/{len(starts)} | {len(marks)} events')
        fig.texts.clear();fig.text(.04,.04,'Left click: add. Right click: remove. Arrows: browse. S: save completed review.\nDo not save a completed reference if any interval is ambiguous; close and request adjudication.')
        fig.canvas.draw_idle()
    def click(event):
        if event.inaxes!=ax or event.xdata is None:return
        sample=int(round(event.xdata*fs))
        if event.button==1 and 0<=sample<len(x):marks.add(sample)
        elif event.button==3 and marks:
            nearest=min(marks,key=lambda p:abs(p-sample))
            if abs(nearest-sample)<=.1*fs:marks.remove(nearest)
        draw()
    def key(event):
        if event.key in ('right','left'):
            position[0]=int(np.clip(position[0]+(1 if event.key=='right' else -1),0,len(starts)-1));draw()
        elif event.key=='s':
            if len(visited)!=len(starts) or not marks:
                print('Incomplete review: visit every window and annotate events.',flush=True);return
            folder=OUT/'referencia_manual';folder.mkdir(exist_ok=True,parents=True)
            target=folder/f'{args.record}_R.csv'
            if target.exists() or target.with_suffix('.json').exists():
                print('Reference already exists; no overwrite. Keep an audit trail for adjudication.',flush=True);return
            with target.open('w',newline='') as stream:
                writer=csv.writer(stream);writer.writerow(['sample','time_s'])
                writer.writerows((p,p/fs) for p in sorted(marks))
            meta=dict(origin='human_manual_independent',blind=True,completed=True,annotator=args.annotator,
                      signal_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),fs=fs,n_samples=len(x),
                      lead={'D1':'I','D2':'II','D3':'III'}[args.record],lead_provenance='user confirmation',
                      localization='manual click; no algorithm seeds or automatic snapping')
            target.with_suffix('.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
            print('Saved independent reference:',target,flush=True)
    fig.canvas.mpl_connect('button_press_event',click);fig.canvas.mpl_connect('key_press_event',key)
    draw();plt.show()


if __name__=='__main__':main()
