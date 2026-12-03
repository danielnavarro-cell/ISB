"""Authenticated evaluation screens and finalization dialog (presentation only)."""
import hashlib
import streamlit as st
from uuid import UUID
from mail_service import MailService, MAIL_ERROR_MESSAGES,mail_error_code,is_fictitious_mail_report,email_enabled
from workflow_runtime import runtime, clear_evaluation_state, public_demo_only
from evaluation_store import validate_person, CONSENT_TEXT
from private_pdf_download import private_pdf_download
from access_entry import entry_gate, show_app_qr
from p4_charts import snapshot_figure
from quality_ui import show_analysis_notices
from app_features import healthypi_enabled
from classification_presentation import reference_title,reference_context


def move(route):
    st.session_state.route = route


def request_cleanup():
    controller=st.session_state.get('_hp5_controller')
    if controller is not None:controller.stop()
    st.session_state.cleanup_request = True
    st.rerun()


@st.dialog("Finalizar evaluación", width="medium", dismissible=False)
def finish_dialog(store, transport, eid):
    token = st.session_state.auth_token
    try:
        record = store.get(token,eid)
        pdf = store.ensure_pdf(token,eid)
    except (PermissionError,ValueError) as exc:
        st.error(str(exc))
        if st.button("Volver a resultados",key="finish_back_error"):
            st.session_state.pop("finish_open",None)
            st.rerun()
        return
    if st.session_state.get('_finish_export_eid')!=eid:
        for field in ('mail_phase','mail_recipient','mail_code','demo_mailbox','qr_requested'):
            st.session_state.pop(field,None)
        st.session_state['_finish_export_eid']=eid
    st.subheader("Informe listo para exportar")
    if record.get('report',{}).get('source_kind')=='public_reference':
        st.caption(reference_title(record['report']['acquisition'])+' · no es el ECG de la ficha administrativa.')
    else:st.caption(f"{record['person']['first_name']} {record['person']['last_name']} · {record['person']['age']} años")
    acquisition=record.get('report',{}).get('acquisition',{})
    st.caption(f"{acquisition.get('duration_s',0):.1f} s · {acquisition.get('samples',0):,} muestras · "
               f"{acquisition.get('unit','unidad no registrada')}")
    private_pdf_download("Descargar PDF",pdf,f"IMPULSO_{eid}.pdf",key="finish_download")
    if not email_enabled():
        with st.container(horizontal=True):
            if st.button('Consultar historial',icon=':material/history:',key='finish_history',on_click=move,args=('Historial',)):
                st.session_state.pop('finish_open',None)
                st.rerun()
            if st.button('QR para abrir IMPULSO',icon=':material/qr_code:',key='finish_qr'):
                st.session_state.qr_requested=eid
        if st.session_state.get('qr_requested')==eid:show_app_qr(key='finish_qr_'+eid)
        with st.container(horizontal=True):
            if st.button('Finalizar y volver al inicio',type='primary',key='finish_no'):
                try:
                    store.finalize(token,eid)
                    request_cleanup()
                except (ValueError,PermissionError) as exc:st.error(str(exc))
            if st.button('Volver a resultados',key='finish_back'):
                st.session_state.pop('finish_open',None)
                st.rerun()
        return
    configuration_error=getattr(transport,'configuration_error',None)
    test_blocked=getattr(transport,'fictitious_only',False) and not is_fictitious_mail_report(record)
    if configuration_error:
        st.info(configuration_error)
    elif transport.simulated:
        st.caption('Correo simulado: no se enviarán mensajes reales.')
    elif getattr(transport,'fictitious_only',False):
        st.info('SMTP real en prueba controlada: solo evaluación ficticia integrada y destinatarios autorizados.')
    if test_blocked:
        st.warning('Este registro no es la evaluación ficticia integrada. En Inicio puedes crear la prueba de correo; conserva este PDF o finaliza sin enviarlo.')
    with st.container(horizontal=True):
        if st.button("Enviar al correo",icon=':material/mail:',key="finish_yes",disabled=bool(configuration_error) or test_blocked):
            st.session_state.mail_phase = True
        if st.button("QR para abrir IMPULSO",icon=':material/qr_code:',key="finish_qr"):
            st.session_state.qr_requested = eid
    with st.container(horizontal=True):
        if st.button("Finalizar sin exportar",key="finish_no"):
            try:
                store.finalize(token,eid)
                request_cleanup()
            except (ValueError,PermissionError) as exc:
                st.error(str(exc))
        if st.button("Volver a resultados",key="finish_back"):
            st.session_state.pop("mail_phase",None)
            st.session_state.pop("finish_open",None)
            st.rerun()
        if st.button('Consultar historial',icon=':material/history:',key='finish_history',on_click=move,args=('Historial',)):
            st.session_state.pop('mail_phase',None)
            st.session_state.pop('finish_open',None)
            st.rerun()
    if st.session_state.get('qr_requested')==eid:
        show_app_qr(key='finish_qr_'+eid)
    if configuration_error or test_blocked or not st.session_state.get("mail_phase"):
        return
    service = MailService(store,transport)
    if transport.simulated:
        st.caption("Verificación de prueba; el código se muestra en el buzón simulado.")
    elif st.button('Comprobar conexión SMTP',key='mail_check_connection'):
        try:
            with st.spinner('Comprobando TLS y autenticación SMTP…'):
                transport.check_connection()
            st.success('Conexión TLS y autenticación SMTP correctas. No se ha enviado ningún mensaje.')
        except Exception as exc:
            st.error(MAIL_ERROR_MESSAGES[mail_error_code(exc)])
    recipient = st.text_input("Destinatario del PDF",value=record['person'].get('email',''),key="mail_recipient")
    if st.button("Solicitar código de verificación",key="mail_request_code"):
        try:
            with st.spinner('Solicitando código de verificación…'):
                code = service.request_verification(token,eid,recipient)
            st.session_state.demo_mailbox = (recipient.strip(),code)
            st.success("Verificación SIMULADA: consulta el código de prueba mostrado abajo; no hubo envío real." if transport.simulated else
                       "Solicitud de verificación aceptada por el servidor SMTP. El mensaje no contiene el reporte ECG; entrega no confirmada.")
        except (ValueError,PermissionError) as exc:
            st.error(str(exc))
    simulated = st.session_state.get("demo_mailbox")
    if transport.simulated and simulated and simulated[0]==recipient.strip() and simulated[1]:
        st.code(f"Buzón simulado · código: {simulated[1]}")
    code = st.text_input("Código de verificación",key="mail_code",max_chars=6)
    if st.button("Validar código",key="mail_verify"):
        try:
            service.verify(token,eid,recipient,code)
        except (ValueError,PermissionError) as exc:
            st.error(str(exc))
    if recipient.strip():
        try:
            verification=service.verification_status(token,eid,recipient)
            if verification=='verificado':
                st.success('Destinatario verificado para esta evaluación. Validez: hasta 10 minutos desde la solicitud del código.')
            elif verification=='pendiente':st.info('Código pendiente de validación. Revisa tu correo y spam.')
            elif verification=='caducado':st.warning('Código vencido. Solicita uno nuevo para continuar.')
            elif verification=='bloqueado':st.warning('Se agotaron los cinco intentos. Solicita un código nuevo.')
        except (ValueError,PermissionError) as exc:
            st.error(str(exc))
    st.write(f"Destinatario que recibiría el PDF: **{recipient}**")
    confirm_key = "mail_confirm_"+hashlib.sha256((eid+recipient).encode()).hexdigest()[:16]
    confirmed = st.checkbox("Confirmo este destinatario y autorizo enviarle el PDF de esta evaluación.",key=confirm_key)
    status = store.get(token,eid)['mail_status']
    if status=='fallido':
        st.warning("Envío fallido. Tus resultados se conservan. Si hubo un corte de conexión, la aceptación puede ser incierta; reintentar podría duplicar el correo.")
        code=store.get(token,eid).get('delivery',{}).get('error_code','provider_failed')
        st.caption(MAIL_ERROR_MESSAGES.get(code,MAIL_ERROR_MESSAGES['provider_failed']))
    if st.button("Reintentar envío confirmado" if status=='fallido' else "Confirmar y enviar PDF",
                 key="mail_send",disabled=status in ('aceptado','pendiente'),type="primary"):
        try:
            with st.status("Envío pendiente de aceptación…",expanded=True) as progress:
                status = service.send_pdf(token,eid,recipient,confirmed)
                progress.update(label=f"Estado: {status}",state="complete" if status=='aceptado' else "error")
                if status=='fallido':
                    code=store.get(token,eid).get('delivery',{}).get('error_code','provider_failed')
                    st.error(MAIL_ERROR_MESSAGES.get(code,MAIL_ERROR_MESSAGES['provider_failed']))
        except (ValueError,PermissionError) as exc:
            st.error(str(exc))
    if status=='aceptado':
        delivery = store.get(token,eid).get('delivery',{})
        st.caption(f"Destinatario del envío aceptado: {delivery.get('recipient','')}")
        st.success("Aceptado por el proveedor simulado. No hubo envío real." if transport.simulated else
                   "Aceptado por el proveedor. No se ha confirmado su entrega en la bandeja de entrada.")
        if st.button("Finalizar y volver al inicio",key="finish_accepted"):
            store.finalize(token,eid)
            request_cleanup()
    elif status=='pendiente':
        st.info("Envío pendiente. No se repetirá automáticamente. Si el proceso se interrumpió, revisa el estado con el administrador.")
    elif status=='fallido':
        st.caption("Puedes reintentar explícitamente, descargar el PDF o finalizar sin enviar.")


