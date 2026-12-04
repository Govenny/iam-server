import re
import logging
from typing import Dict, List, Optional, Tuple, Any
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.sub_platform import PermSubPlatform

logger = logging.getLogger("iam-service.platform_catalog")

# 默认预置的 4 大子平台（仅在 perm_sub_platform 为空时初始化一次；后续可自由修改 code 或删除）
DEFAULT_SUB_PLATFORMS = [
    {
        "platform_code": "MODEL_ENGINE",
        "platform_name": "模型工程平台",
        "module_prefix": "platform:model_engine:",
        "default_scope": "platform:model_engine:module:*",
        "description": "模型训练、微调与推理部署",
        "sort_order": 10,
        "status": 1,
    },
    {
        "platform_code": "COMPUTE",
        "platform_name": "算力调度平台",
        "module_prefix": "platform:compute:",
        "default_scope": "platform:compute:module:k8s",
        "description": "K8s 算力资源监控与任务调度",
        "sort_order": 20,
        "status": 1,
    },
    {
        "platform_code": "AGENT",
        "platform_name": "Agent 工程沙箱",
        "module_prefix": "platform:agent:",
        "default_scope": "platform:agent:module:*",
        "description": "智能体编排、工具链与沙箱测试",
        "sort_order": 30,
        "status": 1,
    },
    {
        "platform_code": "CAICT_DATA_ENG",
        "platform_name": "信通院数据工程",
        "module_prefix": "platform:caict_data:",
        "default_scope": "platform:caict_data:module:*",
        "description": "工业语料治理与可信数据流通",
        "sort_order": 40,
        "status": 1,
    },
]

_CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,62}$")


def normalize_platform_code(raw: str) -> str:
    """规范化并校验平台编码（支持字母、数字、下划线、短横线）。"""
    code = (raw or "").strip().upper()
    if not _CODE_PATTERN.match(code):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="platform_code 格式无效：请使用 2~63 位字母、数字、下划线(_)或短横线(-)",
        )
    return code


def derive_module_prefix(platform_code: str) -> str:
    """根据平台编码生成标准模块前缀。"""
    return f"platform:{platform_code.strip().lower()}:"


def derive_default_scope(platform_code: str) -> str:
    """根据平台编码生成默认授权范围标识。"""
    return f"{derive_module_prefix(platform_code)}module:*"


def ensure_default_platforms(db: Session) -> None:
    """当平台字典表完全为空时，预置默认 4 个平台（修改默认编码后重启不会重复回插）。"""
    try:
        if db.query(PermSubPlatform).count() > 0:
            return
        for item in DEFAULT_SUB_PLATFORMS:
            db.add(PermSubPlatform(**item))
        db.commit()
    except IntegrityError:
        db.rollback()
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed default sub-platforms: {e}")


def list_platforms(db: Session, enabled_only: bool = True) -> List[PermSubPlatform]:
    """按排序返回子平台目录列表。"""
    ensure_default_platforms(db)
    q = db.query(PermSubPlatform)
    if enabled_only:
        q = q.filter(PermSubPlatform.status == 1)
    return q.order_by(PermSubPlatform.sort_order.asc(), PermSubPlatform.id.asc()).all()


def resolve_platform_prefix(platform_code: Optional[str], db: Optional[Session] = None) -> str:
    """优先从数据库解析指定平台编码对应的模块前缀，支持自定义/已改名的编码。"""
    if not platform_code:
        return ""
    norm = platform_code.strip().upper()
    if db is not None:
        platforms = list_platforms(db, enabled_only=False)
        for p in platforms:
            if p.platform_code.upper() == norm:
                return p.module_prefix
    # 兜底映射（未传入 db 时兼容默认编码与动态编码命名约定）
    for d in DEFAULT_SUB_PLATFORMS:
        if d["platform_code"] == norm:
            return d["module_prefix"]
    return derive_module_prefix(norm)


def is_platform_disabled(platform_code: Optional[str], db: Optional[Session] = None) -> bool:
    """判断指定平台编码在字典中是否已被显式停用 (status != 1)。"""
    if not platform_code or db is None:
        return False
    norm = platform_code.strip().upper()
    for p in list_platforms(db, enabled_only=False):
        if p.platform_code.upper() == norm:
            return p.status != 1
    return False


