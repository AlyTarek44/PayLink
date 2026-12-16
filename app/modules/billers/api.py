import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app.modules.billers.callbacks import TopUpNetCallbackHandler

router = APIRouter(tags=["biller-callbacks"])


def get_callback_handler() -> TopUpNetCallbackHandler:
    raise HTTPException(
        status_code=503,
        detail="TopUpNet callback handler is not configured",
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
