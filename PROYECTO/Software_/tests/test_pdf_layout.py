"""Presentation only: complete content, attached headings and immutable snapshot."""
from io import BytesIO
import json
import re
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
        headings=sum(h in text for h in ['Vista global del registro analizado','Detalle: primeros hasta 10 s'])
        assert text.count('Original | Filtrado | Candidatos R (sin verificar)')==headings
    combined=re.sub(r'\s+','', ''.join(pages))
    for caution in record['report']['cautions']:
        assert re.sub(r'\s+','',caution) in combined
    for value in (eid,record['report']['analysis_id'],record['report']['source_sha256']):
        assert value in combined
    assert json.dumps(record,sort_keys=True)==before
