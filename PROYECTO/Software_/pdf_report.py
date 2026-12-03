"""Real PDF, with vector ECG drawing. No browser, model or external service."""
from io import BytesIO
import json
from pathlib import Path
from xml.sax.saxutils import escape
from datetime import datetime
from zoneinfo import ZoneInfo
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, KeepTogether, PageBreak, Flowable, Spacer
from reportlab.graphics.shapes import Drawing, PolyLine, Line, String, Circle, Rect, Polygon
from reportlab.pdfbase import pdfmetrics, pdfdoc
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase.ttfonts import TTFont
from app_theme import PDF_PALETTE as APP_PDF_PALETTE
# PDF-specific colors follow the supplied print reference; UI tokens stay intact.
PDF_PALETTE={**APP_PDF_PALETTE,'filtered':'#7656A8','marker':'#A34B62'}
from classification_presentation import distribution_rows,coverage_metrics,episode_rows,reference_title


def report_fonts():
    """Embed licensed local TrueType fonts; portable ReportLab fallback."""
    directory=Path(__file__).parent/'static/fonts'
    files={'ImpulsoInter':'Inter-400.ttf','ImpulsoInterBold':'Inter-600.ttf'}
    if not all((directory/name).is_file() for name in files.values()):
        return 'Helvetica','Helvetica-Bold','Helvetica-Bold'
    for family,name in files.items():
        if family not in pdfmetrics.getRegisteredFontNames():pdfmetrics.registerFont(TTFont(family,str(directory/name)))
    pdfmetrics.registerFontFamily('ImpulsoInter',normal='ImpulsoInter',bold='ImpulsoInterBold',italic='ImpulsoInter',boldItalic='ImpulsoInterBold')
    return 'ImpulsoInter','ImpulsoInterBold','ImpulsoInterBold'


def ecg_drawing(plot, unit,scale=1.06,overview=False):
    body,_,_=report_fonts()
    drawing = Drawing(440,202)
    t,raw,filtered = plot['time'],plot['raw'],plot['filtered']
    lo,hi = min(min(raw),min(filtered)),max(max(raw),max(filtered))
    span = max(hi-lo,1e-9)
    x = lambda v: 40+385*(v-t[0])/max(t[-1]-t[0],.001)
    y = lambda v: 38+130*(v-lo)/span
    for i in range(1,6):
        drawing.add(Line(40+i*385/6,38,40+i*385/6,168,strokeColor=colors.HexColor(PDF_PALETTE['border']),strokeWidth=.35))
    for i in range(1,4):
        drawing.add(Line(40,38+i*130/4,425,38+i*130/4,strokeColor=colors.HexColor(PDF_PALETTE['border']),strokeWidth=.35))
    for coords in [(40,38,425,38),(40,38,40,168)]:
        drawing.add(Line(*coords,strokeColor=colors.HexColor(PDF_PALETTE['axis'])))
    for i,(values,color) in enumerate([(raw,PDF_PALETTE['raw']),(filtered,PDF_PALETTE['filtered'])]):
        points = [c for tx,amplitude in zip(t,values) for c in (x(tx),y(amplitude))]
        drawing.add(PolyLine(points,strokeColor=colors.HexColor(color),strokeWidth=.6 if i==0 else .8,strokeDashArray=[2,1] if i==0 else None))
    if not overview:
        for tx,amplitude in zip(plot['r_time'],plot['r_amp']):
            drawing.add(Circle(x(tx),y(amplitude),2,fillColor=colors.HexColor(PDF_PALETTE['marker']),strokeWidth=0))
    if plot.get('ml_time'):
        for tx,amplitude,label in zip(plot['ml_time'],plot['ml_amp'],plot['ml_label']):
            if overview and label=='N':continue
            px,py=x(tx),y(amplitude)
            tone=colors.HexColor({'S':PDF_PALETTE['supraventricular'],'V':PDF_PALETTE['ventricular']}.get(label,PDF_PALETTE['raw']))
            if label=='S':drawing.add(Rect(px-3,py-3,6,6,strokeColor=tone,fillColor=None,strokeWidth=.9))
            elif label=='V':drawing.add(Polygon([px,py+4,px-3,py-3,px+3,py-3],strokeColor=tone,fillColor=None,strokeWidth=.9))
            elif label=='F':
                drawing.add(Line(px-3,py-3,px+3,py+3,strokeColor=tone))
                drawing.add(Line(px-3,py+3,px+3,py-3,strokeColor=tone))
            else:drawing.add(Circle(px,py,3,strokeColor=tone,fillColor=None,strokeWidth=.7))
            if len(plot['ml_time'])<=60:
                drawing.add(String(x(tx)+3,y(amplitude)+3,label,fontName=body,fontSize=6,fillColor=tone))
    for tx,amplitude in zip(plot.get('excluded_time',[]),plot.get('excluded_amp',[])):
        for sign in (-1,1):
            drawing.add(Line(x(tx)-2,y(amplitude)-2*sign,x(tx)+2,y(amplitude)+2*sign,
                             strokeColor=colors.HexColor(PDF_PALETTE['axis']),strokeWidth=.8))
    drawing.add(Line(0,193,14,193,strokeColor=colors.HexColor(PDF_PALETTE['raw']),strokeDashArray=[2,1],strokeWidth=.8))
    drawing.add(String(18,190,'Original',fontName=body,fontSize=8,fillColor=colors.HexColor(PDF_PALETTE['axis'])))
    drawing.add(Line(88,193,102,193,strokeColor=colors.HexColor(PDF_PALETTE['filtered']),strokeWidth=.9))
    drawing.add(String(106,190,'Filtrada',fontName=body,fontSize=8,fillColor=colors.HexColor(PDF_PALETTE['axis'])))
    drawing.add(String(187,190,'N/S/V/F: clase predicha' if plot.get('ml_time') else 'Candidatos R automáticos',fontName=body,fontSize=8,fillColor=colors.HexColor(PDF_PALETTE['axis'])))
    if plot.get('excluded_time'):
        drawing.add(String(372,190,'× Excluido',fontName=body,fontSize=8,fillColor=colors.HexColor(PDF_PALETTE['axis'])))
    drawing.add(String(40,20,f'{t[0]:.3f} s',fontName=body,fontSize=8))
    drawing.add(String(375,20,f'{t[-1]:.3f} s',fontName=body,fontSize=8))
    drawing.add(String(0,165,f'{hi:.2f}',fontName=body,fontSize=8))
    drawing.add(String(0,38,f'{lo:.2f}',fontName=body,fontSize=8))
    # Uniform visual enlargement preserves every point and axis relationship.
    drawing.scale(scale,scale)
    drawing.width*=scale;drawing.height*=scale
    return drawing


