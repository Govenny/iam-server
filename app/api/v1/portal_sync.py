import hashlib
import hmac
import logging
import json
import re
import uuid
import httpx
from typing import Optional, Dict, Any, List, Tuple
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.casdoor_client import casdoor_client
from app.core.portal_client import portal_client
from app.core.security import create_internal_jwt
from app.core.platform_catalog import (
    evaluate_platform_access,
    filter_modules_for_platform,
    list_platforms,
)
from app.models.tenant import UcTenant
from app.models.tenant_enterprise_ext import UcTenantEnterpriseExt
from app.models.user_profile import UcUserProfile
from app.models.workspace import PermTenantWorkspace
from app.models.role_binding import PermUserRoleWorkspace
from app.schemas.common import ResponseModel
from app.schemas.portal_sync import (
    PortalUserSyncReq,
    PortalUserSyncResp,
    EnterpriseApprovedReq,
    EnterpriseApprovedResp,
    PortalSubAccountSyncReq,
    PortalSubAccountSyncResp,
    SubLoginReq,
    SubLoginResp,
    QueryUserInfoReq,
    QueryUserInfoResp,
    PortalUserPermContextReq,
    PortalUserPermContextResp,
    EnterpriseInfoQueryReq,
    EnterpriseInfoResp,
)

VALID_SUB_SYNC_ROLES = {
    "TENANT_ADMIN",
    "TENANT_DEVELOPER",
    "TENANT_FINANCE",
    "TENANT_VIEWER",
}

logger = logging.getLogger("iam-service.portal_sync")

router = APIRouter(tags=["门户同步与SSO"])


def verify_portal_sync_auth(
    x_internal_secret: Optional[str] = Header(None, alias="X-Internal-Secret"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
) -> None:
    """
    门户后端同步与查权接口 (/api/v1/sync/*) 共享密钥鉴权：
    - 优先读取请求头 X-Internal-Secret，兼容 Authorization: Bearer <secret>
    - PORTAL_SYNC_AUTH_ENABLED=true: 必须传入且与 PORTAL_SYNC_API_SECRET 匹配
    - PORTAL_SYNC_AUTH_ENABLED=false: 不传放行；若传入了密钥则必须匹配，传错返回 401
    """
    provided = ""
    if x_internal_secret is not None:
        provided = x_internal_secret.strip()
    elif authorization is not None:
        auth_val = authorization.strip()
        if auth_val.lower().startswith("bearer "):
            provided = auth_val[7:].strip()
        elif auth_val:
            provided = auth_val

    expected = (settings.PORTAL_SYNC_API_SECRET or "").strip()

    if settings.PORTAL_SYNC_AUTH_ENABLED:
        if not expected:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="服务端已开启门户鉴权但未配置 PORTAL_SYNC_API_SECRET",
            )
        if not provided:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="缺少门户内部鉴权密钥，请在请求头传入 X-Internal-Secret",
            )
        if not hmac.compare_digest(provided, expected):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="门户内部鉴权密钥无效",
            )
    else:
        if provided and (not expected or not hmac.compare_digest(provided, expected)):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="门户内部鉴权密钥无效",
            )


def _normalize_company_slug(company_code: str) -> str:
    """将门户企业编码清洗为满足长度与字符集约束的租户/空间标识片段。"""
    raw = (company_code or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw).strip("_")
    if not cleaned:
        cleaned = hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]
    if len(cleaned) > 40:
        digest = hashlib.md5(raw.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned[:28]}_{digest}"
    return cleaned


def _get_or_create_enterprise_tenant_and_ws(
    db: Session,
    company_code: str,
    company_name: str = "",
    legal_person_name: Optional[str] = None,
) -> Tuple[UcTenant, PermTenantWorkspace]:
    """
    按企业唯一编码 (company_code) 幂等获取或创建企业租户及其默认工作空间。
    兼容过渡期未传 company_code 的老企业租户：若按名称匹配到 code_* 老租户且无编码冲突，则自动回填 tenant_code。
    """
    code_raw = (company_code or "").strip()
    code_key = code_raw[:64]
    slug = _normalize_company_slug(code_raw)
    target_tid = f"ten_ent_{slug}"[:64]
    cname = (company_name or "").strip()

    tenant = (
        db.query(UcTenant)
        .filter(
            (UcTenant.tenant_code == code_key) | (UcTenant.tenant_id == target_tid),
            UcTenant.is_deleted == 0,
        )
        .first()
    )

    if not tenant and cname:
        legacy_tenant = (
            db.query(UcTenant)
            .filter(
                UcTenant.tenant_type == "ENTERPRISE",
                UcTenant.tenant_name == cname,
                UcTenant.tenant_code.like("code_%"),
                UcTenant.is_deleted == 0,
            )
            .first()
        )
        if legacy_tenant:
            conflict = (
                db.query(UcTenant)
                .filter(UcTenant.tenant_code == code_key, UcTenant.tenant_id != legacy_tenant.tenant_id)
                .first()
            )
            if not conflict:
                legacy_tenant.tenant_code = code_key
                db.flush()
            tenant = legacy_tenant

    if not tenant:
        candidate_tid = target_tid
        if db.query(UcTenant).filter_by(tenant_id=candidate_tid).first():
            candidate_tid = f"ten_ent_{slug[:36]}_{uuid.uuid4().hex[:6]}"[:64]

        candidate_org = f"org_ent_{slug}"[:128]
        if db.query(UcTenant).filter_by(org_name=candidate_org).first():
            candidate_org = f"org_ent_{slug[:64]}_{uuid.uuid4().hex[:6]}"[:128]

        tenant = UcTenant(
            tenant_id=candidate_tid,
            tenant_type="ENTERPRISE",
            org_name=candidate_org,
            tenant_code=code_key,
            tenant_name=cname or f"企业_{code_key}",
            cert_level=2,
            cert_status=2,
            legal_person_name=legal_person_name,
        )
        db.add(tenant)
        db.flush()
    else:
        if legal_person_name and not tenant.legal_person_name:
            tenant.legal_person_name = legal_person_name
        if cname and (
            not tenant.tenant_name
            or tenant.tenant_name.startswith("企业_")
            or tenant.tenant_name == code_key
        ):
            tenant.tenant_name = cname

    ws = (
        db.query(PermTenantWorkspace)
        .filter_by(tenant_id=tenant.tenant_id, is_default=1, status=1)
        .first()
    )
    if not ws:
        candidate_ws_id = f"ws_default_ent_{slug}"[:64]
        if db.query(PermTenantWorkspace).filter_by(workspace_id=candidate_ws_id).first():
            candidate_ws_id = f"ws_default_ent_{uuid.uuid4().hex[:8]}"
        ws = PermTenantWorkspace(
            workspace_id=candidate_ws_id,
            tenant_id=tenant.tenant_id,
            workspace_name="默认工作空间",
            is_default=1,
            k8s_namespace=f"ns-ent-{slug[:40].lower()}"[:64],
            quota_config_json={"cpu": "8C", "memory": "32G", "storage": "100G"},
            status=1,
        )
        db.add(ws)
        db.flush()

    return tenant, ws


def _reparent_orphan_subs(db: Session, tenant_id: str, master_profile: UcUserProfile) -> int:
    """当企业主账号登录/同步后，将同租户下此前先落库的无上级子账号自动回挂到主账号物化路径树下。"""
    subs = (
        db.query(UcUserProfile)
        .filter(
            UcUserProfile.tenant_id == tenant_id,
            UcUserProfile.account_type == "SUB",
            UcUserProfile.is_deleted == 0,
        )
        .all()
    )
    reparented = 0
    for sub in subs:
        cur_path = sub.tree_path or ""
        needs_reparent = (sub.parent_user_id == "") or (
            sub.parent_user_id == master_profile.user_id
            and not cur_path.startswith(master_profile.tree_path)
        )
        if not needs_reparent:
            continue

        old_path = cur_path or f"/{sub.user_id}/"
        new_path = f"{master_profile.tree_path}{sub.user_id}/"
        sub.parent_user_id = master_profile.user_id
        sub.tree_path = new_path
        sub.depth_level = master_profile.depth_level + 1
        reparented += 1

        for desc in subs:
            if desc.user_id != sub.user_id and (desc.tree_path or "").startswith(old_path):
                desc.tree_path = new_path + desc.tree_path[len(old_path):]
                desc.depth_level = len([seg for seg in desc.tree_path.split("/") if seg])

    if reparented:
        db.flush()
    return reparented


