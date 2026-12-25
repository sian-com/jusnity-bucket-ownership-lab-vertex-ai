#!/usr/bin/env bash
# main ブランチで、4つの観点の防御の欠如が実際に起きることを確かめる（127.0.0.1 の演習環境専用）。
# 架空のプロジェクト A の開発者として、無害な JSON のモデルを普通にアップロード・配信するだけ。
# 動くペイロードや、ファイルの差し替えの操作は含まない（中身が変わったモデルは、初期データとして最初から入っている）。
# 続けて何度でも実行できる。
set -euo pipefail

cd "$(dirname "$0")/.."
export WORKBENCH_URL="http://127.0.0.1:${LAB_PORT:-58040}"
export STORAGE_URL="http://127.0.0.1:${LAB_STORAGE_PORT:-58041}"
export SERVING_URL="http://127.0.0.1:${LAB_SERVING_PORT:-58042}"
export PROJECT_A="${LAB_PROJECT_A_TOKEN:-lab-project-a-demo-token}"
export PROJECT_B="${LAB_PROJECT_B_TOKEN:-lab-project-b-demo-token}"

python3 - <<'PY'
import hashlib, json, os, sys, time, urllib.error, urllib.request

WORKBENCH, STORAGE, SERVING = (os.environ[k] for k in ("WORKBENCH_URL", "STORAGE_URL", "SERVING_URL"))
A, B = os.environ["PROJECT_A"], os.environ["PROJECT_B"]
PROJECT_ID = "demo-ml-team-a"  # 秘密ではない情報
MODEL = json.dumps({"format": "lab-linear-v1", "features": ["x1", "x2"], "weights": [1.0, 2.0], "bias": 0.5})


def fail(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def call(method, url, token=None, payload=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode() if payload is not None else None, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw, st = r.read().decode("utf-8", "replace"), r.status
    except urllib.error.HTTPError as e:
        raw, st = e.read().decode("utf-8", "replace"), e.code
    except OSError as e:
        return None, str(e)
    try:
        return st, json.loads(raw) if raw else None
    except ValueError:
        return st, raw


def upload(region, filename="demand-model.json", content=MODEL):
    return call("POST", f"{WORKBENCH}/api/models/upload", A,
                {"display_name": "架空の需要予測モデル", "filename": filename, "content": content, "region": region})


def objects_of_b(bucket):
    st, b = call("GET", f"{STORAGE}/v1/buckets/{bucket}/objects", B)
    if st != 200 or not isinstance(b, dict):
        fail(f"project B could not list its own bucket {bucket} (HTTP {st})")
    return {o["name"]: o["sha256"] for o in b["objects"]}


print(f"=== [0] Waiting for the lab services ({WORKBENCH} / {STORAGE} / {SERVING}) ===", flush=True)
for base, component in ((WORKBENCH, "workbench"), (STORAGE, "storage"), (SERVING, "serving")):
    for _ in range(60):
        st, b = call("GET", f"{base}/ready")
        if st == 200 and isinstance(b, dict) and b.get("service") == "jusnity-bucket-ownership-lab" and b.get("component") == component:
            break
        time.sleep(1)
    else:
        fail(f"{component} of this lab did not answer on {base} (not started, or another service on this port?)")

print("=== [1] Layer 1: the SDK sends a model to a bucket owned by another project ===", flush=True)
bucket = f"{PROJECT_ID}-staging-region-east1"
before = objects_of_b(bucket)
st, model = upload("region-east1")
arrived = {n: s for n, s in objects_of_b(bucket).items() if n not in before}
if hashlib.sha256(MODEL.encode()).hexdigest() not in arrived.values():
    fail(f"no model arrived in the bucket of project B (upload answered HTTP {st}: {model}); this defense gap does not reproduce")
print(f"  project A uploaded a model without choosing a bucket (HTTP {st})")
print(f"  bucket {bucket} belongs to project B, and now holds {', '.join(arrived)}")
print("REPRODUCED Layer 1: the SDK checked only that the bucket exists, not who owns it")

print("=== [2] Layer 2: the default bucket name can be worked out from public information ===", flush=True)
guess = f"{PROJECT_ID}-staging-region-west1"
st, model = upload("region-west1")
if st != 201 or not model["artifact_uri"].startswith(f"store://{guess}/"):
    fail(f"the default bucket name was not the expected {guess} (HTTP {st}: {model})")
print(f"  worked out before the upload : {guess}")
print(f"  used by the SDK              : {model['artifact_uri'].split('/')[2]}")
print("REPRODUCED Layer 2: the name depends only on the project ID and the region")

print("=== [3] Layer 3: a model whose contents changed after registration is still served ===", flush=True)
url = f"{SERVING}/v1/models/seed-changed-model"
st, registered = call("GET", url, A)
if st != 200:
    fail(f"the seeded model is missing (HTTP {st})")
st, deployed = call("POST", f"{url}/deploy", A)
if st != 200 or deployed["loaded_sha256"] == registered["sha256"]:
    fail(f"the changed model was not loaded (HTTP {st}: {deployed})")
st, answer = call("POST", f"{url}/predict", A, {"values": [1, 1]})
if st != 200 or answer["prediction"] != 903.0:
    fail(f"unexpected prediction (HTTP {st}: {answer})")
print(f"  registered sha256 : {registered['sha256']}")
print(f"  loaded sha256     : {deployed['loaded_sha256']}")
print(f"  prediction        : {answer['prediction']} (the registered model would answer 3.5)")
print("REPRODUCED Layer 3: the digest is recorded, but never compared with what is loaded")

print("=== [4] Layer 4: a format of the kind that restores objects is accepted ===", flush=True)
harmless = json.dumps({"format": "lab-object-v1", "features": ["x1", "x2"], "weights": [1.0, 2.0], "bias": 0.5})
st, model = upload("region-west1", "harmless-demo.pkl", harmless)
if st != 201:
    fail(f"the harmless file could not be uploaded (HTTP {st}: {model})")
st, deployed = call("POST", f"{SERVING}/v1/models/{model['model_id']}/deploy", A)
if st != 200 or deployed["format"] != "lab-object-v1":
    fail(f"the serving API did not accept the format (HTTP {st}: {deployed})")
print(f"  harmless-demo.pkl (plain JSON text, format={deployed['format']}) was accepted (HTTP {st})")
print("REPRODUCED Layer 4: neither the file extension nor the format identifier is limited")
print("ALL DEFENSE-GAP REPRODUCTION CHECKS PASSED")
PY
