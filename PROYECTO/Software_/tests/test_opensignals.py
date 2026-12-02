import io
import json
import numpy as np
import pytest
from ecg_import import load_ecg_file
from filters import preprocess_ecg
from server import app, run_pipeline


def recording(fs=1000, n=15000, sensors=None, channels=None):
    t = np.arange(n) / fs
    ecg = 512 + 100 * np.sin(2 * np.pi * 1.2 * t)
    header = {"device": {"sampling rate": fs, "column": ["nSeq", "I1", "I2", "O1", "O2", "A1", "A2"], "channels": channels or [1, 2], "sensor": sensors or ["EDA", "ECG"], "convertedValues": 0}}
    rows = np.column_stack([np.arange(n) % 16, np.zeros((n, 4)), np.ones(n), ecg])
    body = io.StringIO()
    np.savetxt(body, rows, delimiter="\t")
    return ("# OpenSignals Text File Format\n# " + json.dumps(header) + "\n# EndOfHeader\n" + body.getvalue()).encode(), ecg


def test_opensignals_uses_header_rate_and_ecg_column():
    content, expected = recording()
    x, fs, meta = load_ecg_file(content, fs=360, start=2, seconds=5)
    assert fs == 1000
    np.testing.assert_allclose(x, expected[2000:7000])
    assert meta["channel"] == "A2"
    assert meta["unit"] == "ADC"


def test_explicit_channel_and_ambiguous_sensor():
    content, expected = recording(sensors=["unknown", "unknown"])
    with pytest.raises(ValueError, match="ECG"):
        load_ecg_file(content)
    x, _, _ = load_ecg_file(content, channel="A2")
    np.testing.assert_allclose(x, expected)
    with pytest.raises(ValueError):
        load_ecg_file(content, channel="A6")


@pytest.mark.parametrize("header", ["", "amplitud\n"])
def test_csv_keeps_first_numeric_sample(header):
    values = np.arange(500) + 10
    content = (header + "\n".join(map(str, values))).encode()
    x, fs, _ = load_ecg_file(content, fs=100, seconds=5)
    np.testing.assert_array_equal(x, values)


@pytest.mark.parametrize("fs", [100, 1000])
def test_filters_are_finite_and_attenuate_high_frequency(fs):
    t = np.arange(10 * fs) / fs
    signal = np.sin(2*np.pi*5*t) + np.sin(2*np.pi*45*t)
    out = preprocess_ecg(signal, fs)
    assert np.isfinite(out).all()
    core = slice(fs, -fs)
    def amplitude(freq):
        return abs(np.mean(out[core] * np.exp(-2j*np.pi*freq*t[core])))
    # 45 Hz is close to the 40 Hz transition: require at least 3x attenuation.
    assert amplitude(5) > 3 * amplitude(45)


def test_api_upload_and_input_errors():
    content, _ = recording()
    client = app.test_client()
    response = client.post("/api/upload", data={"file": (io.BytesIO(content), "ecg.txt"), "seconds": "5"})
    assert response.status_code == 200
    data = response.get_json()
    assert data["fs"] == 1000
    assert len(data["raw"]) == 5000
    assert data["validation"] is None
    assert data["acquisition"]["unit"] == "ADC"
    for fields in ({"fs": "bad"}, {"start": "nan"}, {"mains": "99"}, {"polarity": "0"}, {"seconds": "nan"}, {"start": "9999"}):
        response = client.post("/api/upload", data={"file": (io.BytesIO(content), "ecg.txt"), **fields})
        assert response.status_code == 400
        assert "error" in response.get_json()
    assert client.post("/api/upload").status_code == 400


def test_invalid_amplitudes_and_short_recordings():
    for value in ("nan", "inf", ""):
        content = ("amplitude\n" + "\n".join(["1"] * 100 + [value] + ["2"] * 500)).encode()
        with pytest.raises(ValueError):
            load_ecg_file(content, fs=100, seconds=6)
    with pytest.raises(ValueError):
        load_ecg_file(b"amplitude\n1\n2\n", fs=100)
    with pytest.raises(ValueError):
        load_ecg_file(b"amplitude\n" + b"1\n" * 500, fs=100)


def test_downsample_limit():
    x = np.sin(np.arange(60000) / 20)
    data = run_pipeline(x, 1000)
    assert len(data["raw"]) <= 25000
    assert all(0 <= p < len(data["filtered"]) for p in data["peaks"])
