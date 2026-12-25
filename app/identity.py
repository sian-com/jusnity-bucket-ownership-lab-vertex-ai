"""デモ用トークンの照合と、架空のプロジェクトの一覧（3つのサービスで共通）。トークンは環境変数から受け取る。"""
import hmac
import os
from typing import NamedTuple

from fastapi import HTTPException


class Project(NamedTuple):
    project_id: str
    project_number: str


PROJECTS = {
    "project-a": Project("demo-ml-team-a", "100000000001"),
    "project-b": Project("demo-other-team-b", "200000000002"),
    "project-l": Project("demo-long-project-for-training", "300000000003"),  # 30文字（上限いっぱいの長い ID）
}
ENV_OF = {
    "project-a": "LAB_PROJECT_A_TOKEN",
    "project-b": "LAB_PROJECT_B_TOKEN",
    "project-l": "LAB_PROJECT_L_TOKEN",
    "serving": "LAB_SERVING_TOKEN",
}


def load_tokens(*roles: str) -> dict[str, str]:
    tokens = {role: os.environ.get(ENV_OF[role], "").strip() for role in roles}
    if not all(tokens.values()) or len(set(tokens.values())) != len(tokens):
        raise RuntimeError("demo tokens must be non-empty and different from each other")
    return tokens


def role_of(tokens: dict[str, str], authorization: str | None) -> str:
    """Authorization: Bearer <token> の持ち主の役割を返す。分からなければ 401。"""
    if authorization and authorization.startswith("Bearer "):
        given = authorization[len("Bearer "):].strip().encode("utf-8")
        for role, token in tokens.items():
            if hmac.compare_digest(given, token.encode("utf-8")):
                return role
    raise HTTPException(401, "authentication_required")


def project_of(tokens: dict[str, str], authorization: str | None) -> Project:
    """プロジェクトのトークンだけを受け付ける。"""
    role = role_of(tokens, authorization)
    if role not in PROJECTS:
        raise HTTPException(403, "project_token_required")
    return PROJECTS[role]
