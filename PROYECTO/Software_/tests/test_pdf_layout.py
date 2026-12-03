"""Presentation only: complete content, attached headings and immutable snapshot."""
from io import BytesIO
import json
import re
from xml.etree import ElementTree as ET
import pytest
from pypdf import PdfReader
from pdf_report import build_pdf
from test_evaluation_flow import setup

@pytest.mark.parametrize('extended',[False,True])
def test_pdf_headings_stay_with_drawings_and_content_is_preserved(setup,extended):
    store,token,_,eid=setup
    record=store.get(token,eid)
    if extended:
        record['person']['last_name']='Identidad ficticia de prueba de longitud ampliada'
        record['report']['cautions']+=['Advertencia técnica de prueba: revisar el registro completo. '*5]*8
    before=json.dumps(record,sort_keys=True)
    reader=PdfReader(BytesIO(build_pdf(record)))
    pages=[p.extract_text() for p in reader.pages]
    if not extended:assert len(pages)==2
    for text in pages:
        headings=sum(h in text for h in ['Vista general del ECG','Segmento ECG · primeros hasta 10 segundos'])
        assert text.count('Original')==headings
    combined=re.sub(r'\s+','', ''.join(pages))
    metadata=ET.fromstring(reader.trailer['/Root']['/Metadata'].get_data())
    snapshot=json.loads(metadata.find('.//{urn:impulso:technical:1}technicalSnapshot').text)
    assert snapshot==dict(evaluation_id=eid,report=record['report'])
    from quality_ui import _TECHNICAL_NOTICES
    for caution in record['report']['cautions']:
        if caution not in _TECHNICAL_NOTICES:assert re.sub(r'\s+','',caution) in combined
    for value in (eid,record['report']['analysis_id'],record['report']['source_sha256']):
        assert value in json.dumps(snapshot) and value not in combined
    assert json.dumps(record,sort_keys=True)==before


def test_results_precede_global_chart_and_detail_is_on_second_page(setup):
    store,token,_,eid=setup
    record=store.get(token,eid)
    reader=PdfReader(BytesIO(build_pdf(record)))
    first,second=[page.extract_text() for page in reader.pages]
    assert first.index('Mediciones del registro')<first.index('Clasificación experimental')<first.index('Vista general del ECG')
    assert 'Segmento ECG' in second and 'Métodos de análisis' in second
    assert record['report']['source_sha256'] not in first+second


def test_public_reference_does_not_attribute_ecg_to_administrative_person(setup):
    store,token,_,eid=setup
    record=store.get(token,eid)
    record['report']['source_kind']='public_reference'
    record['report']['acquisition']['public_record']='101'
    record['person'].update(first_name='NO_ATRIBUIR',last_name='IDENTIDAD_ADMINISTRATIVA')
    text=''.join(page.extract_text() for page in PdfReader(BytesIO(build_pdf(record))).pages)
    assert 'MIT-BIH' in text and 'no corresponde a la persona' in text
    assert 'NO_ATRIBUIR' not in text and 'IDENTIDAD_ADMINISTRATIVA' not in text


def test_reference_design_sections_page_totals_and_model_counts(setup):
    store,token,_,eid=setup
    record=store.get(token,eid)
    # Rendering fixture only: these counts are never predictions on a person.
    record['report']['classification']=dict(available=True,family='xgboost',detected=5,classified=4,excluded=1,
        class_counts=dict(N=1,S=1,V=1,F=1),model=dict(runtime_version='fixture-only'),patterns=dict(available=False))
    before=json.dumps(record,sort_keys=True)
    pages=PdfReader(BytesIO(build_pdf(record))).pages
    assert len(pages)==2
    first,second=[page.extract_text() for page in pages]
    assert '1 / 2' in first and '2 / 2' in second
    for number in ('01','02','03'):assert number in first
    for number in ('04','05','06'):assert number in second
    assert '4 clasificados' in first and '1 excluidos' in first and '80,00 % de cobertura' in first
    assert first.count('25,00 %')==4
    assert 'Detalle del trazado y ritmo' in second and 'Alcance de los resultados' in second
    assert json.dumps(record,sort_keys=True)==before


def test_chart_legend_does_not_draw_outside_its_reserved_height():
    from reportlab.graphics.shapes import String
    from pdf_report import ecg_drawing
    plot=dict(time=[0.,1.,2.],raw=[0.,1.,0.],filtered=[0.,1.,0.],r_time=[1.],r_amp=[1.],
              ml_time=[1.],ml_amp=[1.],ml_label=['S'],excluded_time=[2.],excluded_amp=[0.])
    for overview in (False,True):
        drawing=ecg_drawing(plot,'ADC',scale=1,overview=overview)
        for item in drawing.contents:
            if isinstance(item,String):assert 0<=item.y and item.y+item.fontSize<=drawing.height
        labels=[item.text for item in drawing.contents if isinstance(item,String)]
        assert '× Excluido' in labels
        assert not any('predicciones experimentales;' in label or 'Vista general:' in label for label in labels)
