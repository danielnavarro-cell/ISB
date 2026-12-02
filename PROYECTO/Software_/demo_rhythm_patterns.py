"""Standalone offline HTML demonstration; only explicitly synthetic beat labels."""
from dataclasses import asdict
from html import escape
from pathlib import Path
import argparse
import json
import numpy as np

from rhythm_patterns import detect_rhythm_patterns, PatternConfig, PATTERN_NAMES
from app_theme import PALETTE

ROOT=Path(__file__).resolve().parents[1]
DEMO_TITLE='DEMOSTRACIÓN CON ETIQUETAS SINTÉTICAS'
SEQUENCES={
    'sin_eventos':'NNNN',
    'bigeminismo':'NVNVNVNV',
    'trigeminismo':'NNVNNVNNV',
    'pareja':'NVVN',
    'racha':'NVVVVN',
    'interrupciones':'VVQVVNVVVNVNVNV',
    'calidad_invalida':'NVNVNVNVNVNVNV',
    'rr_irregular':'NVNVNV',
}


def build_cases(config=None, selected='todos'):
    if selected!='todos' and selected not in SEQUENCES:
        raise ValueError('Caso sintético desconocido.')
    cases=[]
    for name,sequence in SEQUENCES.items():
        if selected!='todos' and selected!=name:
            continue
        peaks=(np.arange(len(sequence))*288+180).tolist()
        if name=='rr_irregular':
            peaks=[180,435,680,1010,1440,2050]
        quality=[True]*len(sequence)
        if name=='calidad_invalida':
            quality[6]=False
        source=dict(kind='synthetic',source='IMPULSO deterministic_demo_v1',validated=False,label_schema='AAMI')
        events=detect_rhythm_patterns(peaks,list(sequence),360,provenance=source,valid_mask=quality,config=config)
        cases.append(dict(name=name,fs=360,r_peaks=peaks,labels=list(sequence),valid_mask=quality,
                          provenance=source,events=[asdict(event) for event in events]))
    return cases


def _drawing(case):
    times=np.array(case['r_peaks'])/case['fs']
    def x(time):return 65+1070*(time-times[0])/max(times[-1]-times[0],.1)
    drawing=['<svg role="img" aria-label="Secuencia de etiquetas sintéticas y episodios candidatos" viewBox="0 0 1200 150">']
    for event in case['events']:
        drawing.append(f'<rect x="{x(event["start_time_s"]):.2f}" y="15" width="{max(4,x(event["end_time_s"])-x(event["start_time_s"])):.2f}" height="100" fill="{PALETTE["accent"]}" opacity=".18"><title>{escape(PATTERN_NAMES[event["pattern_type"]])}; {event["quality_status"]}</title></rect>')
    drawing.append(f'<line x1="65" x2="1135" y1="55" y2="55" stroke="{PALETTE["raw"]}"/>')
    for i,(time,label,valid) in enumerate(zip(times,case['labels'],case['valid_mask'])):
        color=PALETTE['marker'] if label=='V' else PALETTE['raw']
        if not valid or label=='Q':color=PALETTE['text']
        drawing.append(f'<circle cx="{x(time):.2f}" cy="55" r="8" fill="{color}"><title>Latido {i}, {label}, calidad válida={valid}</title></circle>')
        for y,text in ((33,f'{i}:{label}'+(' ×' if not valid else '')),(92,f'{time:.2f} s'),(114,f'R={case["r_peaks"][i]}')):
            drawing.append(f'<text x="{x(time):.2f}" y="{y}" text-anchor="middle" fill="{PALETTE["text"]}" font-size="12">{escape(text)}</text>')
    return ''.join(drawing)+'</svg>'


