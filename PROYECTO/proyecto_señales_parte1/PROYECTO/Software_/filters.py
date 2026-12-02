"""Filtrado de ECG para análisis exploratorio por ventanas."""
import numpy as np
from scipy.signal import butter, sosfiltfilt, filtfilt, iirnotch


def bandpass_filter(signal, fs, lowcut=0.5, highcut=40.0, order=4):
    if not 0 < lowcut < highcut < fs / 2:
        raise ValueError("La frecuencia de muestreo no permite el pasa-banda de 0.5–40 Hz.")
    sos = butter(order, [lowcut, highcut], btype="bandpass", fs=fs, output="sos")
    return sosfiltfilt(sos, signal)


def notch_filter(signal, fs, freq=60.0, quality=30.0):
    if freq >= fs / 2:
        return np.asarray(signal, dtype=float).copy()
    b, a = iirnotch(freq, quality, fs=fs)
    return filtfilt(b, a, signal)


def preprocess_ecg(signal, fs, mains=60):
    """Notch opcional (50/60 Hz), seguido de pasa-banda de 0.5–40 Hz.

    El filtrado de fase cero usa la ventana completa; no es un filtro en vivo.
    Un notch por encima de Nyquist se omite, sin corregir aliasing previo.
    """
    if mains not in (0, 50, 60):
        raise ValueError("La interferencia de red debe ser 0, 50 o 60 Hz.")
    x = np.asarray(signal, dtype=float)
    if mains:
        x = notch_filter(x, fs, freq=mains)
    return bandpass_filter(x, fs)


# P1 display branch, integrated independently of the unchanged detection path.
from dataclasses import dataclass, field, asdict
from scipy.signal import bessel, medfilt, tf2sos, welch


@dataclass
class BandPlan:
    fs: float
    low: float
    high: float
    mains_hz: int
    source: str | None
    analog_band: tuple | None = None
    analog_band_verified: bool = False
    family: str = 'butterworth_zero_phase'
    adaptive: bool = False
    indicators: dict = field(default_factory=dict)
    limitations: list = field(default_factory=list)
    notch_frequencies: list = field(default_factory=list)

    def as_dict(self):
        return {**asdict(self), 'clinical_validation': False,
                'amplitude_calibration_performed': False}


def plan_band(fs, source=None, analog_band=None, mains=0, low=.05):
    """Plan digital limits; device-family names are not calibration evidence.

    An explicit analog_band must come from documented acquisition metadata.
    BITalino without a confirmed sensor revision retains a conservative 40 Hz
    display cap; this is an assumption, not a measured analog specification.
    """
    if isinstance(fs, (bool, np.bool_)) or not np.isfinite(fs) or not 100 <= fs <= 10000:
        raise ValueError('Frecuencia incompatible con la visualización ECG.')
    if mains not in (0,50,60) or not np.isfinite(low) or low <= 0:
        raise ValueError('Notch o corte inferior inválido.')
    band = None
    if analog_band is not None:
        a = np.asarray(analog_band,dtype=float)
        if a.shape != (2,) or not np.isfinite(a).all() or not 0 <= a[0] < a[1]:
            raise ValueError('La banda de adquisición documentada no es válida.')
        band = tuple(map(float,a))
    high = min(150., .45*fs, band[1] if band else 150.)
    limitations = ['Visualización experimental; no valida amplitudes, ST ni límites clínicos QRS.']
    if band is None:
        limitations.append('Banda analógica no acreditada para esta adquisición.')
        if source == 'bitalino':
            high = min(high,40.)
            limitations.append('Límite conservador de 40 Hz por familia BITalino; revisión del sensor pendiente.')
    elif band[0] > low:
        limitations.append(f'La adquisición documentada limita componentes inferiores a {band[0]:g} Hz; el software no las recupera.')
    if high == .45*fs:
        limitations.append('Corte superior limitado a 0,45·fs; no acredita la banda analógica.')
    if not low < high:
        raise ValueError('Los cortes solicitados no dejan una banda digital válida.')
    if mains and mains >= fs/2:
        limitations.append('Notch omitido por estar en o sobre Nyquist.')
    return BandPlan(float(fs),float(low),float(high),int(mains),source,band,band is not None,
                    limitations=limitations)


def bitalino_adc_to_mv(adc, *, n_bits, vcc, gain, verified=False, evidence=''):
    """Conditional PLUX transfer: explicit verified parameters, never defaults."""
    if verified is not True or not isinstance(evidence,str) or not evidence.strip():
        raise ValueError('Se requiere calibración acreditada del sensor/canal y su procedencia.')
    if isinstance(n_bits,bool) or not isinstance(n_bits,(int,np.integer)) or not 1 <= n_bits <= 32:
        raise ValueError('Resolución ADC inválida.')
    if any(isinstance(v,bool) or not np.isfinite(v) or v <= 0 for v in (vcc,gain)):
        raise ValueError('Vcc y ganancia deben ser parámetros verificados positivos.')
    x=np.asarray(adc,dtype=float)
    if not np.isfinite(x).all() or np.any(x<0) or np.any(x>2**n_bits-1) or np.any(x!=np.floor(x)):
        raise ValueError('Cuentas ADC fuera del rango entero declarado.')
    return (x/2**n_bits-.5)*vcc/gain*1000.


