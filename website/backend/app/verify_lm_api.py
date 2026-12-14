"""Browser administrator operations for deployment-wide model settings."""

from http.client import HTTPException as GatewayHTTPException
from urllib.error import HTTPError

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.kb_core.endpoints import checked_url
from src.kb_core.errors import BenchmarkError
from src.kb_core.llm_judge import JudgeConfig, JudgeUnavailable

from .auth import auth_error, require_local_admin
from .db import get_db
from .models import VerifyLMSettings
from .verify_lm import check_judge, list_gateway_models, stored_config

router = APIRouter(prefix="/api/auth/verify-lm", dependencies=[Depends(require_local_admin)])


class VerifyLMConnection(BaseModel):
    revision: int = Field(ge=0)
    base_url: str = Field(max_length=2048)
    auth_scheme: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
    api_key: SecretStr | None = Field(default=None, max_length=4096)


class VerifyLMInput(VerifyLMConnection):
    model: str = Field(max_length=256)


def _has_key(key: str) -> bool:
    return bool(key.strip() and key.strip() != "xxxxxxx" and not key.lstrip().startswith("<"))


def _view(config: JudgeConfig, revision: int) -> dict:
    return {"revision": revision, "base_url": config.base_url, "model": config.model,
            "auth_scheme": config.auth_scheme, "has_api_key": _has_key(config.api_key)}


def _conflict() -> None:
    auth_error(409, "VERIFY_LM_CHANGED", "Verify LM 配置已更新，请刷新后重试")


def _gateway(db: Session, body: VerifyLMConnection) -> tuple[str, str]:
    settings = db.get(VerifyLMSettings, 1)
    if (settings.revision if settings else 0) != body.revision:
        _conflict()
    previous = stored_config(settings)
    base_url = body.base_url.strip().rstrip("/")
    try:
        checked_url(base_url)
    except BenchmarkError:
        auth_error(422, "VERIFY_LM_INVALID", "请填写有效的网关基础地址")
    if "?" in base_url or "#" in base_url or any(char.isspace() for char in base_url):
        auth_error(422, "VERIFY_LM_INVALID", "请填写有效的网关基础地址")
    key = body.api_key.get_secret_value().strip() if body.api_key else ""
    if not key and base_url == previous.base_url:
        key = previous.api_key
    if not _has_key(key) or any(char.isspace() for char in key):
        auth_error(422, "VERIFY_LM_KEY_REQUIRED", "请填写有效的 API Key。更换网关地址时需重新填写密钥")
    return base_url, key


def _candidate(db: Session, body: VerifyLMInput) -> JudgeConfig:
    base_url, key = _gateway(db, body)
    if not (model := body.model.strip()):
        auth_error(422, "VERIFY_LM_INVALID", "请选择裁判模型")
    return JudgeConfig(base_url, key, model, body.auth_scheme)


@router.get("")
def verify_lm_settings(db: Session = Depends(get_db)):
    settings = db.get(VerifyLMSettings, 1)
    return _view(stored_config(settings), settings.revision if settings else 0)


@router.post("/models")
def verify_lm_models(body: VerifyLMConnection, db: Session = Depends(get_db)):
    base_url, key = _gateway(db, body)
    db.rollback()
    try:
        return {"items": list_gateway_models(base_url, key, body.auth_scheme)}
    except HTTPError as error:
        message = f"网关 /models 返回 HTTP {error.code}，请检查基础地址、密钥和权限"
        error.close()
        auth_error(502, "VERIFY_LM_MODELS_FAILED", message)
    except (OSError, ValueError, GatewayHTTPException, RecursionError):
        auth_error(502, "VERIFY_LM_MODELS_FAILED", "读取模型列表失败，请检查容器到网关的连通性和 /models 响应")


@router.put("")
def save_verify_lm_settings(body: VerifyLMInput, db: Session = Depends(get_db)):
    config = _candidate(db, body)
    revision = body.revision + 1
    values = {"revision": revision, "base_url": config.base_url, "model": config.model,
              "auth_scheme": config.auth_scheme, "api_key": config.api_key}
    if body.revision == 0:
        statement = insert(VerifyLMSettings).values(id=1, **values).on_conflict_do_nothing(index_elements=["id"])
    else:
        statement = update(VerifyLMSettings).where(VerifyLMSettings.id == 1,
                                                   VerifyLMSettings.revision == body.revision).values(**values)
    try:
        if db.execute(statement).rowcount != 1:
            db.rollback()
            _conflict()
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        auth_error(503, "VERIFY_LM_SAVE_FAILED", "暂时无法保存 Verify LM 配置，请重试")
    return _view(config, revision)


@router.post("/check")
def check_verify_lm_settings(body: VerifyLMInput, db: Session = Depends(get_db)):
    config = _candidate(db, body)
    db.rollback()
    try:
        check_judge(config)
    except JudgeUnavailable as error:
        message = "裁判未返回预期判定，请检查模型是否支持在线判分"
        if str(error) == "request_failed":
            message = "裁判请求失败，请检查网关连通性、密钥及模型调用权限"
        auth_error(502, "VERIFY_LM_CHECK_FAILED", message)
    return {"ok": True}
