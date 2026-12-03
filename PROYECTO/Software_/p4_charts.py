"""Interactive presentation only: never send reduced samples to processing."""
import numpy as np
import plotly.graph_objects as go

from p4_pipeline import AnalysisResult, display_indices, display_signal
from app_theme import get_palette, chart_template, qrs_styles,aami_styles
from qrs_integration import NAMES


def _axis_colors(fig, palette):
    """Explicit contrast; Streamlit's Plotly defaults may replace template gray."""
    for update in (fig.update_xaxes,fig.update_yaxes):
        update(tickfont=dict(color=palette['muted_text']),title_font=dict(color=palette['text']),
               gridcolor=palette['border'],zerolinecolor=palette['border'])


def _classification_points(result,start,end):
    info=getattr(result,'classification_info',None) or {}
    if not info.get('available'):return {}
    rows=[r for r in info.get('beats',[]) if r.get('classified') and
          start<=r['time_original_s']<=end and r.get('predicted_class') in ('F','N','S','V')]
    samples=np.asarray([r['r_sample_original'] for r in rows],dtype=int)
    excluded=[r for r in info.get('beats',[]) if not r.get('classified') and start<=r['time_original_s']<=end]
    excluded_samples=np.asarray([r['r_sample_original'] for r in excluded],dtype=int)
    return dict(ml_time=[r['time_original_s'] for r in rows],
                ml_amp=display_signal(result)[samples].tolist(),ml_label=[r['predicted_class'] for r in rows],
                excluded_time=[r['time_original_s'] for r in excluded],
                excluded_amp=display_signal(result)[excluded_samples].tolist(),
                excluded_reason=[r.get('exclusion_reason','') for r in excluded])


def _add_classification_traces(fig,points,palette,*,overview=False):
    from classification_presentation import CLASS_NAMES
    styles=aami_styles(palette)
    for label in ('N','S','V','F'):
        rows=[i for i,value in enumerate(points.get('ml_label',[])) if value==label]
        if not rows:continue
        fig.add_trace(go.Scattergl(x=[points['ml_time'][i] for i in rows],y=[points['ml_amp'][i] for i in rows],
            mode='markers' if overview else 'markers+text',name=f'{label} · {CLASS_NAMES[label]}',
            visible='legendonly' if overview and (label=='N' or len(rows)>200) else True,
            text=None if overview else [label]*len(rows),textposition='top center',
            textfont=dict(color=styles[label]['color'],size=11),
            marker=dict(**styles[label],size=11,line=dict(width=2)),
            hovertemplate='%{x:.3f} s<extra>'+label+' · XGBoost experimental</extra>'))
    if points.get('excluded_time'):
        fig.add_trace(go.Scattergl(x=points['excluded_time'],y=points['excluded_amp'],mode='markers',
            name='Excluido · sin clase',customdata=points.get('excluded_reason'),
            marker=dict(color=palette['muted_text'],symbol='x-open',size=11),
            hovertemplate='%{x:.3f} s · %{customdata}<extra>Excluido</extra>'))


def ecg_figure(result: AnalysisResult, start_s: float, end_s: float,*,overview=False) -> go.Figure:
    palette=get_palette()
    indices = display_indices(result, start_s, end_s)
    origin = result.acquisition["start_s"]
    time = origin + indices / result.fs
    peaks = result.peaks[(origin + result.peaks/result.fs >= start_s)
                         & (origin + result.peaks/result.fs <= end_s)]
    fig = go.Figure()
    visual=display_signal(result)
    fig.add_trace(go.Scattergl(x=time, y=result.raw[indices], name="ECG original",
                              mode="lines", line=dict(color=palette['raw'], width=1.1,dash='dot'),
                              hovertemplate="%{x:.3f} s · %{y:.2f}<extra>Original</extra>"))
    filtered_name = "Filtrado · polaridad invertida" if result.config.invert else "ECG filtrado"
    plan=getattr(result,'morphology_plan',None)
    if plan:filtered_name+=f" · {plan['low']:g}–{plan['high']:g} Hz"
    fig.add_trace(go.Scattergl(x=time, y=visual[indices], name=filtered_name,
                              mode="lines", line=dict(color=palette['filtered'], width=1.8),
                              hovertemplate="%{x:.3f} s · %{y:.2f}<extra>Filtrado</extra>"))
    fig.add_trace(go.Scattergl(x=origin+peaks/result.fs, y=visual[peaks],
                              mode="markers", name=f"R · {NAMES[result.config.detector]}",
                              visible='legendonly' if overview else True,
                              marker=dict(color=palette['marker'], size=8, symbol="diamond",line=dict(color='white',width=1)),
                              hovertemplate="%{x:.3f} s<extra>Pico detectado</extra>"))
    fig.update_layout(height=490, margin=dict(l=18, r=18, t=110, b=40),
                      font=dict(family='Inter, Segoe UI, Arial, sans-serif',size=12,color=palette['text']),
                      template=chart_template(), paper_bgcolor=palette['panel'], plot_bgcolor=palette['panel'],
                      dragmode="pan", legend=dict(orientation="h", y=1.02, yanchor='bottom',x=0,font=dict(size=11),maxheight=.28),
                      uirevision=f"{getattr(result,'analysis_id','legacy')}:"+('overview' if overview else f'{start_s}:{end_s}'),
                      xaxis=dict(title="Tiempo desde el inicio del archivo (s)",
                                 range=[start_s, end_s], rangeslider=dict(visible=True, thickness=.10)),
                      yaxis=dict(title=f"Amplitud ({result.acquisition['unit']})", fixedrange=False))
    _shade_quality(fig,getattr(result,'quality',None),start_s,end_s)
    _add_classification_traces(fig,_classification_points(result,start_s,end_s),palette,overview=overview)
    _axis_colors(fig,palette)
    return fig


