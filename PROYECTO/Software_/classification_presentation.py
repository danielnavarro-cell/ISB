"""Read-only formatting of existing classifications/events; no ECG processing."""
CLASS_NAMES={'N':'Normal / otros','S':'Supraventricular','V':'Ventricular','F':'Fusión'}


def coverage_metrics(info):
    detected=info.get('detected');classified=info.get('classified')
    return dict(detected=detected,classified=classified,excluded=info.get('excluded'),
        coverage_pct=100*classified/detected if detected and classified is not None else None)


def distribution_rows(info):
    total=info.get('classified',0);counts=info.get('class_counts',{})
    return [dict(code=code,name=name,count=counts.get(code),
                 percent=100*counts[code]/total if total and code in counts else None)
            for code,name in CLASS_NAMES.items()]


def episode_rows(info):
    from rhythm_patterns import PATTERN_NAMES
    beats=info.get('beats',[]);rows=[]
    for i,event in enumerate((info.get('patterns') or {}).get('events',[])):
        a,b=event['start_beat'],event['end_beat']
        labels=[row.get('predicted_class','') for row in beats[a:b+1]] if 0<=a<=b<len(beats) else []
        rows.append(dict(episode=i+1,pattern=PATTERN_NAMES.get(event['pattern_type'],event['pattern_type']),
            start_s=event['start_time_s'],end_s=event['end_time_s'],
            duration_s=event['end_time_s']-event['start_time_s'],n_beats=event['n_beats'],
            sequence=' '.join(labels) if labels else 'Secuencia no registrada',start_beat=a,end_beat=b))
    return rows


def episode_window(episode,origin,end,margin=2.):
    return max(origin,episode['start_s']-margin),min(end,episode['end_s']+margin)


def reference_title(acquisition):
    return 'Referencia pública MIT-BIH — Registro '+str(acquisition.get('public_record','no registrado'))


def reference_context(acquisition,info=None):
    record=str(acquisition.get('public_record',''))
    if record=='101':
        return 'DS1 · utilizado para entrenamiento. Inferencia del análisis actual; no evaluación independiente. No es el ECG de la persona registrada.'
    return 'DS2 · evaluación previa. Predicciones archivadas; sin nueva inferencia ni evaluación. No es el ECG de la persona registrada.'
