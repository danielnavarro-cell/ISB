"""Read-only technical quality warnings; no clinical alert or RF activation."""
from dataclasses import asdict
import streamlit as st


# Only these known, static methodological statements are condensed. Unknown or
# acquisition-dependent messages always remain actionable warnings on screen.
_TECHNICAL_NOTICES = frozenset({
    'El detector procesa el original con su filtrado interno; BPM máximo no se aplica a este método.',
    'Visualización experimental; no valida amplitudes, ST ni límites clínicos QRS.',
    'Los picos son detecciones automaticas sin verificacion manual; la regla RR no confirma arritmias.',
    'Umbral global y picos positivos: sensible a ondas T, artefactos y cambios de amplitud.',
    'Variante py-ecg-detectors, no réplica exacta de 1985; sin prueba explícita de pendiente de T.',
    'La localización existente en ECG original puede elegir un artefacto o deflexión distinta de R.',
    'Configuración existente de WFDB con inspección de T desactivada; requiere revisión ante artefactos o morfología atípica.',
    'El filtro 0.5–40 Hz/notch solo se usa para dibujar. El detector procesa el original con su filtrado interno; BPM máximo no se aplica a este método.',
    'SDNN calculada sobre RR sin depuracion de artefactos; no equivale a HRV clinica.',
    'Filtrado de fase cero fuera de línea; no es monitorizacion continua.',
    'Apoyo experimental a revision; no sustituye triaje ni ECG diagnostico de 12 derivaciones.',
})
_CSV_NOTICE = 'CSV: frecuencia introducida manualmente; RR y FC son nominales bajo esa configuración. Las unidades originales no implican calibración en mV.'


def show_analysis_notices(cautions, *, unit, synthetic=False):
    """Compact safety context; never discard unrecognized/actionable notices.

    Callers retain the complete original cautions in their analysis expander.
    No report, metric, validity decision or stored warning is changed here.
    """
    unique=list(dict.fromkeys(cautions))
    context=['Candidatos R no verificados; uso experimental.']
    if synthetic:context.insert(0,'Datos sintéticos; no corresponden a un paciente.')
    if unit=='ADC':context.insert(0,'Señal ADC sin calibración en mV.')
    elif unit not in ('mV','V','µV','uV'):
        context.insert(0,'Amplitud sin calibración física acreditada.')
    if _CSV_NOTICE in unique:context.append('CSV: fs manual; RR y FC nominales.')
    st.warning(' '.join(context))
    for caution in unique:
        if caution not in _TECHNICAL_NOTICES and caution!=_CSV_NOTICE:
            st.warning(caution)


def show_quality(report, *, key, show_alert=True):
    if report is None:
        st.caption('Calidad técnica no evaluada en este resultado histórico.')
        return
    summary=report.summary
    affected=summary['window_counts']['compromised']+summary['window_counts']['invalid']
    if affected and show_alert:
        st.warning(f'Calidad técnica: {affected} ventana(s) con indicadores de revisión. '
                   'Revise los intervalos sombreados y sus candidatos R.')
    if not report.windows and report.pending_samples:
        st.caption('Calidad pendiente · Aún no hay una ventana completa.')
    coverage=[]
    if not report.metadata.get('adc_saturation_assessed') and report.unit=='ADC':
        coverage.append('Saturación no evaluada: falta rango/resolución ADC aplicable.')
    if not report.metadata.get('continuity_assessed'):
        coverage.append('Continuidad no evaluada: no hay contador acreditado; no se infieren pérdidas del ECG.')
    else:
        coverage.append('Contador disponible para las ventanas cerradas; los ciclos completos omitidos de un contador modular pueden ser indetectables.')
    if report.metadata.get('note'):coverage.append(report.metadata['note'])
    panel=st.expander('Detalles técnicos · Calidad de señal',expanded=False,key=key,on_change='rerun')
    if panel.open:
        with panel:
            st.caption(f"Ventanas de {report.config.window_s:g} s: {len(report.windows)} evaluadas, "
                       f"{affected} con indicadores, {sum(not w.complete for w in report.windows)} incompletas; "
                       f"{report.pending_samples/report.fs:.2f} s pendientes de cierre.")
            st.caption(' '.join(coverage))
            rows=[dict(inicio_muestra=w.start_sample,fin_exclusivo_muestra=w.end_sample,
                       inicio_s=w.start_time_s,fin_s=w.end_time_s,completa=w.complete,estado=w.status,
                       indicadores=', '.join(w.flags) or 'Sin indicadores',motivos=' '.join(w.reasons)) for w in report.windows]
            if rows:
                st.dataframe(rows,hide_index=True,width='stretch',alt='Calidad técnica de ventanas observadas, con índices originales y motivos.')
            else:
                st.info('Todavía no hay ventanas cerradas; la parte pendiente no se considera fiable por defecto.')
            st.caption('Umbrales experimentales. Sin indicadores no acredita normalidad clínica; no se corrigen ni descartan picos automáticamente.')
            st.json(asdict(report.config),expanded=False)
