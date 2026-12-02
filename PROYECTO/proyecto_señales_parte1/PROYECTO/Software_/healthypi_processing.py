"""Causal HealthyPi experiment: explicit frequency, original received grid.

No firmware writes, models, retrospective processing, Streamlit or AAMI labels.
Reuse the existing causal filters/quality; detection is HealthyPi-specific.
"""
from dataclasses import dataclass, asdict
from numbers import Real, Integral
from time import perf_counter
import math

import numpy as np
from scipy.signal import sosfreqz

from ecg_replay import CausalProcessor, ReplayConfig
from healthypi_qrs import HealthyPiQRSDetector, DETECTOR_NAME
from ecg_quality import StreamingQuality, QualityConfig
from healthypi_protocol import HealthyPiFramer, decode_ecg

VERSION = 'impulso_healthypi_causal_v2'


@dataclass(frozen=True)
class Frequency:
    hz: float
    source: str  # verified_spec, manual, estimate; never selected implicitly
    evidence: str

    def __post_init__(self):
        if isinstance(self.hz, bool) or not isinstance(self.hz, Real) or not math.isfinite(self.hz) or not 100 <= self.hz <= 10000:
            raise ValueError('Explicit fs in [100,10000] Hz is required by the causal processor.')
        if self.source not in ('verified_spec', 'manual', 'estimate'):
            raise ValueError('Declare fs source: verified_spec, manual or estimate.')
        if not isinstance(self.evidence, str) or not self.evidence.strip():
            raise ValueError('Record the specification, manual choice or estimation method; no silent certification.')


def filter_response(fs, notch_hz=0):
    """Numerical review of the EXISTING SOS cascade, not clinical validation."""
    if notch_hz not in (0, 50, 60) or notch_hz and notch_hz >= fs/2:
        raise ValueError('Notch must be below Nyquist, without silent omission.')
    base = CausalProcessor(fs, ReplayConfig(mains_hz=0))
    candidate = CausalProcessor(fs, ReplayConfig(mains_hz=notch_hz))
    frequencies = np.linspace(.5, 40, 4001)
    _, h0 = sosfreqz(base.sos, worN=frequencies, fs=fs)
    _, h = sosfreqz(candidate.sos, worN=frequencies, fs=fs)
    poles = [abs(p) for section in candidate.sos for p in np.roots(section[3:])]
    points = np.array([.5, 1, 5, 10, 20, 30, 40, 60.])
    points = points[points < fs/2]
    _, hp = sosfreqz(candidate.sos, worN=points, fs=fs)
    return dict(fs_hz=float(fs), notch_hz=notch_hz, nyquist_hz=fs/2,
                notch_margin_hz=fs/2-notch_hz if notch_hz else None,
                max_pole_radius=float(max(poles)), stable=bool(max(poles) < 1),
                max_notch_change_0_5_to_40_db=float(np.max(abs(20*np.log10(np.maximum(abs(h/h0),1e-300))))),
                response_db={str(float(f)):float(20*np.log10(max(abs(v),1e-300))) for f,v in zip(points,hp)},
                sos=candidate.sos.tolist())


@dataclass(frozen=True)
class LiveConfig:
    frequency: Frequency
    notch_hz: int = 0
    notch_reviewed: bool = False
    invert: bool = False
    max_bpm: int = 200
    quality_window_s: float = 5.

    def __post_init__(self):
        if not isinstance(self.frequency, Frequency):
            raise ValueError('Frequency and provenance are mandatory.')
        if type(self.invert) is not bool or type(self.notch_reviewed) is not bool:
            raise ValueError('Polarity and notch acknowledgement must be boolean.')
        if isinstance(self.notch_hz,bool) or not isinstance(self.notch_hz,Integral):
            raise ValueError('Notch frequency must be an explicit integer (0,50,60).')
        if isinstance(self.max_bpm,bool) or not isinstance(self.max_bpm,Integral) or not 40 <= self.max_bpm <= 300:
            raise ValueError('max_bpm must be an integer in [40,300].')
        QualityConfig(window_s=self.quality_window_s)
        response = filter_response(self.frequency.hz, self.notch_hz)
        if not response['stable'] or response['max_notch_change_0_5_to_40_db'] > 1:
            raise ValueError('Numerical filter review failed (stability/passband change).')
        if self.notch_hz and not self.notch_reviewed:
            raise ValueError('Notch is opt-in: inspect filter_response and acknowledge its review.')


