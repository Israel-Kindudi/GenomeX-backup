# vps/api/routes/health.py
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from datetime import datetime
from ..db.session import get_db
from ..config import settings

router = APIRouter()


@router.get("")
async def health(db: AsyncSession = Depends(get_db)):
    checks = {}
    
    # DB
    try:
        await db.execute(text("SELECT 1"))
        checks['database'] = 'ok'
    except Exception as e:
        checks['database'] = f'error: {e}'
    
    # Redis
    try:
        import redis.asyncio as redis
        r = redis.from_url(settings.redis_url)
        await r.ping()
        await r.close()
        checks['redis'] = 'ok'
    except Exception as e:
        checks['redis'] = f'error: {e}'
    
    # Disk
    import shutil
    total, used, free = shutil.disk_usage(settings.model_dir)
    checks['disk_free_gb'] = round(free / (1024**3), 1)
    checks['disk_ok'] = free / total > 0.1
    
    return {
        'status': 'healthy' if all(
            v in ('ok', True) for k, v in checks.items()
            if k in ('database', 'redis', 'disk_ok')
        ) else 'degraded',
        'timestamp': datetime.utcnow().isoformat(),
        'checks': checks,
    }