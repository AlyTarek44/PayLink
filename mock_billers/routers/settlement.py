from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mock_billers.settlement import SettlementError, generate_settlement

router = APIRouter(prefix="/mock/settlement", tags=["settlement"])


class GenerateSettlementRequest(BaseModel):
    biller_code: str
    business_date: str
    anomalies: list[Any] = Field(default_factory=list)


@router.post("/generate")
def generate_settlement_endpoint(body: GenerateSettlementRequest) -> JSONResponse:
    try:
        settlement_file = generate_settlement(
            biller_code=body.biller_code,
            business_date=body.business_date,
            anomalies=body.anomalies,
        )
    except SettlementError as exc:
        return JSONResponse(
            status_code=422,
            content={
                "status": "error",
                "error_code": exc.error_code,
                "message": exc.message,
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "biller_code": body.biller_code.strip().upper(),
            "business_date": body.business_date,
            "filename": settlement_file.filename,
            "row_count": settlement_file.row_count,
            "csv": settlement_file.csv,
        },
    )
