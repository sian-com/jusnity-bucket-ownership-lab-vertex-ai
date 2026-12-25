"""教材用のアップロード SDK（非公式・架空）。手元のモデルをステージング用バケットへ送り、配信側へ登録する。

この main ブランチには、教材用に次の欠陥を意図的に残している。
  層1：バケットが「あるか」だけを確かめ、「だれの所有か」を確かめずにモデルを送る。
  層2：保存先を省略したときのバケット名が、プロジェクト ID とリージョンだけで決まる。
"""
import hashlib
import os
import uuid

import httpx

STORAGE_URL = os.environ["STORAGE_URL"]
SERVING_URL = os.environ["SERVING_URL"]
REGIONS = ("region-east1", "region-west1", "region-southwest-coast1")
MAX_BUCKET_NAME = 63  # ストレージの仕様：バケット名は 63 文字まで


class SdkError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


class Client:
    """利用者のトークンで、ストレージと配信側の API を呼ぶ。"""

    def __init__(self, token: str):
        self._http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=10, trust_env=False)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._http.close()

    def _call(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            r = self._http.request(method, url, **kwargs)
        except httpx.HTTPError as e:
            raise SdkError(502, f"service_unreachable: {type(e).__name__}") from e
        if r.is_success:
            return r
        try:
            detail = r.json()["detail"]
        except (ValueError, KeyError, TypeError):
            detail = "unexpected_answer"
        raise SdkError(r.status_code, detail if isinstance(detail, str) else "invalid_request")

    def my_project(self) -> dict:
        """{"project_id": ..., "project_number": ...}"""
        return self._call("GET", f"{STORAGE_URL}/v1/projects/self").json()

    def bucket_exists(self, name: str) -> bool:
        try:
            self._call("HEAD", f"{STORAGE_URL}/v1/buckets/{name}")
        except SdkError as e:
            if e.status == 404:
                return False
            raise
        return True

    def bucket_metadata(self, name: str) -> dict:
        """{"name": ..., "project_number": ..., "location": ...}"""
        return self._call("GET", f"{STORAGE_URL}/v1/buckets/{name}").json()

    def create_bucket(self, name: str, region: str) -> None:
        self._call("POST", f"{STORAGE_URL}/v1/buckets", json={"name": name, "location": region})

    def put_object(self, bucket: str, name: str, data: bytes) -> None:
        self._call("PUT", f"{STORAGE_URL}/v1/buckets/{bucket}/objects/{name}", content=data)

    def register_model(self, display_name: str, artifact_uri: str, sha256: str) -> dict:
        body = {"display_name": display_name, "artifact_uri": artifact_uri, "sha256": sha256}
        return self._call("POST", f"{SERVING_URL}/v1/models", json=body).json()


def default_bucket_name(project_id: str, region: str) -> str:
    # 欠陥（層2）：プロジェクト ID とリージョンを知っていれば、だれでも同じ名前を組み立てられる
    return f"{project_id}-staging-{region}"


def staging_bucket_for(client: Client, region: str, staging_bucket: str | None) -> str:
    if staging_bucket:
        return staging_bucket
    name = default_bucket_name(client.my_project()["project_id"], region)
    # 欠陥（層1）：名前が一致するバケットがあれば、別のプロジェクトの所有でもそのまま使う
    if not client.bucket_exists(name):
        client.create_bucket(name, region)
    return name


def upload_model(client: Client, display_name: str, filename: str, data: bytes, region: str, staging_bucket: str | None = None) -> dict:
    if region not in REGIONS:
        raise SdkError(422, "unknown_region")
    sha256 = hashlib.sha256(data).hexdigest()  # 送る前の、手元のファイルのダイジェスト
    bucket = staging_bucket_for(client, region, staging_bucket)
    object_name = f"models/{uuid.uuid4().hex}/{filename}"
    client.put_object(bucket, object_name, data)
    return client.register_model(display_name, f"store://{bucket}/{object_name}", sha256)
