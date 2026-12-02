"""Appearance contracts using synthetic ECG only; no hardware or RF inference."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from threading import local

import numpy as np
from pypdf import PdfReader
import pytest

import app_theme
from p4_charts import ecg_figure, rr_figure, snapshot_figure, replay_figure
from p4_pipeline import AnalysisConfig, analyze_file
from workflow_runtime import synthetic_ecg
from healthypi_view_charts import incremental_packet, signal_figures
from healthypi_viewer import Snapshot
from ecg_replay import ECGReplay, ReplayConfig
from pdf_report import build_pdf, PDF_PALETTE
from test_evaluation_flow import setup


def contrast(a,b):
    def luminance(color):
        rgb=[int(color[i:i+2],16)/255 for i in (1,3,5)]
        return sum(w*(x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4)
                   for w,x in zip((.2126,.7152,.0722),rgb))
    values=sorted([luminance(a),luminance(b)])
    return (values[1]+.05)/(values[0]+.05)


@pytest.mark.parametrize('mode,bg,panel,text,muted,accent,purple,border',[
    ('light','#F7F8FA','#FFFFFF','#14243D','#64748B','#B91C3C','#7656A8','#E2E8F0'),
    ('dark','#101827','#1B293D','#F8FAFC','#CBD5E1','#FB7185','#B59AF2','#344157')])
def test_native_palette_and_readable_text(mode,bg,panel,text,muted,accent,purple,border):
    p=app_theme.get_palette(mode)
    assert [p[k] for k in ('background','panel','text','muted','accent','filtered','border')]==[bg,panel,text,muted,accent,purple,border]
    for surface in (bg,panel):
        for foreground in (text,p['muted_text']):assert contrast(surface,foreground)>=4.5
        for foreground in (text,accent,purple):assert contrast(surface,foreground)>=3
    assert contrast(accent,p['button_text'])>=4.5
    p['raw']='changed'
    assert app_theme.get_palette(mode)['raw']==text


def test_parallel_sessions_do_not_share_mutable_palette(monkeypatch):
    context=local()
    monkeypatch.setattr(app_theme,'current_mode',lambda:context.mode)
    def tokens(mode):
        context.mode=mode
        return [app_theme.get_palette()['background'] for _ in range(100)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        light,dark=list(pool.map(tokens,('light','dark')))
    assert set(light)=={'#F7F8FA'} and set(dark)=={'#101827'}


def trace_values(fig):
    return [(np.asarray(t.x).tolist(),np.asarray(t.y).tolist(),t.name) for t in fig.data]


def test_retrospective_rr_and_replay_keep_samples_and_state_across_themes(monkeypatch):
    content=synthetic_ecg()
    result=analyze_file(content,AnalysisConfig(detector='find_peaks'))
    clock=[0.]
    replay=ECGReplay.from_file(content,ReplayConfig(),evaluation_id='synthetic',clock=lambda:clock[0])
    replay.start();clock[0]=5.;replay.advance();replay.pause()
    before=(result.raw.copy(),result.filtered.copy(),result.peaks.copy(),dict(result.metrics),replay.cursor,replay.generation)
    pictures=[]
    for mode in ('light','dark','light'):
        monkeypatch.setattr(app_theme,'current_mode',lambda:mode)
        pictures.append([ecg_figure(result,0,10),rr_figure(result),replay_figure(replay)])
        assert pictures[-1][0].layout.paper_bgcolor==app_theme.get_palette()['panel']
        assert pictures[-1][0].data[0].line.color==app_theme.get_palette()['raw']
    for index in range(3):
        assert trace_values(pictures[0][index])==trace_values(pictures[1][index])==trace_values(pictures[2][index])
    for original,after in zip(before[:3],(result.raw,result.filtered,result.peaks)):
        np.testing.assert_array_equal(original,after)
    assert before[3:]==(dict(result.metrics),replay.cursor,replay.generation)


def test_live_packet_and_reused_figures_only_change_colors(monkeypatch):
    snap=Snapshot(np.arange(20),np.arange(20),np.linspace(-1,1,20),np.zeros(20,int),20,128.,'detenido','',False,True,1280)
    packets=[];figures=None;values=[]
    for mode in ('light','dark','light'):
        monkeypatch.setattr(app_theme,'current_mode',lambda:mode)
        packets.append(incremental_packet(snap,'synthetic',{'stream':'synthetic','index':5}))
        figures=signal_figures(snap,figures)
        values.append([trace_values(f) for f in figures])
        assert figures[0].layout.paper_bgcolor==app_theme.get_palette()['panel']
        assert figures[1].data[0].line.color==app_theme.get_palette()['filtered']
    for key in packets[0]:
        if key!='colors':assert packets[0][key]==packets[1][key]==packets[2][key]
    assert values[0]==values[1]==values[2]


def test_pdf_print_identity_is_independent_of_ui_theme(setup,monkeypatch):
    store,token,_,eid=setup
    record=store.get(token,eid)
    original=json.dumps(record,sort_keys=True)
    content=[];streams=[]
    for mode in ('light','dark'):
        monkeypatch.setattr(app_theme,'current_mode',lambda:mode)
        pages=PdfReader(BytesIO(build_pdf(record))).pages
        content.append([page.extract_text() for page in pages])
        streams.append([page.get_contents().get_data() for page in pages])
    assert content[0]==content[1] and streams[0]==streams[1]
    assert PDF_PALETTE['raw']=='#14243D'
    assert json.dumps(record,sort_keys=True)==original
