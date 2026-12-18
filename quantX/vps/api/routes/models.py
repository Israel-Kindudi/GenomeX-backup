# vps/api/routes/models.py
from fastapi import APIRouter, Depends, HTTPException
import os
import joblib
from ..security import auth_required
from ..config import settings


router = APIRouter()


@router.get("")
async def list_models(actor=Depends(auth_required)):
    """List all trained model versions."""
    if not os.path.exists(settings.model_dir):
        return {"versions": [], "active": None}
    
    versions = []
    for d in os.listdir(settings.model_dir):
        path = os.path.join(settings.model_dir, d)
        if os.path.isdir(path):
            reports_file = os.path.join(path, 'reports.pkl')
            versions.append({
                'version': d,
                'created': os.path.getctime(path),
                'has_reports': os.path.exists(reports_file),
            })
    
    active_file = os.path.join(settings.model_dir, 'ACTIVE')
    active = None
    if os.path.exists(active_file):
        with open(active_file) as f:
            active = f.read().strip()
    
    return {"versions": versions, "active": active}


@router.post("/{version}/activate")
async def activate_model(version: str, actor=Depends(auth_required)):
    """Set a model version as the active one for inference."""
    model_path = os.path.join(settings.model_dir, version)
    if not os.path.exists(os.path.join(model_path, 'fold_models.pkl')):
        raise HTTPException(404, "Model version not found")
    
    with open(os.path.join(settings.model_dir, 'ACTIVE'), 'w') as f:
        f.write(version)
    
    return {"active": version}