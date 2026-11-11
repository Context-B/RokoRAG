# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from fastapi import FastAPI

from app.api.router import api_router


app = FastAPI(
    title="RokoRAG",
    version="0.1.0",
    description="File indexing service for crawling, extracting, and vectorizing documents.",
)

app.include_router(api_router)

@app.on_event("startup")
def startup_message() -> None:
    print("RokoRAG application startup complete.")
    print("Indexing scaffold is running.")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