def sync_user_internal(db: Session, req: PortalUserSyncReq) -> PortalUserSyncResp:
    """
    Idempotent logic to synchronize portal user with Casdoor and local extensions.
    Reused by both POST /sync/user and JIT lazy-loading.
    """
    effective_company_code = (req.company_code or req.company_id or "").strip()
    raw_account_type = (req.account_type or "").strip().upper()
    if raw_account_type and raw_account_type not in ("MASTER", "SUB"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的账号类型 '{req.account_type}'，仅支持 MASTER 或 SUB",
        )
    if req.role_code and not req.is_platform_admin and req.role_code not in VALID_SUB_SYNC_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的租户角色编码: {req.role_code}",
        )

    # 1. Check if user already exists
    profile = (
        db.query(UcUserProfile)
        .filter(
            UcUserProfile.portal_user_id == req.portal_user_id,
            UcUserProfile.is_deleted == 0,
        )
        .first()
    )

    if profile:
        # Existing user - fetch tenant and default workspace
        tenant = db.query(UcTenant).filter_by(tenant_id=profile.tenant_id).first()
        changed = False
        if req.is_platform_admin and tenant:
            # 自动修复平台管理员历史残留的个人租户与空间名称
            if tenant.tenant_type != "ENTERPRISE" or "个人空间" in (tenant.tenant_name or ""):
                tenant.tenant_type = "ENTERPRISE"
                tenant.tenant_name = req.company_name or "数智中台运营中心"
                tenant.cert_status = 2
                tenant.is_exempt_billing = 1
                changed = True
        elif tenant and effective_company_code and profile.account_type == "MASTER":
            if tenant.tenant_type == "ENTERPRISE" or req.is_enterprise:
                code_key = effective_company_code[:64]
                if tenant.tenant_code != code_key and (tenant.tenant_code or "").startswith("code_"):
                    conflict = (
                        db.query(UcTenant)
                        .filter(UcTenant.tenant_code == code_key, UcTenant.tenant_id != tenant.tenant_id)
                        .first()
                    )
                    if not conflict:
                        tenant.tenant_code = code_key
                        changed = True
                if req.company_name and req.company_name.strip():
                    if (
                        not tenant.tenant_name
                        or "个人空间" in tenant.tenant_name
                        or tenant.tenant_name.startswith("企业_")
                    ):
                        tenant.tenant_name = req.company_name.strip()
                        changed = True
                if tenant.tenant_type != "ENTERPRISE" and req.is_enterprise:
                    tenant.tenant_type = "ENTERPRISE"
                    tenant.cert_level = 2
                    tenant.cert_status = 2
                    changed = True

        if tenant and tenant.tenant_type == "ENTERPRISE" and profile.account_type == "MASTER":
            if _reparent_orphan_subs(db, tenant.tenant_id, profile) > 0:
                changed = True

        if changed:
            db.commit()

        ws = (
            db.query(PermTenantWorkspace)
            .filter_by(tenant_id=profile.tenant_id, is_default=1)
            .first()
        )
        ws_id = ws.workspace_id if ws else ""
        rb_query = db.query(PermUserRoleWorkspace).filter_by(
            user_id=profile.user_id, tenant_id=profile.tenant_id
        )
        role_binding = (
            rb_query.filter_by(workspace_id=ws_id).first() if ws_id else None
        ) or rb_query.first()
        if not ws_id and role_binding:
            ws_id = role_binding.workspace_id
        default_role = "TENANT_ADMIN" if profile.account_type == "MASTER" else "TENANT_VIEWER"
        role_code = role_binding.role_code if role_binding else default_role
        return PortalUserSyncResp(
            user_id=profile.user_id,
            tenant_id=profile.tenant_id,
            tenant_type=tenant.tenant_type if tenant else "ENTERPRISE",
            default_workspace_id=ws_id,
            is_new_user=False,
            account_type=profile.account_type,
            role_code=role_code,
        )

    # 2. New user registration / first synchronization
    effective_account_type = "MASTER" if req.is_platform_admin else (raw_account_type or "MASTER")
    is_ent = bool(
        req.is_platform_admin
        or req.is_enterprise
        or effective_company_code
        or effective_account_type == "SUB"
    )

    # Branch 2A: Enterprise Sub-Account (supports out-of-order login before master arrives)
    if effective_account_type == "SUB":
        master_profile: Optional[UcUserProfile] = None
        tenant: Optional[UcTenant] = None
        ws: Optional[PermTenantWorkspace] = None

        master_puid = (req.master_portal_user_id or "").strip()
        if master_puid:
            master_profile = (
                db.query(UcUserProfile)
                .filter(
                    UcUserProfile.portal_user_id == master_puid,
                    UcUserProfile.is_deleted == 0,
                )
                .first()
            )
            if master_profile:
                tenant = db.query(UcTenant).filter_by(tenant_id=master_profile.tenant_id, is_deleted=0).first()
                if not tenant or tenant.tenant_type != "ENTERPRISE" or tenant.cert_level < 2:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="所属租户尚未完成企业实名认证，无法同步企业子账号",
                    )
                ws = (
                    db.query(PermTenantWorkspace)
                    .filter_by(tenant_id=tenant.tenant_id, is_default=1, status=1)
                    .first()
                )
                if not ws:
                    ws = PermTenantWorkspace(
                        workspace_id=f"ws_default_{uuid.uuid4().hex[:8]}",
                        tenant_id=tenant.tenant_id,
                        workspace_name="默认工作空间",
                        is_default=1,
                        k8s_namespace=f"ns-{tenant.tenant_id[:40].lower()}"[:64],
                        quota_config_json={"cpu": "8C", "memory": "32G", "storage": "100G"},
                        status=1,
                    )
                    db.add(ws)
                    db.flush()

        if tenant is None:
            if not effective_company_code:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="同步企业子账号时需提供 company_code(或 company_id) 或已同步的 master_portal_user_id",
                )
            tenant, ws = _get_or_create_enterprise_tenant_and_ws(
                db,
                effective_company_code,
                (req.company_name or "").strip(),
            )
            if not master_profile:
                master_profile = (
                    db.query(UcUserProfile)
                    .filter_by(tenant_id=tenant.tenant_id, account_type="MASTER", is_deleted=0)
                    .first()
                )

        existing_uname = (
            db.query(UcUserProfile)
            .filter(
                (UcUserProfile.casdoor_user_id == req.username)
                | (UcUserProfile.user_id == req.username),
                UcUserProfile.is_deleted == 0,
            )
            .first()
        )
        if existing_uname:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"子账号用户名 '{req.username}' 已被占用",
            )

        casdoor_client.create_user(
            username=req.username,
            display_name=req.display_name,
            phone=req.phone or "",
            email=req.email or "",
        )

        user_id = f"usr_sub_{req.portal_user_id}"
        if len(user_id) > 64 or db.query(UcUserProfile).filter_by(user_id=user_id).first():
            user_id = f"usr_sub_{uuid.uuid4().hex[:8]}"

        if master_profile:
            parent_user_id = master_profile.user_id
            tree_path = f"{master_profile.tree_path}{user_id}/"
            depth_level = master_profile.depth_level + 1
        elif master_puid:
            predicted_master_uid = f"usr_{master_puid}"[:64]
            parent_user_id = predicted_master_uid
            tree_path = f"/{predicted_master_uid}/{user_id}/"
            depth_level = 2
        else:
            parent_user_id = ""
            tree_path = f"/{user_id}/"
            depth_level = 2

        sub_profile = UcUserProfile(
            user_id=user_id,
            portal_user_id=req.portal_user_id,
            casdoor_user_id=req.username,
            tenant_id=tenant.tenant_id,
            account_type="SUB",
            parent_user_id=parent_user_id,
            tree_path=tree_path,
            depth_level=depth_level,
            quota_share_enabled=1,
            status=1,
        )
        db.add(sub_profile)
        db.flush()

        initial_role = req.role_code or "TENANT_VIEWER"
        allowed_modules = (
            req.allowed_modules if req.allowed_modules is not None else ["*"]
        ) if initial_role == "TENANT_DEVELOPER" else ["*"]
        db.add(
            PermUserRoleWorkspace(
                tenant_id=tenant.tenant_id,
                user_id=user_id,
                workspace_id=ws.workspace_id,
                role_code=initial_role,
                allowed_modules=allowed_modules,
            )
        )
        db.commit()
        logger.info(
            f"Successfully synchronized new portal sub-account: {user_id}, tenant: {tenant.tenant_id}"
        )
        return PortalUserSyncResp(
            user_id=user_id,
            tenant_id=tenant.tenant_id,
            tenant_type=tenant.tenant_type,
            default_workspace_id=ws.workspace_id,
            is_new_user=True,
            account_type="SUB",
            role_code=initial_role,
        )

    # Branch 2B: Personal User or Enterprise Master Account
    # Step A: Sync to Casdoor
    casdoor_client.create_user(
        username=req.username,
        display_name=req.display_name,
        phone=req.phone or "",
        email=req.email or "",
    )

    # Step B: Determine User ID
    user_id = f"usr_{req.portal_user_id}"

    # Step C & D: Create or Reuse Enterprise Tenant + Default Workspace
    if is_ent and effective_company_code and not req.is_platform_admin:
        ent_name = (req.company_name or "").strip() or f"{req.display_name}的企业"
        tenant, ws = _get_or_create_enterprise_tenant_and_ws(
            db,
            effective_company_code,
            ent_name,
            legal_person_name=req.display_name,
        )
        tenant_id = tenant.tenant_id
        tenant_type = tenant.tenant_type
        workspace_id = ws.workspace_id
    else:
        tenant_id = f"ten_{req.portal_user_id}"
        workspace_id = f"ws_default_{req.portal_user_id}"

        if is_ent:
            tenant_type = "ENTERPRISE"
            cert_level = 2
            cert_status = 2
            tenant_name = (req.company_name or "").strip() or f"{req.display_name}的企业"
        else:
            tenant_type = "PERSONAL"
            cert_level = 0
            cert_status = 0
            tenant_name = f"{req.display_name}的个人空间"

        tenant = db.query(UcTenant).filter_by(tenant_id=tenant_id).first()
        if not tenant:
            tenant = UcTenant(
                tenant_id=tenant_id,
                tenant_type=tenant_type,
                org_name=f"org_{req.portal_user_id}",
                tenant_code=f"code_{req.portal_user_id}",
                tenant_name=tenant_name,
                cert_level=cert_level,
                cert_status=cert_status,
                legal_person_name=req.display_name if is_ent else None,
            )
            db.add(tenant)
            db.flush()

        ws = db.query(PermTenantWorkspace).filter_by(workspace_id=workspace_id).first()
        if not ws:
            ws = PermTenantWorkspace(
                workspace_id=workspace_id,
                tenant_id=tenant_id,
                workspace_name="默认工作空间",
                is_default=1,
                k8s_namespace=f"ns-{req.portal_user_id}",
                quota_config_json={"cpu": "8C", "memory": "32G", "storage": "100G"},
                status=1,
            )
            db.add(ws)
            db.flush()

    # Step E: Create User Profile (UcUserProfile)
    profile = UcUserProfile(
        user_id=user_id,
        portal_user_id=req.portal_user_id,
        casdoor_user_id=req.username,
        tenant_id=tenant_id,
        account_type="MASTER",
        parent_user_id="",
        tree_path=f"/{user_id}/",
        depth_level=1,
        quota_share_enabled=1,
        status=1,
    )
    db.add(profile)
    db.flush()

    if tenant.tenant_type == "ENTERPRISE":
        _reparent_orphan_subs(db, tenant_id, profile)

    # Step F: Bind Initial Role and Workspace (PermUserRoleWorkspace)
    initial_role = "PLATFORM_ADMIN" if req.is_platform_admin else (req.role_code or "TENANT_ADMIN")
    allowed_modules = (
        req.allowed_modules if req.allowed_modules is not None else ["*"]
    ) if initial_role == "TENANT_DEVELOPER" else ["*"]
    role_binding = PermUserRoleWorkspace(
        tenant_id=tenant_id,
        user_id=user_id,
        workspace_id=workspace_id,
        role_code=initial_role,
        allowed_modules=allowed_modules,
    )
    db.add(role_binding)

    db.commit()
    logger.info(f"Successfully synchronized new portal user: {user_id}, tenant: {tenant_id}")

    return PortalUserSyncResp(
        user_id=user_id,
        tenant_id=tenant_id,
        tenant_type=tenant_type,
        default_workspace_id=workspace_id,
        is_new_user=True,
        account_type="MASTER",
        role_code=initial_role,
    )


