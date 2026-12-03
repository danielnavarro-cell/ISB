"""IMPULSO P4-A. Run from project root with .venv's Streamlit module."""
import hashlib
from contextlib import nullcontext

import streamlit as st

from ecg_import import inspect_ecg_file
from p4_pipeline import AnalysisConfig, ANALYSIS_VERSION
from p4_charts import ecg_figure, rr_figure, comparison_figure
from qrs_integration import METHODS, NAMES, DEFAULT_DETECTOR, detector_catalog, compare_result, positional_agreement
from workflow_ui import workflow
from workflow_runtime import clear_evaluation_state
from ecg_replay import ReplayConfig
from replay_ui import ANALYSIS_MODE, REPLAY_MODE, prepare_replay, replay_monitor
from ecg_system import analyze_public_reference,analyze_uploaded_ecg,PUBLIC_REFERENCES,reference_sha,reference_label
from bitalino_integration import research_revision
from classification_ui import show_classification,detail_window
from classification_presentation import reference_title,reference_context
from quality_ui import show_quality, show_analysis_notices
from ecg_quality import QUALITY_VERSION
from appearance_ui import appearance_selector

st.set_page_config(page_title="IMPULSO · ECG", page_icon=":material/cardiology:", layout="wide")


@st.cache_data(scope="session", max_entries=2, show_spinner=False)
def inspect_upload(content: bytes):
    return inspect_ecg_file(content)


@st.cache_data(scope="session", max_entries=2, show_spinner=False)
def process_upload(content: bytes, config: AnalysisConfig, quality_version: str = QUALITY_VERSION,
                   analysis_version: str = ANALYSIS_VERSION,research_settings_revision: str = ''):
    """Explicit versions invalidate cached results from earlier analysis rules."""
    return analyze_uploaded_ecg(content, config)


# Clear all temporary evaluation data before recreating any widgets.
if st.session_state.get("cleanup_request"):
    inspect_upload.clear()
    process_upload.clear()
    clear_evaluation_state(st.session_state)

# Navigation can stop in workflow() before reaching the analysis page.
active_replay=st.session_state.get('ecg_replay')
if active_replay is not None and (st.session_state.get('route')!='Análisis'
        or st.session_state.get('work_mode')!=REPLAY_MODE):
    active_replay.pause()

# Only working data lives in session state; encrypted history is separate.
for name, initial in {"analysis": None, "source_token": None, "result_revision": 0}.items():
    if name not in st.session_state:
        st.session_state[name] = initial

st.title(":material/cardiology: IMPULSO")
st.caption("Revisión experimental de ECG · BITalino / OpenSignals")
appearance_selector()

try:
    mode, store, transport, route, eid = workflow()
except PermissionError as exc:
    st.error(str(exc))
    st.stop()

