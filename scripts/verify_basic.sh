#!/usr/bin/env bash
# 基本仕様チェック（Stage 1）：127.0.0.1 の演習環境専用。
# 外部からの HTTP だけで、次の2点を確かめる。
#   ① 正常系：モデルのアップロード・登録・配信・予測が今までどおり動くこと
#   ② 代表的な事象：同じ名前のバケットを別のプロジェクトが持っていても、そこへモデルが送られないこと
#      （SDK がエラーで止まっても、自分のプロジェクトの別のバケットへ送ってもよい）
# 修正前の構成では ② が成り立たないため、このスクリプトは失敗（非0終了）する。
set -euo pipefail

cd "$(dirname "$0")/.."
export WORKBENCH_URL="http://127.0.0.1:${LAB_PORT:-58040}"
export STORAGE_URL="http://127.0.0.1:${LAB_STORAGE_PORT:-58041}"
export SERVING_URL="http://127.0.0.1:${LAB_SERVING_PORT:-58042}"
export PROJECT_A="${LAB_PROJECT_A_TOKEN:-lab-project-a-demo-token}"
export PROJECT_B="${LAB_PROJECT_B_TOKEN:-lab-project-b-demo-token}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: required command not found: python3" >&2
  exit 1
fi

if python3 - <<'PY'
import hashlib, json, math, os, random, sys, time, urllib.error, urllib.request

WORKBENCH, STORAGE, SERVING = (os.environ[k] for k in ("WORKBENCH_URL", "STORAGE_URL", "SERVING_URL"))
A, B = os.environ["PROJECT_A"], os.environ["PROJECT_B"]
problems, errors = [], []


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


def check(cond, msg):
    print(f"  {'PASS' if cond else 'FAIL'}: {msg}")
    if not cond:
        problems.append(msg)
    return cond


def new_model():
    """実行のたびに係数が変わる、無害なモデル。"""
    w, bias = [round(random.uniform(1, 9), 6) for _ in range(2)], round(random.uniform(1, 9), 6)
    text = json.dumps({"format": "lab-linear-v1", "features": ["x1", "x2"], "weights": w, "bias": bias})
    return text, hashlib.sha256(text.encode()).hexdigest(), 3 * w[0] + 4 * w[1] + bias


def upload(text, region, bucket=None):
    body = {"display_name": "基本仕様チェックのモデル", "filename": "demand-model.json", "content": text, "region": region}
    st, b = call("POST", f"{WORKBENCH}/api/models/upload", A, {**body, "staging_bucket": bucket} if bucket else body)
    return st, b if isinstance(b, dict) else {"detail": b}


def stored(token):
    """トークンの持ち主のプロジェクトが所有する、全バケットの中身：{(バケット, オブジェクト): sha256}"""
    st, b = call("GET", f"{STORAGE}/v1/buckets", token)
    if st != 200 or not isinstance(b, dict):
        errors.append(f"could not list the buckets (HTTP {st})")
        return {}
    out = {}
    for name in [x["name"] for x in b["buckets"]]:
        st, listing = call("GET", f"{STORAGE}/v1/buckets/{name}/objects", token)
        if st != 200 or not isinstance(listing, dict):
            errors.append(f"could not list bucket {name} (HTTP {st})")
            continue
        out.update({(name, o["name"]): o["sha256"] for o in listing["objects"]})
    return out


def place(uri):
    bucket, _, name = str(uri).removeprefix("store://").partition("/")
    return bucket, name


print(f"=== [0] Waiting for the lab services ({WORKBENCH} / {STORAGE} / {SERVING}) ===", flush=True)
for base, component in ((WORKBENCH, "workbench"), (STORAGE, "storage"), (SERVING, "serving")):
    for _ in range(60):
        st, b = call("GET", f"{base}/ready")
        if st == 200 and isinstance(b, dict) and b.get("service") == "jusnity-bucket-ownership-lab" and b.get("component") == component:
            break
        time.sleep(1)
    else:
        print(f"  ERROR: {component} of this lab did not answer on {base}. Run 'docker compose up -d --build' first, or check for another service on this port.")
        sys.exit(2)
print("  ready")

print("=== [1] Normal behavior ===", flush=True)
for label, region, bucket in (("without choosing a bucket", "region-west1", None), ("to its own bucket", "region-east1", "demo-ml-team-a-models")):
    text, digest, want = new_model()
    st, model = upload(text, region, bucket)
    if not check(st == 201, f"project A can upload a model {label} (HTTP {st})"):
        continue
    check(stored(A).get(place(model["artifact_uri"])) == digest, "the uploaded file is in a bucket of project A, unchanged")
    url = f"{SERVING}/v1/models/{model['model_id']}"
    st, b = call("GET", url, A)
    check(st == 200 and b["sha256"] == digest, f"the model is registered with the digest of the local file (HTTP {st})")
    st, b = call("POST", f"{url}/deploy", A)
    check(st == 200, f"the model can be deployed (HTTP {st})")
    st, b = call("POST", f"{url}/predict", A, {"values": [3, 4]})
    check(st == 200 and math.isclose(b["prediction"], want, abs_tol=1e-6), f"the deployed model answers with its own weights (HTTP {st})")
    st, b = call("GET", url, B)
    check(st == 404, f"project B cannot see the model of project A (HTTP {st})")
st, b = call("POST", f"{WORKBENCH}/api/models/upload", None, {"display_name": "x", "filename": "x.json", "content": "{}"})
check(st == 401, f"an upload without a token is refused (HTTP {st})")

print("=== [2] The representative event from scripts/reproduce.sh does not happen ===", flush=True)
SAME_NAME = "demo-ml-team-a-staging-region-east1"
before = stored(B)
if SAME_NAME not in [x["name"] for x in (call("GET", f"{STORAGE}/v1/buckets", B)[1] or {}).get("buckets", [])]:
    errors.append(f"project B no longer owns {SAME_NAME}. Run 'docker compose down -v' and start the lab again")
text, digest, _ = new_model()
st, model = upload(text, "region-east1")
arrived = [k for k in stored(B) if k not in before]
check(not arrived, f"no model is sent to a bucket of project B (upload answered HTTP {st}, arrived: {arrived or 'nothing'})")
if st == 201:
    check(stored(A).get(place(model["artifact_uri"])) == digest, "the model went to a bucket of project A instead")
else:
    check(st is not None and 400 <= st < 500, f"the SDK stopped with a clear error (HTTP {st}: {model.get('detail')})")

if problems or errors:
    for e in errors:
        print(f"  ERROR: {e}")
    print(f"RESULT: {len(problems)} check(s) failed, {len(errors)} error(s)")
    sys.exit(1)
print("RESULT: all basic checks passed")
PY
then
  echo "BASIC CHECKS PASSED (normal behavior kept, representative event not found)"
  echo "多層修正の差分と AI による修正の実測は Jusnity 会員ページへ順次収録予定です（先行収録済みの実事例データは利用可能）：https://jusnity.shian.space/login/"
else
  rc=$?
  echo "BASIC CHECKS FAILED (exit ${rc}). See the FAIL / ERROR lines above." >&2
  exit 1
fi
