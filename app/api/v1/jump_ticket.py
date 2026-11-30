import time
import json
import uuid
import logging
from typing import Dict, Any, List, Optional
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.redis_client import get_redis_client
from app.core.security import (
    encrypt_ticket_payload,
    decrypt_ticket_payload,
    generate_gateway_headers,
    verify_internal_jwt,
)
from app.api.deps import AuthContext, get_current_context
from app.api.v1.portal_sync import _build_portal_perm_context
from app.models.tenant import UcTenant
from app.models.user_profile import UcUserProfile
from app.models.workspace import PermTenantWorkspace
from app.models.role_binding import PermUserRoleWorkspace
from app.schemas.common import ResponseModel
from app.schemas.jump_ticket import (
    JumpTicketIssueReq,
    JumpTicketIssueResp,
    JumpTicketVerifyReq,
    JumpTicketContextResp,
)
from app.schemas.portal_sync import PermTokenVerifyReq, PermTokenVerifyResp

logger = logging.getLogger("iam-service.jump_ticket")

AUDIT_LOG_KEY = "audit:jump_tickets"
MAX_AUDIT_LOGS = 200


def push_jump_audit_log(entry: Dict[str, Any]) -> None:
    try:
        r = get_redis_client()
        if hasattr(r, "lpush"):
            r.lpush(AUDIT_LOG_KEY, json.dumps(entry, ensure_ascii=False))
            if hasattr(r, "ltrim"):
                r.ltrim(AUDIT_LOG_KEY, 0, MAX_AUDIT_LOGS - 1)
    except Exception as e:
        logger.warning(f"Failed to record jump ticket audit: {e}")


router = APIRouter(prefix="/auth", tags=["跨平台免密JumpTicket"])


@router.post(
    "/jump-ticket/issue",
    response_model=ResponseModel[JumpTicketIssueResp],
    summary="跨平台免密跳转换票签发（60秒时效）",
)
def issue_jump_ticket(
    req: JumpTicketIssueReq,
    db: Session = Depends(get_db),
    ctx: AuthContext = Depends(get_current_context),
):
    """
    当门户系统需要免密跳转至底层底座（模型工程、算力调度、Agent工程、信通院数据工程）时调用。
    校验用户对目标工作空间的访问权，生成 AES-256 加密的 60s 单次票据，并存入 Redis。
    """
    # 1. 校验空间访问权
    ws = (
        db.query(PermTenantWorkspace)
        .filter(
            PermTenantWorkspace.workspace_id == req.workspace_id,
            PermTenantWorkspace.tenant_id == ctx.tenant_id,
            PermTenantWorkspace.status == 1,
        )
        .first()
    )
    if not ws:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"目标工作空间 {req.workspace_id} 不存在或不可用",
        )

    # 检查空间授权
    binding = (
        db.query(PermUserRoleWorkspace)
        .filter_by(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            workspace_id=req.workspace_id,
        )
        .first()
    )
    if not binding and ctx.role_code != "PLATFORM_ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"用户无权访问目标工作空间 {req.workspace_id}",
        )

    # 2. 生成票据流水号与载荷
    ticket_id = f"tkt_{uuid.uuid4().hex}"
    payload: Dict[str, Any] = {
        "ticket_id": ticket_id,
        "tenant_id": ctx.tenant_id,
        "user_id": ctx.user_id,
        "workspace_id": req.workspace_id,
        "target_platform": req.target_platform,
        "issued_at": int(time.time()),
        "expires_in": 60,
    }

    # 3. AES-256 密文加密
    encrypted_ticket = encrypt_ticket_payload(payload)

    # 4. 写入 Redis（60秒TTL，初始状态 UNCONSUMED）
    redis_key = f"jump:ticket:{ticket_id}"
    try:
        r = get_redis_client()
        r.setex(redis_key, 60, "UNCONSUMED")
    except Exception as e:
        logger.error(f"Failed to save jump ticket to Redis: {e}")
        # 若 Redis 异常仍抛出错误确保单次核销安全
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="安全票据存储异常，请稍后重试",
        )

    logger.info(f"Jump ticket issued: {ticket_id} for user {ctx.user_id} -> {req.target_platform}")

    push_jump_audit_log({
        "ticket_id": ticket_id,
        "user_id": ctx.user_id,
        "username": ctx.profile.casdoor_user_id if ctx.profile else ctx.user_id,
        "tenant_id": ctx.tenant_id,
        "workspace_id": req.workspace_id,
        "target_platform": req.target_platform,
        "status": "ISSUED",
        "issued_at": payload["issued_at"],
        "verified_at": None,
        "detail": "票据签发成功 (60s有效)",
    })

    return ResponseModel(
        data=JumpTicketIssueResp(
            jump_ticket=encrypted_ticket,
            expires_in=60,
        )
    )