def stored_results(record):
    report = record.get('report')
    if not report:
        st.info("Evaluación registrada; todavía no contiene un análisis.")
        return
    public=report.get('source_kind')=='public_reference'
    if public:
        st.subheader(reference_title(report['acquisition']))
        st.caption(reference_context(report['acquisition'],report.get('classification')))
    else:st.write(f"{record['person']['first_name']} {record['person']['last_name']} · {record['person']['age']} años")
    with st.container(horizontal=True,gap='medium'):
        for key,label in [('bpm','FC estimada · BPM'),('n_peaks','QRS detectados'),('mean_rr_ms','RR medio · ms'),('sdnn_rr_ms','SD de RR · ms')]:
            value=report['metrics'].get(key)
            st.metric(label,'—' if value is None else (str(value) if key=='n_peaks' else f'{value:.1f}'),border=True,width='stretch')
    info=report.get('detector_info') or {}
    unit = report['acquisition']['unit']
    scope = report.get('analysis_scope','segment')
    fixture=(report.get('classification') or {}).get('adaptation',{}).get('source_origin')=='synthetic_fixture'
    show_analysis_notices(report.get('cautions',[]),unit=unit,
                          synthetic=bool(record.get('synthetic')) or report.get('source_kind')=='synthetic' or fixture,
                          classification_available=bool((report.get('classification') or {}).get('available')),public_reference=public)
    st.caption(f"{report.get('detector','Método no registrado')} · {unit} · "
               +('Registro completo' if scope=='full_record' else 'Segmento histórico'))
    with st.expander('Información técnica y alcance',expanded=False):
        if public:st.caption(f"Ficha administrativa vinculada: {record['person']['first_name']} {record['person']['last_name']}; no es la fuente del ECG público.")
        st.json(report['metrics'])
        if report.get('quality_summary'):st.json(report['quality_summary'],expanded=False)
        st.caption(f"Detector guardado: {report.get('detector','histórico sin método declarado')} · "
                   f"versión: {info.get('version','no registrada')} · "
                   f"análisis: {report.get('analysis_version','histórico sin versión explícita')} · "
                   f"ID: {report.get('analysis_id') or 'no registrado'}")
        st.caption('Métricas del registro completo' if scope=='full_record' else 'Evaluación histórica de un segmento; no se recalculó ni convirtió a registro completo.')
        for caution in dict.fromkeys(report.get('cautions',[])):st.caption(caution)
    if record.get('overview'):
        st.plotly_chart(snapshot_figure(record['overview'],unit,overview=True),width='stretch',key='stored_overview',
                        alt='Vista global del registro analizado, con candidatos R.')
    st.plotly_chart(snapshot_figure(record['plot'],unit),width='stretch',key='stored_detail',
                    alt='Detalle ECG conservado con candidatos R sin verificación manual.')
    from classification_ui import show_classification
    from p4_pipeline import matches_stored_analysis
    current=st.session_state.get('analysis')
    current=current if current is not None and matches_stored_analysis(current,report) else None
    show_classification(report.get('classification'),key='stored_ml_'+str(report.get('analysis_id') or record['evaluation_id']),
                        result=current,stored_plot=record.get('overview') or record.get('plot'),unit=unit,show_notice=False)
    st.caption('Regla RR preliminar; no confirma arritmias.')


