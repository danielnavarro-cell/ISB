"""Read-only exploration of existing classes and episodes, never inference."""
import streamlit as st
import pandas as pd
from typing import Any
from classification_presentation import coverage_metrics,distribution_rows,episode_rows,episode_window


def show_classification(info,*,key='classification',result=None,stored_plot=None,unit=None,show_notice=True):
    info=info or {}
    if not info.get('available'):
        st.info(info.get('reason','Clasificación XGBoost no disponible para este registro.'))
        return
    if show_notice:st.caption('XGBoost experimental · etiquetas predichas, sin interpretación diagnóstica.')
    st.caption('Predicciones experimentales · rendimiento limitado en S y F · sin validación clínica.')
    if info.get('research_domain')=='bitalino':
        if show_notice and info.get('adaptation',{}).get('source_origin')=='synthetic_fixture':
            st.warning('Prueba de software con ECG sintético; no es una adquisición BITalino ni un resultado en personas.')
    metrics=coverage_metrics(info)
    with st.container(horizontal=True,gap='medium'):
        st.metric('Latidos detectados',metrics['detected'],border=True,width='stretch',help='Detecciones de la ruta de clasificación. Pueden diferir de los QRS del análisis en muestreo original.')
        st.metric('Latidos clasificados',metrics['classified'],border=True,width='stretch')
        st.metric('Latidos excluidos',metrics['excluded'],border=True,width='stretch')
        st.metric('Cobertura de clasificación',f"{metrics['coverage_pct']:.2f}%" if metrics['coverage_pct'] is not None else '—',
                  border=True,width='stretch',
                  help='Clasificados / detectados. Es cobertura, no exactitud ni confianza.')
    if metrics['coverage_pct'] is not None and 0<=metrics['coverage_pct']<=100:
        st.progress(metrics['coverage_pct']/100,text='Proporción de detecciones clasificadas · no mide exactitud')
    rows=distribution_rows(info)
    names={'N':'Latidos normales y otros (AAMI N)','S':'Latidos ectópicos supraventriculares',
           'V':'Latidos ectópicos ventriculares','F':'Latidos de fusión'}
    st.dataframe(pd.DataFrame([{'Clase':r['code']+' · '+names[r['code']],'Latidos':r['count'],
                                '%':r['percent']} for r in rows]),
                 hide_index=True,width='stretch',column_config={
                     'Clase':st.column_config.TextColumn(width='medium'),
                     'Latidos':st.column_config.NumberColumn(width='small'),
                     '%':st.column_config.NumberColumn(format='%.2f%%',width='small',help='Porcentaje entre latidos clasificados; no exactitud ni confianza.')},
                 alt='Distribución por clase y proporción entre latidos clasificados; no probabilidades.')
    distribution=st.expander('Distribución gráfica',expanded=False,key=key+'_bars',on_change='rerun')
    if distribution.open:
        from p4_charts import class_distribution_figure
        with distribution:
            st.plotly_chart(class_distribution_figure(info),key=key+'_distribution',width='stretch',
                            config={'displaylogo':False},alt='Conteos reales de N, S, V y F; porcentaje del total clasificado.')
    panel=st.expander('Información técnica y alcance · Clasificación',expanded=False,key=key+'_technical',on_change='rerun')
    if panel.open:
        with panel:
            st.caption('S y F tienen rendimiento limitado. N agrupa latidos normales y otros de la categoría AAMI N; no constituye un diagnóstico.')
            if info.get('archived_result'):st.caption('Predicciones DS2 archivadas · máscara estricta original · sin nueva inferencia.')
            if info.get('research_domain')=='bitalino':st.caption('Conversión nominal a mV; rendimiento externo no acreditado ni equivalencia exacta con MLII.')
            st.caption(f"Modelo: {info['model']['id']} · XGBoost {info['model']['runtime_version']} · calidad estricta")
            st.caption(info['model'].get('recipe','Receta del modelo conservada en sus metadatos originales.'))
            st.json(info['model'],expanded=False)
            if result is not None and getattr(result,'quality',None) is not None:
                st.json(result.quality.summary,expanded=False)
            st.dataframe(pd.DataFrame(info['beats'])[['r_sample_original','time_original_s','predicted_class','quality_valid','exclusion_reason']],
                         hide_index=True,width='stretch',alt='Predicción experimental o exclusión, alineada con la muestra original.')
            if info.get('adaptation'):st.json(info['adaptation'])
    show_patterns(info,key=key,result=result,stored_plot=stored_plot,unit=unit)