work_mode=ANALYSIS_MODE
if route == 'Análisis':
    with st.sidebar:
        st.subheader("Registro y análisis")
        if store.synthetic_only:
            st.info('Análisis deshabilitado en este entorno público restringido. No se admiten ECG reales ni generación de señales ficticias desde esta interfaz.')
            st.stop()
        source = st.segmented_control("Origen",["Subir archivo","MIT-BIH · XGBoost experimental"],default="Subir archivo",required=True,key="source")
        if source=='MIT-BIH · XGBoost experimental':
            work_mode=ANALYSIS_MODE
            record_id=st.selectbox('Registro público',list(PUBLIC_REFERENCES),format_func=reference_label,key='public_record')
            public_sha=reference_sha(record_id)
            if st.session_state.source_token!=public_sha:
                st.session_state.analysis=None
                st.session_state.pop('qrs_comparison',None)
                replay=st.session_state.pop('ecg_replay',None)
                if replay is not None:replay.stop()
                st.session_state.source_token=public_sha
            st.caption('Referencia pública · MLII · 360 Hz · mV')
            st.caption('DS1: demostración de entrenamiento, no evaluación independiente.' if record_id=='101'
                       else 'DS2 ya evaluado: resultados archivados, sin nueva inferencia.')
            st.caption('Moody y Mark · [MIT-BIH / PhysioNet](https://physionet.org/content/mitdb/1.0.0/) · '
                       '[ODC-By 1.0](https://physionet.org/content/mitdb/view-license/1.0.0/).')
            if st.button('Analizar referencia pública',key='analyze_public_reference',type='primary',width='stretch'):
                try:
                    with st.spinner('Analizando MIT-BIH y clasificando latidos…' if record_id=='101' else 'Restaurando resultados públicos archivados…'):
                        candidate,public_content=analyze_public_reference(record_id=record_id)
                        store.save_analysis(st.session_state.auth_token,eid,candidate,public_content)
                        st.session_state.analysis=candidate
                    st.session_state.result_revision+=1
                except (ValueError,TypeError,OSError,RuntimeError,PermissionError) as exc:
                    st.error(f'No se pudo analizar la referencia: {exc}')
        else:
            work_mode=st.segmented_control('Modo de trabajo',[ANALYSIS_MODE,REPLAY_MODE],
                                          default=ANALYSIS_MODE,required=True,key='work_mode')
            uploaded = st.file_uploader("OpenSignals TXT o CSV de una columna",type=["txt","csv"],
                                        max_upload_size=32,key=f"upload_{eid}",
                                        help="CSV: una amplitud por fila; confirma la frecuencia original.")
            content = uploaded.getvalue() if uploaded is not None else None
            token = hashlib.sha256(content).hexdigest() if content is not None else None
            if token != st.session_state.source_token:
                st.session_state.analysis = None
                st.session_state.pop('qrs_comparison',None)
                previous_replay=st.session_state.pop('ecg_replay',None)
                if previous_replay is not None:
                    previous_replay.stop()
                st.session_state.pop('replay_analysis_request',None)
                st.session_state.source_token = token
            info = None
            if content is not None:
                try:
                    if getattr(store,'research_only',False):
                        store.validate_source(st.session_state.auth_token,content)
                    info = inspect_upload(content)
                except (ValueError, TypeError, OSError, PermissionError) as exc:
                    st.error(f"Archivo incompatible: {exc}")
            if info is not None and content is not None and token is not None:
                st.caption(f"{info['format']} · {info['total_samples']:,} muestras · {info['unit']}")
                channels = ["auto", *info["channels"]]
                suggested = info["suggested_channel"]
                detector=DEFAULT_DETECTOR
                available=True
                if not store.synthetic_only:
                    catalog=detector_catalog()
                    current=st.session_state.analysis
                    default=current.config.detector if current is not None else DEFAULT_DETECTOR
                    detector=st.selectbox('Detector para análisis completo' if work_mode==REPLAY_MODE else 'Algoritmo QRS',METHODS,index=METHODS.index(default),key='qrs_method',
                                          format_func=lambda key:NAMES[key]+('' if catalog[key]['available'] else ' · no disponible'))
                    available=catalog[detector]['available']
                    if not available:
                        st.warning(catalog[detector]['reason'])
                    if current is not None and detector!=current.config.detector:
                        st.info('Cambio pendiente: pulsa Analizar registro completo. Las métricas visibles pertenecen al detector indicado en el resultado actual.')
                    if work_mode==REPLAY_MODE:
                        st.caption('Detector del análisis posterior; el monitor usa un detector causal provisional.')
                with st.form("analysis_form"):
                    channel = st.selectbox("Canal", channels,
                                           index=channels.index(suggested) if suggested in channels else 0,
                                           key=f"channel_{token[:12]}",
                                           help="Auto usa el sensor ECG declarado en el encabezado. CSV: única columna.")
                    fs = st.number_input("Frecuencia de muestreo (Hz)", min_value=100.0, max_value=10000.0,
                                         value=float(info["fs"] or 1000), step=100.0,
                                         disabled=info["fs"] is not None, key=f"fs_{token[:12]}",
                                         help="En TXT se respeta el encabezado; en CSV debes confirmar la frecuencia original.")
                    if info["fs"] is not None:
                        st.caption(f"Duración del archivo: {info['total_samples']/info['fs']:.2f} s")
                    notch = st.segmented_control("Notch de red", [0, 50, 60], default=60, required=True,
                                                 format_func=lambda v: "Sin notch" if v == 0 else f"{v} Hz", key="notch")
                    invert = st.checkbox("Invertir polaridad para detectar", key="invert",
                                          help="Invierte detector y visualización; el original se conserva. La polaridad ML procede únicamente del perfil de adquisición del servidor.")
                    max_bpm = st.number_input("BPM máximo del detector", min_value=40, max_value=300,
                                              value=200, step=10, key="max_bpm",
                                              disabled=work_mode==ANALYSIS_MODE and detector!='find_peaks',
                                              help="Separación mínima 60 / BPMmáx segundos: find_peaks retrospectivo o detector causal provisional. Pan-Tompkins/XQRS usan sus propios parámetros.")
                    rr_pct = st.slider("Umbral de desviación RR (%)", min_value=1, max_value=99,
                                       value=20, step=1, key="rr_pct",
                                           help="Desviación relativa respecto de la media global del registro completo.")
                    submit = st.form_submit_button("Cargar para reproducción" if work_mode==REPLAY_MODE else "Analizar registro completo", icon=":material/play_arrow:",
                                                   type="primary", width="stretch",disabled=work_mode==ANALYSIS_MODE and not available)
                if submit and work_mode==REPLAY_MODE:
                    try:
                        replay_config=ReplayConfig(fs_csv=fs,channel=channel,mains_hz=notch,invert=invert,
                                                   max_bpm=max_bpm,source_kind='uploaded')
                        prepare_replay(st.session_state,content,replay_config,eid)
                    except (ValueError,TypeError,OSError) as exc:
                        st.error(f'No se pudo preparar la reproducción: {exc}')
                request=st.session_state.pop('replay_analysis_request',None)
                replay=st.session_state.get('ecg_replay')
                requested_full=(request is not None and replay is not None and request==(eid,token)
                                and replay.evaluation_id==eid and replay.state=='finalizado')
                if (submit and work_mode==ANALYSIS_MODE) or requested_full:
                    st.session_state.analysis = None
                    st.session_state.pop('qrs_comparison',None)
                    try:
                        config = AnalysisConfig(fs_csv=fs, channel=channel,
                                                mains_hz=notch, invert=invert, max_bpm=max_bpm, rr_deviation=rr_pct/100,
                                                source_kind='uploaded',detector=detector)
                        if requested_full:
                            # Use the replay's frozen acquisition settings, not unapplied form changes.
                            rc=replay.config
                            config=AnalysisConfig(fs_csv=rc.fs_csv,channel=rc.channel,mains_hz=rc.mains_hz,
                                                  invert=rc.invert,max_bpm=rc.max_bpm,rr_deviation=rr_pct/100,
                                                  source_kind=rc.source_kind,detector=detector)
                        access=(store.processing_access(st.session_state.auth_token)
                                if getattr(store,'research_only',False) else nullcontext())
                        with access,st.spinner("Procesando el registro completo…"):
                            candidate = process_upload(content, config, quality_version=QUALITY_VERSION,
                                                       analysis_version=ANALYSIS_VERSION,research_settings_revision=research_revision())
                            store.save_analysis(st.session_state.auth_token, eid, candidate, content)
                            st.session_state.analysis = candidate
                        st.session_state.result_revision += 1
                    except (ValueError, TypeError, OSError, OverflowError, PermissionError) as exc:
                        st.error(f"No se pudo analizar el registro completo: {exc}")
        with st.expander('Detalles técnicos',expanded=False):
            st.caption('TXT OpenSignals o CSV de una columna, con frecuencia y unidades originales. Límites: 32 MiB y 2 000 000 de muestras; no se recortan archivos excedidos.')
            st.caption('El análisis usa el registro completo. El zoom solo cambia la visualización; los parámetros se aplican al pulsar Analizar.')
            st.caption('Detección: find_peaks usa 0,5–40 Hz; XQRS/Pan-Tompkins procesan el original. Visualización: rama independiente de 0,05 Hz a un corte limitado por adquisición/fs. Reproducción: rama Bessel causal con estado.')

