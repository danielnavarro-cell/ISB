"""Two plain signals, no metrics, markers, inference or signal modification."""
import plotly.graph_objects as go
import numpy as np
from app_theme import get_palette, chart_template


def incremental_packet(snapshot, stream, acknowledgement=None):
    """Resend unacknowledged original samples; never advance on send alone.

    The existing acquisition ring retains ten nominal seconds. If a client
    falls behind it, report unavailable history explicitly, never invent data.
    A browser acknowledgement is a display cursor, not proof of acquisition.
    """
    palette=get_palette()
    ack=acknowledgement if isinstance(acknowledgement,dict) else {}
    cursor=ack.get('index')
    valid=(ack.get('stream')==stream and type(cursor) is int
           and -1<=cursor<snapshot.total)
    first=int(snapshot.indices[0]) if len(snapshot.indices) else snapshot.total
    missed=max(0,first-cursor-1) if valid else 0
    select=snapshot.indices>cursor if valid else np.ones(len(snapshot.indices),dtype=bool)
    rows=[[int(i),int(x),float(y),int(e)] for i,x,y,e in
          zip(snapshot.indices[select],snapshot.raw[select],snapshot.filtered[select],snapshot.epochs[select])]
    return dict(stream=stream,fs=snapshot.fs,rows=rows,missed=missed,
                history_before_window=0 if valid else first,total=snapshot.total,
                colors=dict(background=palette['panel'],text=palette['text'],
                            raw=palette['raw'],filtered=palette['filtered']))


def signal_figures(snapshot, previous=None, max_points=640):
    """Reuse figures; select existing extrema for display, never change ECG data.

    The point budget is soft at continuity boundaries, which must stay visible.
    Plotly transport remains full-figure; this is not incremental browser I/O.
    """
    palette=get_palette()
    indices=snapshot.indices
    end=(int(indices[-1])+1)/snapshot.fs if len(indices) else 0.
    start=max(0.,end-10)
    chosen=np.arange(len(indices))
    if len(indices)>max_points:
        points={0,len(indices)-1}
        bounds=np.linspace(0,len(indices),max(2,(max_points-2)//4+1),dtype=int)
        for a,b in zip(bounds[:-1],bounds[1:]):
            for values in (snapshot.raw,snapshot.filtered):
                points.update([a+int(np.argmin(values[a:b])),a+int(np.argmax(values[a:b]))])
        gaps=np.flatnonzero(np.diff(snapshot.epochs)!=0)
        for gap in gaps:points.update([int(gap),int(gap+1)])
        chosen=np.array(sorted(points))
    figures=[]
    for values,title,color in [(snapshot.raw,'ECG original · cuentas ADC',palette['raw']),
                               (snapshot.filtered,'ECG filtrado causal · cuentas derivadas',palette['filtered'])]:
        x=[];y=[]
        for pos,i in enumerate(chosen):
            index,value=indices[i],values[i]
            if pos and snapshot.epochs[i]!=snapshot.epochs[chosen[pos-1]]:x.append(None);y.append(None)
            x.append(int(index)/snapshot.fs);y.append(float(value))
        if previous is None:
            fig=go.Figure(go.Scattergl(mode='lines',name=title,
                                     line=dict(color=color,width=1.2),connectgaps=False))
            fig.update_layout(title=title,height=280,template=chart_template(),
                          paper_bgcolor=palette['panel'],plot_bgcolor=palette['panel'],
                          margin=dict(l=12,r=12,t=42,b=35),showlegend=False,
                          yaxis_title='Cuentas ADC' if len(figures)==0 else 'Cuentas derivadas de ADC')
        else:fig=previous[len(figures)]
        fig.data[0].line.color=color
        fig.update_layout(template=chart_template(),font=dict(color=palette['text']),
                          paper_bgcolor=palette['panel'],plot_bgcolor=palette['panel'])
        for update in (fig.update_xaxes,fig.update_yaxes):
            update(tickfont=dict(color=palette['muted_text']),title_font=dict(color=palette['text']),
                   gridcolor=palette['border'],zerolinecolor=palette['border'])
        fig.data[0].x=x;fig.data[0].y=y
        limit=max(1.,float(np.max(np.abs(values)))*1.15) if len(values) else 1.
        old=fig.layout.yaxis.range
        if old:limit=max(limit,abs(old[0]),abs(old[1]))
        fig.update_layout(uirevision='healthypi-view',
                          xaxis=dict(title='Segundos nominales · fs provisional configurada',range=[start,max(10.,end)]),
                          yaxis=dict(range=[-limit,limit],autorange=False))
        figures.append(fig)
    return tuple(figures)