def build_demo_html(cases, config):
    content=[]
    for case in cases:
        rows=[]
        for event in case['events']:
            values=[PATTERN_NAMES[event['pattern_type']],event['start_beat'],event['end_beat'],
                    f"{event['start_time_s']:.3f}",f"{event['end_time_s']:.3f}",event['n_beats'],
                    event['ventricular_beats'],event['quality_status'],json.dumps(event['source'],ensure_ascii=False)]
            rows.append('<tr>'+''.join('<td>'+escape(str(value))+'</td>' for value in values)+'</tr>')
        if rows:
            headings=['Patrón candidato','Inicio (latido)','Fin (latido)','Inicio (s)','Fin (s)','Latidos','V','Calidad','Procedencia']
            table='<div class="scroll"><table><tr>'+''.join('<th>'+h+'</th>' for h in headings)+'</tr>'+''.join(rows)+'</table></div>'
        else:
            table='<p>Sin eventos que cumplan estas reglas. Esto no significa «ritmo normal».</p>'
        content.append(f'<details open><summary>{escape(case["name"])} · {len(case["labels"])} latidos · {len(rows)} eventos</summary><p>fs={case["fs"]} Hz; tiempos = muestra R / fs. ×: calidad inválida; Q: no clasificable.</p>{_drawing(case)}{table}</details>')
    return f'''<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>IMPULSO · {DEMO_TITLE}</title><style>
:root {{ color-scheme:dark; }} body {{ background:{PALETTE['background']}; color:{PALETTE['text']}; font:16px system-ui; margin:24px; }}
main {{ max-width:1300px; margin:auto; }} details {{ background:{PALETTE['panel']}; border:1px solid {PALETTE['border']}; margin:20px 0; padding:16px; }}
summary {{ cursor:pointer; font-weight:bold; }} svg {{ width:100%; min-width:650px; }} details,.scroll {{ overflow-x:auto; }}
table {{ border-collapse:collapse; }} th,td {{ padding:10px; text-align:left; border-bottom:1px solid {PALETTE['border']}; }} code {{ white-space:pre-wrap; }}
</style><main><h1>IMPULSO · {DEMO_TITLE}</h1>
<p>Entradas de prueba creadas explícitamente. Los puntos son etiquetas de latidos, no una señal ECG ni predicciones de pacientes. No usa modelos, historial, PDF, correo ni adquisición.</p>
<p>Configuración: <code>{escape(json.dumps(asdict(config)))}</code>. Prioridad: grupos V máximos → trigeminismo → bigeminismo. Tiempos y extremos de latido inclusivos; índices desde cero.</p>
<p>Los eventos son candidatos secuenciales, no diagnósticos. Una racha no se interpreta como taquicardia ventricular.</p>
{''.join(content)}</main></html>'''


def main():
    parser=argparse.ArgumentParser(description=DEMO_TITLE)
    parser.add_argument('--case',choices=['todos',*SEQUENCES],default='todos')
    parser.add_argument('--min-bigeminy-cycles',type=int,default=3)
    parser.add_argument('--min-trigeminy-cycles',type=int,default=3)
    parser.add_argument('--min-run-beats',type=int,default=3)
    parser.add_argument('--output',type=Path,default=ROOT/'resultados_bitalino/p4_rhythm_01/demo_sintetica.html')
    args=parser.parse_args()
    try:
        config=PatternConfig(args.min_bigeminy_cycles,args.min_trigeminy_cycles,args.min_run_beats)
        if args.output.suffix.lower()!='.html':
            raise ValueError('La salida de demostración debe tener extensión .html.')
        cases=build_cases(config,args.case)
    except ValueError as exc:
        parser.error(str(exc))
    args.output.parent.mkdir(exist_ok=True,parents=True)
    args.output.write_text(build_demo_html(cases,config),encoding='utf-8')
    args.output.with_suffix('.json').write_text(json.dumps(dict(title=DEMO_TITLE,config=asdict(config),cases=cases),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(DEMO_TITLE)
    for case in cases:print(f"{case['name']}: {len(case['events'])} evento(s) candidato(s)")
    print(f'Abrir localmente: {args.output}')


if __name__=='__main__':
    main()
