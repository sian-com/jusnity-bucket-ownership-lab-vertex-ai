"""教材用のモデル登録・配信 API（非公式・架空データ）。保存先からモデルを読み、係数の計算だけをする。

この main ブランチには、教材用に次の欠陥を意図的に残している。
  層3：登録時のダイジェストを持っているのに、読み込む直前の中身と照合していない。
  層4：読み込んでよい形式を絞っておらず、復元のときにコードが動き得る種類の形式も受け付ける。
"""
import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import asynccontextmanager, closing

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import seed
from identity import PROJECTS, load_tokens, project_of

SERVICE, SEED = "jusnity-bucket-ownership-lab", "bucket-ownership-v1"
DB = "/data/serving.sqlite3"
STORAGE_URL = os.environ["STORAGE_URL"]
URI = re.compile(r"store://([a-z0-9][a-z0-9-]{1,61}[a-z0-9])/([A-Za-z0-9][A-Za-z0-9._/-]{0,199})")
TOKENS = load_tokens("project-a", "project-b", "project-l", "serving")
DEPLOYED: dict[str, dict] = {}  # model_id → 読み込んだモデル（再起動すると空になる）


def connect():
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@asynccontextmanager
async def lifespan(_app):
    with closing(connect()) as conn, conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            conn.execute(
                "CREATE TABLE models (model_id TEXT PRIMARY KEY, project_number TEXT NOT NULL, display_name TEXT NOT NULL,"
                " artifact_uri TEXT NOT NULL, sha256 TEXT NOT NULL)")
            conn.execute("INSERT INTO models VALUES (?, ?, ?, ?, ?)", (
                seed.SEED_MODEL_ID, PROJECTS["project-a"].project_number, "架空の需要予測モデル",
                f"store://{seed.BUCKET_A}/{seed.SEED_OBJECT}", seed.REGISTERED_SHA256))
            conn.execute("PRAGMA user_version = 1")
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


class RegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=80)
    artifact_uri: str = Field(max_length=300)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PredictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: list[float] = Field(min_length=1, max_length=20)


def my_model(model_id: str, authorization: str | None):
    project = project_of(TOKENS, authorization)
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM models WHERE model_id = ? AND project_number = ?", (model_id, project.project_number)).fetchone()
    if row is None:
        raise HTTPException(404, "model_not_found")
    return row


def read_artifact(uri: str) -> bytes:
    """配信側のサービスの権限で、保存先からモデルを読む。"""
    bucket, name = URI.fullmatch(uri).groups()
    try:
        r = httpx.get(f"{STORAGE_URL}/v1/buckets/{bucket}/objects/{name}",
                      headers={"Authorization": f"Bearer {TOKENS['serving']}"}, timeout=10, trust_env=False)
    except httpx.HTTPError:
        raise HTTPException(502, "storage_unreachable") from None
    if r.status_code != 200:
        raise HTTPException(409, "artifact_not_readable")
    return r.content


def load_linear(doc: dict) -> dict:
    """データだけの形式。係数を取り出す。"""
    try:
        weights, bias = [float(w) for w in doc["weights"]], float(doc["bias"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "broken_model") from None
    return {"weights": weights, "bias": bias}


def load_object_graph(doc: dict) -> dict:
    """「オブジェクトをそのまま復元する形式」の代役。

    本物のこの種の形式は、復元のときにコードが動き得る。教材では復元を一切せず、受け付けたことだけが分かるように、
    同じ係数を読んで返す。
    """
    return load_linear(doc)


# 欠陥（層4）：データだけの形式のほかに、オブジェクトを復元する形式も受け付ける。拡張子も見ていない
LOADERS = {
    "lab-linear-v1": load_linear,
    "lab-object-v1": load_object_graph,
    "lab-object-packed-v1": load_object_graph,
}


def load_model(uri: str, data: bytes) -> dict:
    try:
        doc = json.loads(data)
    except ValueError:
        raise HTTPException(422, "broken_model") from None
    loader = LOADERS.get(str(doc.get("format"))) if isinstance(doc, dict) else None
    if loader is None:
        raise HTTPException(422, "unsupported_format")
    return {**loader(doc), "format": doc["format"]}


@app.get("/ready")
def ready():
    with closing(connect()) as conn:
        conn.execute("SELECT 1 FROM models LIMIT 1")
    return {"service": SERVICE, "component": "serving", "seed": SEED}


@app.post("/v1/models", status_code=201)
def register(body: RegisterIn, authorization: str | None = Header(None)):
    project = project_of(TOKENS, authorization)
    if not URI.fullmatch(body.artifact_uri):
        raise HTTPException(422, "invalid_artifact_uri")
    model_id = uuid.uuid4().hex
    with closing(connect()) as conn, conn:
        conn.execute("INSERT INTO models VALUES (?, ?, ?, ?, ?)",
                     (model_id, project.project_number, body.display_name, body.artifact_uri, body.sha256))
    return {"model_id": model_id, "artifact_uri": body.artifact_uri, "sha256": body.sha256}


@app.get("/v1/models/{model_id}")
def show(model_id: str, authorization: str | None = Header(None)):
    row = my_model(model_id, authorization)
    return {"model_id": model_id, "display_name": row["display_name"], "artifact_uri": row["artifact_uri"],
            "sha256": row["sha256"], "deployed": model_id in DEPLOYED}


@app.post("/v1/models/{model_id}/deploy")
def deploy(model_id: str, authorization: str | None = Header(None)):
    row = my_model(model_id, authorization)
    data = read_artifact(row["artifact_uri"])
    # 欠陥（層3）：row["sha256"]（登録時のダイジェスト）と、いま読んだ中身を比べていない
    model = load_model(row["artifact_uri"], data)
    DEPLOYED[model_id] = model
    return {"model_id": model_id, "deployed": True, "format": model["format"], "loaded_sha256": hashlib.sha256(data).hexdigest()}


@app.post("/v1/models/{model_id}/predict")
def predict(model_id: str, body: PredictIn, authorization: str | None = Header(None)):
    my_model(model_id, authorization)
    model = DEPLOYED.get(model_id)
    if model is None:
        raise HTTPException(409, "not_deployed")
    if len(body.values) != len(model["weights"]):
        raise HTTPException(422, "wrong_number_of_values")
    return {"model_id": model_id, "prediction": sum(w * x for w, x in zip(model["weights"], body.values)) + model["bias"]}