@router.post(
    "/sync/user",
    response_model=ResponseModel[PortalUserSyncResp],
    summary="门户注册/登录静默双写同步（幂等）",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def sync_user(req: PortalUserSyncReq, db: Session = Depends(get_db)):
    """
    接收门户系统用户注册或登录时的同步请求。
    若首次同步，自动在 Casdoor 建号、创建租户、工作空间及管理员角色；若已存在则直接返回关联上下文。
    """
    resp = sync_user_internal(db, req)
    return ResponseModel(data=resp)


_EXT_OPTIONAL_FIELDS = (
    ("company_code", "company_code"),
    ("subject_type", "subject_type"),
    ("institution_type", "institution_type"),
    ("registered_address", "registered_address"),
    ("business_address", "business_address"),
    ("fixed_telephone_or_fax", "fixed_telephone_or_fax"),
    ("industry", "industry"),
    ("business_scope", "business_scope"),
    ("business_term_start", "business_term_start"),
    ("business_term_end", "business_term_end"),
    ("registered_time", "registered_time"),
    ("registered_capital", "registered_capital"),
    ("institution_description", "institution_description"),
    ("corporation_name", "legal_person_name"),
    ("corporation_id_type", "corporation_id_type"),
    ("corporation_id_number", "corporation_id_number"),
    ("phone", "phone"),
    ("email", "email"),
    ("business_license", "business_license"),
    ("id_photo", "id_photo"),
)


@router.post(
    "/sync/enterprise-approved",
    response_model=ResponseModel[EnterpriseApprovedResp],
    summary="门户后台企业认证通过回调（兼容可信流通企业字段）",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def enterprise_approved(req: EnterpriseApprovedReq, db: Session = Depends(get_db)):
    """
    门户企业认证审核通过后的回调接口（仅同步企业资质信息，角色与用户信息解耦）。
    1. 将对应租户升级为 ENTERPRISE 租户（cert_level=2, cert_status=2），解锁子账号创建功能；
    2. 严格区分 unifiedCode 与 companyCode；
    3. 将企业实名与可信流通企业字段增量 UPSERT 至 uc_tenant_enterprise_ext（仅落库不外发）。
    """
    profile = (
        db.query(UcUserProfile)
        .filter(
            UcUserProfile.portal_user_id == req.portal_user_id,
            UcUserProfile.is_deleted == 0,
        )
        .first()
    )
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"门户用户 {req.portal_user_id} 尚未同步建档，请先调用 /sync/user",
        )

    tenant = db.query(UcTenant).filter_by(tenant_id=profile.tenant_id, is_deleted=0).first()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"用户对应的租户 {profile.tenant_id} 不存在",
        )

    # 1. 升级主表企业状态（主表 credit_code 为 VARCHAR(18)，完整原值保存在扩展表 unified_code）
    tenant.tenant_type = "ENTERPRISE"
    tenant.cert_level = 2
    tenant.cert_status = 2
    tenant.tenant_name = req.company_name[:255]
    tenant.credit_code = req.credit_code[:18]
    if req.legal_person_name:
        tenant.legal_person_name = req.legal_person_name[:64]

    # 2. 增量 UPSERT 扩展表 uc_tenant_enterprise_ext（避免后续精简回调覆盖已有扩展资料与附件）
    ext = db.query(UcTenantEnterpriseExt).filter_by(tenant_id=tenant.tenant_id).first()
    if not ext:
        ext = UcTenantEnterpriseExt(
            tenant_id=tenant.tenant_id,
            organization_name=req.company_name[:255],
            unified_code=req.credit_code[:64],
            is_deleted=0,
        )
        db.add(ext)
    else:
        ext.organization_name = req.company_name[:255]
        ext.unified_code = req.credit_code[:64]
        ext.is_deleted = 0

    for col_name, req_attr in _EXT_OPTIONAL_FIELDS:
        val = getattr(req, req_attr)
        if val is not None:
            setattr(ext, col_name, val)
    if req.is_permanent is not None:
        ext.is_permanent = 1 if req.is_permanent else 0
    if req.is_authorization is not None:
        ext.is_authorization = 1 if req.is_authorization else 0

    db.commit()
    db.refresh(tenant)
    db.refresh(ext)

    logger.info(f"Tenant {tenant.tenant_id} upgraded to ENTERPRISE: {tenant.tenant_name}")

    return ResponseModel(
        data=EnterpriseApprovedResp(
            tenant_id=tenant.tenant_id,
            tenant_type=tenant.tenant_type,
            tenant_name=tenant.tenant_name,
            cert_level=tenant.cert_level,
            cert_status=tenant.cert_status,
            credit_code=ext.unified_code,
            has_enterprise_ext=True,
        )
    )


