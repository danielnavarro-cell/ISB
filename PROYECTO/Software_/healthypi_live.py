"""P4-LIVE-01B CLI: replay first, then explicit COM8 capture with causal DSP.

The verified 01A reader is unchanged. A read-only tap forwards each actual USB
read to processing before returning it to the recorder. No UI or model loading.
"""
import argparse
import csv
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import time
from importlib.metadata import version

import numpy as np

from healthypi_reader import SerialConnection, capture, verify_capture
from healthypi_processing import Frequency, LiveConfig, WireProcessor, filter_response


def write_json(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')


def write_csv(path,rows,fields):
    with path.open('x',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def export_results(wire,output,summary):
    """Only new local artifacts. Original capture/reference files stay read-only."""
    names=['healthypi_processing.py','healthypi_live.py','healthypi_protocol.py',
           'healthypi_reader.py','ecg_replay.py','ecg_quality.py']
    summary['source_sha256']={n:hashlib.sha256(Path(__file__).with_name(n).read_bytes()).hexdigest() for n in names}
    summary['versions']={n:version(n) for n in ('numpy','scipy','pyserial')}
    write_json(output/'resultados.json',summary)
    for i,engine in enumerate(wire.engines):
        dest=output/f'fs_{engine.fs:g}_{i}'
        dest.mkdir(exist_ok=False)
        raw,filtered=engine.raw,engine.filtered
        write_json(dest/'resumen.json',engine.summary())
        write_json(dest/'respuesta_filtro.json',filter_response(engine.fs,engine.config.notch_hz))
        write_json(dest/'calidad.json',[asdict(w) for w in engine.quality_windows()])
        events=engine.event_table()
        fields=list(events[0]) if events else ['event_index','received_sample','confirmed_received_sample','segment_id','nominal_time_s','rr_previous_ms']
        write_csv(dest/'picos_rr.csv',events,fields)
        write_csv(dest/'senal.csv',
                  (dict(received_index=n,nominal_time_s=n/engine.fs,original_adc=int(x),filtered_adc_derived=float(y))
                   for n,(x,y) in enumerate(zip(raw,filtered))),
                  ['received_index','nominal_time_s','original_adc','filtered_adc_derived'])
        if len(raw):
            # Scientific artifact only; no plotting/UI in the causal processing path.
            os.environ.setdefault('MPLCONFIGDIR',str((output/'.matplotlib').resolve()))
            import matplotlib
            matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            fig,axes=plt.subplots(2,1,figsize=(12,6))
            for ax,(start,stop) in zip(axes,[(0,len(raw)),(min(round(5*engine.fs),len(raw)-1),min(round(10*engine.fs),len(raw)))]):
                t=np.arange(start,stop)/engine.fs
                ax.plot(t,raw[start:stop],color='gray',alpha=.5,lw=.6,label='Original ADC')
                ax.plot(t,filtered[start:stop],lw=.7,label='Filtrado causal (ADC derivadas)')
                peaks=engine.peaks[(engine.peaks>=start)&(engine.peaks<stop)]
                ax.scatter(peaks/engine.fs,filtered[peaks],s=12,c='red',label='Maximos provisionales sin verificar')
                for w in engine.quality_windows():
                    if w.status in ('compromised','invalid') and w.start_sample<stop and w.end_sample>start:
                        ax.axvspan(max(start,w.start_sample)/engine.fs,min(stop,w.end_sample)/engine.fs,color='orange',alpha=.2)
                ax.set_xlabel('Tiempo nominal con fs configurada (s); no certificado')
                ax.set_ylabel('Cuentas / cuentas derivadas')
                ax.legend(fontsize=7,loc='upper right')
            fig.suptitle(f'HealthyPi experimental; fs={engine.fs:g} ({engine.config.frequency.source}); notch={engine.config.notch_hz}')
            fig.tight_layout()
            fig.savefig(dest/'ecg.png',dpi=150)
            plt.close(fig)


def replay_capture(directory,configs,output):
    directory,output=Path(directory),Path(output)
    verified=verify_capture(directory)
    meta=json.loads((directory/'metadata.json').read_text(encoding='utf-8'))
    output.mkdir(parents=True,exist_ok=False)
    wire=WireProcessor(meta['capture_id'],configs)
    with (directory/'raw.bin').open('rb') as raw,(directory/'reads.jsonl').open(encoding='utf-8') as receipts:
        for line in receipts:
            receipt=json.loads(line)
            if raw.tell()!=receipt['byte_offset']:
                raise ValueError('Input read receipts are misaligned.')
            wire.feed(raw.read(receipt['bytes']),receipt['elapsed_s'])
    if wire.received!=verified['received_ecg_samples']:
        raise ValueError('Decoder and processing sample counts differ.')
    summary=wire.finish()
    summary.update(mode='replay_01a_real_capture',source_capture=str(directory),
                   source_raw_sha256=meta['raw_sha256'],provenance=meta['provenance'])
    export_results(wire,output,summary)
    return wire,summary


class ProcessingTap:
    """No port ownership or writes. One recorder and one shared byte stream.

    01A assigns capture_id before the first read; the tap binds to that identity.
    tap times mark USB read completion, while recorder receipts follow tap DSP.
    Neither host clock is a device acquisition timestamp.
    """
    def __init__(self,source,capture_directory,configs,clock=time.monotonic):
        self.source=source
        self.capture_directory=Path(capture_directory)
        self.configs=configs
        self.clock=clock
        self.began=clock()
        self.wire=None
        self.processing_error=None

    def read(self,size):
        data=self.source.read(size)
        received=self.clock()-self.began
        if self.processing_error is None:
            try:
                if self.wire is None:
                    meta=json.loads((self.capture_directory/'metadata.json').read_text(encoding='utf-8'))
                    self.wire=WireProcessor(meta['capture_id'],self.configs)
                self.wire.feed(data,received)
            except Exception as exc:
                # Acquisition has priority: return already-read bytes to the
                # unchanged recorder, freeze DSP, and report its failure later.
                self.processing_error=type(exc).__name__
        return data


def live_capture(port,configs,output,seconds,*,openview_closed=False):
    output=Path(output)
    if output.exists():
        raise FileExistsError('Select a NEW output directory.')
    if not np.isfinite(seconds) or not 0<seconds<=3600:
        raise ValueError('seconds must be in (0,3600].')
    # Keep port ownership in the verified 01A context manager.
    with SerialConnection(port,openview_closed=openview_closed) as source:
        output.mkdir(parents=True,exist_ok=False)
        tap=ProcessingTap(source,output/'wire_capture',configs)
        error=None
        try:
            meta=capture(tap,output/'wire_capture',seconds,provenance=dict(kind='serial_real',port=port,
                         hardware='HealthyPi 5 declared by operator',read_source='causal_tap_before_recorder'))
            status=meta['status'] if meta['status'] in ('completed','interrupted') else 'failed'
        except Exception as exc:
            error=type(exc).__name__
            status='disconnected' if isinstance(exc,OSError) else 'failed'
        if tap.processing_error is not None:
            status,error='failed',tap.processing_error
        if tap.wire is None:
            write_json(output/'resultados.json',dict(status=status,error_type=error,received_samples=0,
                        note='No processed batches. Recorder metadata retains any read failure.'))
            return None,dict(status=status,error_type=error)
        summary=tap.wire.finish(status)
        summary.update(mode='live_serial',status=status,error_type=error,
                       reconnect_policy='new capture and new filter/detector/quality state; never splice RR',
                       host_time_origin='tap created before recorder; not device acquisition time')
        export_results(tap.wire,output,summary)
    return tap.wire,summary


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=['replay','live'])
    p.add_argument('--capture',type=Path)
    p.add_argument('--port',default='COM8')
    p.add_argument('--openview-closed',action='store_true')
    p.add_argument('--seconds',type=float,default=60)
    p.add_argument('--fs',type=float,nargs='+',required=True)
    p.add_argument('--fs-source',choices=['verified_spec','manual','estimate'],required=True)
    p.add_argument('--fs-evidence',required=True)
    p.add_argument('--notch',type=int,choices=[0,50,60],default=0)
    p.add_argument('--notch-reviewed',action='store_true')
    p.add_argument('--invert',action='store_true')
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args(argv)
    if len(set(args.fs))!=len(args.fs):
        p.error('Duplicate frequency scenarios.')
    configs=[LiveConfig(Frequency(fs,args.fs_source,args.fs_evidence),notch_hz=args.notch,
                        notch_reviewed=args.notch_reviewed,invert=args.invert) for fs in args.fs]
    if args.mode=='replay':
        if args.capture is None:p.error('--capture is required for replay.')
        _,summary=replay_capture(args.capture,configs,args.output)
    else:
        _,summary=live_capture(args.port,configs,args.output,args.seconds,openview_closed=args.openview_closed)
    print(json.dumps(summary,ensure_ascii=True,indent=2))
    return 0 if summary.get('status','completed')=='completed' else 2


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except (OSError,ValueError,RuntimeError) as exc:
        raise SystemExit(f'HealthyPi causal processing stopped: {exc}')
