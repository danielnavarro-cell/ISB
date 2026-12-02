"""Experimental QRS scoring. Separate from historical Flask/feature matching."""
import csv
import json
from pathlib import Path
import numpy as np


def _events(values, strict=False):
    values = np.asarray(values)
    if (values.ndim != 1 or not np.isfinite(values).all() or
        np.any(values < 0) or np.any(values != np.floor(values))):
        raise ValueError("Eventos deben ser indices enteros no negativos finitos.")
    values = values.astype(np.int64)
    if np.any(np.diff(values) <= 0 if strict else np.diff(values) < 0):
        raise ValueError("Eventos desordenados o referencias duplicadas.")
    return values


def match_events(detected, reference, tolerance):
    """Maximum-cardinality ordered interval matching, earliest feasible first.

    O(N+M), inclusive tolerance. Each event may be used once. Duplicate
    predictions count as separate events (extras are FP); references must be
    unique. This maximizes TP but does NOT minimize total timing error among
    tied assignments. Real ambiguities are therefore visible in event tables.
    """
    p, r = _events(detected), _events(reference, strict=True)
    if not np.isfinite(tolerance) or tolerance < 0 or tolerance != int(tolerance):
        raise ValueError("Tolerancia debe ser un entero no negativo.")
    result = np.full(len(p), -1, dtype=int)
    i = j = 0
    while i < len(p) and j < len(r):
        if p[i] < r[j]-tolerance:
            i += 1
        elif r[j] < p[i]-tolerance:
            j += 1
        else:
            result[i] = j
            i += 1
            j += 1
    return result


def score_events(detected, reference, fs, tolerance_ms=50):
    """None means no valid reference; undefined ratios use None, not zero."""
    if reference is None:
        return None
    if not np.isfinite(fs) or fs <= 0 or not np.isfinite(tolerance_ms) or tolerance_ms < 0:
        raise ValueError("Frecuencia/tolerancia invalida.")
    p, r = _events(detected), _events(reference, strict=True)
    mapping = match_events(p, r, round(fs*tolerance_ms/1000))
    used = mapping >= 0
    tp = int(used.sum()); fp = len(p)-tp; fn = len(r)-tp
    error = (p[used]-r[mapping[used]])/fs*1000
    return dict(TP=tp, FP=fp, FN=fn,
                sensibilidad=tp/(tp+fn) if tp+fn else None,
                VPP=tp/(tp+fp) if tp+fp else None,
                F1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None,
                error_mediano_ms=float(np.median(error)) if len(error) else None,
                error_absoluto_mediano_ms=float(np.median(abs(error))) if len(error) else None)


def load_independent_reference(path, signal_sha256, fs, n_samples):
    """Require explicit independent-human provenance, matching source and scope.

    A declaration is not a cryptographic guarantee of independence. The
    experiment retains the declaration and checksum for review. No AI or
    algorithm predictions are silently promoted to ground truth.
    """
    path = Path(path)
    meta = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
    if (meta.get('origin') != 'human_manual_independent' or meta.get('blind') is not True or
        meta.get('completed') is not True or not meta.get('annotator') or
        meta.get('signal_sha256') != signal_sha256 or meta.get('fs') != fs or
        meta.get('n_samples') != n_samples):
        raise ValueError("Referencia no independiente o procedencia/alcance no verificados.")
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    samples = _events(np.array([float(row['sample']) for row in rows]), strict=True)
    if not len(samples) or samples[-1] >= n_samples:
        raise ValueError("Referencia vacia o fuera del archivo.")
    if any(abs(float(row['time_s'])-p/fs) > .5/fs for row,p in zip(rows,samples)):
        raise ValueError("Tiempos y muestras de referencia inconsistentes.")
    return samples
