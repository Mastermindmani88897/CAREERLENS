from fastapi import APIRouter

from app.api.v1.endpoints import (
    applications,
    auth,
    autofill,
    connectors,
    health,
    matching,
    opportunities,
    profiles,
    recommendations,
    resumes,
    worker_bridge,
)

api_router = APIRouter()
api_router.include_router(health.router, tags=["health"])
api_router.include_router(auth.router, prefix="/auth", tags=["authentication"])
api_router.include_router(resumes.router, prefix="/resumes", tags=["resumes"])
api_router.include_router(profiles.router, prefix="/profiles", tags=["profiles"])
api_router.include_router(opportunities.router, prefix="/opportunities", tags=["opportunities"])
api_router.include_router(connectors.router, prefix="/connectors", tags=["connectors"])
api_router.include_router(
    recommendations.router,
    prefix="/recommendations",
    tags=["recommendations"],
)
api_router.include_router(
    matching.router,
    prefix="/matches",
    tags=["matching"],
)
api_router.include_router(
    applications.router,
    prefix="/applications",
    tags=["applications"],
)
api_router.include_router(
    autofill.router,
    prefix="/autofill",
    tags=["autofill"],
)
api_router.include_router(
    worker_bridge.router,
    prefix="/worker-bridge",
    tags=["worker-bridge"],
)
