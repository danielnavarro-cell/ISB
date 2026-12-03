"""Visual identity invariants, no patient data or model execution."""
from pathlib import Path
import numpy as np
from reportlab.graphics.shapes import PolyLine,Circle
from app_theme import PALETTE
from pdf_report import ecg_drawing,report_fonts

def test_licensed_local_fonts_are_available_to_pdf_and_browser():
    root=Path(__file__).resolve().parents[1]/'static/fonts'
    for name in ('Inter-400.ttf','Inter-600.ttf','Manrope-600.ttf','Manrope-700.ttf','Inter-OFL.txt','Manrope-OFL.txt'):
        assert (root/name).is_file()
    assert report_fonts()==('ImpulsoInter','ImpulsoInterBold','ImpulsoInterBold')

def test_chart_identity_and_pdf_geometry_use_original_values():
    assert PALETTE['raw']=='#17334A' and PALETTE['filtered']=='#087F83' and PALETTE['marker']=='#546B7B'
    plot=dict(time=[0.,.1,.2],raw=[200.,210.,205.],filtered=[-2.,5.,0.],r_time=[.1],r_amp=[5.])
    drawing=ecg_drawing(plot,'ADC')
    curves=[s for s in drawing.contents if isinstance(s,PolyLine)]
    peaks=[s for s in drawing.contents if isinstance(s,Circle)]
    y=lambda value:38+130*(value+2)/212
    for curve,values in zip(curves,[plot['raw'],plot['filtered']]):
        np.testing.assert_allclose(curve.points,[v for t,a in zip(plot['time'],values) for v in (40+385*t/.2,y(a))])
    assert peaks[0].cx==40+385*.1/.2 and peaks[0].cy==y(5.)
    assert plot['raw']==[200.,210.,205.] and plot['r_time']==[.1]