@router.post(
    "/jump-ticket/verify",
    response_model=ResponseModel[JumpTicketContextResp],
    summary="子平台单次原子核销票据与网关签名生成",
)
def verify_jump_ticket(
    req: JumpTicketVerifyReq,
    db: Session = Depends(get_db),
):
    """
    子平台后端回调此接口核销票据。
    使用 Redis GETDEL 原子读取并删除（防重放与二次核销，二次调用将直接返回 HTTP 403）。
    核销成功返回完整的租户、主子账号、角色、工作空间、K8s命名空间及 9 大网关签名请求头。
    """
    # 1. 解密 AES-256 票据
    payload = decrypt_ticket_payload(req.jump_ticket)
    if not payload or "ticket_id" not in payload:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="票据非法、已被篡改或无法解密",
        )

    ticket_id = payload.get("ticket_id")
    target_platform = payload.get("target_platform")
    tenant_id = payload.get("tenant_id")
    user_id = payload.get("user_id")
    workspace_id = payload.get("workspace_id")

    # 2. Redis 原子核销防重放 (GETDEL)
    redis_key = f"jump:ticket:{ticket_id}"
    try:
        r = get_redis_client()
        # GETDEL: 原子获取并删除
        ticket_state = r.getdel(redis_key)
    except Exception as e:
        logger.error(f"Redis getdel operation failed for ticket {ticket_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="安全核销缓存服务异常",
        )

    if not ticket_state or ticket_state != "UNCONSUMED":
        logger.warning(f"Replay or expired ticket rejected: {ticket_id}")
        push_jump_audit_log({
            "ticket_id": ticket_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "workspace_id": workspace_id,
            "target_platform": target_platform,
            "status": "REPLAY_BLOCKED",
            "issued_at": payload.get("issued_at", int(time.time())),
            "verified_at": int(time.time()),
            "detail": "票据重复核销或已过期被拦截",
        })
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="票据已失效、已核销或已过期，严禁重复使用",
        )

    # 3. 校验调用方平台一致性
    if target_platform != req.caller_platform:
        push_jump_audit_log({
            "ticket_id": ticket_id,
            "user_id": user_id,
            "tenant_id": tenant_id,
            "workspace_id": workspace_id,
            "target_platform": target_platform,
            "status": "PLATFORM_MISMATCH",
            "issued_at": payload.get("issued_at", int(time.time())),
            "verified_at": int(time.time()),
            "detail": f"目标平台不符: 目标为 {target_platform}，调用方为 {req.caller_platform}",
        })
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"目标平台不符: 票据仅限访问 {target_platform}，当前调用方为 {req.caller_platform}",
        )

    # 4. 组装完整上下文
    tenant = db.query(UcTenant).filter_by(tenant_id=tenant_id).first()
    tenant_type = tenant.tenant_type if tenant else "PERSONAL"
    cert_level = tenant.cert_level if tenant else 0

    profile = db.query(UcUserProfile).filter_by(user_id=user_id).first()
    account_type = profile.account_type if profile else "MASTER"
    master_user_id = user_id

    if profile and profile.account_type == "SUB":
        # 物化路径解析出顶层主账号 ID: 如 /usr_master/usr_sub/ -> usr_master
        segments = [s for s in profile.tree_path.split("/") if s]
        if segments:
            master_user_id = segments[0]
        elif profile.parent_user_id:
            master_user_id = profile.parent_user_id

    ws = db.query(PermTenantWorkspace).filter_by(workspace_id=workspace_id).first()
    k8s_ns = ws.k8s_namespace if ws else ""

    bindings = (
        db.query(PermUserRoleWorkspace)
        .filter_by(
            tenant_id=tenant_id,
            user_id=user_id,
            workspace_id=workspace_id,
        )
        .all()
    )
    roles = list({b.role_code for b in bindings}) if bindings else ["TENANT_VIEWER"]
    allowed_modules = list({m for b in bindings for m in (b.allowed_modules or [])})

    primary_role = roles[0] if roles else "TENANT_VIEWER"

    # 5. 生成网关 9 大可信签名请求头
    gw_headers = generate_gateway_headers(
        tenant_id=tenant_id,
        user_id=user_id,
        master_user_id=master_user_id,
        workspace_id=workspace_id,
        role_code=primary_role,
        shadow_account="",
    )

    logger.info(f"Jump ticket {ticket_id} verified and consumed successfully for {user_id}")

    push_jump_audit_log({
        "ticket_id": ticket_id,
        "user_id": user_id,
        "username": profile.casdoor_user_id if profile else user_id,
        "tenant_id": tenant_id,
        "workspace_id": workspace_id,
        "target_platform": target_platform,
        "status": "VERIFIED",
        "issued_at": payload.get("issued_at", int(time.time())),
        "verified_at": int(time.time()),
        "detail": f"原子核销成功，已签发 {req.caller_platform} 网关访问签名",
    })

    return ResponseModel(
        data=JumpTicketContextResp(
            tenant_id=tenant_id,
            tenant_type=tenant_type,
            cert_level=cert_level,
            user_id=user_id,
            master_user_id=master_user_id,
            account_type=account_type,
            active_workspace_id=workspace_id,
            roles=roles,
            allowed_modules=allowed_modules,
            k8s_namespace=k8s_ns,
            gateway_headers=gw_headers,
        )
    )


