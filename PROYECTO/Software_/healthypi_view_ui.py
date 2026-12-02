"""Local MVP presentation only. No evaluation/history writes or derived vitals."""
import hashlib
import os
from uuid import uuid4
import streamlit as st
from healthypi_reader import available_ports
from healthypi_viewer import ViewSession, LATEST_CAPTURE, hardware_allowed
from healthypi_view_charts import incremental_packet
from healthypi_canvas import persistent_ecg
from healthypi_download import download


@st.cache_resource(scope='session',max_entries=1,show_spinner=False,
                   on_release=lambda controller: controller.stop())
def controller_for_owner(owner):
    return ViewSession()


@st.cache_data(scope='session',ttl=2,show_spinner=False)
def ports_for_view():
    return [p['port'] for p in available_ports()]


def stop_local_view():
    controller=st.session_state.get('_hp5_controller')
    if controller is not None:controller.stop()


# Requesting 10 Hz did not sustain 10 visible updates/s in the measured client.
REFRESH_HZ=int(os.getenv('IMPULSO_HP5_REFRESH_HZ','8'))
if REFRESH_HZ not in (8,10):raise ValueError('Display refresh must be 8 or 10 Hz.')


@st.fragment(run_every=1/REFRESH_HZ)
def monitor():
    controller=st.session_state['_hp5_controller']
    controller.heartbeat()
    busy=controller.running
    source='USB en vivo'
    if os.getenv('IMPULSO_HP5_TEST_REPLAY')=='1':
        source=st.segmented_control('Origen HealthyPi 5',['Captura guardada','USB en vivo'],
                                    default='Captura guardada',required=True,key='hp5_source',disabled=busy)
    fs=st.selectbox('Frecuencia configurada (provisional, sin certificar)',[125,128],index=1,
                    key='hp5_fs',disabled=busy)
    st.caption('ADC sin calibración · fs manual, no certificada · Notch desactivado')
    if source=='Captura guardada':
        st.caption('Reproducción de captura guardada · No es adquisición USB')
        if st.button('Preparar captura',key='hp5_load',disabled=busy):
            try:controller.load_replay(LATEST_CAPTURE,fs)
            except (OSError,ValueError) as exc:st.error('No se pudo verificar/cargar la captura local: '+str(exc))
    else:
        try:ports=ports_for_view()
        except (OSError,RuntimeError):ports=[]
        selected=st.selectbox('Puerto serial',ports,index=ports.index('COM8') if 'COM8' in ports else (0 if ports else None),
                              key='hp5_port',disabled=busy)
        confirmed=st.checkbox('OpenView está completamente cerrado',key='hp5_openview_closed',disabled=busy)
        if not ports:st.info('No hay puertos disponibles. Conecta el USB del RP2040.')
        if st.button('Conectar',key='hp5_connect',disabled=busy or not selected or not confirmed):
            try:controller.connect(selected,fs,openview_closed=confirmed)
            except (OSError,ValueError,PermissionError) as exc:st.error(str(exc))
    with st.container(horizontal=True):
        recording=controller.recording
        if st.button('Iniciar adquisición',key='hp5_start',disabled=not controller.running or (recording is not None and not recording.done.is_set())):
            try:controller.start_acquisition()
            except (ValueError,OSError) as exc:st.error(str(exc))
        if st.button('Detener y desconectar',key='hp5_stop',disabled=not controller.running):
            controller.stop()
    snapshot=controller.snapshot()
    st.write('Estado: '+snapshot.state)
    st.caption('Conexión USB: '+('activa' if snapshot.connected else 'cerrada'))
    st.metric('Muestras recibidas',snapshot.total)
    if snapshot.error:st.error(snapshot.error)
    recording=controller.recording
    if recording is not None:
        st.caption(f'Grabación: {recording.written} muestras guardadas; independiente de la ventana visual.')
        if recording.done.is_set() and recording.metadata.get('status')=='partial':st.warning('Captura parcial. Conserva y revisa los metadatos antes de analizar.')
        if recording.error:st.warning('Captura parcial: '+recording.error)
        if not controller.running and recording.done.is_set():
            try:
                cache=st.session_state.get('_hp5_export')
                if cache is None or cache[0]!=recording.capture_id:
                    cache=(recording.capture_id,*recording.export())
                    st.session_state['_hp5_export']=cache
                download('Exportar ECG original (CSV)',cache[1],recording.capture_id+'.csv','text/csv','hp5_csv')
                download('Exportar metadatos (JSON)',cache[2],recording.capture_id+'.json','application/json','hp5_json')
                st.caption('Conserve CSV y JSON; al importar, confirme fs provisional y unidad ADC.')
            except (ValueError,OSError) as exc:st.error('No se pudo exportar: '+str(exc))
    if snapshot.total and not snapshot.displaying:
        st.info('Recepción activa. Pulse Iniciar adquisición para visualizar y guardar.')
    # Always keep the component mounted, including idle/stop states. Preparing a
    # source changes only its data stream; it never creates another USB reader.
    source_id=st.session_state.get('_hp5_display_source')
    if source_id is None or source_id[0] is not controller.buffer:
        source_id=(controller.buffer,uuid4().hex)
        st.session_state['_hp5_display_source']=source_id
    component_state=st.session_state.get('hp5_ecg_canvas',{})
    acknowledgement=component_state.get('ack') if hasattr(component_state,'get') else None
    packet=incremental_packet(snapshot,source_id[1],acknowledgement)
    if not snapshot.displaying:
        packet['rows']=[]  # Receiving is independent; Start still gates display.
    persistent_ecg(packet)
    with st.expander('Detalles técnicos · Adquisición',expanded=False):
        st.caption(f'Actualización solicitada: {REFRESH_HZ} Hz; buffer de 10 s nominales. Recepción USB y filtrado independientes del dibujo.')
        st.caption('Frecuencia seleccionada manualmente; eje temporal nominal y amplitud ADC, sin conversión a mV. Notch desactivado.')
        st.caption('Visualización causal: pasa-altos 0,05 Hz + Bessel; corte superior nominal min(150 Hz, 0,45·fs). Banda analógica sin acreditar; no es una medición diagnóstica.')
        st.caption('Una trama válida no demuestra ausencia de pérdidas: no hay contador del dispositivo. Los errores de adquisición se muestran en el monitor.')
        st.caption('Las capturas se guardan en almacenamiento privado local; no se añaden al historial. CSV y JSON conservan muestras y metadatos.')
        if snapshot.displaying:
            st.caption(f'Gráfica conservada a {snapshot.fs:g} Hz configurados. Los controles no modifican la señal ya recibida.')


def render_view():
    # Defense in depth; never instantiate a receiver for public/cloud mode.
    if not hardware_allowed():
        st.info('HealthyPi local no está disponible en la publicación de demostración.')
        return
    owner=hashlib.sha256(st.session_state['auth_token'].encode()).hexdigest()
    controller=controller_for_owner(owner)
    st.session_state['_hp5_controller']=controller
    st.subheader('HealthyPi 5 — USB en vivo')
    monitor()