def comparison_figure(result, comparison, start_s, end_s):
    fig=ecg_figure(result,start_s,end_s)
    fig.data=fig.data[:2]
    origin=result.acquisition['start_s']
    for key,run in comparison['runs'].items():
        times=origin+run.peaks/result.fs
        mask=(times>=start_s)&(times<=end_s)
        peaks=run.peaks[mask]
        fig.add_trace(go.Scattergl(x=times[mask],y=display_signal(result)[peaks],mode='markers',
                                  name=NAMES[key],marker=qrs_styles()[key],
                                  hovertemplate='%{x:.3f} s<extra>'+NAMES[key]+'</extra>'))
    return fig


def rr_figure(result: AnalysisResult) -> go.Figure:
    palette=get_palette()
    table = result.rr_table
    fig = go.Figure(go.Scatter(x=table.fin_s, y=table.rr_ms, mode="lines+markers",
                              name="RR detectado", line=dict(color=palette['filtered']),
                              marker=dict(color=np.where(table.regla_rr == "Fuera del umbral RR",
                                                         palette['marker'], palette['filtered'])),
                              hovertemplate="%{x:.3f} s · %{y:.1f} ms<extra>RR</extra>"))
    mean = result.metrics["mean_rr_ms"]
    if mean is not None:
        fig.add_hline(y=mean, line_dash="dash", line_color=palette['raw'], annotation_text="Media RR")
        for sign in (-1, 1):
            fig.add_hline(y=mean*(1+sign*result.config.rr_deviation), line_dash="dot",
                          line_color=palette['marker'])
    fig.update_layout(height=320, template=chart_template(),font=dict(family='Inter, Segoe UI, Arial, sans-serif',color=palette['text']), paper_bgcolor=palette['panel'],
                      plot_bgcolor=palette['panel'], margin=dict(l=12, r=12, t=25, b=25),
                      xaxis_title="Final del intervalo desde inicio del archivo (s)",
                      yaxis_title="Intervalo RR (ms)")
    _axis_colors(fig,palette)
    return fig


def plot_snapshot(result, start_s, end_s, max_points=2500):
    """Reduced drawing only. Both metrics and R indices remain full resolution."""
    origin = result.acquisition['start_s']
    indices = display_indices(result,start_s,end_s,max_points=max_points)
    times = origin+result.peaks/result.fs
    peaks = result.peaks[(times>=start_s)&(times<=end_s)]
    return dict(time=(origin+indices/result.fs).tolist(),raw=result.raw[indices].tolist(),
                filtered=display_signal(result)[indices].tolist(),r_time=(origin+peaks/result.fs).tolist(),
                r_amp=display_signal(result)[peaks].tolist(),detector_name=NAMES[result.config.detector],
                display_plan=getattr(result,'morphology_plan',None),**_classification_points(result,start_s,end_s))


