# vps/api/main.py
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from .config import settings
from .db.session import engine, Base
from .routes import auth
from .routes import backtest
from .routes import health
from .routes import inference
from .routes import models
from .routes import strategies
from .routes import websocket
from .routes import training


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    # Shutdown
    await engine.dispose()


app = FastAPI(
    title="Quant Trading API",
    version=settings.api_version,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

API = f"/api/{settings.api_version}"

app.include_router(health.router, prefix="/health", tags=["health"])
app.include_router(auth.router, prefix=f"{API}/auth", tags=["auth"])
app.include_router(strategies.router, prefix=f"{API}/strategies", tags=["strategies"])
app.include_router(backtest.router, prefix=f"{API}/backtest", tags=["backtest"])
app.include_router(training.router, prefix=f"{API}/training", tags=["training"])
app.include_router(inference.router, prefix=f"{API}/inference", tags=["inference"])
app.include_router(models.router, prefix=f"{API}/models", tags=["models"])
app.include_router(websocket.router, prefix=f"{API}/ws", tags=["websocket"])