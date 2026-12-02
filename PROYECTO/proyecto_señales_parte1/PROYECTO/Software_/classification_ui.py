"""Experimental model outputs, separate from ECG measurements and RR rule."""
import streamlit as st
import pandas as pd


def show_classification(info,*,key='classification'):
    info=info or {}
    if not info.get('available'):
        st.info(info.get('reason','Clasificación XGBoost no disponible para este registro.'))
        return
    st.warning('XGBoost experimental · S y F tienen limitaciones importantes. Sin alertas ni interpretación diagnóstica.')
    if info.get('archived_result'):st.caption('Predicciones DS2 archivadas · máscara estricta original · sin nueva inferencia.')
    if info.get('research_domain')=='bitalino':
        st.caption('BITalino · investigación local · conversión nominal a mV · XQRS a 360 Hz. Rendimiento externo no acreditado.')
        if info.get('adaptation',{}).get('source_origin')=='synthetic_fixture':
            st.warning('Prueba de software con ECG sintético; no es una adquisición BITalino ni un resultado en personas.')
    with st.container(horizontal=True):
        st.metric('Latidos clasificados',info['classified'])
        st.metric('Latidos excluidos',info['excluded'])
    st.dataframe(pd.DataFrame({'Clase predicha':list(info['class_counts']),
                              'Latidos':list(info['class_counts'].values())}),hide_index=True,width='stretch',
                 alt='Distribución de clases experimentales; los conteos no son probabilidades.')
    with st.expander('Detalles técnicos · Clasificación',expanded=False):
        st.caption(f"Modelo: {info['model']['id']} · XGBoost {info['model']['runtime_version']} · calidad estricta")
        st.dataframe(pd.DataFrame(info['beats'])[['r_sample_original','time_original_s','predicted_class','quality_valid','exclusion_reason']],
                     hide_index=True,width='stretch',alt='Predicción experimental o exclusión, alineada con la muestra original.')
        if info.get('adaptation'):st.json(info['adaptation'])
    show_patterns(info.get('patterns'))


def show_patterns(patterns):
    if not patterns or not patterns.get('available'):return
    from rhythm_patterns import PATTERN_NAMES
    st.subheader('Secuencias candidatas · etiquetas predichas')
    st.caption('No son arritmias confirmadas. Los latidos excluidos o inválidos interrumpen las secuencias.')
    st.dataframe(pd.DataFrame({'Secuencia':[PATTERN_NAMES[k] for k in patterns['counts']],
                              'Episodios':list(patterns['counts'].values())}),hide_index=True,width='stretch',
                 alt='Conteos de secuencias experimentales de etiquetas, no diagnósticos.')
    if patterns['events']:
        with st.expander('Detalles técnicos · Secuencias',expanded=False):
            st.dataframe(pd.DataFrame(patterns['events']).drop(columns=['source']),hide_index=True,width='stretch',
                         alt='Límites temporales originales de secuencias predichas.')