def snapshot_figure(plot, unit,*,overview=False):
    palette=get_palette()
    fig = go.Figure()
    for name,key,color in [('Original','raw',palette['raw']),('Filtrado','filtered',palette['filtered'])]:
        fig.add_trace(go.Scattergl(x=plot['time'],y=plot[key],mode='lines',name=name,line=dict(color=color,width=1.2 if key=='raw' else 1.7,dash='dot' if key=='raw' else 'solid')))
    fig.add_trace(go.Scattergl(x=plot['r_time'],y=plot['r_amp'],mode='markers',
                             visible='legendonly' if overview else True,
                             name='R · '+plot.get('detector_name','detector histórico'),marker=dict(color=palette['marker'],symbol='diamond',size=8,line=dict(color='white',width=1))))
    fig.update_layout(template=chart_template(),height=400,font=dict(family='Inter, Segoe UI, Arial, sans-serif',color=palette['text']),margin=dict(l=18,r=18,t=105,b=40),xaxis_title='Tiempo desde inicio del archivo (s)',
                      yaxis_title=f'Amplitud ({unit})',legend=dict(orientation='h',y=1.02,yanchor='bottom',maxheight=.28),paper_bgcolor=palette['panel'],plot_bgcolor=palette['panel'])
    _axis_colors(fig,palette)
    _add_classification_traces(fig,plot,palette,overview=overview)
    return fig


def class_distribution_figure(info):
    from classification_presentation import distribution_rows
    palette=get_palette();rows=distribution_rows(info);styles=aami_styles(palette)
    fig=go.Figure(go.Bar(x=[r['code'] for r in rows],y=[r['count'] for r in rows],
        marker=dict(color=[styles[r['code']]['color'] for r in rows],pattern_shape=['','/','x','.']),
        customdata=[[r['name'],r['percent']] for r in rows],
        text=[f"{r['count']} ({r['percent']:.2f}%)" if r['percent'] is not None else 'No disponible' for r in rows],
        textposition='outside',cliponaxis=False,
        hovertemplate='%{x} · %{customdata[0]}<br>%{y} latidos · %{customdata[1]:.2f}% del total clasificado<extra></extra>'))
    fig.update_layout(height=300,template=chart_template(),paper_bgcolor=palette['panel'],plot_bgcolor=palette['panel'],
        margin=dict(l=20,r=20,t=30,b=45),font=dict(color=palette['text']),
        xaxis_title='Clase predicha',yaxis_title='Latidos clasificados',showlegend=False)
    _axis_colors(fig,palette)
    return fig


def crop_snapshot(plot,start,end):
    """Historical values only; never interpolate or recompute stored signals."""
    clipped=dict(plot)
    for time_key,keys in [('time',('raw','filtered')),('r_time',('r_amp',)),
                          ('ml_time',('ml_amp','ml_label')),('excluded_time',('excluded_amp','excluded_reason'))]:
        times=plot.get(time_key,[]);keep=[i for i,t in enumerate(times) if start<=t<=end]
        if time_key in plot:clipped[time_key]=[times[i] for i in keep]
        for key in keys:
            if key in plot:clipped[key]=[plot[key][i] for i in keep]
    return clipped


def replay_figure(replay):
    """Use the existing min/max drawing and snapshot traces, observed prefix only."""
    from types import SimpleNamespace
    end=replay.cursor/replay.fs
    start=max(0.,end-10)
    view=SimpleNamespace(raw=replay.raw[:replay.cursor],filtered=replay.morphology[:replay.cursor],
                         peaks=replay.peaks,fs=replay.fs,acquisition={'start_s':0.})
    indices=display_indices(view,start,max(end,1/replay.fs))
    peaks=view.peaks[view.peaks/replay.fs>=start]
    plot=dict(time=(indices/replay.fs).tolist(),raw=view.raw[indices].tolist(),
              filtered=view.filtered[indices].tolist(),r_time=(peaks/replay.fs).tolist(),
              r_amp=view.filtered[peaks].tolist(),detector_name='causal provisional')
    fig=snapshot_figure(plot,replay.acquisition['unit'])
    fig.data[1].name='Visualización causal · Bessel/SOS con estado'
    fig.update_layout(height=440,xaxis=dict(range=[start,max(10.,end)]),
                      uirevision=f'{replay.source_sha256}:{replay.generation}')
    _shade_quality(fig,replay.quality.snapshot(),start,end)
    return fig


def _shade_quality(fig, report, start, end):
    palette=get_palette()
    if report is None:return
    for w in report.windows:
        if w.status in ('compromised','invalid') and w.start_time_s<end and w.end_time_s>start:
            fig.add_vrect(x0=max(start,w.start_time_s),x1=min(end,w.end_time_s),
                          fillcolor=palette['quality'],opacity=.14,line_width=0,layer='below')
