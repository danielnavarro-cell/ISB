"""Drawing-only envelope and figure reuse; full samples remain untouched."""
import numpy as np
from healthypi_viewer import ViewBuffer,Snapshot
from healthypi_view_charts import signal_figures


def snapshot(values):
    b=ViewBuffer(128);b.push(values)
    i,x,y,e,n=b.arrays()
    return Snapshot(i,x,y,e,n,128,'detenido','',False,True,b.capacity)


def test_envelope_only_selects_existing_samples_preserves_endpoints_and_extrema():
    s=snapshot(np.random.default_rng(1).integers(-3000,3000,1280,dtype=np.int32))
    raw=s.raw.copy();filtered=s.filtered.copy()
    figures=signal_figures(s)
    for f,values in zip(figures,[raw,filtered]):
        ix=np.rint(np.array(f.data[0].x)*128).astype(int)
        assert len(ix)<=640 and ix[0]==0 and ix[-1]==1279
        np.testing.assert_array_equal(f.data[0].y,values[ix])
        assert min(f.data[0].y)==min(values) and max(f.data[0].y)==max(values)
    np.testing.assert_array_equal(s.raw,raw)
    np.testing.assert_array_equal(s.filtered,filtered)
    assert figures[0].layout.xaxis.range==figures[1].layout.xaxis.range


def test_figure_identity_reused_and_vertical_scale_does_not_pump():
    s=snapshot(np.arange(1280,dtype=np.int32))
    figures=signal_figures(s);ranges=[f.layout.yaxis.range for f in figures]
    quiet=snapshot(np.zeros(1280,dtype=np.int32))
    updated=signal_figures(quiet,previous=figures)
    assert all(a is b for a,b in zip(figures,updated))
    assert [f.layout.yaxis.range for f in updated]==ranges
