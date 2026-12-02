"""Inline Components v2 display: two persistent canvases, no external assets.

    Only presentation runs in this component; acquisition/DSP remain in Python.
"""
import streamlit as st

_HTML="""
<section class="hp5-ecg-root" aria-label="Monitor ECG original y filtrado">
  <div class="signal"><strong>ECG original · cuentas ADC</strong><canvas aria-label="ECG original, diez segundos nominales" role="img"></canvas></div>
  <div class="signal"><strong>ECG filtrado causal · cuentas derivadas de ADC</strong><canvas aria-label="ECG filtrado, mismos índices y ventana" role="img"></canvas></div>
  <p class="notice" role="status">Esperando muestras.</p>
</section>
"""
_CSS="""
.hp5-ecg-root {color:var(--st-text-color);font-family:var(--st-font);width:100%}
.signal {background:var(--st-secondary-background-color);padding:16px;border:1px solid var(--st-border-color);border-radius:10px;margin:12px 0}
canvas {display:block;width:100%;height:240px}
.notice {font-size:0.85rem;min-height:2.5em;margin:6px 0}
"""
_JS="""
const instances = new WeakMap();
export default function({data, parentElement, setStateValue}) {
  const root=parentElement.querySelector('.hp5-ecg-root');
  if(!root)return;
  let s=instances.get(parentElement);
  if(!s){
    s={rows:[],last:-1,stream:null,limits:[1,1],canvases:Array.from(root.querySelectorAll('canvas')),
       stages:[document.createElement('canvas'),document.createElement('canvas')],
       draws:0,gaps:0,raf:0,mount:1,drawMs:0,disposed:false,ackSent:null};
    instances.set(parentElement,s);root.__hp5=s;
    // Acknowledge painted data at most twice a second. An ACK is a widget
    // state event: emitting it on every drawing could drive extra reruns.
    s.lastAckAt=-Infinity;s.ackTimer=0;
    s.requestAck=()=>{
      if(s.ackTimer || s.last<0)return;
      s.ackTimer=setTimeout(()=>{
        s.ackTimer=0;if(s.disposed || s.drawnLast<0)return;
        const signature=s.stream+':'+s.drawnLast;
        if(s.ackSent!==signature){
          s.ackSent=signature;s.lastAckAt=performance.now();
          s.emit('ack',{stream:s.stream,index:s.drawnLast});
        }
      },Math.max(0,500-(performance.now()-s.lastAckAt)));
    };
    s.draw=()=>{
      s.raf=0;if(s.disposed)return;
      const started=performance.now(), fs=s.fs||128;
      const end=s.last<0?10:Math.max(10,(s.last+1)/fs), begin=Math.max(0,end-10);
      const bg=s.colors?.background||'#FFFFFF',text=s.colors?.text||'#202631';
      for(let ch=0;ch<2;ch++){
        const canvas=s.canvases[ch],stage=s.stages[ch];
        const width=Math.max(180,Math.round(canvas.getBoundingClientRect().width)),height=240;
        const dpr=window.devicePixelRatio||1;
        if(stage.width!==Math.round(width*dpr)||stage.height!==Math.round(height*dpr)){
          stage.width=Math.round(width*dpr);stage.height=Math.round(height*dpr);
        }
        const ctx=stage.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);
        ctx.fillStyle=bg;ctx.fillRect(0,0,width,height);
        for(const r of s.rows)s.limits[ch]=Math.max(s.limits[ch],Math.abs(r[ch+1])*1.15);
        const limit=s.limits[ch], left=62, right=width-12, top=15, bottom=208;
        ctx.setLineDash([]);ctx.strokeStyle=text;ctx.globalAlpha=.16;ctx.lineWidth=.6;ctx.beginPath();
        for(let k=0;k<=10;k++){const x=left+(right-left)*k/10;ctx.moveTo(x,top);ctx.lineTo(x,bottom);}
        for(let k=0;k<=4;k++){const y=top+(bottom-top)*k/4;ctx.moveTo(left,y);ctx.lineTo(right,y);}
        ctx.stroke();ctx.globalAlpha=1;ctx.fillStyle=text;ctx.font='12px Inter, "Segoe UI", Arial, sans-serif';
        for(let k=0;k<=4;k++)ctx.fillText((limit*(1-k/2)).toPrecision(3),0,top+(bottom-top)*k/4+4);
        for(let k=0;k<=10;k+=2)ctx.fillText((begin+k).toFixed(1),left+(right-left)*k/10-10,225);
        ctx.fillText('Segundos nominales · fs provisional',left,239);
        ctx.save();ctx.beginPath();ctx.rect(left,top,right-left,bottom-top);ctx.clip();
        ctx.strokeStyle=ch===0?s.colors?.raw:s.colors?.filtered;ctx.lineWidth=1.5;ctx.setLineDash(ch===0?[3,2]:[]);ctx.beginPath();
        let previous=null;
        for(const row of s.rows){
          const x=left+(row[0]/fs-begin)/10*(right-left);
          const y=top+(1-row[ch+1]/limit)/2*(bottom-top);
          if(previous && row[0]===previous[0]+1 && row[3]===previous[3])ctx.lineTo(x,y);
          else ctx.moveTo(x,y);
          previous=row;
        }
        ctx.stroke();ctx.restore();
        // Compose offscreen, then replace the visible bitmap in one JS task.
        // Never clear a visible canvas while waiting for data/rendering.
        if(canvas.width!==stage.width||canvas.height!==stage.height){canvas.width=stage.width;canvas.height=stage.height;}
        canvas.getContext('2d').drawImage(stage,0,0);
      }
      s.draws++;s.drawMs=performance.now()-started;s.drawnLast=s.last;
      root.dataset.lastIndex=String(s.last);root.dataset.draws=String(s.draws);
      const notice=s.error || (s.gaps?`Advertencia: ${s.gaps} muestras anteriores ya no están disponibles para esta vista. No se han reconstruido.`:
        (s.history?`Vista iniciada desde el índice ${s.history}; el historial anterior no está en el buffer.`:'Datos originales y filtrados sin interpolación temporal. fs provisional.'));
      root.querySelector('.notice').textContent=s.last<0?'Esperando muestras.':notice;
      root.dispatchEvent(new CustomEvent('hp5-draw',{detail:{last:s.last,ms:s.drawMs,
        waitMs:s.pendingSince?started-s.pendingSince:0,count:s.rows.length}}));
      s.pendingSince=null;
      s.requestAck();
    };
    s.schedule=()=>{if(!s.raf)s.raf=requestAnimationFrame(s.draw);};
    s.resize=new ResizeObserver(s.schedule);for(const c of s.canvases)s.resize.observe(c);
  }
  s.emit=setStateValue;
  if(!data)return;
  if(s.stream!==data.stream){
    s.rows=[];s.last=-1;s.stream=data.stream;s.limits=[1,1];s.gaps=0;s.history=data.history_before_window;
    s.ackSent=null;s.error=null;s.drawnLast=-1;
    clearTimeout(s.ackTimer);s.ackTimer=0;s.lastAckAt=-Infinity;
  }
  const colorsChanged=JSON.stringify(s.colors)!==JSON.stringify(data.colors);
  s.fs=data.fs;s.colors=data.colors;
  if(s.last<0 && data.rows.length)s.history=Math.max(data.history_before_window||0,data.rows[0][0]);
  const added=[];
  for(const row of data.rows){
    if(row.length!==4 || !Number.isSafeInteger(row[0]) || !row.every(Number.isFinite)){
      s.error='Datos gráficos incompatibles; se conserva la última señal.';continue;
    }
    if(row[0]<=s.last)continue;
    if(s.last>=0 && row[0]!==s.last+1)s.gaps+=row[0]-s.last-1;
    s.rows.push(row);s.last=row[0];added.push(row);
  }
  // Keep acquisition indices; trimming is the explicitly requested moving view.
  const first=s.last-Math.round(10*s.fs)+1;
  while(s.rows.length && s.rows[0][0]<first)s.rows.shift();
  if(added.length){
    if(!s.pendingSince)s.pendingSince=performance.now();
    root.dispatchEvent(new CustomEvent('hp5-append',{detail:added}));
  }
  if(added.length || !s.draws || s.error || colorsChanged)s.schedule();
  return ()=>{s.disposed=true;cancelAnimationFrame(s.raf);clearTimeout(s.ackTimer);s.resize.disconnect();instances.delete(parentElement);delete root.__hp5;};
}
"""

_CANVAS=st.components.v2.component('impulso_healthypi_canvas',html=_HTML,css=_CSS,js=_JS)


def persistent_ecg(packet):
    """Stable session-scoped widget; no global ECG state, HTTP routes or assets."""
    return _CANVAS(data=packet,key='hp5_ecg_canvas',on_ack_change=lambda:None,
                   height=620,width='stretch')