def workflow():
    """Returns the analysis route context, or stops after rendering other screens."""
    try:
        config = dict(st.secrets.get('impulso',{}))
    except FileNotFoundError:
        config = {}
    entry_gate(config)
    demo_only=public_demo_only(config)
    if demo_only and not config.get('professional_emails'):
        st.info('Acceso profesional pendiente: configura OIDC y professional_emails en el servidor.')
        st.stop()
    try:
        mode,store,transport = runtime(config,user_claims=lambda: dict(st.user))
    except (ValueError,OSError) as exc:
        st.error(f"Configuración del servidor no disponible: {exc}")
        st.stop()
    if demo_only and mode!='oidc':
        st.info('El acceso profesional de la publicación requiere mode="oidc" y un proveedor de identidad configurado.')
        st.stop()
    if mode=='demo':
        st.caption("Sesión profesional local")
    else:
        if not st.user.get('is_logged_in',False):
            if st.session_state.get('auth_token'):
                store.logout(st.session_state.auth_token)
                clear_evaluation_state(st.session_state)
                st.session_state.pop('auth_token',None)
            try:
                auth_configured=bool(st.secrets.get('auth',{}).get('client_id'))
            except FileNotFoundError:
                auth_configured=False
            if not auth_configured:
                st.info('Acceso profesional pendiente: configura [auth] con tu proveedor OIDC en Secrets.')
                st.stop()
            st.write("Acceda con su identidad profesional autorizada.")
            if st.button("Identificarse",key="oidc_login"):
                st.login()
            st.stop()
        issuer = st.user.get('iss',config.get('issuer',''))
        subject = st.user.get('sub','')
        if demo_only:
            allowed={str(x).strip().lower() for x in config.get('professional_emails',[])}
            if st.user.get('email_verified') is not True or str(st.user.get('email','')).lower() not in allowed:
                st.error('Esta identidad no está autorizada para el acceso profesional de este entorno público.')
                if st.button('Salir de la cuenta',key='oidc_denied_logout'):
                    st.logout()
                st.stop()
        fingerprint = hashlib.sha256((str(issuer)+'\0'+str(subject)).encode()).hexdigest()
        if st.session_state.get('oidc_identity')!=fingerprint:
            if st.session_state.get('auth_token'):
                store.logout(st.session_state.auth_token)
            clear_evaluation_state(st.session_state)
            st.session_state.auth_token = store.oidc_session(issuer,subject,'Operador de demostración' if demo_only else st.user.get('name','Operador'))
            st.session_state.oidc_identity = fingerprint
    if not st.session_state.get('auth_token'):
        st.subheader("Acceso del operador")
        with st.form('operator_login',width=540):
            login = st.text_input("Usuario local",key="login_name")
            password = st.text_input("Contraseña",type="password",key="login_password")
            submitted = st.form_submit_button("Acceder",key="login_submit",type='primary',width='stretch')
        if submitted:
            try:
                st.session_state.auth_token = store.login(login,password)
                request_cleanup()
            except PermissionError as exc:
                st.error(str(exc))
        st.stop()
    token = st.session_state.auth_token
    try:
        identity = store.identity(token)
    except PermissionError as exc:
        st.error(str(exc))
        if st.button("Volver al acceso",key="reauth"):
            clear_evaluation_state(st.session_state)
            st.session_state.pop('auth_token',None)
            st.rerun()
        st.stop()
    if 'route' not in st.session_state:
        st.session_state.route = 'Inicio'
    if st.session_state.get('next_route'):
        st.session_state.route = st.session_state.pop('next_route')
    with st.sidebar:
        st.subheader("IMPULSO")
        st.caption(f"Operador: {identity['display'] if not demo_only else 'Operador autorizado'} · {identity['role']}")
        if st.button("Cerrar sesión",key="logout"):
            controller=st.session_state.get('_hp5_controller')
            if controller is not None:controller.stop()
            store.logout(token)
            clear_evaluation_state(st.session_state)
            st.session_state.pop('auth_token',None)
            if mode=='oidc':
                st.logout()
            st.rerun()
    requested = st.query_params.get('report')
    if requested:
        st.subheader('Reporte protegido de IMPULSO')
        try:
            linked_id = str(UUID(str(requested)))
            linked = store.get(token,linked_id)
            if not linked['has_pdf']:
                st.info('El PDF todavía no está disponible. Se prepara al pulsar Finalizar evaluación.')
            else:
                st.caption(f"Evaluación {linked_id}")
                private_pdf_download('Descargar PDF',store.ensure_pdf(token,linked_id),f'IMPULSO_{linked_id}.pdf',key='linked_pdf')
        except (PermissionError,ValueError):
            st.error('Reporte no disponible para esta identidad.')
        if st.button('Volver a la aplicación',key='close_linked_report'):
            del st.query_params['report']
            st.rerun()
        st.stop()
    research_only=getattr(store,'research_only',False)
    if research_only:
        st.info('INVESTIGACIÓN WEB · Solo identidades ficticias y ECG anonimizados. '
                'Historial temporal cifrado (máximo 24 h; puede perderse al reiniciar). '
                'Descargue el PDF. Sin USB ni correo.')
    routes=['Inicio','Registro','Análisis','Resultados','Historial']
    if not demo_only and healthypi_enabled(config):routes.append('HealthyPi 5')
    if st.session_state.get('route') not in routes:
        st.session_state.route='Inicio'
    route = st.segmented_control("Navegación",routes,
                                 key='route',required=True)
    if route!='HealthyPi 5':
        controller=st.session_state.get('_hp5_controller')
        if controller is not None:controller.stop()
    else:
        from healthypi_view_ui import render_view
        render_view()
        st.stop()
    if route not in ('Resultados','Historial'):
        st.session_state.pop('finish_open',None)
    eid = st.session_state.get('evaluation_id')
    if route=='Inicio':
        st.subheader("Evaluaciones ECG")
        st.caption('Cree una evaluación ficticia para importar un ECG anonimizado.' if research_only
                   else "Registre a la persona evaluada para importar su ECG.")
        if eid:
            st.caption(f"Evaluación activa: {eid}. Finalízala antes de registrar otra persona.")
            st.button("Continuar evaluación",on_click=move,args=('Resultados' if st.session_state.get('analysis') else 'Análisis',),key='continue')
        else:
            st.button("Nueva evaluación",type='primary',on_click=move,args=('Registro',),key='new',
                      disabled=store.synthetic_only,width='stretch')
            if email_enabled() and not demo_only and (getattr(transport,'fictitious_only',False)
                                  or config.get('mail',{}).get('test_only') is True):
                if st.button('Crear evaluación ficticia de correo',key='smtp_create_fixture'):
                    from workflow_runtime import synthetic_ecg
                    from p4_pipeline import analyze_file,AnalysisConfig
                    content=synthetic_ecg()
                    with st.spinner('Preparando evaluación ficticia…'):
                        result=analyze_file(content,AnalysisConfig(source_kind='synthetic'))
                        fixture_id=store.create(token,dict(first_name='Persona',last_name='Ficticia',age=30,email=''),True,True)
                        store.save_analysis(token,fixture_id,result,content)
                    st.session_state.evaluation_id=fixture_id
                    st.session_state.analysis=result
                    st.session_state.next_route='Resultados'
                    st.rerun()
        st.stop()
    if route=='Registro':
        if eid:
            st.info("Ya existe una evaluación activa. Vuelve a sus resultados para finalizarla.")
            st.stop()
        if store.synthetic_only:
            st.info('Registro deshabilitado: este entorno público no está habilitado para datos personales ni ECG reales.')
            st.stop()
        st.subheader('Registro de investigación' if research_only else "Registro de la persona evaluada")
        with st.form('person_registration',width=760):
            if research_only:
                from web_research import FICTIONAL_PERSON, RESEARCH_CONSENT
                first,last,age=(FICTIONAL_PERSON[k] for k in ('first_name','last_name','age'))
                st.caption('Identidad administrativa: Persona Ficticia · 30 años ficticios. No introduzca datos personales.')
            else:
                first = st.text_input("Nombre",key='person_first',max_chars=80)
                last = st.text_input("Apellido",key='person_last',max_chars=80)
                age = st.number_input("Edad (años)",min_value=0,max_value=120,value=30,key='person_age')
            email = (st.text_input("Correo electrónico (opcional)",key='person_email',disabled=demo_only,
                                  help='Solo al confirmar el envío del informe.' if demo_only else None)
                     if email_enabled() and not research_only else '')
            consent = st.checkbox(RESEARCH_CONSENT if research_only else "Confirmo que la persona autorizó procesar su ECG y conservar esta evaluación en mi historial.",key='person_consent')
            with st.expander('Información de la evaluación',expanded=False):
                st.caption('Los datos corresponden a la persona evaluada; la identidad del operador se mantiene.')
                st.caption(CONSENT_TEXT)
            submitted = st.form_submit_button("Guardar registro y continuar",key='register_submit',type='primary')
        if submitted:
            try:
                person = validate_person(first,last,age,email)
                st.session_state.evaluation_id = store.create(token,person,consent,synthetic=False)
                st.session_state.next_route = 'Análisis'
                st.rerun()
            except (ValueError,PermissionError) as exc:
                st.error(str(exc))
        st.stop()
    if route=='Historial':
        st.subheader("Historial de la identidad autorizada")
        records = store.history(token)
        if not records:
            st.info("Tu cuenta todavía no tiene evaluaciones.")
            st.stop()
        options = {r['evaluation_id']:r for r in records}
        selected = st.selectbox("Evaluación guardada",list(options),key='history_selected',
                                format_func=lambda k:f"{options[k]['created'][:10]} · {options[k]['person']['first_name']} {options[k]['person']['last_name']} · {options[k]['status']} · {k[:8]}")
        record = store.get(token,selected)  # Never trust a selected/query id without authorization.
        st.caption('Evaluación finalizada' if record['status']=='finalizada' else 'Evaluación en curso')
        if email_enabled():
            simulation = 'SIMULADO · ' if record.get('delivery',{}).get('simulated') else ''
            st.caption(f"ID {selected} · envío: {simulation}{record['mail_status']}")
        if email_enabled() and record.get('delivery'):
            st.caption(f"Destinatario confirmado: {record['delivery']['recipient']}")
        stored_results(record)
        if record['status']=='finalizada' and record['has_pdf']:
            private_pdf_download('Descargar PDF del historial',store.ensure_pdf(token,selected),
                                 f'IMPULSO_{selected}.pdf',key='history_pdf')
        elif record.get('report') and (not eid or selected==eid):
            if st.button('Finalizar evaluación',key='history_finish'):
                st.session_state.evaluation_id = selected
                st.session_state.finish_open = selected
            if st.session_state.get('finish_open')==selected:
                finish_dialog(store,transport,selected)
        st.stop()
    if not eid:
        st.info("Registra primero una evaluación autorizada.")
        st.stop()
    record = store.get(token,eid)
    public_context=(record.get('report') or {}).get('source_kind')=='public_reference' or st.session_state.get('source')=='MIT-BIH · XGBoost experimental'
    if public_context:
        st.caption('Referencia pública · independiente de la ficha administrativa.')
    else:
        with st.container(border=True):
            st.markdown(f"**{record['person']['first_name']} {record['person']['last_name']}**")
            st.caption(f"Persona evaluada · {record['person']['age']} años")
    if route=='Resultados':
        if record.get('report'):
            if st.button('Finalizar evaluación',key='finish_evaluation',type='primary'):
                st.session_state.finish_open = eid
            if st.session_state.get('finish_open')==eid:
                finish_dialog(store,transport,eid)
        else:
            st.info("Primero analiza un registro completo en la pantalla Análisis.")
        from p4_pipeline import matches_stored_analysis
        current=st.session_state.get('analysis')
        if current is None or not matches_stored_analysis(current,record.get('report',{})):
            stored_results(record)
            st.stop()
    return mode,store,transport,route,eid