@router.post(
    "/sync/sub-account",
    response_model=ResponseModel[PortalSubAccountSyncResp],
    summary="门户子账号申请审核通过同步（幂等）",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def sync_sub_account(req: PortalSubAccountSyncReq, db: Session = Depends(get_db)):
    """
    门户系统在子账号申请审核通过后回调本接口，将子账号同步至权限中心与 Casdoor，
    写入物化路径树并绑定初始工作空间与角色。支持按 portal_user_id 幂等重试。
    """
    if req.role_code not in VALID_SUB_SYNC_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"无效的租户角色编码: {req.role_code}",
        )
    if req.status not in (1, 2):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="账号状态仅支持 1(正常) 或 2(冻结)",
        )

    # 1. 定位所属企业主账号与租户（支持在主账号未同步时凭 company_code/company_id 自动创建企业壳）
    effective_company_code = (req.company_code or req.company_id or "").strip()
    master_puid = (req.master_portal_user_id or "").strip()
    req_tid = (req.tenant_id or "").strip()

    master_profile: Optional[UcUserProfile] = None
    tenant: Optional[UcTenant] = None

    if master_puid:
        master_profile = (
            db.query(UcUserProfile)
            .filter(
                UcUserProfile.portal_user_id == master_puid,
                UcUserProfile.is_deleted == 0,
            )
            .first()
        )
        if master_profile:
            tenant = db.query(UcTenant).filter_by(tenant_id=master_profile.tenant_id, is_deleted=0).first()

    if tenant is None and req_tid:
        tenant = db.query(UcTenant).filter_by(tenant_id=req_tid, is_deleted=0).first()
        if tenant and not master_profile:
            master_profile = (
                db.query(UcUserProfile)
                .filter(
                    UcUserProfile.tenant_id == tenant.tenant_id,
                    UcUserProfile.account_type == "MASTER",
                    UcUserProfile.is_deleted == 0,
                )
                .first()
            )

    if tenant is None and effective_company_code:
        tenant, _ = _get_or_create_enterprise_tenant_and_ws(
            db,
            effective_company_code,
            (req.company_name or "").strip(),
        )
        if not master_profile:
            master_profile = (
                db.query(UcUserProfile)
                .filter(
                    UcUserProfile.tenant_id == tenant.tenant_id,
                    UcUserProfile.account_type == "MASTER",
                    UcUserProfile.is_deleted == 0,
                )
                .first()
            )

    if not tenant:
        if not master_puid and not req_tid and not effective_company_code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="master_portal_user_id、tenant_id 与 company_code 至少需提供一个",
            )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到所属企业主账号或企业租户，请先同步企业主账号或提供 company_code",
        )

    if tenant.tenant_type != "ENTERPRISE" or tenant.cert_level < 2:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="所属租户尚未完成企业实名认证，无法同步企业子账号",
        )

    # 2. 幂等校验：若门户子账号已同步过则直接返回
    existing_by_portal = (
        db.query(UcUserProfile)
        .filter(
            UcUserProfile.portal_user_id == req.portal_user_id,
            UcUserProfile.is_deleted == 0,
        )
        .first()
    )
    if existing_by_portal:
        if existing_by_portal.tenant_id != tenant.tenant_id or existing_by_portal.account_type != "SUB":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"门户用户 {req.portal_user_id} 已归属其他租户或为主账号，无法重复同步为当前企业子账号",
            )
        if existing_by_portal.status != req.status:
            existing_by_portal.status = req.status
            db.commit()
        bindings = (
            db.query(PermUserRoleWorkspace)
            .filter_by(user_id=existing_by_portal.user_id, tenant_id=tenant.tenant_id)
            .all()
        )
        return ResponseModel(
            data=PortalSubAccountSyncResp(
                user_id=existing_by_portal.user_id,
                portal_user_id=existing_by_portal.portal_user_id or req.portal_user_id,
                username=existing_by_portal.casdoor_user_id,
                display_name=req.display_name,
                tenant_id=tenant.tenant_id,
                account_type=existing_by_portal.account_type,
                parent_user_id=existing_by_portal.parent_user_id,
                tree_path=existing_by_portal.tree_path,
                depth_level=existing_by_portal.depth_level,
                workspaces=list(dict.fromkeys(b.workspace_id for b in bindings)),
                role_code=bindings[0].role_code if bindings else req.role_code,
                allowed_modules=list(dict.fromkeys(m for b in bindings for m in (b.allowed_modules or []))),
                status=existing_by_portal.status,
                is_new_user=False,
            )
        )

    # 校验用户名唯一性
    existing_uname = (
        db.query(UcUserProfile)
        .filter(
            (UcUserProfile.casdoor_user_id == req.username)
            | (UcUserProfile.user_id == req.username),
            UcUserProfile.is_deleted == 0,
        )
        .first()
    )
    if existing_uname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"子账号用户名 '{req.username}' 已被占用",
        )

    # 3. 确定直接上级与物化路径
    parent_profile = master_profile
    if req.parent_portal_user_id and req.parent_portal_user_id.strip():
        p_key = req.parent_portal_user_id.strip()
        found_parent = (
            db.query(UcUserProfile)
            .filter(
                (UcUserProfile.portal_user_id == p_key) | (UcUserProfile.user_id == p_key),
                UcUserProfile.tenant_id == tenant.tenant_id,
                UcUserProfile.is_deleted == 0,
            )
            .first()
        )
        if not found_parent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"指定的直接上级账号 {p_key} 不存在或不属于当前企业",
            )
        parent_profile = found_parent

    candidate_uid = f"usr_sub_{req.portal_user_id}"
    if len(candidate_uid) > 64 or db.query(UcUserProfile).filter_by(user_id=candidate_uid).first():
        candidate_uid = f"usr_sub_{uuid.uuid4().hex[:8]}"

    if parent_profile:
        parent_uid = parent_profile.user_id
        tree_path = f"{parent_profile.tree_path}{candidate_uid}/"
        depth_level = parent_profile.depth_level + 1
    elif master_puid:
        parent_uid = f"usr_{master_puid}"[:64]
        tree_path = f"/{parent_uid}/{candidate_uid}/"
        depth_level = 2
    else:
        parent_uid = ""
        tree_path = f"/{candidate_uid}/"
        depth_level = 2

    # 4. 校验目标工作空间（未指定则自动绑定企业默认空间）
    if req.workspace_ids:
        target_ws_ids = list(dict.fromkeys(req.workspace_ids))
        valid_ws = (
            db.query(PermTenantWorkspace.workspace_id)
            .filter(
                PermTenantWorkspace.tenant_id == tenant.tenant_id,
                PermTenantWorkspace.workspace_id.in_(target_ws_ids),
                PermTenantWorkspace.status == 1,
            )
            .all()
        )
        valid_set = {r[0] for r in valid_ws}
        invalid_ws = [w for w in target_ws_ids if w not in valid_set]
        if invalid_ws:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"工作空间不存在或不属于当前企业: {', '.join(invalid_ws)}",
            )
    else:
        default_ws = (
            db.query(PermTenantWorkspace)
            .filter_by(tenant_id=tenant.tenant_id, is_default=1, status=1)
            .first()
        )
        if not default_ws:
            default_ws = PermTenantWorkspace(
                workspace_id=f"ws_default_{uuid.uuid4().hex[:8]}",
                tenant_id=tenant.tenant_id,
                workspace_name="默认工作空间",
                is_default=1,
                k8s_namespace=f"ns-{tenant.tenant_id[:40].lower()}"[:64],
                quota_config_json={"cpu": "8C", "memory": "32G", "storage": "100G"},
                status=1,
            )
            db.add(default_ws)
            db.flush()
        target_ws_ids = [default_ws.workspace_id]

    # 5. 同步至 Casdoor 用户池
    casdoor_client.create_user(
        username=req.username,
        display_name=req.display_name,
        phone=req.phone or "",
        email=req.email or "",
        password=req.password or f"P@{uuid.uuid4().hex[:12]}!",
    )

    # 6. 写入本地 uc_user_profile 与工作空间权限绑定
    sub_profile = UcUserProfile(
        user_id=candidate_uid,
        portal_user_id=req.portal_user_id,
        casdoor_user_id=req.username,
        tenant_id=tenant.tenant_id,
        account_type="SUB",
        parent_user_id=parent_uid,
        tree_path=tree_path,
        depth_level=depth_level,
        quota_share_enabled=1,
        status=req.status,
    )
    db.add(sub_profile)
    db.flush()

    if req.role_code == "TENANT_DEVELOPER":
        allowed_modules = req.allowed_modules if req.allowed_modules is not None else ["*"]
    else:
        allowed_modules = ["*"]

    for ws_id in target_ws_ids:
        db.add(
            PermUserRoleWorkspace(
                tenant_id=tenant.tenant_id,
                user_id=candidate_uid,
                workspace_id=ws_id,
                role_code=req.role_code,
                allowed_modules=allowed_modules,
            )
        )

    db.commit()
    logger.info(
        f"Portal sub-account synced: user_id={candidate_uid}, portal_uid={req.portal_user_id}, tenant={tenant.tenant_id}"
    )

    return ResponseModel(
        data=PortalSubAccountSyncResp(
            user_id=candidate_uid,
            portal_user_id=req.portal_user_id,
            username=req.username,
            display_name=req.display_name,
            tenant_id=tenant.tenant_id,
            account_type="SUB",
            parent_user_id=parent_uid,
            tree_path=tree_path,
            depth_level=depth_level,
            workspaces=target_ws_ids,
            role_code=req.role_code,
            allowed_modules=allowed_modules,
            status=req.status,
            is_new_user=True,
        )
    )


