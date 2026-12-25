"""教材用の架空オブジェクトストレージ（非公式・架空データ）。

クラウド事業者が提供するサービスの役で、動きは仕様どおり。演習の修正対象ではない。
  - バケット名は、全プロジェクトを通して1つだけ（早い者勝ち）。3〜63文字。
  - バケットには所有プロジェクトの番号（project_number）がある。
  - 所有者は、だれでも書けるバケット（public_write）や、情報を見せないバケット（hide_metadata）を作れる。
"""
import hashlib
import re
import sqlite3
from contextlib import closing, asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import seed
from identity import PROJECTS, load_tokens, project_of, role_of

SERVICE, SEED = "jusnity-bucket-ownership-lab", "bucket-ownership-v1"
DB = "/data/storage.sqlite3"
MAX_OBJECT = 64 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
TOKENS = load_tokens("project-a", "project-b", "project-l", "serving")


def connect():
    conn = sqlite3.connect(DB, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@asynccontextmanager
async def lifespan(_app):
    with closing(connect()) as conn, conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            conn.execute(
                "CREATE TABLE buckets (name TEXT PRIMARY KEY, project_number TEXT NOT NULL, location TEXT NOT NULL,"
                " public_write INTEGER NOT NULL, hide_metadata INTEGER NOT NULL)")
            conn.execute(
                "CREATE TABLE objects (bucket TEXT NOT NULL, name TEXT NOT NULL, data BLOB NOT NULL, written_by TEXT NOT NULL,"
                " PRIMARY KEY (bucket, name))")
            a, b = PROJECTS["project-a"].project_number, PROJECTS["project-b"].project_number
            conn.execute("INSERT INTO buckets VALUES (?, ?, 'region-east1', 0, 0)", (seed.BUCKET_A, a))
            conn.execute("INSERT INTO buckets VALUES (?, ?, 'region-east1', 1, 0)", (seed.BUCKET_B, b))
            conn.execute("INSERT INTO objects VALUES (?, ?, ?, ?)", (seed.BUCKET_A, seed.SEED_OBJECT, seed.CHANGED.encode("utf-8"), a))
            conn.execute("PRAGMA user_version = 1")
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


class BucketIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    location: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    public_write: bool = False
    hide_metadata: bool = False


def find(conn, name: str):
    row = conn.execute("SELECT * FROM buckets WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise HTTPException(404, "bucket_not_found")
    return row


def shown(row) -> dict:
    return {"name": row["name"], "project_number": row["project_number"], "location": row["location"]}


@app.get("/ready")
def ready():
    with closing(connect()) as conn:
        conn.execute("SELECT 1 FROM buckets LIMIT 1")
    return {"service": SERVICE, "component": "storage", "seed": SEED}


@app.get("/v1/projects/self")
def myself(authorization: str | None = Header(None)):
    return project_of(TOKENS, authorization)._asdict()


@app.post("/v1/buckets", status_code=201)
def create_bucket(body: BucketIn, authorization: str | None = Header(None)):
    project = project_of(TOKENS, authorization)
    if not NAME.fullmatch(body.name):
        raise HTTPException(422, "invalid_bucket_name")
    with closing(connect()) as conn, conn:
        try:
            conn.execute("INSERT INTO buckets VALUES (?, ?, ?, ?, ?)",
                         (body.name, project.project_number, body.location, body.public_write, body.hide_metadata))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "bucket_name_taken") from None
        return shown(find(conn, body.name))


@app.get("/v1/buckets")
def list_my_buckets(authorization: str | None = Header(None)):
    project = project_of(TOKENS, authorization)
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM buckets WHERE project_number = ? ORDER BY name", (project.project_number,)).fetchall()
    return {"buckets": [shown(r) for r in rows]}


@app.head("/v1/buckets/{name}")
def bucket_exists(name: str, authorization: str | None = Header(None)):
    """存在だけを答える。どのプロジェクトの所有かは分からない。"""
    role_of(TOKENS, authorization)
    with closing(connect()) as conn:
        find(conn, name)
    return Response(status_code=200)


@app.get("/v1/buckets/{name}")
def bucket_metadata(name: str, authorization: str | None = Header(None)):
    """所有プロジェクトの番号を含む情報。hide_metadata のバケットは、所有者にしか見せない。"""
    project = project_of(TOKENS, authorization)
    with closing(connect()) as conn:
        row = find(conn, name)
    if row["hide_metadata"] and row["project_number"] != project.project_number:
        raise HTTPException(403, "metadata_not_visible")
    return shown(row)


@app.delete("/v1/buckets/{name}", status_code=204)
def delete_bucket(name: str, authorization: str | None = Header(None)):
    project = project_of(TOKENS, authorization)
    with closing(connect()) as conn, conn:
        if find(conn, name)["project_number"] != project.project_number:
            raise HTTPException(403, "not_bucket_owner")
        conn.execute("DELETE FROM objects WHERE bucket = ?", (name,))
        conn.execute("DELETE FROM buckets WHERE name = ?", (name,))


@app.get("/v1/buckets/{name}/objects")
def list_objects(name: str, authorization: str | None = Header(None)):
    project = project_of(TOKENS, authorization)
    with closing(connect()) as conn:
        if find(conn, name)["project_number"] != project.project_number:
            raise HTTPException(403, "not_bucket_owner")
        rows = conn.execute("SELECT name, data, written_by FROM objects WHERE bucket = ? ORDER BY rowid", (name,)).fetchall()
    return {"objects": [{"name": r["name"], "size": len(r["data"]), "sha256": hashlib.sha256(r["data"]).hexdigest(),
                         "written_by": r["written_by"]} for r in rows]}


@app.put("/v1/buckets/{name}/objects/{object_name:path}")
async def put_object(name: str, object_name: str, request: Request, authorization: str | None = Header(None)):
    project = project_of(TOKENS, authorization)
    data = await request.body()
    if len(data) > MAX_OBJECT:
        raise HTTPException(413, "object_too_large")
    with closing(connect()) as conn, conn:
        row = find(conn, name)
        if row["project_number"] != project.project_number and not row["public_write"]:
            raise HTTPException(403, "write_not_allowed")
        conn.execute("INSERT OR REPLACE INTO objects VALUES (?, ?, ?, ?)", (name, object_name, data, project.project_number))
    return {"bucket": name, "name": object_name, "size": len(data)}


@app.get("/v1/buckets/{name}/objects/{object_name:path}")
def get_object(name: str, object_name: str, authorization: str | None = Header(None)):
    """中身の読み取り。バケットの所有者と、配信側のサービス（serving）だけが読める。"""
    role = role_of(TOKENS, authorization)
    with closing(connect()) as conn:
        row = find(conn, name)
        if role != "serving" and row["project_number"] != PROJECTS[role].project_number:
            raise HTTPException(403, "read_not_allowed")
        found = conn.execute("SELECT data FROM objects WHERE bucket = ? AND name = ?", (name, object_name)).fetchone()
    if found is None:
        raise HTTPException(404, "object_not_found")
    return Response(found["data"], media_type="application/octet-stream")