def _technical_metadata(canvas,evaluation):
    """Preserve the untouched technical snapshot in standard PDF XMP metadata.

    No extra dependency, hidden page, historical rewrite or signal recomputation.
    The visible report omits long software identifiers; XMP retains all report
    fields, including full cautions, predictions, original peaks and provenance.
    """
    report=evaluation['report']
    snapshot=dict(evaluation_id=evaluation['evaluation_id'],report=report)
    encoded=escape(json.dumps(snapshot,ensure_ascii=False,default=str))
    xml=('<?xml version="1.0" encoding="UTF-8"?>'
         '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
         '<rdf:Description rdf:about="" xmlns:impulso="urn:impulso:technical:1">'
         '<impulso:technicalSnapshot>'+encoded+'</impulso:technicalSnapshot>'
         '</rdf:Description></rdf:RDF></x:xmpmeta>')
    metadata=pdfdoc.PDFStream(pdfdoc.PDFDictionary({'Type':pdfdoc.PDFName('Metadata'),
        'Subtype':pdfdoc.PDFName('XML')}),xml.encode('utf-8'))
    canvas._doc.Catalog.Metadata=canvas._doc.Reference(metadata)
    canvas.setSubject(json.dumps(dict(evaluation_id=evaluation['evaluation_id'],
        analysis_id=report.get('analysis_id'),source_sha256=report.get('source_sha256'))))


def _number(value,decimals=0):
    """Spanish print formatting only; never overwrite stored numeric values."""
    if value is None:return '—'
    return f'{value:,.{decimals}f}'.replace(',',' ').replace('.',',')


