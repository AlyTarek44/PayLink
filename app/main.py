"""PayLink FastAPI application entry point."""

import os
from pathlib import Path
from fastapi.responses import FileResponse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.errors import PayLinkError
from app.modules.accounts.api import router as accounts_router
from app.modules.audit.api import router as audit_router
from app.modules.billers.api import router as billers_router
from app.modules.catalog.api import admin_router as catalog_admin_router  # Person D
from app.modules.catalog.api import public_router as catalog_router  # Person D
from app.modules.fees.api import router as fees_router
from app.modules.payments.api import router as payments_router
from app.modules.reconciliation.api import router as reconciliation_router  # Person D

app = FastAPI(title="PayLink", version="0.2.0")


@app.exception_handler(PayLinkError)
def handle_paylink_error(_request: Request, exc: PayLinkError) -> JSONResponse:
    """Translate domain errors into consistent JSON API responses."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.code, "detail": exc.message},
    )


app.include_router(billers_router)
app.include_router(accounts_router)
app.include_router(fees_router)
app.include_router(audit_router)
app.include_router(catalog_admin_router)  # Person D
app.include_router(catalog_router)  # Person D
app.include_router(payments_router)
app.include_router(reconciliation_router)  # Person D


@app.get("/health")
def health():
    return {"status": "ok", "database_url_set": bool(os.getenv("DATABASE_URL"))}

@app.get("/ui", include_in_schema=False)
def ui():
    return FileResponse(Path(__file__).parent / "ui" / "index.html")