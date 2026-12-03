"""Build a reviewable upload folder locally. Never connects to GitHub/Cloud."""
from pathlib import Path
import hashlib
import json
import shutil

ROOT=Path(__file__).resolve().parents[1]
FILES=(
    'app.py','access_entry.py','public_demo.py','workflow_ui.py','workflow_runtime.py','web_research.py','report_qr.py',
    'mail_service.py','evaluation_store.py','pdf_report.py','private_pdf_download.py',
    'app_theme.py','appearance_ui.py','p4_pipeline.py','p4_charts.py','ecg_import.py','filters.py',
    'peak_detection.py','features.py','classification.py','requirements-app.txt',
    'qrs_integration.py','qrs_evaluation.py','ecg_quality.py','quality_inputs.py',
    'quality_ui.py','ecg_replay.py','replay_ui.py','rhythm_adapter.py','rhythm_patterns.py',
    'xgboost_integration.py',
    'xgboost_worker.py','ecg_system.py','classification_ui.py','classification_presentation.py','app_features.py','bitalino_integration.py',
)


def build(destination):
    destination=Path(destination)
    allowed={'PROYECTO/Software_/'+name for name in FILES}
    # Only licensed font assets are added to the public allowlist.
    fonts=tuple((ROOT/'Software_/static/fonts').glob('*'))
    fonts=tuple(p for p in fonts if p.name in ('Inter-400.ttf','Inter-600.ttf','Manrope-600.ttf','Manrope-700.ttf','Inter-OFL.txt','Manrope-OFL.txt'))
    assets=tuple(ROOT/'Software_/ml_assets'/name for name in ('IMPULSO_XGBoost29_Entrega.zip','mitbih_101.npz','provenance.json',
                 'mitbih_100.npz','mitbih_100_archived.json','mitbih_200.npz','mitbih_200_archived.json'))
    allowed.update('PROYECTO/Software_/ml_assets/'+p.name for p in assets)
    allowed.update('PROYECTO/Software_/static/fonts/'+p.name for p in fonts)
    allowed.update({'.streamlit/config.toml','PROYECTO/Software_/requirements.txt','PROYECTO/Software_/cloud_demo.flag','MANIFIESTO.json'})
    if destination.exists() and any(str(p.relative_to(destination)).replace('\\','/') not in allowed
                                    for p in destination.rglob('*') if p.is_file()):
        raise ValueError('El destino contiene archivos fuera de la lista pública autorizada. Usa otra carpeta vacía.')
    target=destination/'PROYECTO/Software_'
    target.mkdir(parents=True,exist_ok=True)
    if any(p.name in ('Data','RandomForest','secrets.toml') for p in destination.rglob('*')):
        raise ValueError('El destino contiene datos/modelos/secretos; usa una carpeta nueva.')
    for name in FILES:
        shutil.copyfile(ROOT/'Software_'/name,target/name)
    asset_target=target/'ml_assets';asset_target.mkdir(exist_ok=True)
    for asset in assets:shutil.copyfile(asset,asset_target/asset.name)
    font_target=target/'static/fonts'
    font_target.mkdir(parents=True,exist_ok=True)
    for font in fonts:shutil.copyfile(font,font_target/font.name)
    theme_dir=destination/'.streamlit'
    theme_dir.mkdir(exist_ok=True)
    shutil.copyfile(ROOT/'.streamlit/config.toml',theme_dir/'config.toml')
    # Entrypoint requirements take precedence in Community Cloud. Do not
    # modify the original local ML/DSP requirements.txt.
    deps=(ROOT/'requirements-deploy.txt').read_text(encoding='utf-8').replace('-r Software_/requirements-app.txt','-r requirements-app.txt')
    (target/'requirements.txt').write_text(deps,encoding='utf-8')
    (target/'cloud_demo.flag').write_text('PUBLIC SAFETY BOUNDARY: anonymous demo; authenticated anonymized research only. No personal data, USB or SMTP. Do not remove.\n',encoding='utf-8')
    manifest={str(p.relative_to(destination)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest()
              for p in destination.rglob('*') if p.is_file() and p.name!='MANIFIESTO.json'}
    (destination/'MANIFIESTO.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    return manifest


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'resultados_bitalino/acceso_app_correo/paquete_cloud')
    output=parser.parse_args().output
    print(json.dumps({'folder':str(output),'files':len(build(output)),
                      'entrypoint':'PROYECTO/Software_/app.py','uploaded':False},indent=2))
