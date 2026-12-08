"""Serves mic_test.html and short-lived room tokens on localhost only. Spike use only."""

import os
import uuid
from datetime import timedelta
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse
from livekit import api

HERE = Path(__file__).resolve().parent
load_dotenv(HERE.parent / ".env")
app = FastAPI()


@app.get("/")
def page():
    return FileResponse(HERE / "mic_test.html")


@app.get("/token")
def token():
    room = f"spike-{uuid.uuid4().hex[:8]}"
    jwt = (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity("tester")
        .with_ttl(timedelta(minutes=10))
        .with_grants(api.VideoGrants(room_join=True, room=room))
        .to_jwt()
    )
    return {"url": os.environ["LIVEKIT_URL"], "token": jwt}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8090)