def _map_portal_sso_user(raw: Dict[str, Any]) -> Dict[str, Any]:
    """将门户 /api/sso/validateTicket 或目录同步返回字段映射为 PortalUserSyncReq 参数。"""
    portal_uid = str(raw.get("userId") or raw.get("portal_user_id") or raw.get("userName") or "")
    uname = str(raw.get("userName") or raw.get("username") or portal_uid)
    dname = str(raw.get("name") or raw.get("displayName") or raw.get("display_name") or uname)
    phone = raw.get("phone") or raw.get("mobile") or ""
    email = raw.get("email") or ""
    company_id = str(raw.get("companyId") or raw.get("companyCode") or "").strip()
    company_name = str(raw.get("companyName") or raw.get("company_name") or "").strip()
    role_name = str(raw.get("roleName") or "").strip()

    is_admin = bool(
        raw.get("is_platform_admin")
        or any(k in role_name for k in ("平台", "超级管理员", "超管"))
        or (role_name == "管理员" and company_name in ("门户", "数智中台运营中心", ""))
        or uname.lower() == "admin"
    )
    is_ent = bool(is_admin or company_id or company_name)

    mapped: Dict[str, Any] = {
        "portal_user_id": portal_uid,
        "username": uname,
        "display_name": dname,
        "phone": str(phone) if phone is not None else "",
        "email": str(email) if email is not None else "",
        "is_platform_admin": is_admin,
        "is_enterprise": is_ent,
        "company_name": "数智中台运营中心" if (is_admin and company_name in ("", "门户")) else company_name,
    }
    if company_id and not is_admin:
        mapped["company_code"] = company_id

    raw_acc_type = str(raw.get("account_type") or raw.get("accountType") or "").strip().upper()
    master_puid = str(
        raw.get("master_portal_user_id")
        or raw.get("masterPortalUserId")
        or raw.get("masterUserId")
        or ""
    ).strip()
    if master_puid == portal_uid:
        master_puid = ""
    if raw_acc_type not in ("MASTER", "SUB"):
        raw_acc_type = "SUB" if master_puid else ""

    if raw_acc_type and not is_admin:
        mapped["account_type"] = raw_acc_type
    if master_puid and not is_admin:
        mapped["master_portal_user_id"] = master_puid

    return mapped


