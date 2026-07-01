from fastapi import FastAPI

from app.api import router

app = FastAPI(
    title="Approval Service",
    version="1.0.0",
    description="Workspace-isolated content approval workflow",
)
app.include_router(router)