def _display_input(signal):
    x=np.asarray(signal,dtype=float)
    if x.ndim!=1 or len(x)<32 or not np.isfinite(x).all():
        raise ValueError('La visualización requiere una señal 1D finita con al menos 32 muestras.')
    return x


def wander_index(x, fs):
    """P1 baseline variability proxy, in input units; not a clinical ST measure."""
    x=_display_input(x)
    hp=butter(1,.05,btype='high',fs=fs,output='sos')
    y=sosfiltfilt(hp,x,padlen=min(len(x)-1,round(fs/.05)))
    # Median padding in P1 is retained; short-window effects remain experimental.
    return float(np.std(medfilt(medfilt(y,round(.2*fs)|1),round(.6*fs)|1)))


def emg_fraction(x, fs, mains=0, high=None):
    """P1 high-frequency power ratio; cannot identify EMG from PSD alone."""
    x=_display_input(x)
    high=.45*fs if high is None else high
    f,p=welch(x,fs=fs,nperseg=min(len(x),round(4*fs)))
    keep=(f>=.5)&(f<=high)
    for k in range(1,6):
        if mains:keep &= abs(f-k*mains)>2
    total=p[keep].sum()
    return float(p[keep & (f>=40)].sum()/total) if total>0 else 0.


def _display_notches(plan):
    # Only documented mains/harmonics within the displayed band; no unused
    # high-frequency cascade and no automatic near-Nyquist HealthyPi notch.
    secs=[];k=1
    while plan.mains_hz and k*plan.mains_hz < min(plan.high,.48*plan.fs):
        frequency=k*plan.mains_hz
        secs.append(tf2sos(*iirnotch(frequency,30,fs=plan.fs)))
        plan.notch_frequencies.append(frequency);k+=1
    return secs


def filter_morphology(signal, fs, mains=0, source=None, analog_band=None,
                      unit='u. originales', *, adaptive=False):
    """P1 HP Butterworth(1,.05) + LP Butterworth(4,cap), offline SOS.

    Experimental adaptive rules (.15 mV baseline, .05 HF power fraction) are
    opt-in. ADC is never silently converted or assigned physical thresholds.
    """
    x=_display_input(signal);plan=plan_band(fs,source,analog_band,mains)
    plan.adaptive=bool(adaptive)
    if unit!='mV':
        plan.limitations.append('Unidad sin calibración a mV: no se adapta el corte inferior por amplitud.')
    if adaptive:
        if unit=='mV':
            plan.indicators['baseline_std_mV']=wander_index(x,fs)
            if plan.indicators['baseline_std_mV']>.15:
                plan.low=.67
                plan.limitations.append('Regla experimental de deriva: corte inferior adaptado a 0,67 Hz.')
        plan.indicators['power_fraction_above_40_hz']=emg_fraction(x,fs,mains,plan.high)
        if plan.high>40 and plan.indicators['power_fraction_above_40_hz']>=.05:
            plan.high=40.
            plan.limitations.append('Regla espectral experimental: corte superior reducido a 40 Hz; no identifica el origen del ruido.')
    sections=_display_notches(plan)+[butter(1 if plan.low==.05 else 2,plan.low,btype='high',fs=fs,output='sos'),
                                    butter(4,plan.high,btype='low',fs=fs,output='sos')]
    y=sosfiltfilt(np.vstack(sections),x,padlen=min(len(x)-1,round(fs/plan.low)))
    if not np.isfinite(y).all():raise ValueError('Salida no finita de visualización.')
    return y,plan


def causal_display_sos(fs, mains=0, source=None, analog_band=None):
    """P1 causal HP .05 Hz + Bessel LP(4,norm=delay), fixed per session.

    The Bessel frequency parameter is not its -3 dB cutoff. Group delay depends
    on fs/frequency/cap; no universal 1.5 ms delay or diagnostic claim is made.
    """
    plan=plan_band(fs,source,analog_band,mains)
    plan.family='butterworth_HP_bessel_LP_causal'
    plan.limitations.append('Fase causal y retardo dependientes de frecuencia; sin corrección temporal de picos.')
    sections=_display_notches(plan)+[butter(1,plan.low,btype='high',fs=fs,output='sos'),
                                    bessel(4,plan.high,btype='low',fs=fs,norm='delay',output='sos')]
    sos=np.vstack(sections)
    if any(np.any(abs(np.roots(s[3:]))>=1) for s in sos):
        raise ValueError('La cascada de visualización no es estable.')
    return sos,plan