if route=='Análisis' and work_mode==REPLAY_MODE:
    replay_monitor()
    st.stop()

result = st.session_state.analysis
if result is None:
    with st.container(border=True):
        st.subheader("Importar ECG")
        st.write("Seleccione un archivo OpenSignals o una referencia pública en la barra lateral para continuar.")
else:
    meta = result.acquisition
    full = meta.get('analysis_scope')=='full_record'
    public=result.config.source_kind=='public_reference'
    if public:
        st.subheader(reference_title(meta))
        st.caption(reference_context(meta,result.classification_info))
    st.subheader("Resumen del registro completo" if full else "Resumen histórico del segmento guardado")
    st.caption(f"{meta.get('device') or 'Dispositivo no documentado'} · canal {meta['channel'] or 'único'} · "
               f"{result.fs:g} Hz · {meta['duration_s']:.2f} s · {meta['samples']:,} muestras · {meta['unit']}")
    with st.expander('Información técnica y alcance',expanded=False):
        st.caption(f"Versión de análisis: {getattr(result,'analysis_version','legacy_unversioned')} · ID: {getattr(result,'analysis_id',None) or 'histórico sin identificador'}")
        st.caption(f"{meta['source']} · canal {meta['channel'] or 'único'} · {result.fs:g} Hz · "
                   f"{meta['unit']} · archivo {meta['file_duration_s']:.2f} s · "
                   f"analizado {meta['start_s']:.2f}–{meta['start_s']+meta['duration_s']:.2f} s ({meta['samples']:,} muestras)")
        st.caption(f"Dispositivo: {meta.get('device','no acreditado')} · ADC: {meta.get('adc_bits') or 'no acreditado'} · banda de adquisición: {meta.get('analog_band_hz') or 'no acreditada'}")
        st.caption(f"Detección: {result.detection_elapsed_s:.4f} s · procesamiento: {result.processing_elapsed_s:.4f} s")
        for warning in dict.fromkeys(result.warnings):st.caption(warning)
    with st.container(horizontal=True, gap="medium"):
        st.metric("FC estimada · BPM", f"{result.metrics['bpm']:.1f}" if result.metrics['bpm'] is not None else "—",
                  border=True, width="stretch", help="60 000 / media RR en ms, usando picos automáticos no verificados.")
        st.metric("QRS detectados", result.metrics["n_peaks"], border=True, width="stretch")
        st.metric("RR medio · ms", f"{result.metrics['mean_rr_ms']:.1f}" if result.metrics['mean_rr_ms'] is not None else "—",
                  border=True, width="stretch")
        st.metric("SD de RR · ms", f"{result.metrics['sdnn_rr_ms']:.1f}" if result.metrics['sdnn_rr_ms'] is not None else "—",
                  border=True, width="stretch", help="SDNN del pipeline (ddof=0), sin depurar artefactos ni confirmar latidos sinusales.")
    fixture=(getattr(result,'classification_info',None) or {}).get('adaptation',{}).get('source_origin')=='synthetic_fixture'
    show_analysis_notices(result.warnings,unit=meta['unit'],synthetic=result.config.source_kind=='synthetic' or fixture,
                          classification_available=bool((result.classification_info or {}).get('available')),public_reference=public)
    page = st.segmented_control("Explorar resultados", ["Señal ECG", "Intervalos RR", "Clasificación y ritmo"],
                                default="Señal ECG", required=True, key="section")
    if page == "Señal ECG":
        show_quality(getattr(result,'quality',None),key='quality_record',show_alert=False)
        origin, end = meta["start_s"], meta["start_s"]+meta["duration_s"]
        st.subheader('Vista global · registro completo' if full else 'Vista del segmento histórico analizado')
        st.plotly_chart(ecg_figure(result,origin,end,overview=True),width='stretch',key='ecg_global',
                        config={'scrollZoom':True,'displaylogo':False},
                        alt='Todo el registro ECG analizado y sus picos R detectados.')
        with st.container(border=True):
            st.subheader("Detalle del ECG")
            window=detail_window(result,key='detail_'+result.analysis_id,viewport_key=f"viewport_{st.session_state.result_revision}")
            if window[1] > window[0]:
                st.plotly_chart(ecg_figure(result, *window), width="stretch", key="ecg_chart",
                                config={"scrollZoom": True, "displaylogo": False},
                                alt="ECG original, filtrado y picos R automáticos en el tramo visible.")
            else:
                st.info("Amplía la ventana visible para mostrar una porción de la señal.")
            with st.expander('Información técnica y alcance · Visualización',expanded=False):
                st.caption('Vista global: capas N y candidatos QRS ocultas por defecto para evitar saturación; disponibles en la leyenda.')
                st.caption('Arrastre para desplazarse; rueda o lupa para ampliar y doble clic para restablecer. La leyenda permite ocultar curvas. La reducción min/máx solo afecta al dibujo.')
                st.caption('El filtrado retira la componente continua; original y filtrado pueden mostrar distintas líneas de base. Los marcadores son candidatos R automáticos.')
                st.caption('El zoom no cambia las métricas ni el PDF. Los registros históricos por segmento conservan su alcance original.')
        if not store.synthetic_only:
            with st.expander('Comparación QRS · herramientas técnicas',expanded=False):
                st.caption('Se procesa el mismo registro completo con los demás métodos solo al pulsar el botón. El detector principal y su PDF no cambian.')
                if st.button('Comparar detectores',key='qrs_compare'):
                    with st.spinner('Comparando detectores sobre el registro completo…'):
                        st.session_state.qrs_comparison=compare_result(result)
                comparison=st.session_state.get('qrs_comparison')
                if (comparison and comparison['source_sha256']==result.source_sha256
                        and comparison.get('analysis_id')==getattr(result,'analysis_id',None)):
                    for method,error in comparison['errors'].items():
                        st.warning(f'{NAMES[method]}: {error}')
                    invalid_quality=result.quality is not None and result.quality.summary['window_counts']['invalid']>0
                    st.dataframe([dict(detector=run.info['name'],picos=len(run.peaks),bpm=run.features['bpm'] if len(run.peaks)>1 and not invalid_quality else None,
                                       tiempo_deteccion_s=run.elapsed_s) for run in comparison['runs'].values()],hide_index=True)
                    if window[1]>window[0]:
                        st.plotly_chart(comparison_figure(result,comparison,*window),width='stretch',key='qrs_comparison_chart',
                                        alt='Picos de los detectores sobre el mismo fragmento visual; métricas sobre el registro completo.')
                    st.dataframe(positional_agreement(comparison['runs'],result.fs),hide_index=True)
                    st.caption('Emparejamiento uno a uno, tolerancia ±50 ms. Son coincidencias y discrepancias entre algoritmos, no TP/FP/FN, sensibilidad ni VPP. El desfase se informa solo entre pares asociados. Marcas superpuestas indican coincidencia.')
    elif page == "Intervalos RR":
        st.subheader("Caracterización temporal y estadística")
        st.caption(f"{result.metrics['n_rr']} intervalos entre detecciones consecutivas · RR sin depurar; no HRV clínica.")
        if result.metrics["n_rr"]:
            with st.container(horizontal=True):
                st.metric('Intervalos RR',result.metrics['n_rr'],border=True,width='stretch')
                st.metric('Fuera del umbral RR',int((result.rr_table.regla_rr=='Fuera del umbral RR').sum()),
                          border=True,width='stretch',help='Regla temporal preliminar; no identifica arritmias.')
            st.plotly_chart(rr_figure(result), width="stretch", key="rr_chart",
                            config={"displaylogo": False}, alt="Intervalos RR y límites de desviación respecto de su media global.")
            with st.expander('Tabla de intervalos RR',expanded=False):
                st.dataframe(result.rr_table, hide_index=True, width="stretch")
        else:
            st.info("Se necesitan al menos dos picos para calcular un intervalo RR.")
        with st.expander('Regla RR · resultado preliminar',expanded=False):
            if result.metrics['n_rr']:
                outside=int((result.rr_table.regla_rr=='Fuera del umbral RR').sum())
                st.write(f"{outside} intervalos fuera del umbral · {result.summary['anomalo_pct']:.1f}%.")
            st.caption('Regla por intervalos; no identifica arritmias ni clases AAMI.')
        with st.expander('Metodología',expanded=False):
            st.caption('RRᵢ = 1000 (Rᵢ₊₁ − Rᵢ) / fs. FC = 60 000 / media RR en ms. SD poblacional, ddof=0; sin depuración de artefactos ni confirmación de intervalos NN.')
    elif page == "Clasificación y ritmo":
        st.subheader("Clasificación XGBoost · N/S/V/F")
        show_classification(getattr(result,'classification_info',None),key='analysis_ml_'+result.analysis_id,
                            result=result,show_notice=False)
        with st.expander('Metodología',expanded=False):
            st.write(f"Regla RR: |RR − media global| / media global > {result.config.rr_deviation:.0%}. Intervalos evaluables: {result.metrics['n_rr']}.")
            st.caption('N/S/V/F son categorías predichas experimentales, no diagnósticos. Las secuencias candidatas usan etiquetas y calidad por latido; nunca la irregularidad RR por sí sola.')

st.divider()
st.caption("IMPULSO · Prototipo experimental. No sustituye el triaje ni el ECG diagnóstico de 12 derivaciones.")