class HealthyPiProcessor:
    """A single connection/capture. No RR or filter state across known gaps.

    Stored arrays are received coordinates, not reconstructed device positions.
    A session is finite (reader capture <=1 h); future UI needs a bounded view.
    """
    def __init__(self, capture_id, config: LiveConfig):
        if not isinstance(capture_id,str) or not capture_id.strip():
            raise ValueError('Capture identity required.')
        self.capture_id = capture_id
        self.config = config
        self.fs = float(config.frequency.hz)
        self.cursor = 0
        self._base = 0
        self._epoch = None
        self._last_packet = -1
        self._last_host_s = None
        self._raw = []
        self._filtered = []
        self._display = []
        self._receipts = []
        self.events = []
        self.windows = []
        self.boundaries = []
        self.segment_id = -1
        self._last_peak = None
        self.finished = False
        self.status = 'running'
        self.processing_s = 0.
        self.processor = None
        self.detector = None
        self.quality = None

    def _new_segment(self, epoch):
        if self.quality is not None:
            self.windows.extend(self.quality.finish().windows)
            self.boundaries.append(dict(received_index=self.cursor, reason='framing_epoch_changed',
                                        previous_epoch=self._epoch, next_epoch=epoch))
        self._base = self.cursor
        self._epoch = epoch
        self.segment_id += 1
        self._last_peak = None
        self.processor = CausalProcessor(self.fs, ReplayConfig(mains_hz=self.config.notch_hz,
                                           invert=self.config.invert, max_bpm=self.config.max_bpm),source='healthypi5')
        # HealthyPi only. File replay, P1 filters and retrospective XQRS remain unchanged.
        self.detector=HealthyPiQRSDetector(self.fs,self.config.max_bpm)
        # No invented ADC rails, sample counters, timestamps or sample rate facts.
        self.quality = StreamingQuality(self.fs,'ADC', start_sample=self.cursor,
                                       config=QualityConfig(window_s=self.config.quality_window_s))

    @property
    def raw(self):
        return np.concatenate(self._raw) if self._raw else np.array([],dtype=np.int32)

    @property
    def filtered(self):
        return np.concatenate(self._filtered) if self._filtered else np.array([],dtype=float)

    @property
    def display(self):
        return np.concatenate(self._display) if self._display else np.array([],dtype=float)

    @property
    def peaks(self):
        return np.array([e['received_sample'] for e in self.events],dtype=np.int64)

    @property
    def rr_ms(self):
        return np.array([e['rr_previous_ms'] for e in self.events if e['rr_previous_ms'] is not None])

    def quality_windows(self):
        return tuple(self.windows)+(self.quality.snapshot().windows if self.quality is not None else ())

    def push(self, samples, *, start, host_elapsed_s, continuity_epoch=0):
        """Consecutive received samples; integer ADC counts, no future access.

        Returns newly confirmed experimental QRS candidates. Host read completion,
        energy-maximum confirmation and filter phase delay are separate quantities.
        """
        if self.finished:
            raise ValueError('Session closed. Reconnect with a NEW processor/capture identity.')
        if isinstance(start,bool) or not isinstance(start,Integral) or start != self.cursor:
            raise ValueError('Out-of-order/duplicate/missing host indices: no samples inserted.')
        if isinstance(host_elapsed_s,bool) or not isinstance(host_elapsed_s,Real) or not math.isfinite(host_elapsed_s) or host_elapsed_s < 0:
            raise ValueError('Finite nonnegative host clock required.')
        if self._last_host_s is not None and host_elapsed_s < self._last_host_s:
            raise ValueError('Host receipts must be monotonic.')
        if isinstance(continuity_epoch,bool) or not isinstance(continuity_epoch,Integral) or continuity_epoch < 0:
            raise ValueError('Invalid continuity epoch.')
        if self._epoch is not None and continuity_epoch < self._epoch:
            raise ValueError('Continuity epoch cannot go backwards.')
        x = np.asarray(samples)
        if x.ndim != 1 or x.dtype.kind not in 'iu' or (len(x) and (int(x.min()) < -(2**31) or int(x.max()) >= 2**31)):
            raise ValueError('Require original signed-int32-compatible ADC samples, without conversion.')
        if not len(x):
            return ()
        x = x.astype(np.int32,copy=True)
        if self._epoch != continuity_epoch:
            self._new_segment(continuity_epoch)
        if self.processor is None or self.quality is None or self.detector is None:
            raise RuntimeError('Causal segment not initialized.')
        began = perf_counter()
        # The shared processor's legacy maxima remain for file replay, but are
        # not consumed here. Reuse its exact filters without changing that API.
        filtered, _ = self.processor.process(x,start-self._base)
        found=self.detector.feed(filtered,start-self._base)
        self.quality.push(x,start)  # closes windows only; no waveform-based loss inference
        self._raw.append(x)
        self._filtered.append(filtered)
        self._display.append(self.processor.last_display)
        self._receipts.extend([float(host_elapsed_s)]*len(x))
        self.cursor += len(x)
        self._last_host_s = float(host_elapsed_s)
        newly = []
        for p, confirmed in found:
            p += self._base
            confirmed += self._base
            rr = (p-self._last_peak)/self.fs*1000 if self._last_peak is not None else None
            event = dict(event_index=len(self.events), received_sample=int(p),
                         confirmed_received_sample=int(confirmed), segment_id=self.segment_id,
                         nominal_time_s=p/self.fs, nominal_confirmation_time_s=confirmed/self.fs,
                         host_read_elapsed_s=float(host_elapsed_s),
                         receipt_to_delivery_ms=max(0.,(host_elapsed_s-self._receipts[p])*1000)+(perf_counter()-began)*1000,
                         confirmation_delay_samples=int(confirmed-p),
                         confirmation_delay_nominal_ms=(confirmed-p)/self.fs*1000,
                         rr_previous_ms=float(rr) if rr is not None else None,
                         instantaneous_bpm=60000/rr if rr else None,
                         quality_at_emission=self._quality_status(p),
                         provisional=True)
            self.events.append(event)
            newly.append(dict(event))
            self._last_peak = p
        self.processing_s += perf_counter()-began
        return tuple(newly)

    def accept(self, batch):
        if batch.capture_id != self.capture_id or batch.channel != 'ecg' or batch.unit != 'ADC':
            raise ValueError('ECG batch identity/channel/unit does not match this session.')
        if batch.packet_index <= self._last_packet:
            raise ValueError('Packet already processed or reordered.')
        if batch.sampling_rate_hz is not None and batch.sampling_rate_hz != self.fs:
            raise ValueError('Input rate conflicts with configured rate.')
        result = self.push(batch.samples,start=batch.received_start_index,
                           host_elapsed_s=batch.received_elapsed_s,continuity_epoch=batch.continuity_epoch)
        self._last_packet = batch.packet_index
        return result

    def _quality_status(self, sample):
        for w in reversed(self.quality_windows()):
            if w.start_sample <= sample < w.end_sample:
                return w.status
        return 'pending'

    def event_table(self):
        # Reporting-time annotation is separate from knowledge at emission.
        return [dict(e,quality_at_report=self._quality_status(e['received_sample'])) for e in self.events]

    def finish(self, status='completed'):
        if status not in ('completed','interrupted','disconnected','failed'):
            raise ValueError('Invalid terminal status.')
        if not self.finished:
            self.finished = True
            self.status = status
            if self.quality is not None:
                self.windows.extend(self.quality.finish().windows)
                self.quality = None
        return self.summary()

    def summary(self):
        rr = self.rr_ms
        windows = self.quality_windows()
        floor_ms=math.ceil(60*self.fs/self.config.max_bpm)/self.fs*1000
        near_floor=float(np.mean(rr<=1.2*floor_ms)) if len(rr) else None
        reliability=[]
        if near_floor is not None and near_floor>=.25:
            reliability.append('At least 25% of RR lie within 20% of the detector refractory floor; review possible noise/extra detections. Not a clinical criterion.')
        if any(w.status in ('compromised','invalid') for w in windows):
            reliability.append('Raw signal windows have technical quality warnings; corresponding maxima are unverified.')
        return dict(version=VERSION,capture_id=self.capture_id,status=self.status,
                    config=asdict(self.config),experimental=True,temporal_certification=False,
                    fs_uncertain=self.config.frequency.source != 'verified_spec',
                    received_samples=self.cursor,nominal_duration_s=self.cursor/self.fs,
                    n_peaks=len(self.events),n_rr=len(rr),
                    rate_interpretation='candidate_rate_only_not_verified_heart_rate',
                    detection_status='experimental_requires_independent_review',
                    mean_rr_ms=float(np.mean(rr)) if len(rr) else None,
                    bpm=float(60000/np.mean(rr)) if len(rr) else None,
                    sd_rr_population_ms=float(np.std(rr)) if len(rr)>1 else None,
                    detector=DETECTOR_NAME,processing_s=self.processing_s,
                    detector_parameters=asdict(self.detector.config) if self.detector else None,
                    detector_rejections=dict(slow_deflections=self.detector.rejected_slow_deflections,
                                             refractory=self.detector.rejected_refractory) if self.detector else None,
                    display_filter=self.processor.display_plan.as_dict() if self.processor else None,
                    refractory_floor_ms=floor_ms,rr_near_refractory_fraction=near_floor,
                    detection_reliability_warnings=reliability,
                    quality_counts={s:sum(w.status==s for w in windows) for s in ('no_flags','compromised','invalid','insufficient')},
                    quality_pending_samples=(self.quality.snapshot().pending_samples if self.quality else 0),
                    quality_scope='raw ADC; generic experimental heuristics; no ADC rail/range evidence',
                    adc_saturation_assessed=False,device_continuity_assessed=False,
                    confirmed_lost_samples=None,known_boundaries=list(self.boundaries),
                    warnings=['Experimental slope-energy candidates, not live-validated Pan-Tompkins/XQRS or diagnoses.',
                              'Nominal time/RR/BPM depend on the explicitly configured fs; not definitive.',
                              'Filter phase delay and true acquisition-to-host latency are not calibrated.',
                              'No device sequence/timestamps/CRC: complete packet losses cannot be excluded.',
                              'Pending/compromised raw windows and gaps require review; no automatic peak deletion.',
                              'No annotations: QRS accuracy and physiological validity are unmeasured.'])


class WireProcessor:
    """Bridge from original reader bytes to the existing framer and causal core."""
    def __init__(self,capture_id,configs):
        if not configs:
            raise ValueError('Supply one or more explicit configurations.')
        self.framer = HealthyPiFramer()
        self.engines = tuple(HealthyPiProcessor(capture_id,c) for c in configs)
        self.received = 0
        self.capture_id = capture_id

    def feed(self,data,host_elapsed_s):
        for frame in self.framer.feed(data,host_elapsed_s):
            batch = decode_ecg(frame,self.received,self.capture_id)
            if batch:
                for engine in self.engines:
                    engine.accept(batch)
                self.received = batch.received_end_index

    def finish(self,status='completed'):
        stats = self.framer.finish()
        return dict(transport=stats,processing=[e.finish(status) for e in self.engines],
                    confirmed_lost_samples=None,device_continuity_assessed=False)
