"""Local Edge/Playwright tests of persistent drawing with synthetic rows only."""
import pytest
from playwright.sync_api import sync_playwright
from healthypi_canvas import _HTML,_CSS,_JS


@pytest.fixture
def canvas():
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge',headless=True)
        page=browser.new_page()
        page.set_content('<div id="host"></div>')
        page.evaluate("""async ({html,css,js})=>{
          const shadow=document.querySelector('#host').attachShadow({mode:'open'});
          shadow.innerHTML='<style>'+css+'</style>'+html;
          const module=await import(URL.createObjectURL(new Blob([js],{type:'text/javascript'})));
          window.acks=[];window.added=[];
          window.root=shadow.querySelector('.hp5-ecg-root');
          root.addEventListener('hp5-append',e=>window.added.push(...e.detail));
          window.render=data=>window.dispose=module.default({data,parentElement:shadow,setStateValue:(key,v)=>acks.push(v)});
          window.originalCanvases=Array.from(root.querySelectorAll('canvas'));
        }""",{'html':_HTML,'css':_CSS,'js':_JS})
        yield page
        browser.close()


def packet(start,end,stream='one',epoch=0):
    return dict(stream=stream,fs=128,history_before_window=0,missed=0,
                colors=dict(background='#17242d',text='#ffffff',raw='#9CB5C2',filtered='#00ffff'),
                rows=[[i,i%100-50,(i%100-50)*.125,epoch] for i in range(start,end)])


def test_persistent_append_dedup_render_slowdown_and_exact_values(canvas):
    # Many consecutive updates in one task, before the browser can draw.
    packets=[packet(i,i+100) for i in range(0,5000,100)]
    canvas.evaluate('(packets)=>{for(const p of packets)render(p);}',packets)
    canvas.wait_for_function('root.__hp5.drawnLast===4999')
    canvas.wait_for_function('acks.at(-1)?.index===4999')
    state=canvas.evaluate("""()=>({rows:root.__hp5.rows,added,ack:acks.at(-1),
      same:Array.from(root.querySelectorAll('canvas')).every((c,i)=>c===originalCanvases[i]),
      opaque:Array.from(root.querySelectorAll('canvas')).every(c=>c.getContext('2d').getImageData(70,30,1,1).data[3]===255)})""")
    assert state['added']==[r for p in packets for r in p['rows']]
    assert state['rows']==[r for p in packets for r in p['rows']][-1280:]
    assert state['ack']=={'stream':'one','index':4999}
    assert state['same'] and state['opaque']
    canvas.evaluate('(p)=>render(p)',packet(4900,5000))
    assert canvas.evaluate('added.length')==5000
    assert canvas.evaluate('root.__hp5.gaps')==0


def test_known_gap_new_source_stop_and_disposal(canvas):
    canvas.evaluate('(p)=>render(p)',packet(0,100))
    canvas.wait_for_function('root.__hp5.drawnLast===99')
    canvas.evaluate('(p)=>render(p)',packet(200,300))
    canvas.wait_for_function('root.__hp5.drawnLast===299')
    assert canvas.evaluate('root.__hp5.gaps')==100
    assert '100 muestras' in canvas.locator('.notice').inner_text()
    before=canvas.evaluate('JSON.stringify(root.__hp5.rows)')
    canvas.wait_for_timeout(150)
    assert canvas.evaluate('JSON.stringify(root.__hp5.rows)')==before
    canvas.evaluate('(p)=>render(p)',packet(0,50,stream='two'))
    canvas.wait_for_function('root.__hp5.drawnLast===49')
    assert canvas.evaluate('root.__hp5.rows.length')==50
    assert canvas.evaluate('root.__hp5.gaps')==0
    assert canvas.evaluate('Array.from(root.querySelectorAll("canvas")).every((c,i)=>c===originalCanvases[i])')
    canvas.evaluate('dispose()')
    assert canvas.evaluate('root.__hp5===undefined')


def test_initial_late_window_is_identified_as_unavailable_history(canvas):
    canvas.evaluate('(p)=>render(p)',packet(200,300))
    canvas.wait_for_function('root.__hp5.drawnLast===299')
    assert 'índice 200' in canvas.locator('.notice').inner_text()
    assert canvas.evaluate('root.__hp5.gaps')==0


def test_acknowledgement_is_throttled_and_pending_timer_is_disposed(canvas):
    canvas.evaluate('(p)=>render(p)',packet(0,100))
    canvas.wait_for_function('acks.at(-1)?.index===99')
    canvas.evaluate('(p)=>render(p)',packet(100,200))
    canvas.wait_for_function('root.__hp5.drawnLast===199')
    assert canvas.evaluate('acks.at(-1).index')==99
    canvas.wait_for_function('acks.at(-1)?.index===199')
    canvas.evaluate('(p)=>render(p)',packet(200,300))
    canvas.wait_for_function('root.__hp5.drawnLast===299')
    before=canvas.evaluate('acks.length')
    canvas.evaluate('dispose()')
    canvas.wait_for_timeout(550)
    assert canvas.evaluate('acks.length')==before