def show_patterns(info,*,key,result=None,stored_plot=None,unit=None):
    patterns=info.get('patterns')
    if not patterns or not patterns.get('available'):return
    st.subheader('Patrones candidatos de ritmo')
    st.caption('No son arritmias confirmadas. Los latidos excluidos o inválidos interrumpen las secuencias.')
    counts=patterns.get('counts',{})
    names={'ventricular_bigeminy':'Bigeminismo','ventricular_trigeminy':'Trigeminismo',
           'ventricular_couplet':'Parejas','ventricular_run':'Rachas'}
    if counts:
        with st.container(horizontal=True,gap='medium'):
            for kind,name in names.items():
                if kind in counts:st.metric(name,counts[kind],border=True)
    episodes=episode_rows(info)
    if not episodes:
        st.caption('No se identificaron secuencias candidatas con los criterios actuales. No descarta alteraciones del ritmo.')
        return
    st.dataframe(pd.DataFrame([{'Episodio':e['episode'],'Patrón':e['pattern'],'Inicio (s)':e['start_s'],
        'Final (s)':e['end_s'],'Duración entre picos (s)':e['duration_s'],'Latidos':e['n_beats'],
        'Secuencia predicha':e['sequence']} for e in episodes]),hide_index=True,width='stretch',
        alt='Episodios candidatos existentes, límites R originales y secuencia de etiquetas predichas.')
    selected=st.selectbox('Episodio candidato',range(len(episodes)),
        format_func=lambda i:f"{episodes[i]['episode']} · {episodes[i]['pattern']} · {episodes[i]['start_s']:.3f}–{episodes[i]['end_s']:.3f} s",key=key+'_episode')
    margin=st.number_input('Margen anterior y posterior (s)',min_value=0.,max_value=10.,value=2.,step=.5,key=key+'_margin')
    if st.button('Visualizar episodio',key=key+'_view_episode'):
        st.session_state[key+'_episode_open']=True
    if st.session_state.get(key+'_episode_open'):
        from p4_charts import ecg_figure,snapshot_figure,crop_snapshot
        if result is not None:
            origin=result.acquisition['start_s'];end=origin+result.acquisition['duration_s']
            window=episode_window(episodes[selected],origin,end,margin)
            st.plotly_chart(ecg_figure(result,*window),key=key+'_episode_chart',width='stretch',
                            config={'displaylogo':False},alt='ECG del episodio candidato con márgenes y coordenadas originales.')
        elif stored_plot and stored_plot.get('time'):
            window=episode_window(episodes[selected],stored_plot['time'][0],stored_plot['time'][-1],margin)
            crop=crop_snapshot(stored_plot,*window)
            st.caption('Resolución del snapshot histórico guardado; no se recalculó ni interpoló el ECG.')
            if len(crop.get('time',[]))>=2:
                st.plotly_chart(snapshot_figure(crop,unit),key=key+'_episode_snapshot',width='stretch',
                                alt='Muestras históricas guardadas del episodio; resolución visual reducida.')
            else:st.info('El snapshot no conserva suficientes puntos de este tramo; abra el registro original para un detalle completo.')
        else:st.info('El ECG completo no está disponible en este resultado; se conservan los tiempos y etiquetas del episodio.')


def _shift_detail_window(viewport_key,width,direction,origin,end):
    current=st.session_state.get(viewport_key,(origin,min(end,origin+width)))
    start=max(origin,min(end-width,current[0]+direction*width))
    st.session_state[viewport_key]=(start,min(end,start+width))


def detail_window(result,*,key,viewport_key=None):
    """View controls only; never call a detector or recompute metrics."""
    origin=float(result.acquisition['start_s']);end=origin+result.acquisition['duration_s']
    viewport_key=viewport_key or key+'_window'
    width=st.segmented_control('Ventana de detalle (s)',[5,10,15,30],default=10,required=True,key=key+'_duration')
    current=st.session_state.get(viewport_key,(origin,min(end,origin+10)))
    old_width=st.session_state.get(key+'_previous_duration',10)
    if width!=old_width:
        start=max(origin,min(current[0],end-width))
        current=(start,min(end,start+width));st.session_state[viewport_key]=current
    st.session_state[key+'_previous_duration']=width
    with st.container(horizontal=True):
        st.button('Anterior',key=key+'_previous',disabled=current[0]<=origin,
                  on_click=_shift_detail_window,args=(viewport_key,width,-1,origin,end))
        st.button('Siguiente',key=key+'_next',disabled=current[1]>=end,
                  on_click=_shift_detail_window,args=(viewport_key,width,1,origin,end))
    # Streamlit infers a range from an existing session value when value=None.
    # Its scalar/range overloads cannot express this documented dynamic case.
    slider_value: Any = None if viewport_key in st.session_state else (origin,min(end,origin+10))
    return st.slider('Ventana visible (s) · no recorta el análisis',min_value=origin,max_value=float(end),
        value=slider_value,step=.1,key=viewport_key)
