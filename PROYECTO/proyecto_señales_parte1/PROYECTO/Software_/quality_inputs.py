"""Sanitized optional quality context; reuse the validated OpenSignals inspector.

Reads ONLY a sequence column in addition to the ECG already imported. No device
identifier/date/header is returned or persisted. No ADC→mV conversion.
"""
import io
import json
import numpy as np
from ecg_import import inspect_ecg_file

BITALINO_ENCODING_SOURCE='https://github.com/BITalinoWorld/python-api/blob/master/bitalino.py'


def quality_inputs(content, acquisition):
    if acquisition.get('unit')!='ADC' or acquisition.get('channel') is None:
        return {},None
    info=inspect_ecg_file(content)
    if info['format']!='OpenSignals':return {},None
    device=next(iter(json.loads(next(h[1:].strip() for h in info['headers'] if h[1:].strip().startswith('{'))).values()))
    columns=device.get('column',[]);resolution=device.get('resolution',[])
    channel=acquisition['channel'];metadata={};counter=None
    if channel not in columns or len(set(columns))!=len(columns):return {},None
    if len(resolution)==len(columns):
        bits=resolution[columns.index(channel)]
    elif len(resolution)==len(device.get('channels',[])) and channel.startswith('A'):
        channels=device['channels'];number=int(channel[1:])
        bits=resolution[channels.index(number)] if number in channels else None
    else:bits=None
    if isinstance(bits,int) and not isinstance(bits,bool):metadata['adc_resolution_bits']=bits
    # Deliberately narrow supported encoding, documented in the manufacturer's
    # API: unsigned 10-bit A1–A4, 6-bit A5/A6 and 4-bit modulo sequence counter.
    native=(device.get('device')=='bitalino_rev' and device.get('convertedValues',0)==0)
    expected=10 if channel in ('A1','A2','A3','A4') else 6
    if native and bits==expected:
        metadata.update(adc_min=0,adc_max=2**bits-1,adc_range_source=BITALINO_ENCODING_SOURCE)
    else:
        metadata['note']='Rango ADC no acreditado para este dispositivo/canal; saturación no evaluada.'
    if native and 'nSeq' in columns and len(resolution)==len(columns) and resolution[columns.index('nSeq')]==4:
        try:
            seq=np.loadtxt(io.BytesIO(content),comments='#',usecols=(columns.index('nSeq'),),ndmin=1)
            if not (np.isfinite(seq).all() and np.all(seq==np.floor(seq)) and np.all((seq>=0)&(seq<16))):
                raise ValueError('Contador fuera de rango')
            first=round(acquisition['start_s']*info['fs']);count=acquisition['samples']
            if len(seq)!=info['total_samples'] or len(seq[first:first+count])!=count:
                raise ValueError('Contador no alineado')
            counter=seq[first:first+count].astype(np.int64)
            counter.setflags(write=False)
            metadata.update(counter_modulus=16,counter_source=BITALINO_ENCODING_SOURCE)
        except (ValueError,TypeError,IndexError):
            metadata['note']='No se pudo acreditar el contador; continuidad no evaluada, sin inferir pérdidas.'
    return metadata,counter
