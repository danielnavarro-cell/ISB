"""Exact technical assertions independent of visual PDF wording/rounding."""
import json
from xml.etree import ElementTree as ET


def technical_report(reader):
    metadata=ET.fromstring(reader.trailer['/Root']['/Metadata'].get_data())
    return json.loads(metadata.find('.//{urn:impulso:technical:1}technicalSnapshot').text)['report']
