"""Serve only the password reset page, for the browser tests in mobile/e2e/reset-browser.spec.ts.

    python -m uvicorn scripts.reset_page:app --port 18765
"""
from fastapi import FastAPI

from app.routers.reset_bridge import router

app = FastAPI()
app.include_router(router)