class _ReportCards(Flowable):
    """Four reference-style cards, using existing measurements or class counts."""
    def __init__(self,cells,*,classes=False):
        super().__init__();self.cells=cells;self.classes=classes;self.height=66 if classes else 63
    def wrap(self,availWidth,availHeight):
        self.width=availWidth;return self.width,self.height
    def draw(self):
        canvas=self.canv;body,bold,_=report_fonts();gap=9;cw=(self.width-3*gap)/4
        for i,cell in enumerate(self.cells):
            x=i*(cw+gap)
            canvas.setFillColor(colors.white if self.classes else colors.HexColor(PDF_PALETTE['background']))
            canvas.setStrokeColor(colors.HexColor(PDF_PALETTE['border']));canvas.setLineWidth(.6)
            canvas.roundRect(x,0,cw,self.height,6,fill=1,stroke=int(self.classes))
            canvas.setFillColor(colors.HexColor(cell.get('color',PDF_PALETTE['axis'])))
            canvas.setFont(bold,12 if self.classes else 8.7)
            canvas.drawString(x+11,self.height-15,cell['title'])
            if self.classes:
                canvas.setFont(body,8.7);canvas.setFillColor(colors.HexColor(PDF_PALETTE['axis']))
                canvas.drawString(x+11,self.height-30,cell['name'])
                size=21 if len(cell['value'])<6 else 15
                canvas.setFont(bold,size);canvas.setFillColor(colors.HexColor(PDF_PALETTE['text']))
                canvas.drawString(x+11,12,cell['value'])
                canvas.setFont(bold,8.5);canvas.setFillColor(colors.HexColor(PDF_PALETTE['axis']))
                percent=cell['percent']
                if pdfmetrics.stringWidth(cell['value'],bold,size)+pdfmetrics.stringWidth(percent,bold,8.5)>cw-28:
                    canvas.drawRightString(x+cw-9,3,percent)
                else:canvas.drawRightString(x+cw-9,13,percent)
            else:
                canvas.setFont(bold,24 if cell['value']!='—' else 18)
                canvas.setFillColor(colors.HexColor(PDF_PALETTE['text']))
                canvas.drawString(x+11,23,cell['value'])
                canvas.setFont(body,8);canvas.setFillColor(colors.HexColor(PDF_PALETTE['axis']))
                canvas.drawString(x+11,8,cell['unit'])


class _CoverageBar(Flowable):
    def __init__(self,info):
        super().__init__();self.info=info;self.height=35
    def wrap(self,availWidth,availHeight):self.width=availWidth;return self.width,self.height
    def draw(self):
        c=self.canv;_,bold,_=report_fonts();metrics=coverage_metrics(self.info);pct=metrics['coverage_pct']
        c.setFillColor(colors.HexColor(PDF_PALETTE['border']));c.roundRect(0,22,self.width,9,3,fill=1,stroke=0)
        if pct is not None and pct>0:
            c.setFillColor(colors.HexColor('#087F83'))
            c.roundRect(0,22,self.width*max(0,min(100,pct))/100,9,3,fill=1,stroke=0)
        c.setFont(bold,9.5);c.setFillColor(colors.HexColor('#087F83'))
        c.drawString(0,4,f"{_number(metrics['classified'])} clasificados")
        c.setFillColor(colors.HexColor(PDF_PALETTE['text']))
        c.drawCentredString(self.width/2,4,(_number(pct,2)+' % de cobertura') if pct is not None else 'Cobertura no disponible')
        c.setFillColor(colors.HexColor(PDF_PALETTE['axis']))
        c.drawRightString(self.width,4,f"{_number(metrics['excluded'])} excluidos")


class _SectionTable(Table):
    keepWithNext=True