def preserve_disabled_platform_modules(
    existing_modules: List[str],
    new_modules: List[str],
    db: Session,
) -> List[str]:
    """
    编辑研发账号勾选白名单时，自动保留原本已勾选但当前处于停用(status=0)状态平台的授权记录，
    避免管理员临时停用某平台期间编辑其他平台时误擦除历史配置；平台恢复启用后自动还原。
    """
    if "*" in (new_modules or []) or "all" in (new_modules or []):
        return list(new_modules)
    all_platforms = list_platforms(db, enabled_only=False)
    disabled_prefixes = [p.module_prefix for p in all_platforms if p.status != 1 and p.module_prefix]
    if not disabled_prefixes:
        return list(new_modules or [])
    merged = list(new_modules or [])
    for old_mod in (existing_modules or []):
        if any(str(old_mod).startswith(pref) for pref in disabled_prefixes):
            if old_mod not in merged:
                merged.append(old_mod)
    return merged


def filter_modules_for_platform(
    modules_raw: List[str],
    platform_code: Optional[str] = None,
    db: Optional[Session] = None,
) -> List[str]:
    """根据动态平台字典裁剪模块准入白名单，已停用平台统一返回空列表，未传平台编码则返回完整清单。"""
    raw = modules_raw or []
    if platform_code and is_platform_disabled(platform_code, db=db):
        return []
    if "*" in raw or "all" in raw:
        return ["*"]
    if not platform_code:
        return list(raw)
    prefix = resolve_platform_prefix(platform_code, db=db)
    if not prefix:
        return list(raw)
    return [m for m in raw if m.startswith(prefix) or m.startswith("platform:common:")]


def evaluate_platform_access(
    modules_raw: List[str],
    all_platforms: List[PermSubPlatform],
    target_platform: Optional[str] = None,
) -> Tuple[Dict[str, bool], bool]:
    """
    计算当前用户在所有启用中子平台的准入布尔映射 (platform_access_map)
    以及针对指定 target_platform 的准入结论 (has_platform_access)。
    """
    raw = modules_raw or []
    has_wildcard = ("*" in raw) or ("all" in raw)
    enabled_platforms = [p for p in all_platforms if p.status == 1]
    disabled_codes = {p.platform_code.upper() for p in all_platforms if p.status != 1}

    access_map: Dict[str, bool] = {}
    for p in enabled_platforms:
        if has_wildcard:
            access_map[p.platform_code] = True
        else:
            access_map[p.platform_code] = any(m.startswith(p.module_prefix) for m in raw)

    has_access = True
    if target_platform:
        code = target_platform.strip().upper()
        if code in disabled_codes:
            has_access = False
        elif code in access_map:
            has_access = access_map[code]
        elif has_wildcard:
            has_access = True
        else:
            prefix = resolve_platform_prefix(code, db=None)
            has_access = any(m.startswith(prefix) for m in raw)

    return access_map, has_access


def invalidate_user_perm_cache(
    redis_client: Any,
    tenant_id: str,
    user_id: str,
    workspace_ids: List[str],
    db: Optional[Session] = None,
) -> None:
    """失效指定用户在特定工作空间下所有平台的权限缓存。"""
    try:
        if not redis_client:
            return
        codes = [d["platform_code"] for d in DEFAULT_SUB_PLATFORMS]
        if db is not None:
            codes = list(dict.fromkeys(codes + [p.platform_code for p in list_platforms(db, enabled_only=False)]))
        keys = [
            f"perm:user:{tenant_id}:{user_id}:{ws_id}:{plat}"
            for ws_id in set(workspace_ids)
            for plat in codes
        ]
        if keys and hasattr(redis_client, "delete"):
            redis_client.delete(*keys)
    except Exception as e:
        logger.warning(f"Failed to invalidate permission cache for user {user_id}: {e}")


def invalidate_all_perm_caches(redis_client: Any) -> None:
    """平台字典编码调整/停用时，清理全部 perm:user:* 缓存。"""
    try:
        if not redis_client:
            return
        if hasattr(redis_client, "store") and isinstance(redis_client.store, dict):
            stale = [k for k in list(redis_client.store.keys()) if str(k).startswith("perm:user:")]
            for k in stale:
                redis_client.store.pop(k, None)
            return
        if hasattr(redis_client, "scan_iter"):
            keys = list(redis_client.scan_iter(match="perm:user:*"))
            if keys and hasattr(redis_client, "delete"):
                redis_client.delete(*keys)
    except Exception as e:
        logger.warning(f"Failed to flush all permission caches: {e}")
