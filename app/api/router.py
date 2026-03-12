from fastapi import APIRouter

from app.api.endpoints import analytics, config, control, health, market, metrics, trades

api_router = APIRouter()

api_router.include_router(health.router, tags=["health"])
api_router.include_router(config.router, tags=["config"])
api_router.include_router(market.router, tags=["market"])
api_router.include_router(trades.router, tags=["trades"])
api_router.include_router(metrics.router, tags=["metrics"])
api_router.include_router(control.router, tags=["control"])
api_router.include_router(analytics.router, tags=["analytics"])