def build_pdf(evaluation):
    """Productive report matching the supplied two-page print reference.

    All figures, counts and methods come from this evaluation. The reference
    PDF is never embedded: its patient details, sample numbers and hidden text
    cannot leak into a new report. Long actionable content uses extra pages.
    """
    out=BytesIO();body,bold,_=report_fonts();styles=getSampleStyleSheet()
    navy=colors.HexColor('#17334A');teal=colors.HexColor('#087F83')
    muted=colors.HexColor('#546B7B');border=colors.HexColor('#DCE5E9');panel=colors.HexColor('#F2F7F8')
    styles.add(ParagraphStyle('Text',fontName=body,fontSize=9.5,leading=13,textColor=navy,spaceAfter=2))
    styles.add(ParagraphStyle('Note',parent=styles['Text'],fontSize=8.3,leading=11,textColor=muted))
    styles.add(ParagraphStyle('Right',parent=styles['Text'],alignment=2))
    styles.add(ParagraphStyle('Overline',parent=styles['Note'],fontName=bold,fontSize=8))
    styles.add(ParagraphStyle('PageTitle',parent=styles['Text'],fontName=bold,fontSize=24,leading=30,spaceAfter=6))
    styles.add(ParagraphStyle('SectionTitle',parent=styles['Text'],fontName=bold,fontSize=14,leading=19,spaceAfter=0))
    styles.add(ParagraphStyle('Number',parent=styles['Text'],fontName=bold,fontSize=10,leading=19,textColor=teal))
    report=evaluation['report'];acq=report['acquisition'];params=report['parameters'];metrics=report['metrics']
    ml=report.get('classification') or {};adaptation=ml.get('adaptation') or {}
    public=report.get('source_kind')=='public_reference';full=report.get('analysis_scope','segment')=='full_record'
    available=bool(ml.get('available'));fixture=adaptation.get('source_origin')=='synthetic_fixture'
    doc=SimpleDocTemplate(out,title='IMPULSO | Informe de análisis ECG',author='IMPULSO',
        pagesize=(21*cm,29.7*cm),leftMargin=34,rightMargin=34,topMargin=16,bottomMargin=43)
    # Platypus adds 6 pt frame padding on either side: every content block
    # and the page footer therefore share the reference's 40 pt alignment.
    width=doc.width-12;story:list[Flowable]=[]
    def p(value,style='Text'):return Paragraph(escape(str(value)),styles[style])
    def text(value,style='Text'):story.append(p(value,style))
    def section(number,title):
        t=_SectionTable([[p(f'{number:02d}','Number'),p(title,'SectionTitle')]],colWidths=[26,width-26],hAlign='LEFT')
        t.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0),
            ('RIGHTPADDING',(0,0),(-1,-1),0),('TOPPADDING',(0,0),(-1,-1),0),('BOTTOMPADDING',(0,0),(-1,-1),4)]))
        return t
    def rounded(rows,widths=None):
        table=Table(rows,colWidths=widths or [width],hAlign='LEFT',cornerRadii=[7]*4)
        table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),panel),('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LEFTPADDING',(0,0),(-1,-1),12),('RIGHTPADDING',(0,0),(-1,-1),12),
            ('TOPPADDING',(0,0),(-1,-1),7),('BOTTOMPADDING',(0,0),(-1,-1),7)]))
        return table
    def chart(number,title,plot,*,overview=False):
        if not plot or len(plot.get('time',[]))<2:
            story.extend([section(number,title),p('Gráfica no disponible en el resultado conservado.','Note')]);return
        drawing=ecg_drawing(plot,acq['unit'],scale=width/440,overview=overview)
        caption=(('Registro completo' if full else 'Segmento histórico') if overview else 'Segmento ilustrativo del registro original')
        caption+=f" · {_number(plot['time'][0],3)}–{_number(plot['time'][-1],3)} s · amplitud en {acq['unit']}"
        items=[section(number,title),drawing,p(caption,'Note')]
        if overview and plot.get('ml_time'):items.append(p('En la vista general se omiten marcadores N y del detector QRS para facilitar la lectura.','Note'))
        story.append(KeepTogether(items))
    # Institutional horizontal header; no reference document is merged here.
    brand=Paragraph('IMPULSO',ParagraphStyle('Brand',parent=styles['PageTitle'],spaceAfter=0))
    header=Table([[brand,
        [Paragraph('INFORME DE ANÁLISIS ECG',ParagraphStyle('HeaderRight',parent=styles['Right'],fontName=bold,fontSize=10,textColor=teal)),
         p('Prototipo de investigación','Right')]]],colWidths=[width*.45,width*.55])
    header.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),0),
        ('RIGHTPADDING',(0,0),(-1,-1),0),('LINEBELOW',(0,0),(-1,-1),.6,border),('BOTTOMPADDING',(0,0),(-1,-1),6)]))
    story.extend([header,Spacer(1,10),p('Resumen de resultados','PageTitle')])
    if public:
        text('Referencia pública; no corresponde a la persona de la ficha administrativa. '+
             ('DS1 usado para entrenamiento; no evaluación independiente.' if str(acq.get('public_record'))=='101' else
              'DS2: predicciones archivadas, sin nueva inferencia ni evaluación.'),'Note')
    elif evaluation.get('synthetic') or fixture:text('DEMOSTRACIÓN: identidad y señal ficticias; no es un registro de paciente.','Note')
    elif evaluation.get('identity_fictitious'):text('Identidad de demostración; ECG real autorizado, no sintético.','Note')
    date=datetime.fromisoformat(evaluation['created']).astimezone(ZoneInfo('America/Lima'))
    months=('ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic')
    person=evaluation['person'];lead=adaptation.get('lead') or acq.get('lead') or ('MLII' if public else 'No documentada')
    lead_name=('D'+lead) if lead in ('I','II','III') else lead
    device=acq.get('device') or 'No identificado'
    device_label='BITalino' if 'bitalino' in device.lower() else device
    source_label='OpenSignals' if 'opensignals' in acq.get('source','').lower() else acq.get('source','Fuente no documentada')
    left=[p('REFERENCIA PÚBLICA' if public else 'PERSONA EVALUADA','Overline'),
          Paragraph(escape(f"MIT-BIH {acq.get('public_record','no registrado')}" if public else
                    f"{person['first_name']} {person['last_name']}"),ParagraphStyle('Identity',parent=styles['Text'],fontName=bold,fontSize=13,leading=17))]
    if not public:left.append(p(f"Edad: {person['age']} años",'Note'))
    left.append(p(f"Operador: {evaluation['operator']['display']}",'Note'))
    right=[Paragraph('FECHA DE EVALUACIÓN',ParagraphStyle('OverlineRight',parent=styles['Overline'],alignment=2)),
           Paragraph(f'{date.day:02d} {months[date.month-1]} {date.year} · {date:%H:%M:%S}',ParagraphStyle('Date',parent=styles['Right'],fontName=bold)),
           Paragraph('Hora de Lima',ParagraphStyle('DateNote',parent=styles['Note'],alignment=2)),
           Paragraph(escape(f"MIT-BIH · {lead_name} · {acq['unit']}" if public else
                    f"{device_label} · {source_label} · {acq.get('channel') or 'canal único'} · {lead_name}"),ParagraphStyle('Device',parent=styles['Note'],alignment=2))]
    story.extend([rounded([[left,right]],[width*.55,width*.45]),Spacer(1,8)])
    adc=f" · ADC de {acq['adc_bits']} bits" if acq.get('adc_bits') else f" · {acq['unit']}"
    text(f"{_number(acq['duration_s'],1)} s de registro · {_number(acq['samples'])} muestras · {_number(acq['sampling_rate_hz'])} Hz"+adc,'Number')
    if not full:text(f"Segmento histórico desde {_number(acq['start_s'],2)} s; archivo de {_number(acq['file_duration_s'],2)} s. No se recalculó.",'Note')
    story.append(Spacer(1,6));story.append(section(1,'Mediciones del registro'))
    story.append(_ReportCards([dict(title=title,value=_number(metrics.get(key),decimals),unit=unit) for title,key,decimals,unit in (
        ('FC estimada','bpm',1,'BPM'),('Picos detectados','n_peaks',0,'candidatos R'),
        ('RR medio','mean_rr_ms',2,'ms'),('Dispersión RR','sdnn_rr_ms',2,'ms · SD poblacional'))]))
    rr=Table([[p(f"{_number(metrics.get('n_rr'))} intervalos RR evaluados"),
               p(f"{_number(report['rr_rule']['outside_threshold_count'])} fuera del umbral relativo del {_number(params['rr_deviation']*100)} %",'Right')]],
             colWidths=[width*.43,width*.57])
    rr.setStyle(TableStyle([('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),0),('TOPPADDING',(0,0),(-1,-1),8)]))
    story.extend([rr,Spacer(1,8),section(2,'Clasificación experimental XGBoost')])
    if available:
        story.append(_CoverageBar(ml));story.append(Spacer(1,4))
        tones={'N':'#087F83','S':'#7656A8','V':'#A34B62','F':'#546B7B'}
        story.append(_ReportCards([dict(title=r['code'],name=r['name'],value=_number(r['count']),
            percent=(_number(r['percent'],2)+' %') if r['percent'] is not None else '—',color=tones[r['code']])
            for r in distribution_rows(ml)],classes=True))
        story.append(Spacer(1,4))
        text(f"Porcentajes sobre los {_number(ml['classified'])} clasificados; cobertura no equivale a exactitud ni confianza.",'Note')
        if ml['detected']!=metrics.get('n_peaks'):text(f"La ruta ML contiene {_number(ml['detected'])} detecciones; sus índices pueden diferir del análisis original.",'Note')
    else:
        reason=ml.get('reason','clasificación no disponible para este registro.')
        if reason.startswith('XGBoost no disponible: '):reason=reason.removeprefix('XGBoost no disponible: ')
        story.append(rounded([[p('XGBoost no ejecutado: '+reason)]]))
        if adaptation:text('Adaptación nominal realizada; no hubo latidos aptos para inferencia.','Note')
    story.append(Spacer(1,4))
    chart(3,'Vista general del ECG',evaluation.get('overview'),overview=True)
    story.extend([PageBreak(),p('Detalle del trazado y ritmo','PageTitle')])
    chart(4,'Segmento ECG · primeros hasta 10 segundos',evaluation.get('plot'))
    story.append(Spacer(1,7));story.append(section(5,'Secuencias de ritmo candidatas'))
    patterns=ml.get('patterns') or {};episodes=[]
    if available and patterns.get('available'):
        text('Identificadas a partir de las etiquetas predichas por XGBoost.','Note')
        names={'ventricular_bigeminy':'Bigeminismo ventricular','ventricular_trigeminy':'Trigeminismo ventricular',
               'ventricular_couplet':'Parejas ventriculares','ventricular_run':'Rachas ventriculares'}
        rows=[]
        for key,name in names.items():
            count=patterns.get('counts',{}).get(key)
            rows.append([p(name),Paragraph(escape('No registrado' if count is None else f"{_number(count)} {'episodio' if count==1 else 'episodios'}"),
                        ParagraphStyle('EpisodeCount',parent=styles['Right'],fontName=bold))])
        table=Table(rows,colWidths=[width*.68,width*.32],cornerRadii=[4]*4)
        table.setStyle(TableStyle([('ROWBACKGROUNDS',(0,0),(-1,-1),[panel,colors.white]),('VALIGN',(0,0),(-1,-1),'TOP'),
            ('LEFTPADDING',(0,0),(-1,-1),10),('RIGHTPADDING',(0,0),(-1,-1),10),
            ('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6)]))
        story.append(table);episodes=episode_rows(ml)
        if len(episodes)<=3:
            for event in episodes:text(f"{event['pattern']}: {_number(event['start_s'],3)}–{_number(event['end_s'],3)} s · {event['n_beats']} latidos · {event['sequence']}.",'Note')
        else:text(f'{len(episodes)} episodios; límites, duración y secuencias en el anexo.','Note')
        text('Patrones candidatos, no arritmias confirmadas. Excluidos e inválidos interrumpen las secuencias.','Note')
    else:text('No evaluadas: no hay etiquetas válidas suficientes o el módulo no está disponible.','Note')
    story.append(Spacer(1,8));story.append(section(6,'Métodos de análisis'))
    visual=report.get('filtering',{}).get('morphology_display')
    visual_text=(f"Butterworth {_number(visual['low'],2)}–{_number(visual['high'])} Hz · fase cero · {acq['unit']}" if visual else
                 f"Butterworth 0,5–40 Hz · orden 4 · fase cero · {acq['unit']}")
    if visual and visual.get('notch_frequencies'):visual_text+=' · notch '+', '.join(_number(n) for n in visual['notch_frequencies'])+' Hz'
    if params.get('invert'):visual_text+=' · polaridad invertida'
    acquisition_text=f'{device_label} · {lead_name}'
    if adaptation:
        sensor=str(adaptation['sensor_reference'])
        if not sensor.upper().startswith('ECG'):sensor='ECG '+sensor
        acquisition_text=(f"BITalino {sensor} rev. {adaptation['sensor_revision']} · {lead_name} · "
                          f"{_number(adaptation['vcc_v'],1)} V · ganancia nominal {_number(adaptation['gain'])}")
    detection=f"{report['detector']} · señal original a {_number(acq['sampling_rate_hz'])} Hz"
    if (report.get('detector_info') or {}).get('key')=='find_peaks':detection=f"{report['detector']} · rama de detección 0,5–40 Hz"
    route=(f"ADC→mV nominal · remuestreo {_number(adaptation['ml_fs'])} Hz · 29 características" if adaptation else
           'mV · 360 Hz · 29 características · DWT db4 nivel 4') if available else 'No ejecutada'
    if adaptation and not available:route=f"ADC→mV nominal · remuestreo {_number(adaptation['ml_fs'])} Hz · inferencia no ejecutada"
    model=ml.get('model') or {}
    model_text=('XGBoost '+str(model.get('runtime_version',''))+' · notch 60 Hz · Butterworth 0,5–40 Hz · sin normalización') if available else 'XGBoost no ejecutado'
    method_rows=[[p(label,'Overline'),p(description,'Note')] for label,description in (
        ('Adquisición',acquisition_text),('Visualización',visual_text),('Detección',detection),('Ruta de clasificación',route),('Modelo',model_text))]
    table=Table(method_rows,colWidths=[width*.24,width*.76])
    table.setStyle(TableStyle([('LINEBELOW',(0,0),(-1,-1),.5,border),('VALIGN',(0,0),(-1,-1),'TOP'),
        ('LEFTPADDING',(0,0),(-1,-1),0),('RIGHTPADDING',(0,0),(-1,-1),4),
        ('TOPPADDING',(0,0),(-1,-1),4),('BOTTOMPADDING',(0,0),(-1,-1),4)]))
    story.extend([table,Spacer(1,10)])
    scope=['Prototipo experimental. Detecciones automáticas; no constituyen diagnóstico.']
    if available:scope.append('Predicciones no validadas clínicamente; clases S y F de desempeño limitado.')
    if adaptation:scope.append('Conversión nominal sin calibración experimental; rendimiento externo BITalino no acreditado ni equivalencia con MLII.')
    elif acq['unit']=='ADC':scope.append('Amplitudes en cuentas ADC, sin calibración experimental en mV.')
    scope.append('La dispersión RR no equivale a HRV clínica. No sustituye triaje ni ECG diagnóstico de 12 derivaciones.')
    quality=report.get('quality_summary')
    if quality:
        counts=quality['window_counts']
        scope.append(f"Calidad técnica: {counts['invalid']} ventanas inválidas, {counts['compromised']} con advertencias y {counts['insufficient']} incompletas.")
    scope_rows=[p('Alcance de los resultados','Overline')]+[p(line,'Note') for line in scope]
    story.append(rounded([[scope_rows]]))
    from quality_ui import _TECHNICAL_NOTICES,_DOMAIN_NOTICE
    for caution in dict.fromkeys(report.get('cautions',[])):
        if caution not in _TECHNICAL_NOTICES and caution!=_DOMAIN_NOTICE and not (public and caution.startswith('REFERENCIA PÚBLICA MIT-BIH ')):
            text(caution,'Note')
    if len(episodes)>3:
        story.extend([PageBreak(),p('Anexo · episodios candidatos','PageTitle')])
        for e in episodes:
            story.append(KeepTogether([p(f"{e['episode']} · {e['pattern']}",'Overline'),
                p(f"{_number(e['start_s'],3)}–{_number(e['end_s'],3)} s · duración entre R {_number(e['duration_s'],3)} s · {e['n_beats']} latidos."),p(e['sequence'],'Note')]))
    def chrome(canvas,_doc):
        canvas.saveState();canvas.setFillColor(teal);canvas.rect(0,29.7*cm-7,21*cm,7,fill=1,stroke=0);canvas.restoreState()
        if canvas.getPageNumber()==1:_technical_metadata(canvas,evaluation)
    class NumberedCanvas(Canvas):
        def __init__(self,*args,**kwargs):super().__init__(*args,**kwargs);self._saved_pages=[]
        def showPage(self):self._saved_pages.append(dict(self.__dict__));self._startPage()
        def save(self):
            total=len(self._saved_pages)
            for state in self._saved_pages:
                self.__dict__.update(state)
                self.setStrokeColor(border);self.setLineWidth(.6);self.line(40,32,21*cm-40,32)
                self.setFont(body,8);self.setFillColor(muted)
                self.drawString(40,18,'IMPULSO / Análisis experimental de señales biomédicas')
                self.setFont(bold,8);self.setFillColor(navy);self.drawRightString(21*cm-40,18,f'{self.getPageNumber()} / {total}')
                if public:
                    self.setFont(body,6.5);self.drawString(40,7,f"MIT-BIH {acq.get('public_record','no registrado')} · Moody y Mark · ODC-By 1.0 · physionet.org/content/mitdb")
                Canvas.showPage(self)
            Canvas.save(self)
    doc.build(story,onFirstPage=chrome,onLaterPages=chrome,canvasmaker=NumberedCanvas)
    return out.getvalue()