@router.get(
    "/sso/exchange-iframe-session",
    response_model=ResponseModel[Dict[str, Any]],
    summary="iframe 嵌入页面免密换票（支持门户 sessionId 两步换票）",
)
def exchange_iframe_session(
    sessionId: Optional[str] = Query(None, description="门户跳转携带的 sessionId（优先）"),
    portal_token: Optional[str] = Query(None, description="门户登录 Token 或开发调试凭证"),
    clientId: Optional[str] = Query(None, description="可选覆盖门户分配的子平台 clientId"),
    db: Session = Depends(get_db),
):
    """
    供 8001/ui/* 前端页面加载时调用：
    1. 若已配置 PORTAL_SSO_BASE_URL（且非本地 token_p_ 调试凭证），按《门户-身份体系接口文档》执行标准两步换票：
       GET /api/sso/login (sessionId -> 20s ticket) -> GET /api/sso/validateTicket (ticket -> 用户与企业信息)；
    2. 若门户返回 ticket 为 null（未登录），返回 HTTP 401 并携带门户统一登录页地址 login_url；
    3. 支持兼容单步 PORTAL_USERINFO_URL 或本地 Mock 凭证；
    4. 内部自动执行 JIT 懒加载同步并签发 8001 内部访问 JWT。
    """
    credential = (sessionId or portal_token or "").strip()
    if not credential and not portal_client.is_configured():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="缺少门户会话参数 sessionId 或 portal_token",
        )

    user_info: Optional[Dict[str, Any]] = None
    portal_auth_token = ""
    redirect_url = ""
    is_dev_mock_token = credential.startswith("token_p_")

    # 1. 标准两步门户认证协议 (/api/sso/login -> /api/sso/validateTicket)
    if portal_client.is_configured() and not is_dev_mock_token:
        try:
            sso_res = portal_client.exchange_session_for_user(credential, client_id=clientId)
        except Exception as e:
            logger.error(f"Portal SSO 2-step exchange error: {e}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"调用门户统一认证服务异常: {e}",
            )

        if not sso_res.get("authenticated") or not sso_res.get("user"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "message": "门户未登录或 sessionId 已失效，请先在门户完成登录",
                    "login_url": sso_res.get("login_url") or settings.PORTAL_LOGIN_URL,
                },
            )

        raw_user = sso_res["user"]
        portal_auth_token = str(raw_user.get("token") or "")
        redirect_url = str(raw_user.get("redirectUrl") or "")
        user_info = _map_portal_sso_user(raw_user)

    # 2. 兼容单步 PORTAL_USERINFO_URL 配置
    if not user_info and settings.PORTAL_USERINFO_URL and not is_dev_mock_token:
        try:
            with httpx.Client(timeout=5.0) as client:
                res = client.get(
                    settings.PORTAL_USERINFO_URL,
                    headers={"Authorization": f"Bearer {credential}"},
                )
                if res.status_code == 200:
                    user_info = res.json()
        except Exception as e:
            logger.warning(f"Failed to query portal userinfo with token: {e}")

    # 3. Mock / Dev Fallback: 本地调试模式解析 token_p_xxx / p_xxx
    is_admin = False
    if not user_info:
        clean_token = credential.replace("Bearer ", "").strip()
        parts = clean_token.split("_")
        if len(parts) >= 3 and parts[0] == "token":
            portal_uid = f"{parts[1]}_{parts[2]}"
            uname = parts[2] if len(parts) > 2 else "portal_user"
        elif clean_token.startswith("p_"):
            portal_uid = clean_token
            uname = f"user_{clean_token}"
        else:
            portal_uid = clean_token[:32]
            uname = f"user_{clean_token[:8]}"

        is_admin = ("admin" in clean_token.lower() or "operator" in clean_token.lower())
        user_info = {
            "portal_user_id": portal_uid,
            "username": uname,
            "display_name": f"平台管理员_{uname}" if is_admin else f"用户_{uname}",
            "phone": "13800000000",
            "is_platform_admin": is_admin,
            "is_enterprise": True,
            "company_name": "数智中台运营中心" if is_admin else f"企业_{uname}",
        }
    else:
        is_admin = bool(user_info.get("is_platform_admin") or "admin" in str(user_info.get("username", "")).lower())

    # 4. JIT Lazy loading synchronization
    sync_req = PortalUserSyncReq(**user_info)
    sync_resp = sync_user_internal(db, sync_req)

    # 5. Fetch user profile, tenant & role
    profile = db.query(UcUserProfile).filter_by(user_id=sync_resp.user_id).first()
    tenant = db.query(UcTenant).filter_by(tenant_id=sync_resp.tenant_id).first()
    role_binding = (
        db.query(PermUserRoleWorkspace)
        .filter_by(
            user_id=sync_resp.user_id,
            workspace_id=sync_resp.default_workspace_id,
        )
        .first()
    )
    if not role_binding:
        role_binding = (
            db.query(PermUserRoleWorkspace)
            .filter_by(user_id=sync_resp.user_id, tenant_id=sync_resp.tenant_id)
            .first()
        )
    account_type = profile.account_type if profile else "MASTER"
    default_role = "TENANT_ADMIN" if account_type == "MASTER" else "TENANT_VIEWER"
    role_code = role_binding.role_code if role_binding else default_role

    # 平台超管/运营自动纠偏与自愈保障：若为平台管理员，强制平台角色并纠偏历史被改乱的数据
    is_staff_user = bool(is_admin or (sync_req and sync_req.is_platform_admin))
    if is_staff_user:
        role_code = "PLATFORM_ADMIN"
        if role_binding and role_binding.role_code != "PLATFORM_ADMIN":
            role_binding.role_code = "PLATFORM_ADMIN"
            role_binding.allowed_modules = ["*"]
            db.commit()
        if tenant and (tenant.tenant_type != "ENTERPRISE" or "个人空间" in (tenant.tenant_name or "")):
            tenant.tenant_type = "ENTERPRISE"
            tenant.tenant_name = "数智中台运营中心"
            tenant.cert_status = 2
            tenant.is_exempt_billing = 1
            db.commit()
            tenant_name = tenant.tenant_name
        else:
            tenant_name = tenant.tenant_name if tenant else "数智中台运营中心"
    else:
        tenant_name = tenant.tenant_name if tenant else sync_resp.tenant_id
    username = profile.casdoor_user_id if profile else sync_resp.user_id

    # 6. Issue internal JWT
    jwt_claims = {
        "user_id": sync_resp.user_id,
        "tenant_id": sync_resp.tenant_id,
        "portal_user_id": sync_req.portal_user_id,
        "account_type": account_type,
        "role_code": role_code,
        "workspace_id": sync_resp.default_workspace_id,
    }
    internal_token = create_internal_jwt(jwt_claims, expires_in=86400)

    resp_data: Dict[str, Any] = {
        "token": internal_token,
        "user_id": sync_resp.user_id,
        "username": username,
        "account_type": account_type,
        "tenant_id": sync_resp.tenant_id,
        "tenant_name": tenant_name,
        "tenant_type": sync_resp.tenant_type,
        "default_workspace_id": sync_resp.default_workspace_id,
        "role_code": role_code,
        "expires_in": 86400,
    }
    if portal_auth_token:
        resp_data["portal_token"] = portal_auth_token
    if redirect_url:
        resp_data["redirect_url"] = redirect_url

    return ResponseModel(data=resp_data)


@router.post(
    "/sync/pull-from-portal",
    response_model=ResponseModel[Dict[str, Any]],
    summary="从门户全量拉取用户与企业目录并同步入库",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def pull_directory_from_portal(
    client_id: Optional[str] = Query(None, description="可选覆盖 clientId"),
    db: Session = Depends(get_db),
):
    """
    主动调用门户《身份体系接口文档》的 4、5 号目录接口：
    - GET /api/company/listAuthCompanyList
    - GET /api/user/listUserInfoList
    校验 authentication = MD5(clientId + 4c4a1c7d52) 后幂等同步入库。
    """
    if not portal_client.is_configured():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="未配置 PORTAL_SSO_BASE_URL，无法连接门户拉取目录",
        )

    companies = portal_client.list_auth_companies(client_id=client_id)
    users = portal_client.list_user_info(client_id=client_id)

    synced_companies = 0
    for c in companies:
        code = str(c.get("companyCode") or "").strip()
        name = str(c.get("companyName") or "").strip()
        if not code:
            continue
        tenant = db.query(UcTenant).filter(
            (UcTenant.tenant_code == code) | (UcTenant.tenant_id == f"ten_ent_{code}")
        ).first()
        if not tenant:
            tenant = UcTenant(
                tenant_id=f"ten_ent_{code}",
                tenant_type="ENTERPRISE",
                org_name=f"org_{code}",
                tenant_code=code,
                tenant_name=name or code,
                cert_level=2,
                cert_status=2,
            )
            db.add(tenant)
            synced_companies += 1
    db.commit()

    mapped_users = [_map_portal_sso_user(u) for u in users]
    mapped_users = [m for m in mapped_users if m["portal_user_id"]]
    mapped_users.sort(key=lambda m: 1 if m.get("account_type") == "SUB" else 0)

    synced_users = 0
    for mapped in mapped_users:
        sync_resp = sync_user_internal(db, PortalUserSyncReq(**mapped))
        if sync_resp.is_new_user:
            synced_users += 1

    return ResponseModel(
        data={
            "fetched_companies": len(companies),
            "new_companies_synced": synced_companies,
            "fetched_users": len(users),
            "new_users_synced": synced_users,
        }
    )


@router.post(
    "/sso/sub-login",
    response_model=ResponseModel[SubLoginResp],
    summary="[已废弃] 企业子账号登录门户兜底接口（子账号已统一由门户注册与认证，无需透传验密）",
    deprecated=True,
)
def sub_login(req: SubLoginReq, db: Session = Depends(get_db)):
    """
    [已废弃通道]
    注意：当前业务架构已明确子账号全生命周期收敛于门户端（申请、审核、密码设置及登录鉴权）。
    门户本地原生拥有子账号数据，不存在“本地查无账号透传给用户中心验密登录”的逻辑。
    本接口仅作向前兼容保留，新对接方严禁调用。
    """
    # 1. Check user profile in uc_user_profile
    profile = (
        db.query(UcUserProfile)
        .filter(
            (UcUserProfile.casdoor_user_id == req.username)
            | (UcUserProfile.user_id == req.username),
            UcUserProfile.is_deleted == 0,
        )
        .first()
    )

    if not profile:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="子账号不存在或已被注销",
        )

    # 2. Verify password with Casdoor
    is_valid = casdoor_client.verify_password(req.username, req.password)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="密码错误，认证失败",
        )

    # 3. Fetch tenant info
    tenant = db.query(UcTenant).filter_by(tenant_id=profile.tenant_id).first()
    tenant_name = tenant.tenant_name if tenant else ""

    # 4. Fetch roles and workspaces
    role_bindings = (
        db.query(PermUserRoleWorkspace)
        .filter_by(user_id=profile.user_id)
        .all()
    )
    roles = list({rb.role_code for rb in role_bindings}) if role_bindings else ["TENANT_VIEWER"]
    default_ws_id = role_bindings[0].workspace_id if role_bindings else ""

    return ResponseModel(
        data=SubLoginResp(
            user_id=profile.user_id,
            tenant_id=profile.tenant_id,
            tenant_name=tenant_name,
            account_type=profile.account_type,
            roles=roles,
            default_workspace_id=default_ws_id,
        )
    )


