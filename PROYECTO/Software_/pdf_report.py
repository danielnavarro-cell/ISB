"""Real PDF, with vector ECG drawing. No browser, model or external service."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from datetime import datetime
from zoneinfo import ZoneInfo
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
from reportlab.graphics.shapes import Drawing, PolyLine, Line, String, Circle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from app_theme import PDF_PALETTE


def report_fonts():
    """Embed licensed local TrueType fonts; portable ReportLab fallback."""
    directory=Path(__file__).parent/'static/fonts'
    files={'ImpulsoInter':'Inter-400.ttf','ImpulsoInterBold':'Inter-600.ttf','ImpulsoManrope':'Manrope-700.ttf'}
    if not all((directory/name).is_file() for name in files.values()):
        return 'Helvetica','Helvetica-Bold','Helvetica-Bold'
    for family,name in files.items():
        if family not in pdfmetrics.getRegisteredFontNames():pdfmetrics.registerFont(TTFont(family,str(directory/name)))
    pdfmetrics.registerFontFamily('ImpulsoInter',normal='ImpulsoInter',bold='ImpulsoInterBold',italic='ImpulsoInter',boldItalic='ImpulsoInterBold')
    return 'ImpulsoInter','ImpulsoInterBold','ImpulsoManrope'


def ecg_drawing(plot, unit,scale=1.06):
    body,_,_=report_fonts()
    drawing = Drawing(440,205)
    t,raw,filtered = plot['time'],plot['raw'],plot['filtered']
    lo,hi = min(min(raw),min(filtered)),max(max(raw),max(filtered))
    span = max(hi-lo,1e-9)
    x = lambda v: 40+385*(v-t[0])/max(t[-1]-t[0],.001)
    y = lambda v: 38+130*(v-lo)/span
    for coords in [(40,38,425,38),(40,38,40,168)]:
        drawing.add(Line(*coords,strokeColor=colors.HexColor(PDF_PALETTE['axis'])))
    for i,(values,color) in enumerate([(raw,PDF_PALETTE['raw']),(filtered,PDF_PALETTE['filtered'])]):
        points = [c for tx,amplitude in zip(t,values) for c in (x(tx),y(amplitude))]
        drawing.add(PolyLine(points,strokeColor=colors.HexColor(color),strokeWidth=.6 if i==0 else .8,strokeDashArray=[2,1] if i==0 else None))
    for tx,amplitude in zip(plot['r_time'],plot['r_amp']):
        drawing.add(Circle(x(tx),y(amplitude),2,fillColor=colors.HexColor(PDF_PALETTE['marker']),strokeWidth=0))
    if plot.get('ml_time'):
        drawing.add(String(40,196,'N/S/V/F: predicciones experimentales; no diagnósticos',fontName=body,fontSize=7))
        for tx,amplitude,label in zip(plot['ml_time'],plot['ml_amp'],plot['ml_label']):
            drawing.add(Circle(x(tx),y(amplitude),3,strokeColor=colors.HexColor(PDF_PALETTE['text']),fillColor=None,strokeWidth=.7))
            if len(plot['ml_time'])<=60:
                drawing.add(String(x(tx)+3,y(amplitude)+3,label,fontName=body,fontSize=6))
    drawing.add(String(40,183,'Original | Filtrado | Candidatos R (sin verificar)',fontName=body,fontSize=9))
    for tx,text in [(40,'Original: puntos'),(170,'Filtrado: continuo'),(300,'Candidatos: círculos')]:
        drawing.add(String(tx,172,text,fontName=body,fontSize=7,fillColor=colors.HexColor(PDF_PALETTE['text'])))
    drawing.add(String(40,20,f'{t[0]:.3f} s',fontName=body,fontSize=8))
    drawing.add(String(375,20,f'{t[-1]:.3f} s',fontName=body,fontSize=8))
    drawing.add(String(0,165,f'{hi:.2f}',fontName=body,fontSize=8))
    drawing.add(String(0,38,f'{lo:.2f}',fontName=body,fontSize=8))
    drawing.add(String(40,3,f'Tiempo desde inicio del archivo (s); amplitud en {unit}',fontName=body,fontSize=8))
    # Uniform visual enlargement preserves every point and axis relationship.
    drawing.scale(scale,scale)
    drawing.width*=scale;drawing.height*=scale
    return drawing


def build_pdf(evaluation):
    out = BytesIO()
    styles = getSampleStyleSheet()
    body,bold,heading=report_fonts()
    for style in styles.byName.values():
        style.fontName=body
        style.textColor=colors.HexColor(PDF_PALETTE['text'])
    for name in ('Title','Heading1','Heading2','Heading3'):
        styles[name].fontName=heading
        styles[name].textColor=colors.HexColor('#14243D')
    styles['Title'].textColor=colors.HexColor('#B91C3C')
    styles['Title'].alignment=0
    styles['Title'].fontSize=22
    styles['Title'].leading=27
    styles['Heading2'].fontSize=12
    styles['Heading2'].leading=16
    styles['Heading2'].spaceBefore=7
    styles['Heading2'].spaceAfter=5
    # Preserve 10 pt body text and the original vector drawings. Reduce only
    # duplicated paragraph spacing and the oversized default page margins.
    styles['BodyText'].spaceBefore=1
    compact_research=bool(evaluation.get('report',{}).get('classification',{}).get('adaptation'))
    if compact_research:
        # Additional acquisition provenance must fit without shrinking type or
        # charts. Remove duplicate paragraph gaps, retaining 10 pt body text.
        styles['BodyText'].leading=11
        styles['Heading2'].spaceBefore=5
        styles['Heading2'].spaceAfter=4
    doc = SimpleDocTemplate(out,title="IMPULSO | Evaluación ECG",author="IMPULSO",pagesize=(21*cm,29.7*cm),
                            leftMargin=1.8*cm,rightMargin=1.8*cm,topMargin=1.5*cm,bottomMargin=1.5*cm)
    story: list = []
    def text(value, style="BodyText"):
        story.append(Paragraph(escape(str(value)),styles[style]))
        if not compact_research:story.append(Spacer(1,1))
    def chart(title, plot, unit):
        story.append(KeepTogether([Paragraph(escape(title),styles['Heading2']),
                                   Spacer(1,2),ecg_drawing(plot,unit,scale=1.0 if compact_research else 1.06)]))
    text("IMPULSO | Resultados ECG", "Title")
    fixture=evaluation.get('report',{}).get('classification',{}).get('adaptation',{}).get('source_origin')=='synthetic_fixture'
    if fixture:text('PRUEBA DE SOFTWARE: identidad y ECG sintéticos; no es una adquisición ni un resultado en personas.')
    if evaluation.get('report',{}).get('source_kind')=='public_reference':
        public_acquisition=evaluation['report']['acquisition']
        reference=public_acquisition.get('public_record','101')
        partition='DS1 entrenamiento' if reference=='101' else 'DS2 archivado'
        text(f'REFERENCIA PÚBLICA MIT-BIH {reference} · {partition}: no es el ECG de la persona evaluada. Identidad de demostración; sin diagnóstico.')
    if evaluation["synthetic"]:
        text("DEMOSTRACIÓN: identidad y señal ficticias. No es un registro de paciente.")
    elif not fixture and evaluation.get('identity_fictitious') and evaluation.get('report',{}).get('source_kind')!='public_reference':
        text("Identidad de demostración. ECG procedente de un archivo subido; no se identifica como señal sintética.")
    person, report = evaluation["person"], evaluation["report"]
    # Group existing identity strings without changing their contents.
    identity=[]
    def identity_text(value,style="BodyText"):identity.append(Paragraph(escape(str(value)),styles[style]))
    identity_text(f"Persona evaluada: {person['first_name']} {person['last_name']} | Edad: {person['age']} años")
    identity_text(f"Evaluación: {evaluation['evaluation_id']}")
    identity_text(f"Versión de análisis: {report.get('analysis_version','histórico sin versión explícita')}")
    if report.get('analysis_id'):
        identity_text(f"Identificador del análisis: {report['analysis_id']}")
    date = datetime.fromisoformat(evaluation["created"]).astimezone(ZoneInfo("America/Lima"))
    identity_text(f"Fecha de evaluación: {date:%d/%m/%Y %H:%M:%S} (America/Lima)")
    identity_text(f"Operador responsable: {evaluation['operator']['display']} (identidad diferente de la persona evaluada)")
    identity_rows=[[identity[0],Paragraph('',styles['BodyText'])]]
    identity_rows += [identity[i:i+2]+([Paragraph('',styles['BodyText'])] if len(identity[i:i+2])==1 else []) for i in range(1,len(identity),2)]
    identity_table=Table(identity_rows,colWidths=[8.45*cm,8.45*cm],hAlign='LEFT')
    identity_table.setStyle(TableStyle([('SPAN',(0,0),(-1,0)),('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#F7F8FA')),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),('TOPPADDING',(0,0),(-1,-1),4),('BOTTOMPADDING',(0,0),(-1,-1),4)]))
    story.append(identity_table)
    acquisition, params = report["acquisition"], report["parameters"]
    text(f"Fuente: {acquisition['source']} | canal: {acquisition['channel'] or 'único'} | "
         f"fs: {acquisition['sampling_rate_hz']:g} Hz | amplitud: {acquisition['unit']}")
    full = report.get('analysis_scope','segment') == 'full_record'
    text('Análisis del registro completo' if full else 'Análisis histórico de un segmento (no es un análisis completo)', 'Heading2')
    text(f"Alcance: inicio {acquisition['start_s']:g} s, duración analizada {acquisition['duration_s']:g} s; "
         f"archivo de {acquisition['file_duration_s']:g} s; {acquisition['samples']} muestras analizadas.")
    quality=report.get('quality_summary')
    if quality:
        counts=quality['window_counts']
        text(f"Calidad técnica: {counts['invalid']} ventanas inválidas, {counts['compromised']} con advertencias y {counts['insufficient']} incompletas. Criterios experimentales.")
    info=report.get('detector_info')
    role='Filtro de visualización (entrada al detector solo para find_peaks)' if info else 'Filtro'
    visual=report.get('filtering',{}).get('morphology_display')
    if visual:
        text(f"Dispositivo: {acquisition.get('device','no identificado')} | ADC: {acquisition.get('adc_bits') or 'resolución no acreditada'} | "
             f"banda de adquisición: {visual.get('analog_band') or 'no acreditada'}.")
        text(f"Visualización: {visual['low']:g}–{visual['high']:g} Hz, Butterworth HP/LP, SOS de fase cero. "
             f"Notch realmente aplicado en esta rama: {visual.get('notch_frequencies',[])} Hz; inversión: {params['invert']}.")
        text('Detección: find_peaks recibe Butterworth 0,5–40 Hz/orden 4 y notch solicitado; '
             'XQRS y Pan-Tompkins reciben el original con su procesamiento interno. Las ramas no se conectan en serie.')
    else:
        text(f"{role}: 0.5–40 Hz, Butterworth orden 4, fase cero; notch solicitado {params['mains_hz']} Hz "
             f"(0 = desactivado); inversión: {params['invert']}.")
    text("Mediciones globales del registro" if full else "Mediciones del segmento", "Heading2")
    labels = {"bpm":"FC estimada (BPM)","n_peaks":"Picos automáticos", "n_rr":"Intervalos RR",
              "mean_rr_ms":"Media RR (ms)","sdnn_rr_ms":"SD de RR, ddof=0 (ms)"}
    rows = [[Paragraph(escape(label),styles['BodyText']),Paragraph('<b>'+('No disponible' if report['metrics'][key] is None else f"{report['metrics'][key]:.2f}")+'</b>',styles['BodyText'])] for key,label in labels.items()]
    table = Table(rows,colWidths=[10.5*cm,6.4*cm],hAlign="LEFT")
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.HexColor(PDF_PALETTE['table'])),
                               ('TEXTCOLOR',(0,0),(-1,-1),colors.HexColor('#14243D')),
                               ('LINEBELOW',(0,0),(-1,-1),.3,colors.white),
                               ('TOPPADDING',(0,0),(-1,-1),3),
                               ("BOTTOMPADDING",(0,0),(-1,-1),3)]))
    story.append(table)
    if evaluation.get('overview'):
        chart("Vista global del registro analizado",evaluation['overview'],acquisition['unit'])
    chart("Detalle: primeros hasta 10 s (solo ilustracion)",evaluation['plot'],acquisition['unit'])
    if info:
        text(f"Algoritmo QRS seleccionado: {info['name']} | {info['package']} {info['version']}")
        text(info['processing'])
        text('Mediciones en muestreo original, sin reducción; la ruta ML usa su propia adaptación cuando se indica.')
        if info['key']=='find_peaks':
            text(f"BPM máximo para separación de picos: {params['max_bpm']}.")
        timing=report.get('timing',{})
        if info.get('archived'):
            text('Índices y predicciones archivados: no se repitieron detección ni inferencia. Las mediciones RR usan esos mismos índices.')
        elif timing:
            text(f"Tiempo de detección: {timing['detection_s']:.4f} s | procesamiento completo: {timing['processing_s']:.4f} s. No incluye generación del PDF.")
    text(f"Algoritmo: {report['detector']}. Los marcadores no son anotaciones manuales.")
    text(f"Regla RR preliminar: desviación > {params['rr_deviation']:.0%} respecto a la media global; "
         f"{report['rr_rule']['outside_threshold_count']} intervalos fuera del umbral. No es clasificación N/S/V/F.")
    ml=report.get('classification',{})
    if ml.get('available'):
        text('Clasificación experimental XGBoost', 'Heading2')
        text(f"{ml['classified']} latidos clasificados; {ml['excluded']} excluidos de {ml['detected']} detecciones. Política de calidad estricta.")
        text('Clases predichas (conteos, no confianza): '+', '.join(f'{c}: {n}' for c,n in ml['class_counts'].items()))
        text(f"Modelo: {ml['model']['id']} | XGBoost {ml['model']['runtime_version']} | SHA-256: {ml['model']['sha256']}")
        adaptation=ml.get('adaptation')
        if adaptation:
            text(f"Ruta ML: {adaptation['original_fs']}→{adaptation['ml_fs']} Hz (9/25, FIR antialias); ADC→mV nominal, sin calibración experimental. {adaptation['sensor_reference']} rev. {adaptation['sensor_revision']}: Vcc={adaptation['vcc_v']:g} V, G={adaptation['gain']}, offset=512 ADC; derivación {adaptation['lead']}, polaridad {adaptation['polarity']}. Sin equivalencia MLII.")
            text('ML: notch 60 Hz/Q30 + Butterworth 0,5–40 Hz/orden 4, fase cero; sin normalización. Asociación ML→original: redondeo ≤0,5 ms. RR/FC principales: detector nativo.')
        patterns=ml.get('patterns') or {}
        if patterns.get('available'):
            short_names=dict(ventricular_bigeminy='bigeminismo',ventricular_trigeminy='trigeminismo',
                             ventricular_couplet='parejas',ventricular_run='rachas')
            text('Secuencias candidatas de etiquetas predichas: '+', '.join(
                f"{short_names[k]}: {v}" for k,v in patterns['counts'].items())+'. Excluidos/Q interrumpen las secuencias; no son arritmias confirmadas.')
        text('S y F tienen rendimiento limitado. Predicciones no aprobadas para interpretación clínica; no generan alertas.'+
             ('' if patterns.get('available') else ' Patrones no evaluados sin etiquetas verificadas.'))
    else:
        if ml.get('adaptation'):
            adaptation=ml['adaptation']
            text(f"Adaptación nominal realizada: ADC→mV, {adaptation['original_fs']}→{adaptation['ml_fs']} Hz (9/25, FIR antialias), G={adaptation['gain']}, Vcc={adaptation['vcc_v']:g} V. No acredita calibración experimental; no hubo latidos aptos para inferencia.")
        if ml.get('family')=='xgboost':text('XGBoost no ejecutado: '+ml.get('reason','compatibilidad no acreditada.'))
    text("Limitaciones del prototipo experimental", "Heading2")
    for caution in report['cautions']:
        text(caution)
    text("La gráfica usa reducción solo visual. Las mediciones usan todas las muestras del registro completo." if full else
         "La gráfica usa reducción solo visual. Las mediciones históricas corresponden al segmento guardado.")
    text(f"Huella SHA-256 del archivo: {report['source_sha256']}")
    text("Este reporte no contiene un diagnóstico y no sustituye la revisión profesional, el triaje ni el ECG diagnóstico de 12 derivaciones.")
    def footer(canvas, _doc):
        canvas.setStrokeColor(colors.HexColor('#B91C3C'));canvas.setLineWidth(1)
        canvas.line(40,39,21*cm-40,39)
        canvas.setFillColor(colors.HexColor('#14243D'))
        canvas.setFont(body,8)
        canvas.drawString(40,25,f"IMPULSO · Prototipo experimental · Página {canvas.getPageNumber()}")
        if report.get('source_kind')=='public_reference':
            canvas.setFont(body,7)
            canvas.drawString(40,13,f"MIT-BIH {acquisition.get('public_record','101')} · Moody y Mark · ODC-By 1.0: https://physionet.org/content/mitdb/view-license/1.0.0/")
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return out.getvalue()
