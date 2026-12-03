"""Only P4 import, presentation and orchestration contracts; no ML evaluation."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from streamlit.testing.v1 import AppTest

from ecg_import import inspect_ecg_file, load_ecg_file
from features import compute_all_features
from filters import preprocess_ecg
from peak_detection import detect_r_peaks
from p4_charts import ecg_figure
from p4_pipeline import AnalysisConfig, analyze_file, display_indices, report_json, report_text, display_signal

ROOT = Path(__file__).resolve().parents[2]
REAL = ROOT / "Data" / "BASAL" / "BASALD1.txt"


@pytest.fixture(scope="module")
def content():
    return REAL.read_bytes()


@pytest.fixture(scope="module")
def result(content):
    return analyze_file(content, AnalysisConfig(scope='segment',duration_s=30,detector='find_peaks'))


def test_window_reader_matches_existing_parser_for_real_txt(content):
    before = hashlib.sha256(content).hexdigest()
    info = inspect_ecg_file(content)
    assert info["fs"] == 1000 and info["suggested_channel"] == "A2"
    for start, duration in [(0,30), (7.123,10), (55,30)]:
        legacy, fs, meta = load_ecg_file(content, start=start, seconds=duration)
        selected, selected_fs, selected_meta = load_ecg_file(content, start=start, seconds=duration, windowed=True)
        np.testing.assert_array_equal(selected, legacy)
        assert selected_fs == fs and selected_meta == meta
    assert hashlib.sha256(REAL.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("header", ["", "amplitud\n"])
def test_csv_header_samples_and_metadata(header):
    samples = np.arange(1500)+10
    data = (header+"\n".join(map(str,samples))).encode()
    info = inspect_ecg_file(data)
    signal, fs, meta = load_ecg_file(data, fs=100, start=2, seconds=5, windowed=True)
    np.testing.assert_array_equal(signal, samples[200:700])
    assert info["total_samples"] == 1500
    assert fs == 100 and meta["unit"] == "u. originales" and meta["file_duration_s"] == 15


@pytest.mark.parametrize("data", [b"", b"x,y\n1,2", b"# OpenSignals\n1\n2", b"\x89HDF\r\n"])
def test_bad_files_are_rejected(data):
    with pytest.raises(ValueError):
        inspect_ecg_file(data)


def test_bad_segments_rejected(content):
    for config in (AnalysisConfig(start_s=100), AnalysisConfig(duration_s=2), AnalysisConfig(channel="A6")):
        with pytest.raises(ValueError):
            analyze_file(content, config)
    for bad in ("nan", "inf", ""):
        data = ("amplitude\n"+"\n".join(["1"]*100+[bad]+["2"]*500)).encode()
        with pytest.raises(ValueError):
            analyze_file(data, AnalysisConfig(fs_csv=100, duration_s=6))


def test_orchestrator_preserves_existing_processing(content, result):
    raw, fs, _ = load_ecg_file(content, seconds=30)
    filtered = preprocess_ecg(raw, fs, mains=60)
    peaks, _ = detect_r_peaks(filtered, fs, max_bpm=200)
    expected = compute_all_features(peaks, fs)
    np.testing.assert_array_equal(result.raw, raw)
    np.testing.assert_array_equal(result.filtered, filtered)
    np.testing.assert_array_equal(result.peaks, peaks)
    np.testing.assert_array_equal(result.rr_table.rr_ms, expected["rr_intervals_ms"])
    assert result.metrics["bpm"] == expected["bpm"]
    assert result.metrics["n_peaks"] == expected["n_latidos"]
    assert result.metrics["n_rr"] == len(peaks)-1
    assert result.aami_labels is None and result.aami_provenance is None
    assert result.config.duration_s == 30


def test_display_keeps_peak_samples_and_never_changes_analysis(result):
    original = result.raw.copy()
    indices = display_indices(result, 0, 30, max_points=800)
    assert len(indices) <= 800
    assert set(result.peaks).issubset(set(indices))
    assert np.argmin(result.raw) in indices and np.argmax(result.raw) in indices
    visual=display_signal(result)
    assert np.argmin(visual) in indices and np.argmax(visual) in indices
    np.testing.assert_array_equal(display_indices(result, 2, 2.5), np.arange(2000,2501))
    fig = ecg_figure(result, 5, 10)
    peaks = result.peaks[(result.peaks>=5000)&(result.peaks<=10000)]
    np.testing.assert_array_equal(fig.data[2].x, peaks/result.fs)
    np.testing.assert_array_equal(fig.data[2].y, visual[peaks])
    np.testing.assert_array_equal(result.raw, original)


def test_report_matches_available_results_and_has_no_invented_labels(result):
    report = json.loads(report_json(result, "BASAL D1"))
    assert report["metrics"] == result.metrics
    assert report["acquisition"]["sampling_rate_hz"] == result.fs
    assert report["source_sha256"] == hashlib.sha256(REAL.read_bytes()).hexdigest()
    assert report["aami_status"] == "no_disponible"
    assert report["rhythm_patterns_status"].startswith("no_evaluados")
    assert len(report["rr_intervals"]) == result.metrics["n_rr"]
    assert "raw" not in report and "headers" not in report["acquisition"]
    assert "AAMI: no disponible" in report_text(result).decode()


def test_inversion_and_shortened_tail_are_explicit(content):
    config = AnalysisConfig(scope='segment',start_s=55, duration_s=30, mains_hz=0, invert=True)
    result = analyze_file(content, config)
    np.testing.assert_array_equal(result.filtered, preprocess_ecg(-result.raw,result.fs,mains=0))
    assert result.acquisition["duration_s"] < 30
    assert any("final del archivo" in w for w in result.warnings)


def test_empty_detection_is_missing_metrics_not_zero_rate(result):
    # A no-peak recording still has a valid signal but no RR-based metrics.
    from unittest.mock import patch
    with patch("qrs_integration.peak_detection.detect_r_peaks", return_value=(np.array([],dtype=int), {})):
        empty = analyze_file(REAL.read_bytes(), AnalysisConfig(detector='find_peaks'))
    assert empty.metrics["bpm"] is None and empty.metrics["mean_rr_ms"] is None
    assert empty.metrics["sdnn_rr_ms"] is None and empty.metrics["n_peaks"] == 0
    assert json.loads(report_json(empty))["metrics"]["bpm"] is None


def test_streamlit_navigation_and_visualization_only(tmp_path, monkeypatch):
    # Full-record metrics must survive viewport changes and navigation.
    from workflow_runtime import runtime
    monkeypatch.setenv("IMPULSO_PRIVATE_DIR",str(tmp_path))
    monkeypatch.setenv("IMPULSO_MODE","demo")
    monkeypatch.setenv("IMPULSO_MAIL_MODE","mock")
    _,store,_ = runtime()
    store.create_demo_account('operator','test-password-1234','Operador ficticio')
    token = store.login('operator','test-password-1234')
    eid = store.create(token,dict(first_name='Persona',last_name='Ficticia',age=30,email=''),True,True)
    at = AppTest.from_file(str(ROOT/"Software_"/"app.py"), default_timeout=20).run()
    at.session_state['auth_token']=token
    at.session_state['evaluation_id']=eid
    at.session_state['route']='Análisis'
    at.run()
    assert not at.exception
    from workflow_runtime import synthetic_ecg
    at.file_uploader[0].upload('fixture.csv',synthetic_ecg()).run()
    assert not any(n.key in ('start','duration') for n in at.number_input)
    next(b for b in at.button if b.label=='Analizar registro completo').click().run()
    assert not at.exception and len(at.metric) == 4
    result = at.session_state["analysis"]
    assert result.fs == 1000 and result.acquisition["samples"] == 30000
    at.segmented_control(key="section").set_value("Intervalos RR").run()
    assert not at.exception and len(at.dataframe) == 1
    at.segmented_control(key="section").set_value("Clasificación y ritmo").run()
    assert not at.exception and len(at.table)==0
    assert any(message.value==result.classification_info['reason'] for message in at.info)
    assert len(at.get("download_button")) == 0
    assert at.session_state["analysis"].source_sha256 == result.source_sha256
    at.segmented_control(key='section').set_value('Señal ECG').run()
    at.slider(key='viewport_1').set_value((5.,7.)).run()
    assert not at.exception and at.session_state['analysis'].metrics==result.metrics
    assert len(at.get('plotly_chart'))==2
    at.session_state['cleanup_request']=True
    at.run()
    assert not at.exception and at.session_state["analysis"] is None
