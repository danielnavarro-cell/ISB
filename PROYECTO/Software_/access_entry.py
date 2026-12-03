"""Separate public synthetic demonstration and protected professional entry."""
import streamlit as st
from report_qr import app_link, qr_png, is_lan_link
from public_demo import clear_demo_state, show_demo


def show_app_qr(config=None,*,key='app_entry_qr'):
    if config is None:
        try:
            config=dict(st.secrets.get('impulso',{}))
        except FileNotFoundError:
            config={}
    try:
        url=app_link(config.get('public_url'))
    except ValueError as exc:
        st.info(str(exc))
        return
    png=qr_png(url)
    st.image(png,width=240,caption='Escanea para abrir IMPULSO en tu celular',alt='Código QR de la URL pública de IMPULSO; no incluye datos personales.')
    st.download_button('Descargar QR',png,file_name='IMPULSO_acceso_QR.png',mime='image/png',
                       key=key+'_download',on_click='ignore')
    st.text(url)
    st.link_button('Abrir IMPULSO',url)
    if is_lan_link(url):
        st.caption('Acceso de prueba en red local: celular y PC deben tener conexión entre sí. No es una publicación en Internet.')
        if url.startswith('http://'):
            st.caption('HTTP no cifra credenciales ni datos: usar solo identidades y ECG ficticios en una red privada de pruebas autorizada.')
    else:
        st.caption('URL configurada de la aplicación. Debe estar publicada y accesible; generar el QR no crea ni verifica el alojamiento.')
    st.caption('El QR abre la entrada de IMPULSO. No contiene un reporte, UUID, datos ECG ni permisos de historial.')


def _choose_professional():
    clear_demo_state(st.session_state)
    st.session_state.access_journey='professional'


def choose_particular():
    st.session_state.access_journey='particular'


def _home():
    clear_demo_state(st.session_state)
    st.session_state.pop('access_journey',None)


def entry_gate(config):
    """A report link or authenticated identity always takes the protected path."""
    if st.session_state.get('auth_token') or st.user.get('is_logged_in',False) or st.query_params.get('report'):
        clear_demo_state(st.session_state)
        return
    if st.session_state.get('access_journey')=='professional':
        clear_demo_state(st.session_state)
        st.button('Volver al inicio',key='entry_home',on_click=_home)
        return
    if st.session_state.get('access_journey')=='particular':
        with st.container(horizontal=True):
            st.button('Volver al inicio',key='public_demo_home',on_click=_home)
            st.button('Acceso profesional',key='public_demo_professional',on_click=_choose_professional)
        show_demo()
        st.stop()
    st.subheader('Abre IMPULSO y elige tu recorrido')
    st.write('Demostración: ECG sintético o referencias públicas, sin registro personal. Profesional: autenticación e historial autorizado.')
    with st.container(horizontal=True):
        st.button('Acceso particular · demostración',key='enter_particular',on_click=choose_particular,type='primary')
        st.button('Acceso profesional',key='enter_professional',on_click=_choose_professional)
    with st.expander('QR para abrir IMPULSO desde otro dispositivo'):
        show_app_qr(config)
    st.stop()
