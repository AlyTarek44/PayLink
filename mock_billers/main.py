from fastapi import FastAPI

from mock_billers.routers import aquaco, electroco, electroco_v2, settlement, topupnet

app = FastAPI(title="PayLink mock billers", version="0.1.0")

app.include_router(electroco.router)
app.include_router(electroco_v2.router)
app.include_router(aquaco.router)
app.include_router(topupnet.router)
app.include_router(settlement.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
