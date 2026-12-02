"""Session WebSocket + browser Blob downloads; no public media endpoint."""
import base64
import streamlit as st
from app_theme import download_css

_DOWNLOAD=st.components.v2.component('impulso_ecg_export',
 html='<button type="button"></button><a hidden></a>',css=download_css(),js="""
export default function({data,parentElement}) {
  const button=parentElement.querySelector('button'),a=parentElement.querySelector('a');
  button.textContent=data.label;
  button.onclick=()=>{
    const bytes=Uint8Array.from(atob(data.content),c=>c.charCodeAt(0));
    const url=URL.createObjectURL(new Blob([bytes],{type:data.mime}));
    a.href=url;a.download=data.filename;a.click();
    setTimeout(()=>{URL.revokeObjectURL(url);a.removeAttribute('href');},1000);
  };
  return ()=>{button.onclick=null;a.removeAttribute('href');};
}
""")


def download(label,content,filename,mime,key):
    _DOWNLOAD(data=dict(label=label,content=base64.b64encode(content).decode('ascii'),filename=filename,mime=mime),key=key,height='content')
