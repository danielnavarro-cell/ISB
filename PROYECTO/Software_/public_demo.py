"""Session-only public demonstration. No store, uploads, mail or hardware.

Only the fixed synthetic ECG or hash-verified public MIT-BIH reference enters the pipeline. Its
predictions/metrics are educational outputs, never reference annotations or
results from a person. The normal report builder receives a fictional record
in memory; it cannot retrieve private evaluations through this module.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib

import streamlit as st
from p4_pipeline import AnalysisConfig, AnalysisResult, analyze_file, report_dict
from p4_charts import ecg_figure, rr_figure, plot_snapshot
from workflow_runtime import synthetic_ecg
from quality_ui import show_quality
from pdf_report import build_pdf
from private_pdf_download import private_pdf_download


@dataclass
class DemoSession:
    result: AnalysisResult
    created: str
    pdf: bytes | None = None


def clear_demo_state(state):
    """Remove demo data only; never clear professional auth/evaluation state."""
    for key in list(state):
        if str(key).startswith('public_demo_'):
            del state[key]


def new_demo():
    """No caller-controlled signal, identity, filesystem path or detector."""
    result=analyze_file(synthetic_ecg(),AnalysisConfig(source_kind='synthetic'))
    return DemoSession(result,datetime.now(timezone.utc).isoformat())


def valid_demo(value):
    """Reject old widget state and accidental reuse of non-demo results."""
    return (isinstance(value,DemoSession) and value.result.config.source_kind=='synthetic'
            and value.result.source_sha256==hashlib.sha256(synthetic_ecg()).hexdigest())


def demo_pdf(demo):
    if not valid_demo(demo):
        raise ValueError('El informe público solo acepta la señal sintética integrada.')
    result=demo.result
    report=report_dict(result,'Demostración pública con señal sintética')
    report['cautions']=[
        'DEMOSTRACIÓN PÚBLICA: ECG generado por software. No pertenece a una persona real.',
        'La identidad y edad son ficticias. No se recopilaron datos personales ni se creó historial.',
        *report['cautions'],
    ]
    origin=result.acquisition['start_s']
    end=origin+result.acquisition['duration_s']
    return build_pdf(dict(
        evaluation_id='DEMO-'+str(result.analysis_id),created=demo.created,synthetic=True,
        person=dict(first_name='Persona',last_name='Ficticia',age=30,email=''),
        operator=dict(display='Demostración pública sin operador'),report=report,
        plot=plot_snapshot(result,origin,min(end,origin+10)),
        overview=plot_snapshot(result,origin,end),
    ))


def show_demo():
    """Render only the synthetic journey; entry_gate stops before runtime()."""
    source=st.segmented_control('Referencia de demostración',['ECG sintético','MIT-BIH · XGBoost'],
                               default='ECG sintético',required=True,key='public_demo_source')
    if source=='MIT-BIH · XGBoost':
        show_public_reference()
        return
    st.subheader('Demostración pública · ECG sintético')
    st.info('DEMOSTRACIÓN · Señal generada por software. No es un ECG de paciente ni una evaluación clínica.')
    st.caption('Sin registro personal, historial, correo, carga de archivos ni conexión a dispositivos.')
    demo=st.session_state.get('public_demo_session')
    if demo is not None and not valid_demo(demo):
        clear_demo_state(st.session_state)
        demo=None
    st.session_state.pop('public_demo_result',None)  # obsolete pre-integration state
    run=st.button('Ejecutar demostración',key='public_demo_run',type='primary',disabled=demo is not None)
    if run:
        try:
            with st.spinner('Analizando la señal sintética con el pipeline de IMPULSO…'):
                demo=new_demo()
            st.session_state.public_demo_session=demo
        except (ValueError,TypeError,RuntimeError,OSError) as exc:
            st.error(f'Demostración no disponible: {exc}')
    if demo is None:
        st.write('Explora una señal fija de 30 segundos. Las mediciones se calculan al ejecutar, no se cargan como resultados prefijados.')
        return
    result=demo.result
    metrics=result.metrics
    st.caption(f"{result.detector_info['name']} · {result.fs:g} Hz · {len(result.raw):,} muestras · "
               f"{result.acquisition['duration_s']:g} s · amplitud sintética adimensional, sin calibración en mV.")
    with st.expander('Información del análisis',expanded=False):
        st.caption(f'Análisis de demostración: {result.analysis_id}')
        for warning in dict.fromkeys(result.warnings):st.caption(warning)
    with st.container(horizontal=True,gap='medium'):
        for key,label in [('bpm','FC de señal sintética · BPM'),('n_peaks','Picos automáticos'),
                          ('mean_rr_ms','RR medio · ms'),('n_rr','Intervalos RR')]:
            value=metrics[key]
            st.metric(label,'—' if value is None else str(value) if key in ('n_peaks','n_rr') else f'{value:.1f}',
                      border=True,width='stretch')
    section=st.segmented_control('Explorar demostración',['Señal ECG','Intervalos RR','Método y límites'],
                                   default='Señal ECG',required=True,key='public_demo_section')
    if section=='Señal ECG':
        duration=float(result.acquisition['duration_s'])
        st.subheader('Vista global · señal sintética completa')
        st.plotly_chart(ecg_figure(result,0,duration),key='public_demo_global',width='stretch',
                        config={'displaylogo':False,'scrollZoom':True},alt='ECG sintético original y filtrado con candidatos R automáticos; registro completo.')
        window=st.slider('Detalle temporal · solo visualización (s)',0.,duration,(0.,min(10.,duration)),
                         step=.1,key='public_demo_window')
        if window[1]>window[0]:
            st.plotly_chart(ecg_figure(result,*window),key='public_demo_detail',width='stretch',
                            config={'displaylogo':False,'scrollZoom':True},alt='Detalle del mismo ECG sintético, sin recalcular sus picos o mediciones.')
        else:
            st.info('Amplía el intervalo para ver el detalle.')
        with st.expander('Detalles técnicos · Visualización',expanded=False):
            st.caption('El zoom cambia únicamente el dibujo. Los símbolos R son detecciones automáticas, no anotaciones expertas.')
    elif section=='Intervalos RR':
        st.plotly_chart(rr_figure(result),key='public_demo_rr',width='stretch',
                        alt='Intervalos RR calculados sobre la señal sintética completa.')
        st.dataframe(result.rr_table,hide_index=True,width='stretch',alt='RR de demostración y regla preliminar por intervalos, sin categorías AAMI.')
        st.caption('Regla RR preliminar; sin clasificación ni diagnóstico.')
    else:
        st.write('Se reutilizan el detector retrospectivo y la rama de visualización independiente. La señal sintética no se clasifica; XGBoost solo está disponible en la referencia pública acreditada.')
        st.write('Los resultados pertenecen exclusivamente a una señal didáctica fija. No permiten estimar sensibilidad, VPP ni rendimiento clínico.')
        show_quality(result.quality,key='public_demo_quality')
    st.divider()
    st.subheader('Reporte ficticio')
    st.caption('Datos ficticios · PDF sin historial personal')
    if st.button('Preparar PDF ficticio',key='public_demo_prepare_pdf',disabled=demo.pdf is not None):
        try:
            demo.pdf=demo_pdf(demo)
        except (ValueError,TypeError,OSError) as exc:
            st.error(f'No se pudo generar el PDF ficticio: {exc}')
    if demo.pdf is not None:
        private_pdf_download('Descargar PDF ficticio',demo.pdf,'IMPULSO_DEMOSTRACION_SINTETICA.pdf',
                             key='public_demo_download')
    st.caption('Prototipo experimental. No contiene un diagnóstico ni sustituye la evaluación profesional.')


def show_public_reference():
    """Fixed licensed reference only: no uploads, database, identity or USB."""
    from ecg_system import analyze_public_reference,PUBLIC_REFERENCES,reference_sha,reference_label
    from classification_ui import show_classification,detail_window
    from classification_presentation import reference_title,reference_context
    record_id=st.selectbox('Registro público',list(PUBLIC_REFERENCES),format_func=reference_label,key='public_demo_mit_record')
    st.subheader(f'Referencia pública MIT-BIH — Registro {record_id}')
    st.caption('DS1: demostración de entrenamiento, no evaluación independiente.' if record_id=='101'
               else 'DS2 ya evaluado: resultados archivados, sin nueva inferencia.')
    st.caption('ECG de base pública, no del visitante. Sin interpretación diagnóstica.')
    st.caption('MIT-BIH 1.0.0 · Moody y Mark · [PhysioNet](https://physionet.org/content/mitdb/1.0.0/) · '
               '[ODC-By 1.0](https://physionet.org/content/mitdb/view-license/1.0.0/).')
    result=st.session_state.get('public_demo_mit_result')
    if result is not None and not (isinstance(result,AnalysisResult)
            and result.config.source_kind=='public_reference' and result.source_sha256==reference_sha(record_id)):
        st.session_state.pop('public_demo_mit_result',None)
        st.session_state.pop('public_demo_mit_pdf_bytes',None)
        result=None
    if st.button('Analizar referencia pública',key='public_demo_mit_run',disabled=result is not None,type='primary'):
        try:
            with st.spinner('Procesando referencia pública completa…'):
                result,_=analyze_public_reference(record_id=record_id)
            st.session_state.pop('public_demo_mit_pdf_bytes',None)
            st.session_state.public_demo_mit_result=result
        except (ValueError,OSError,RuntimeError) as exc:st.error(str(exc))
    if result is None:return
    st.caption(reference_context(result.acquisition,result.classification_info))
    with st.container(horizontal=True):
        st.metric('FC estimada · BPM',result.metrics['bpm'])
        st.metric('Picos detectados',result.metrics['n_peaks'])
        st.metric('RR medio · ms',round(result.metrics['mean_rr_ms'],1) if result.metrics['mean_rr_ms'] is not None else '—')
    duration=result.acquisition['duration_s']
    st.caption('Capas seleccionables en la leyenda; N y XQRS ocultos por defecto en vista general.')
    st.plotly_chart(ecg_figure(result,0,duration,overview=True),key='public_demo_mit_global',width='stretch',
                    alt='Registro público completo con candidatos R y señal morfológica independiente.')
    window=detail_window(result,key='public_detail_'+result.analysis_id)
    if window[1]>window[0]:st.plotly_chart(ecg_figure(result,*window),key='public_demo_mit_detail',width='stretch',alt='Detalle de la referencia pública.')
    show_classification(result.classification_info,key='public_mit_ml_'+result.analysis_id,result=result)
    if st.button('Preparar PDF de referencia',key='public_demo_mit_pdf'):
        report=report_dict(result,f'MIT-BIH {record_id} · referencia pública')
        record=dict(evaluation_id='PUBLIC-'+result.analysis_id,created=datetime.now(timezone.utc).isoformat(),
            synthetic=False,identity_fictitious=True,person=dict(first_name='Referencia',last_name='Pública',age=30,email=''),
            operator=dict(display='Demostración sin operador'),report=report,
            plot=plot_snapshot(result,0,10),overview=plot_snapshot(result,0,duration))
        st.session_state.public_demo_mit_pdf_bytes=build_pdf(record)
    if st.session_state.get('public_demo_mit_pdf_bytes'):
        private_pdf_download('Descargar PDF de referencia',st.session_state.public_demo_mit_pdf_bytes,
                             'IMPULSO_REFERENCIA_PUBLICA.pdf',key='public_demo_mit_download')
