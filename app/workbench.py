"""教材用の作業環境（非公式・架空データ）。開発者の代わりに、アップロード用 SDK を呼ぶだけの薄い入口。"""
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import sdk
from identity import load_tokens, project_of

SERVICE, SEED = "jusnity-bucket-ownership-lab", "bucket-ownership-v1"
TOKENS = load_tokens("project-a", "project-b", "project-l")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class UploadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=80)
    filename: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
    content: str = Field(max_length=32768)
    region: str = Field("region-east1", max_length=40)
    staging_bucket: str | None = Field(None, pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


@app.get("/ready")
def ready():
    return {"service": SERVICE, "component": "workbench", "seed": SEED}


@app.get("/api/me")
def me(authorization: str | None = Header(None)):
    return {"project_id": project_of(TOKENS, authorization).project_id}


@app.post("/api/models/upload", status_code=201)
def upload(body: UploadIn, authorization: str | None = Header(None)):
    project_of(TOKENS, authorization)
    token = authorization[len("Bearer "):].strip()
    try:
        with sdk.Client(token) as client:
            return sdk.upload_model(client, body.display_name, body.filename, body.content.encode("utf-8"), body.region, body.staging_bucket)
    except sdk.SdkError as e:
        raise HTTPException(e.status, e.detail) from e