@router.post(
    "/verify-token",
    response_model=ResponseModel[PermTokenVerifyResp],
    summary="子平台间互调核验 perm_token 并实时返回权限上下文",
)
def verify_perm_token(
    req: Optional[PermTokenVerifyReq] = Body(default=None),
    target_platform: Optional[str] = Query(None, description="调用方子平台编码（可选，兼容Query传参）"),
    workspace_id: Optional[str] = Query(None, description="工作空间ID（可选，覆盖Token内置空间）"),
    enforce_access: Optional[bool] = Query(None, description="为true时无平台权限返回403"),
    authorization: Optional[str] = Header(None, description="Authorization: Bearer <perm_token>"),
    db: Session = Depends(get_db),
):
    """
    供被调用子平台（如数据平台在收到模型平台查询请求时）向用户中心实时核验 perm_token：
    1. 支持从 Header (Authorization: Bearer ...) 或 JSON Body (perm_token/token) 读取凭证；
    2. 验签有效期并实时回查用户状态、最新租户、工作空间授权与模块白名单；
    3. 返回实时权限上下文供下游做多租户/工作空间数据隔离。
    """
    raw_token = ""
    if req:
        raw_token = (req.perm_token or req.token or "").strip()
    if not raw_token and authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少鉴权凭据 (perm_token 或 Authorization Bearer)",
        )

    claims = verify_internal_jwt(raw_token)
    if not claims or not claims.get("user_id"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="perm_token 无效或已过期，请从门户重新获取会话",
        )

    user_id = str(claims["user_id"])
    profile = db.query(UcUserProfile).filter_by(user_id=user_id, is_deleted=0).first()
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="凭据关联的用户档案不存在或已注销",
        )
    if profile.status != 1:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="凭据关联的用户账号已被停用或冻结",
        )

    eff_platform = (req.target_platform if req and req.target_platform else None) or target_platform
    eff_ws_id = (req.workspace_id if req and req.workspace_id else None) or workspace_id or (claims.get("workspace_id") or None)
    eff_enforce = req.enforce_access if (req is not None and enforce_access is None) else bool(enforce_access)

    ctx_data = _build_portal_perm_context(
        db=db,
        target_portal_uid="",
        target_uid=user_id,
        workspace_id=eff_ws_id,
        target_platform=eff_platform,
        include_perm_token=False,
    )

    if eff_enforce and not ctx_data.has_platform_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"用户无权访问目标平台 {eff_platform}",
        )

    return ResponseModel(
        data=PermTokenVerifyResp(
            valid=True,
            caller_platform=eff_platform,
            **ctx_data.model_dump(exclude={"perm_token", "perm_token_expires_in"}),
        ),
        api_name="verifyPermToken",
    )
