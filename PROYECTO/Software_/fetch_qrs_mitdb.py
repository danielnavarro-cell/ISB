"""Fetch only 60 s of MLII and beat references for strict MIT-BIH DS2.

Writes an experiment cache, never the ECG originals or classifier datasets.
Run explicitly; comparison itself never downloads silently.
"""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import argparse
import hashlib
import json
import numpy as np
import wfdb
from data_loader import get_split
from validation import BEAT_SYMBOLS

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT/'resultados_bitalino/tarea_03/cache_mitdb'


def fetch(record, cache):
    target = cache/f'{record}.npz'
    if target.exists():
        return record, 'cached'
    record_data = wfdb.rdrecord(record, pn_dir='mitdb', sampto=60*360)
    ann = wfdb.rdann(record, 'atr', pn_dir='mitdb', sampto=60*360)
    ch = record_data.sig_name.index('MLII')
    signal = record_data.p_signal[:,ch]
    if record_data.fs != 360 or len(signal) != 21600 or not np.isfinite(signal).all():
        raise ValueError(f'Unexpected record format {record}')
    mask = np.array([s in BEAT_SYMBOLS for s in ann.symbol])
    refs = ann.sample[mask]
    symbols = np.asarray(ann.symbol)[mask]
    np.savez_compressed(target, signal=signal, fs=360, reference=refs, symbols=symbols)
    metadata = dict(record=record, source='PhysioNet mitdb 1.0.0', lead='MLII',
                    unit=record_data.units[ch], start_s=0, end_s=60,
                    signal_sha256=hashlib.sha256(signal.astype('<f8').tobytes()).hexdigest(),
                    annotation_sha256=hashlib.sha256(refs.astype('<i8').tobytes()+','.join(symbols).encode()).hexdigest())
    target.with_suffix('.json').write_text(json.dumps(metadata,indent=2),encoding='utf-8')
    return record, 'downloaded'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache',type=Path,default=DEFAULT_CACHE)
    args=parser.parse_args();args.cache.mkdir(parents=True,exist_ok=True)
    records=get_split('mitbih')[1]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[pool.submit(fetch,r,args.cache) for r in records]
        for future in futures:
            print(*future.result(),flush=True)


if __name__=='__main__':main()
