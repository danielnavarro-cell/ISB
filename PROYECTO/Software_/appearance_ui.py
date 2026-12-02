"""Visible appearance control delegating to Streamlit's native dual themes.

There is no public Python theme setter in Streamlit 1.67. The small CCv2
bridge clicks the native menu's accessible Light/Dark controls, rather than
rewriting CSS, using React internals or changing global server configuration.
The native browser preference contains no evaluation or identity data.
"""
import streamlit as st
from app_theme import current_mode, get_palette

_HTML = """
<section aria-label="Apariencia de IMPULSO">
  <span>Tema</span>
  <div role="radiogroup" aria-label="Tema de IMPULSO">
    <button type="button" role="radio" data-mode="light">Claro</button>
    <button type="button" role="radio" data-mode="dark">Oscuro</button>
  </div>
  <small role="status" aria-live="polite"></small>
</section>
"""
_CSS = """
section {display:flex;flex-wrap:wrap;align-items:center;gap:.65rem;
 color:var(--st-text-color);font:600 14px var(--st-font), 'Segoe UI', Arial, sans-serif}
[role=radiogroup] {display:flex;gap:4px}
button {background:var(--st-secondary-background-color);color:var(--st-text-color);
 border:1px solid var(--st-border-color);border-radius:8px;min-height:44px;
 padding:8px 16px;font:inherit;cursor:pointer}
button[aria-checked=true] {border-color:var(--st-primary-color);box-shadow:inset 0 -3px var(--st-primary-color)}
button:focus-visible {outline:2px solid var(--st-primary-color);outline-offset:2px}
small {font-weight:400;font-size:12px}
"""
_JS = """
const instances = new WeakMap();
export default function({parentElement, data, setStateValue}) {
  const root=parentElement.querySelector('section');
  if(!root)return;
  let state=instances.get(parentElement);
  if(!state){state={notified:null,busy:false};instances.set(parentElement,state);}
  const buttons=Array.from(root.querySelectorAll('button'));
  const style=getComputedStyle(root);
  // Native CCv2 tokens follow the active browser theme, including changes made
  // through Streamlit's own menu. No clinical or acquisition state is stored.
  const rgb=style.getPropertyValue('--st-background-color').trim();
  const matches=hex=>{
    const channels=[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16));
    return rgb.toLowerCase()===hex.toLowerCase()||rgb===`rgb(${channels.join(', ')})`;
  };
  const mode=matches(data.backgrounds.dark)?'dark':matches(data.backgrounds.light)?'light':data.mode;
  document.documentElement.dataset.impulsoTheme=mode;
  for(const b of buttons){b.setAttribute('aria-checked',String(b.dataset.mode===mode));b.tabIndex=b.dataset.mode===mode?0:-1;}
  if(state.pendingFocus===mode && data.mode===mode){
    state.pendingFocus=null;
    requestAnimationFrame(()=>buttons.find(b=>b.dataset.mode===mode)?.focus({preventScroll:true}));
  }
  if(mode!==data.mode && state.notified!==mode){state.notified=mode;setStateValue('appearance',mode);}
  if(mode===data.mode)state.notified=null;
  const waitFor=async find=>{
    for(let i=0;i<30;i++){const el=find();if(el)return el;await new Promise(resolve=>setTimeout(resolve,20));}
    throw new Error('Control de apariencia no disponible');
  };
  const select=async target=>{
    if(state.busy||target===mode)return;
    state.busy=true;
    state.pendingFocus=target;
    const notice=root.querySelector('small');notice.textContent='';
    let menu;
    try {
      // This is the only host-DOM integration. Accessible labels are checked
      // by browser regression tests; there are no hashed CSS selectors.
      menu=document.querySelector('button[aria-label="Main menu"]');
      if(!menu)throw new Error('Menú nativo no disponible');
      if(menu.getAttribute('aria-expanded')!=='true')menu.click();
      const name=target==='dark'?'Dark':'Light';
      const choice=await waitFor(()=>Array.from(document.querySelectorAll('[role="menuitemradio"]')).find(el=>
        Array.from(el.childNodes).some(node=>node.nodeType===Node.TEXT_NODE && node.textContent.trim()===name)));
      choice.click();
      if(menu.getAttribute('aria-expanded')==='true')menu.click();
      // CCv2 re-executes on the native theme update and notifies Python once.
      // No page reload, connection restart or evaluation reset is requested.
    } catch(error) {
      state.pendingFocus=null;
      console.warn('IMPULSO appearance bridge:',error.message);
      notice.textContent='Usa el menú superior → Light / Dark. El tema no se cambió.';
      if(menu?.getAttribute('aria-expanded')==='true')menu.click();
    } finally {state.busy=false;}
  };
  for(const b of buttons){
    b.onclick=()=>select(b.dataset.mode);
    b.onkeydown=e=>{if(['ArrowLeft','ArrowRight','Home','End'].includes(e.key)){
      e.preventDefault();const next=e.key==='Home'?'light':e.key==='End'?'dark':mode==='dark'?'light':'dark';
      buttons.find(x=>x.dataset.mode===next).focus();select(next);
    }};
  }
}
"""
_CONTROL=st.components.v2.component('impulso_appearance',html=_HTML,css=_CSS,js=_JS)


def appearance_selector():
    """Mount on every route; appearance survives evaluation cleanup natively."""
    # Streamlit 1.67 has no primary-button text token. Pink + white falls below
    # 4.5:1, so this narrowly scoped exception uses button kinds (not hash classes).
    # All other native control styling comes from official theme configuration.
    ink=get_palette('dark')['button_text']
    st.html(f'''<style>
    :root[data-impulso-theme="dark"] button[kind="primary"],
    :root[data-impulso-theme="dark"] button[kind="primaryFormSubmit"] {{color:{ink};}}
    </style>''')
    _CONTROL(data={'mode':current_mode(),'backgrounds':{
                 mode:get_palette(mode)['background'] for mode in ('light','dark')}},key='impulso_appearance',
             on_appearance_change=lambda:None,height='content',width='stretch')
