from fastapi import APIRouter

from app.api.v1.admin_and_docs import router as admin_docs_router
from app.api.v1.audit import router as audit_router
from app.api.v1.monitoring import router as monitoring_router
from app.api.v1.tasks import router as tasks_router

api_router = APIRouter()
api_router.include_router(tasks_router)
api_router.include_router(monitoring_router)
api_router.include_router(audit_router)
api_router.include_router(admin_docs_router)