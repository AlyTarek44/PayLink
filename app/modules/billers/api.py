import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.modules.billers.callbacks import TopUpNetCallbackHandler
from app.modules.billers.config import load_biller_settings
from app.modules.billers.repositories import SqlCallbackRepository
from app.modules.payments.api import get_payment_service

router = APIRouter(tags=["biller-callbacks"])


def get_callback_handler(
    db: Annotated[Session, Depends(get_db)],
) -> TopUpNetCallbackHandler:
    settings = load_biller_settings()
    if not settings.topupnet_callback_token:
        raise HTTPException(
            status_code=503,
            detail="TOPUPNET_CALLBACK_TOKEN is not configured",
        )
    payment_service = get_payment_service(db)
    repository = SqlCallbackRepository(db)
    return TopUpNetCallbackHandler(
        repository=repository,
        apply_biller_result=payment_service.apply_biller_result,
        expected_token=settings.topupnet_callback_token,
    )


@router.post("/api/v1/callbacks/topupnet")
async def receive_topupnet_callback(
    request: Request,
    handler: Annotated[TopUpNetCallbackHandler, Depends(get_callback_handler)],
    x_biller_token: Annotated[str | None, Header(alias="X-Biller-Token")] = None,
) -> JSONResponse:
    raw_body = await request.body()
    try:
        payload: object = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None

    outcome = handler.handle(token=x_biller_token, payload=payload)
    return JSONResponse(status_code=outcome.http_status, content=outcome.body)