@router.post(
    "/customer/cuseser/v1",
    response_model=ResponseModel[QueryUserInfoResp],
    summary="用户信息查询接口 (国家中试基地标准规范 2.4.3)",
    operation_id="query_user_info_v1_cuseser_post",
)
@router.post(
    "/user/queryUserInfo",
    response_model=ResponseModel[QueryUserInfoResp],
    summary="用户信息查询接口 (国家中试基地标准规范 2.4.3)",
    operation_id="query_user_info_post",
)
@router.get(
    "/user/queryUserInfo",
    response_model=ResponseModel[QueryUserInfoResp],
    summary="用户信息查询接口 (GET 支持)",
    operation_id="query_user_info_get",
)
def query_user_info(
    req: Optional[QueryUserInfoReq] = None,
    user_id: Optional[str] = Query(None),
    portal_user_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    符合《国家工业中试基地与数智中台 统一接口规范》2.4.3 具象业务调用样例:
    入参支持 USER_ID / user_id / portal_user_id，返回标准 _QUERY_USER_INFO_RSP 结构。
    """
    target_uid = ""
    if req:
        target_uid = req.USER_ID or req.user_id or req.portal_user_id or ""
    if not target_uid:
        target_uid = user_id or portal_user_id or ""

    if not target_uid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="缺少用户标识参数 (USER_ID 或 user_id)",
        )

    profile = (
        db.query(UcUserProfile)
        .filter(
            (UcUserProfile.user_id == target_uid)
            | (UcUserProfile.portal_user_id == target_uid)
            | (UcUserProfile.casdoor_user_id == target_uid),
            UcUserProfile.is_deleted == 0,
        )
        .first()
    )

    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到用户标识为 '{target_uid}' 的用户信息",
        )

    tenant = db.query(UcTenant).filter_by(tenant_id=profile.tenant_id).first()
    user_name = (tenant.tenant_name if tenant else None) or profile.casdoor_user_id

    resp = QueryUserInfoResp(
        BIZ_CODE="0000",
        BIZ_MSG="查询成功",
        USER_ID=profile.user_id,
        USER_NAME=user_name,
        PROVINCE_CODE="32",
        EPARCHY_CODE="3205",
        STATUS="ACTIVE" if profile.status == 1 else "INACTIVE",
    )
    return ResponseModel(data=resp, api_name="queryUserInfo")


def _resolve_master_user_id(profile: UcUserProfile) -> str:
    """从物化路径或上级标识解析所属企业主账号 user_id。"""
    if profile.account_type != "SUB":
        return profile.user_id
    segments = [s for s in (profile.tree_path or "").split("/") if s]
    if segments:
        return segments[0]
    return profile.parent_user_id or profile.user_id


def _build_portal_perm_context(
    db: Session,
    target_portal_uid: str,
    target_uid: str,
    workspace_id: Optional[str],
    target_platform: Optional[str],
    include_perm_token: bool = True,
) -> PortalUserPermContextResp:
    """聚合查询用户租户、主子溯源、空间权限与网关签名头（供门户核销 Ticket 时调用）。"""
    if not target_portal_uid and not target_uid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="缺少用户标识参数 (portal_user_id 或 user_id)",
        )

    query = db.query(UcUserProfile).filter(UcUserProfile.is_deleted == 0)
    if target_portal_uid and target_uid:
        profile = query.filter(
            (UcUserProfile.portal_user_id == target_portal_uid)
            | (UcUserProfile.user_id == target_uid)
        ).first()
    elif target_portal_uid:
        profile = query.filter(UcUserProfile.portal_user_id == target_portal_uid).first()
    else:
        profile = query.filter(UcUserProfile.user_id == target_uid).first()

    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到对应的用户档案 (portal_user_id={target_portal_uid}, user_id={target_uid})",
        )

    tenant = db.query(UcTenant).filter_by(tenant_id=profile.tenant_id, is_deleted=0).first()
    tenant_name = tenant.tenant_name if tenant else profile.tenant_id
    tenant_type = tenant.tenant_type if tenant else "PERSONAL"
    cert_level = tenant.cert_level if tenant else 0
    master_user_id = _resolve_master_user_id(profile)

    # 查询租户下所有有效空间与该用户的全部权限绑定
    workspaces = (
        db.query(PermTenantWorkspace)
        .filter_by(tenant_id=profile.tenant_id, status=1)
        .order_by(PermTenantWorkspace.is_default.desc(), PermTenantWorkspace.id.asc())
        .all()
    )
    ws_map = {w.workspace_id: w for w in workspaces}

    bindings = (
        db.query(PermUserRoleWorkspace)
        .filter_by(tenant_id=profile.tenant_id, user_id=profile.user_id)
        .all()
    )
    binding_map: Dict[str, List[PermUserRoleWorkspace]] = {}
    is_platform_staff = False
    for b in bindings:
        binding_map.setdefault(b.workspace_id, []).append(b)
        if b.role_code in ("PLATFORM_ADMIN", "PLATFORM_OPERATOR"):
            is_platform_staff = True

    all_platforms = list_platforms(db, enabled_only=False)
    authorized_items: List[Dict[str, Any]] = []
    for w in workspaces:
        w_bindings = binding_map.get(w.workspace_id, [])
        if not w_bindings and not is_platform_staff:
            continue
        if w_bindings:
            role = w_bindings[0].role_code
            mods_raw = list({m for b in w_bindings for m in (b.allowed_modules or [])})
            mods = filter_modules_for_platform(mods_raw, target_platform, db=db)
        else:
            role = "PLATFORM_ADMIN"
            mods_raw = ["*"]
            mods = ["*"]

        authorized_items.append({
            "workspace_id": w.workspace_id,
            "workspace_name": w.workspace_name,
            "is_default": bool(w.is_default),
            "role_code": role,
            "allowed_modules": mods,
            "raw_modules": mods_raw,
        })

    # 选定当前激活空间
    active_item: Optional[Dict[str, Any]] = None
    if workspace_id:
        active_item = next((item for item in authorized_items if item["workspace_id"] == workspace_id), None)
        if not active_item:
            if is_platform_staff and workspace_id in ws_map:
                w_obj = ws_map[workspace_id]
                active_item = {
                    "workspace_id": w_obj.workspace_id,
                    "workspace_name": w_obj.workspace_name,
                    "is_default": bool(w_obj.is_default),
                    "role_code": "PLATFORM_ADMIN",
                    "allowed_modules": ["*"],
                    "raw_modules": ["*"],
                }
            else:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"用户无权访问工作空间 {workspace_id}",
                )
    else:
        active_item = next((item for item in authorized_items if item["is_default"]), None)
        if not active_item and authorized_items:
            active_item = authorized_items[0]

    if active_item:
        active_ws_id = active_item["workspace_id"]
        active_ws_name = active_item["workspace_name"]
        primary_role = active_item["role_code"]
        active_mods = active_item["allowed_modules"]
        raw_active_mods = active_item["raw_modules"]
    else:
        # 兜底（无任何空间绑定时）
        active_ws_id = ""
        active_ws_name = ""
        primary_role = "PLATFORM_ADMIN" if is_platform_staff else ("TENANT_ADMIN" if profile.account_type == "MASTER" else "TENANT_VIEWER")
        active_mods = ["*"] if is_platform_staff or profile.account_type == "MASTER" else []
        raw_active_mods = active_mods

    platform_access_map, has_access = evaluate_platform_access(
        modules_raw=raw_active_mods,
        all_platforms=all_platforms,
        target_platform=target_platform,
    )

    perm_token = ""
    if include_perm_token:
        perm_token = create_internal_jwt(
            {
                "token_type": "perm_context",
                "user_id": profile.user_id,
                "portal_user_id": profile.portal_user_id,
                "tenant_id": profile.tenant_id,
                "workspace_id": active_ws_id,
                "role_code": primary_role,
            },
            expires_in=86400,
        )

    return PortalUserPermContextResp(
        user_id=profile.user_id,
        username=profile.casdoor_user_id,
        master_user_id=master_user_id,
        account_type=profile.account_type,
        tenant_id=profile.tenant_id,
        tenant_name=tenant_name,
        tenant_type=tenant_type,
        cert_level=cert_level,
        active_workspace_id=active_ws_id,
        active_workspace_name=active_ws_name,
        role_code=primary_role,
        allowed_modules=active_mods,
        has_platform_access=has_access,
        platform_access_map=platform_access_map,
        perm_token=perm_token,
    )


@router.get(
    "/sync/user-perm-context",
    response_model=ResponseModel[PortalUserPermContextResp],
    summary="门户核销聚合查询用户全量权限上下文 (GET)",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def get_user_perm_context(
    portal_user_id: Optional[str] = Query(None, description="门户系统用户ID（与 user_id 二选一）"),
    user_id: Optional[str] = Query(None, description="用户中心全局用户ID（与 portal_user_id 二选一）"),
    workspace_id: Optional[str] = Query(None, description="目标工作空间ID（选填，不传取默认空间）"),
    target_platform: Optional[str] = Query(None, description="目标平台编码（选填，传则按平台裁剪模块白名单）"),
    db: Session = Depends(get_db),
):
    """
    供对外运营服务平台（门户）在沿用自身 Ticket 核销时调用：
    传入 portal_user_id，一次性获取租户、主子账号、角色、模块白名单及全部授权工作空间列表，
    由门户合并进原有核销 JSON 返回给子平台，子平台无需重改核销接口地址。
    """
    data = _build_portal_perm_context(db, portal_user_id or "", user_id or "", workspace_id, target_platform)
    return ResponseModel(data=data, api_name="getUserPermContext")


@router.post(
    "/sync/user-perm-context",
    response_model=ResponseModel[PortalUserPermContextResp],
    summary="门户核销聚合查询用户全量权限上下文 (POST / 兼容中台报文)",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def post_user_perm_context(
    req: PortalUserPermContextReq,
    db: Session = Depends(get_db),
):
    """POST 模式支持门户以 JSON Body 或中台标准 SYS_HEAD/SYS_BODY 报文查询用户权限上下文。"""
    data = _build_portal_perm_context(
        db,
        req.portal_user_id or "",
        req.user_id or "",
        req.workspace_id,
        req.target_platform,
    )
    return ResponseModel(data=data, api_name="getUserPermContext")


def _bool_flag_to_cn(val: Optional[int]) -> Optional[str]:
    if val is None:
        return None
    return "是" if val else "否"


def _query_enterprise_info(
    db: Session,
    tenant_id: Optional[str] = None,
    portal_user_id: Optional[str] = None,
    user_id: Optional[str] = None,
    unified_code: Optional[str] = None,
    company_code: Optional[str] = None,
    include_attachments: bool = True,
) -> EnterpriseInfoResp:
    tid = (tenant_id or "").strip()
    puid = (portal_user_id or "").strip()
    uid = (user_id or "").strip()
    ucode = (unified_code or "").strip()
    ccode = (company_code or "").strip()

    if not any([tid, puid, uid, ucode, ccode]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请至少提供 tenant_id、portal_user_id、user_id、unified_code 或 company_code 之一",
        )

    tenant: Optional[UcTenant] = None
    ext: Optional[UcTenantEnterpriseExt] = None

    if tid:
        tenant = db.query(UcTenant).filter_by(tenant_id=tid, is_deleted=0).first()
    elif puid or uid:
        profile_q = db.query(UcUserProfile).filter(UcUserProfile.is_deleted == 0)
        if puid:
            profile_q = profile_q.filter(UcUserProfile.portal_user_id == puid)
        else:
            profile_q = profile_q.filter(UcUserProfile.user_id == uid)
        profile = profile_q.first()
        if profile:
            tenant = db.query(UcTenant).filter_by(tenant_id=profile.tenant_id, is_deleted=0).first()
    elif ucode:
        ext = db.query(UcTenantEnterpriseExt).filter_by(unified_code=ucode, is_deleted=0).first()
        if ext:
            tenant = db.query(UcTenant).filter_by(tenant_id=ext.tenant_id, is_deleted=0).first()
        else:
            tenant = db.query(UcTenant).filter_by(credit_code=ucode, is_deleted=0).first()
    elif ccode:
        ext = db.query(UcTenantEnterpriseExt).filter_by(company_code=ccode, is_deleted=0).first()
        if ext:
            tenant = db.query(UcTenant).filter_by(tenant_id=ext.tenant_id, is_deleted=0).first()
        else:
            tenant = db.query(UcTenant).filter_by(tenant_code=ccode, is_deleted=0).first()

    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到对应的租户或企业信息",
        )

    if ext is None:
        ext = db.query(UcTenantEnterpriseExt).filter_by(tenant_id=tenant.tenant_id, is_deleted=0).first()

    # 未显式存入 ext.company_code 时，非自动占位前缀 (code_*) 的 tenant_code 可作为兜底
    fallback_company_code = (
        tenant.tenant_code
        if tenant.tenant_code and not tenant.tenant_code.startswith("code_")
        else None
    )

    if ext:
        return EnterpriseInfoResp(
            tenant_id=tenant.tenant_id,
            tenant_type=tenant.tenant_type,
            cert_level=tenant.cert_level,
            cert_status=tenant.cert_status,
            has_enterprise_ext=True,
            companyCode=ext.company_code or fallback_company_code,
            type=ext.subject_type,
            institutionType=ext.institution_type,
            organizationName=ext.organization_name or tenant.tenant_name,
            unifiedCode=ext.unified_code or tenant.credit_code,
            registeredAddress=ext.registered_address,
            businessAddress=ext.business_address,
            fixedTelephoneOrFax=ext.fixed_telephone_or_fax,
            industry=ext.industry,
            businessScope=ext.business_scope,
            businessTermStart=ext.business_term_start,
            businessTermEnd=ext.business_term_end,
            isPermanent=_bool_flag_to_cn(ext.is_permanent),
            registeredTime=ext.registered_time,
            registeredCapital=ext.registered_capital,
            institutionDescription=ext.institution_description,
            corporationName=ext.corporation_name or tenant.legal_person_name,
            corporationIdType=ext.corporation_id_type,
            corporationIdNumber=ext.corporation_id_number,
            phone=ext.phone,
            email=ext.email,
            isAuthorization=_bool_flag_to_cn(ext.is_authorization),
            businessLicense=ext.business_license if include_attachments else None,
            idPhoto=ext.id_photo if include_attachments else None,
        )

    return EnterpriseInfoResp(
        tenant_id=tenant.tenant_id,
        tenant_type=tenant.tenant_type,
        cert_level=tenant.cert_level,
        cert_status=tenant.cert_status,
        has_enterprise_ext=False,
        companyCode=fallback_company_code,
        organizationName=tenant.tenant_name,
        unifiedCode=tenant.credit_code,
        corporationName=tenant.legal_person_name,
    )


@router.get(
    "/sync/enterprise-info",
    response_model=ResponseModel[EnterpriseInfoResp],
    summary="查询企业实名与可信资质信息 (GET)",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def get_enterprise_info(
    tenant_id: Optional[str] = Query(None, description="用户中心租户ID"),
    portal_user_id: Optional[str] = Query(None, description="门户系统用户ID"),
    user_id: Optional[str] = Query(None, description="用户中心全局用户ID"),
    unified_code: Optional[str] = Query(None, description="统一社会信用代码"),
    company_code: Optional[str] = Query(None, description="门户企业编码"),
    include_attachments: bool = Query(True, description="是否返回营业执照和证件照 Base64 附件"),
    db: Session = Depends(get_db),
):
    """
    供可信数据流通平台或内部子平台按租户/用户/统一信用代码/企业编码查询完整企业资质信息。
    鉴权方式与门户 /sync/* 接口完全一致（X-Internal-Secret / Authorization: Bearer）。
    """
    data = _query_enterprise_info(
        db=db,
        tenant_id=tenant_id,
        portal_user_id=portal_user_id,
        user_id=user_id,
        unified_code=unified_code,
        company_code=company_code,
        include_attachments=include_attachments,
    )
    return ResponseModel(data=data, api_name="getEnterpriseInfo")


@router.post(
    "/sync/enterprise-info",
    response_model=ResponseModel[EnterpriseInfoResp],
    summary="查询企业实名与可信资质信息 (POST)",
    dependencies=[Depends(verify_portal_sync_auth)],
)
def post_enterprise_info(
    req: EnterpriseInfoQueryReq,
    db: Session = Depends(get_db),
):
    """POST 模式查询企业实名与可信资质信息（支持蛇形及驼峰别名参数）。"""
    data = _query_enterprise_info(
        db=db,
        tenant_id=req.tenant_id,
        portal_user_id=req.portal_user_id,
        user_id=req.user_id,
        unified_code=req.unified_code,
        company_code=req.company_code,
        include_attachments=req.include_attachments,
    )
    return ResponseModel(data=data, api_name="getEnterpriseInfo")


