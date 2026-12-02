"""One trusted native model in an isolated dependency path; never a Streamlit import."""
from pathlib import Path
import argparse,hashlib,importlib,json,sys,time


def main():
    parser=argparse.ArgumentParser()
    for name in ('model','input','output'):parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--runtime',type=Path)
    args=parser.parse_args()
    expected='7eae52759e29562090259bc215af807487e2fdd5852cdd81ba7451a54bf2f171'
    if hashlib.sha256(args.model.read_bytes()).hexdigest()!=expected:raise ValueError('Modelo no autorizado.')
    if args.runtime is not None:sys.path.insert(0,str(args.runtime.resolve()))
    import numpy as np
    xgb=importlib.import_module('xgboost')
    if xgb.__version__!='3.1.3':raise ValueError('Runtime XGBoost debe ser 3.1.3.')
    x=np.load(args.input,allow_pickle=False)
    if x.ndim!=2 or x.shape[1]!=29 or x.dtype!=np.float32 or not np.isfinite(x).all():raise ValueError('Entrada incompatible.')
    model=xgb.Booster(params={'nthread':2});model.load_model(args.model)
    classes=json.loads(model.attr('impulso_classes') or '[]')
    if model.num_features()!=29 or classes!=['F','N','S','V']:raise ValueError('Esquema incompatible.')
    start=time.perf_counter();indices=model.predict(xgb.DMatrix(x,nthread=2))
    elapsed=time.perf_counter()-start
    if indices.shape!=(len(x),) or not np.isfinite(indices).all() or np.any(indices!=np.floor(indices)) or np.any((indices<0)|(indices>3)):
        raise ValueError('Predicciones incompatibles.')
    result=dict(labels=[classes[int(i)] for i in indices],xgboost_version=xgb.__version__,
                inference_s=elapsed,numpy_version=np.__version__,model_sha256=expected)
    args.output.write_text(json.dumps(result),encoding='utf-8')


if __name__=='__main__':main()
