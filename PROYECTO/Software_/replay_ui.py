"""Session-only replay presentation; no persistence or retrospective processing."""
import hashlib
import streamlit as st
from ecg_replay import ECGReplay, DETECTOR_NAME
from p4_charts import replay_figure
from quality_ui import show_quality

ANALYSIS_MODE='Analizar ECG completo'
REPLAY_MODE='Reproducir ECG grabado'


def prepare_replay(state, content, config, evaluation_id):
    """Reuse the current engine for an unchanged source/config/evaluation."""
    previous=state.get('ecg_replay')
    digest=hashlib.sha256(content).hexdigest()
    if (previous is not None and previous.evaluation_id==evaluation_id
            and previous.source_sha256==digest and previous.config==config):
        return previous
    candidate=ECGReplay.from_file(content,config,evaluation_id=evaluation_id)
    if previous is not None:
        previous.stop()
    state['ecg_replay']=candidate
    return candidate


def _active():
    replay=st.session_state.get('ecg_replay')
    if (replay is None or not st.session_state.get('auth_token')
            or st.session_state.get('route')!='Análisis'
            or st.session_state.get('work_mode')!=REPLAY_MODE
            or replay.evaluation_id!=st.session_state.get('evaluation_id')
            or replay.source_sha256!=st.session_state.get('source_token')):
        return None
    return replay


def _control(action):
    replay=_active()
    if replay is not None:
        getattr(replay,action)()


def _request_full_analysis():
    replay=_active()
    if replay is not None and replay.state=='finalizado':
        st.session_state.replay_analysis_request=(replay.evaluation_id,replay.source_sha256)
        st.session_state.work_mode=ANALYSIS_MODE


@st.fragment(run_every='250ms',key='ecg_replay_monitor')
def replay_monitor():
    replay=_active()
    if replay is None:
        st.info('Selecciona un archivo y pulsa Cargar para reproducción. No se inicia automáticamente.')
        return
    replay.advance()
    st.subheader('Monitor · reproducción de ECG grabado a 1×')
    st.caption('Reproducción de archivo · Detecciones provisionales, sin validación clínica.')
    if replay.acquisition['unit']=='ADC':st.info('Señal ADC sin calibración en mV.')
    elif replay.acquisition['unit']=='u. originales':st.info('Amplitud sin calibración física; confirme la frecuencia del CSV.')
    with st.container(horizontal=True):
        st.button('Iniciar',key='replay_start',on_click=_control,args=('start',),disabled=replay.state!='listo')
        st.button('Pausar',key='replay_pause',on_click=_control,args=('pause',),disabled=replay.state!='reproduciendo')
        st.button('Reanudar',key='replay_resume',on_click=_control,args=('resume',),disabled=replay.state!='pausado')
        st.button('Detener',key='replay_stop',on_click=_control,args=('stop',),disabled=replay.state not in ('reproduciendo','pausado'))
        st.button('Reiniciar',key='replay_restart',on_click=_control,args=('restart',))
    st.write(f'Estado: **{replay.state}**')
    st.progress(replay.cursor/len(replay.raw),text=f'Tiempo reproducido: {replay.cursor/replay.fs:.2f} / {replay.duration_s:.2f} s')
    metrics=replay.metrics
    with st.container(horizontal=True):
        st.metric('FC estimada · BPM',f"{metrics['bpm']:.1f}" if metrics['bpm'] is not None else '—',help='Solo tramo reproducido; candidatos provisionales.')
        st.metric('Picos R provisionales',metrics['n_peaks'])
        st.metric('RR medio · ms',f"{metrics['mean_rr_ms']:.1f}" if metrics['mean_rr_ms'] is not None else '—')
        st.metric('SD RR · ms',f"{metrics['sd_rr_ms']:.1f}" if metrics['sd_rr_ms'] is not None else '—')
    st.plotly_chart(replay_figure(replay),key='replay_ecg',width='stretch',
                    config={'displaylogo':False},alt='Ventana móvil de 10 segundos: únicamente ECG y picos ya reproducidos; filtrado causal.')
    show_quality(replay.quality.snapshot(),key='quality_live')
    if replay.quality_error:
        st.warning('No se pudo continuar la evaluación de calidad: '+replay.quality_error+
                   '. La reproducción ECG continúa; los intervalos pendientes no se acreditan.')
    if replay.processor.warnings:
        st.warning(' '.join(dict.fromkeys(replay.processor.warnings)))
    if replay.last_error:
        st.error(replay.last_error)
    if replay.state=='detenido':
        st.warning('Reproducción detenida antes del final. Las métricas corresponden exclusivamente a la parte reproducida; no son resultados del registro completo.')
    elif replay.state=='finalizado':
        st.success('Se reprodujo la última muestra. Puedes ejecutar ahora el análisis retrospectivo completo.')
        if st.button('Analizar registro completo',key='replay_analyze_full',on_click=_request_full_analysis,type='primary'):
            st.rerun(scope='app')
    with st.expander('Detalles técnicos · Reproducción',expanded=False):
        st.caption(f"{replay.cursor:,} / {len(replay.raw):,} muestras · {replay.fs:g} Hz · canal {replay.acquisition['channel'] or 'único'} · "
                   f"{replay.acquisition['unit']} · bloques de {replay.block_size} muestras ({replay.block_size/replay.fs*1000:g} ms)")
        st.caption(f'Detector: {DETECTOR_NAME}. No es adquisición de hardware ni Pan-Tompkins/XQRS incremental.')
        if len(replay.rr_ms):st.caption(f'Último RR: {replay.rr_ms[-1]:.1f} ms · {len(replay.rr_ms)} intervalos observados.')
        delay=f'{replay.events[-1].latency_ms:.1f} ms' if replay.events else 'no disponible aún'
        st.caption(f'Latencia de entrega: {delay}, relativa al máximo de la rama de detección; incluye espera de bloque y actualización, no el retardo de la curva visual.')
        st.caption(f'Confirmación: 1 muestra ({1000/replay.fs:g} ms). Cómputo causal: {replay.processing_s*1000:.1f} ms; {replay.block_count} bloques procesados una vez.')
        if replay.last_blocks>1:st.caption(f'Recuperados {replay.last_blocks} bloques consecutivos en esta actualización.')
        st.caption('Filtro causal con estado; calentamiento de 1 s, umbral EWMA de 2 s y periodo refractario. Detector sensible a polaridad, T y artefactos; sin etiquetas AAMI ni diagnóstico.')
        st.caption('Detección: Butterworth 0,5–40 Hz. Visualización: pasa-altos 0,05 Hz + Bessel, estados independientes; marcadores sin compensación de fase.')
        st.json(replay.processor.display_plan.as_dict())
        st.caption('Mediciones parciales: al menos dos picos para FC. Al finalizar, el análisis retrospectivo usa el selector lateral y actualiza historial/PDF.')
        st.caption('La reproducción solo vive en esta sesión; no exporta métricas parciales ni cambia el análisis guardado. Se pausa al salir; recargar pierde el estado temporal.')
