import os

from fastapi import FastAPI

app = FastAPI(title="PayLink", version="0.1.0")


# Just to test the app and have GH workflow run the first phase test
@app.get("/health")
def health():
    return {"status": "ok", "database_url_set": bool(os.getenv("DATABASE_URL"))}
