"""Stopped persistent canvas recolors without adding or dropping samples."""
from test_healthypi_canvas_browser import canvas


def test_stopped_canvas_theme_changes_keep_mount_and_exact_samples(canvas):
    rows=[[i,100+i,float(i-20),0] for i in range(40)]
    light=dict(background='#FFFFFF',text='#14243D',raw='#14243D',filtered='#7656A8')
    dark=dict(background='#1B293D',text='#F8FAFC',raw='#F8FAFC',filtered='#B59AF2')
    base=dict(stream='synthetic',fs=128,history_before_window=0)
    canvas.evaluate('p=>render(p)',dict(base,rows=rows,colors=light))
    canvas.wait_for_function('root.__hp5.drawnLast===39')
    for colors,rgb in [(dark,[27,41,61]),(light,[255,255,255])]:
        number=canvas.evaluate('root.__hp5.draws')
        canvas.evaluate('p=>render(p)',dict(base,rows=[],colors=colors))
        canvas.wait_for_function('n=>root.__hp5.draws>n',arg=number)
        state=canvas.evaluate('''()=>({rows:root.__hp5.rows,added,last:root.__hp5.last,
          same:Array.from(root.querySelectorAll('canvas')).every((c,i)=>c===originalCanvases[i]),
          pixel:Array.from(root.querySelector('canvas').getContext('2d').getImageData(5,5,1,1).data)})''')
        assert state['rows']==state['added']==rows
        assert state['last']==39 and state['same']
        assert state['pixel']==rgb+[255]
