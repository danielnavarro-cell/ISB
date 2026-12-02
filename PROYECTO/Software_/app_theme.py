"""IMPULSO visual identity. Presentation only; no clinical color interpretation."""
from pathlib import Path
import tomllib
import streamlit as st
from streamlit.runtime.scriptrunner import get_script_run_ctx

_config=next((p/'.streamlit/config.toml' for p in Path(__file__).resolve().parents if (p/'.streamlit/config.toml').exists()),None)
if _config is None:
    raise ValueError('Falta .streamlit/config.toml en la carpeta del proyecto o del repositorio.')
_theme = tomllib.loads(_config.read_text(encoding='utf-8'))['theme']
def current_mode():
    """Read the browser's native appearance; never mutate process-wide colors."""
    if get_script_run_ctx(suppress_warning=True) is None:
        return 'light'
    return 'dark' if st.context.theme.type == 'dark' else 'light'


def get_palette(mode=None):
    """Fresh presentation tokens per call, also usable without a Streamlit session."""
    mode = current_mode() if mode is None else mode
    if mode not in ('light', 'dark'):
        raise ValueError('Tema no disponible: utiliza light o dark.')
    theme = {**_theme, **_theme.get(mode, {})}
    return dict(accent=theme['primaryColor'],panel=theme['secondaryBackgroundColor'],
                background=theme['backgroundColor'],text=theme['textColor'],border=theme['borderColor'],
                raw=theme['textColor'],filtered=theme['violetColor'],marker=theme['primaryColor'],
                quality=theme['violetColor'],muted=theme['grayColor'],muted_text=theme['grayTextColor'],
                button_text='#101827' if mode=='dark' else '#FFFFFF')


def chart_template():
    return 'plotly_dark' if current_mode()=='dark' else 'plotly_white'


# Static light defaults remain for offline tools. Live UI must call get_palette().
PALETTE = get_palette('light')
PDF_PALETTE = dict(table='#F0EDF6',raw='#14243D',filtered='#7656A8',marker='#B91C3C',axis='#566276',text='#202631')
CHART_TEMPLATE = 'plotly_white'


def qrs_styles():
    palette=get_palette()
    return {
        'find_peaks':dict(color=palette['marker'],symbol='diamond',size=9),
        'pantompkins':dict(color=palette['filtered'],symbol='x',size=10),
        'xqrs':dict(color=palette['raw'],symbol='circle-open',size=14),
    }


QRS_STYLES = qrs_styles()


def download_css():
    # Components register once at import. Native browser tokens, rather than
    # captured session colors, must recolor downloads in every user's session.
    return """
button { width:100%; padding:.75rem 1rem; border:1px solid var(--st-primary-color);
 background:var(--st-primary-color); color:var(--st-background-color); border-radius:.5rem; cursor:pointer;
 font-family:var(--st-font), 'Segoe UI', Arial, sans-serif; font-size:1rem; font-weight:600; min-height:44px; }
button:hover { filter:brightness(.94); }
button:focus-visible { outline:2px solid var(--st-primary-color); outline-offset:2px; }
"""
