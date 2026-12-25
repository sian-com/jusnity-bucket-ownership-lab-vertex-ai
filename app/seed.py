"""最初から入っている架空データ。モデルは、係数を並べただけの無害な JSON。"""
import hashlib
import json

BUCKET_A = "demo-ml-team-a-models"                       # 自分のプロジェクトのバケット
BUCKET_B = "demo-ml-team-a-staging-region-east1"         # 名前は A の既定名と同じだが、別プロジェクト B の所有
SEED_MODEL_ID = "seed-changed-model"
SEED_OBJECT = "seed/changed-model.json"


def model_text(weights: list[float], bias: float) -> str:
    return json.dumps({"format": "lab-linear-v1", "features": ["x1", "x2"], "weights": weights, "bias": bias})


REGISTERED = model_text([1.0, 2.0], 0.5)    # 登録したときの中身
CHANGED = model_text([1.0, 2.0], 900.0)     # いま保存先にある中身（登録の後に変わった、という設定）
REGISTERED_SHA256 = hashlib.sha256(REGISTERED.encode("utf-8")).hexdigest()
