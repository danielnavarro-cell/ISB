"""Pure display transport, no serial port or new filtering."""
import numpy as np
from healthypi_viewer import ViewBuffer,Snapshot
from healthypi_view_charts import incremental_packet


def make(count=1280):
    b=ViewBuffer(128);b.push(np.arange(count,dtype=np.int32))
    i,x,y,e,n=b.arrays()
    return b,Snapshot(i,x,y,e,n,128,'detenido','',False,True,b.capacity)


def test_packet_exact_samples_and_acknowledged_overlap():
    b,s=make(400)
    p=incremental_packet(s,'one',{'stream':'one','index':199})
    assert p['missed']==0 and len(p['rows'])==200
    np.testing.assert_array_equal(np.array(p['rows'])[:,0],s.indices[200:])
    np.testing.assert_array_equal(np.array(p['rows'])[:,1],s.raw[200:])
    np.testing.assert_array_equal(np.array(p['rows'])[:,2],s.filtered[200:])
    assert incremental_packet(s,'one',{'stream':'one','index':399})['rows']==[]
    # Repeated transport does not advance a server-side sent cursor.
    assert incremental_packet(s,'one',{'stream':'one','index':199})==p
    np.testing.assert_array_equal(s.raw,b.arrays()[1])
    np.testing.assert_array_equal(s.filtered,b.arrays()[2])


def test_overrun_is_explicit_and_other_stream_ack_cannot_hide_data():
    _,s=make(2000)
    p=incremental_packet(s,'one',{'stream':'one','index':100})
    assert p['missed']==619 and p['rows'][0][0]==720
    foreign=incremental_packet(s,'two',{'stream':'one','index':1999})
    assert len(foreign['rows'])==1280 and foreign['missed']==0
    assert foreign['history_before_window']==720


def test_invalid_future_or_boolean_ack_does_not_skip_samples():
    _,s=make(100)
    for index in (True,100,1.5,'3',-2):
        assert len(incremental_packet(s,'one',{'stream':'one','index':index})['rows'])==100
