from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _pick_alias(raw: Dict[str, Any], aliases: tuple[str, ...]) -> Any:
    """按别名优先级提取非空值（保留 0 和 False，忽略 None 与纯空白字符串），同时兼容全小写键名。"""
    for key in aliases:
        if key in raw:
            val = raw[key]
            if val is None or (isinstance(val, str) and val.strip() == ""):
                continue
            return val.strip() if isinstance(val, str) else val

    lower_map: Dict[str, Any] = {}
    for k, v in raw.items():
        if isinstance(k, str):
            lk = k.lower()
            if lk not in lower_map:
                lower_map[lk] = v

    for key in aliases:
        lk = key.lower()
        if lk in lower_map:
            val = lower_map[lk]
            if val is None or (isinstance(val, str) and val.strip() == ""):
                continue
            return val.strip() if isinstance(val, str) else val
    return None


def _parse_bool_flag(val: Any, allow_long_term: bool = False) -> Optional[bool]:
    """统一解析多态布尔入参：是/否、1/0、true/false（以及可选 '长期'）。"""
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        if val == 1:
            return True
        if val == 0:
            return False
        raise ValueError(f"无效布尔数值: {val}")
    if isinstance(val, str):
        s = val.strip().lower()
        if s == "":
            return None
        true_vals = {"1", "true", "是"}
        if allow_long_term:
            true_vals.add("长期")
        if s in true_vals:
            return True
        if s in {"0", "false", "否"}:
            return False
    raise ValueError(f"无效布尔值: {val}")


def _validate_date_str(val: Optional[str], field_label: str, allow_long_term: bool = False) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip()
    if s == "":
        return None
    if allow_long_term and s == "长期":
        return s
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            datetime.strptime(s, fmt)
            return s
        except ValueError:
            continue
    raise ValueError(f"{field_label} 日期格式无效，需为 yyyy-MM-dd 或 yyyy-MM-dd HH:mm:ss")


class PortalUserSyncReq(BaseModel):
    portal_user_id: str = Field(..., description="门户系统用户ID")
    username: str = Field(..., description="登录账号名")
    display_name: str = Field(..., description="真实姓名或显示名")
    phone: Optional[str] = Field(None, description="手机号")
    email: Optional[str] = Field(None, description="邮箱")
    is_platform_admin: bool = Field(False, description="是否平台超级管理员")
    is_enterprise: bool = Field(False, description="是否企业认证账号")
    company_name: Optional[str] = Field("", description="企业名称")
    company_code: Optional[str] = Field(None, description="企业唯一编码/ID（用于同企业主子账号归并至同一租户，与 company_id 等价）")
    company_id: Optional[str] = Field(None, description="企业唯一ID（company_code 兼容别名）")
    account_type: Optional[str] = Field(None, description="账号主子属性：MASTER(主账号) / SUB(企业子账号)，不传默认 MASTER")
    master_portal_user_id: Optional[str] = Field(None, description="所属企业主账号在门户的用户ID（子账号可选传，用于预建立/绑定主子树）")
    role_code: Optional[str] = Field(None, description="初始租户标准角色（可选；主账号默认 TENANT_ADMIN，子账号默认 TENANT_VIEWER）")
    allowed_modules: Optional[List[str]] = Field(None, description="研发模块准入白名单（role_code=TENANT_DEVELOPER 时生效，不传默认 ['*']）")


class PortalUserSyncResp(BaseModel):
    user_id: str
    tenant_id: str
    tenant_type: str
    default_workspace_id: str
    is_new_user: bool
    account_type: str = "MASTER"
    role_code: str = ""


_ENTERPRISE_APPROVED_ALIASES: Dict[str, tuple[str, ...]] = {
    "portal_user_id": ("portal_user_id", "portalUserId"),
    "company_name": ("company_name", "organizationName", "companyName", "enterprise"),
    # unifiedCode / credit_code 严格不回退读取 companyCode / company_code / company_id
    "credit_code": ("credit_code", "unifiedCode", "unifiedCreditCode"),
    "company_code": ("company_code", "companyCode", "company_id", "companyId"),
    "legal_person_name": ("legal_person_name", "corporationName", "name"),
    "subject_type": ("subject_type", "type"),
    "institution_type": ("institution_type", "institutionType", "instiutionType"),
    "registered_address": ("registered_address", "registeredAddress"),
    "business_address": ("business_address", "businessAddress"),
    "fixed_telephone_or_fax": ("fixed_telephone_or_fax", "fixedTelephoneOrFax", "telephone"),
    "industry": ("industry",),
    "business_scope": ("business_scope", "businessScope"),
    "business_term_start": ("business_term_start", "businessTermStart"),
    "business_term_end": ("business_term_end", "businessTermEnd"),
    "is_permanent": ("is_permanent", "isPermanent"),
    "registered_time": ("registered_time", "registeredTime", "registerTime"),
    "registered_capital": ("registered_capital", "registeredCapital"),
    "institution_description": ("institution_description", "institutionDescription"),
    "corporation_id_type": ("corporation_id_type", "corporationIdType", "idType"),
    "corporation_id_number": ("corporation_id_number", "corporationIdNumber", "idNumber"),
    "is_authorization": ("is_authorization", "isAuthorization"),
    "phone": ("phone",),
    "email": ("email",),
    "business_license": ("business_license", "businessLicense"),
    "id_photo": ("id_photo", "idPhoto"),
}


class EnterpriseApprovedReq(BaseModel):
    model_config = ConfigDict(extra="ignore")

    portal_user_id: str = Field(..., min_length=1, description="门户系统用户ID (portalUserId)")
    company_name: str = Field(..., min_length=1, description="企业/单位全称 (organizationName/companyName/enterprise)")
    credit_code: str = Field(..., min_length=1, description="统一社会信用代码 (unifiedCode/unifiedCreditCode，严禁与 companyCode 混用)")
    company_code: Optional[str] = Field(None, description="门户企业编码 (companyCode/company_id)")
    legal_person_name: Optional[str] = Field(None, description="法人姓名 (corporationName/name)")
    subject_type: Optional[str] = Field(None, description="主体类型 (type，如 法人)")
    institution_type: Optional[str] = Field(None, description="机构类型 (institutionType/instiutionType)")
    registered_address: Optional[str] = Field(None, description="注册地址 (registeredAddress)")
    business_address: Optional[str] = Field(None, description="经营地址 (businessAddress)")
    fixed_telephone_or_fax: Optional[str] = Field(None, description="固定电话或传真 (fixedTelephoneOrFax/telephone)")
    industry: Optional[int] = Field(None, description="所属行业整数编码 (industry)")
    business_scope: Optional[str] = Field(None, description="经营范围 (businessScope)")
    business_term_start: Optional[str] = Field(None, description="经营期限开始 (businessTermStart)")
    business_term_end: Optional[str] = Field(None, description="经营期限结束 (businessTermEnd)")
    is_permanent: Optional[bool] = Field(None, description="经营期限是否长期 (isPermanent)")
    registered_time: Optional[str] = Field(None, description="注册时间 (registeredTime/registerTime)")
    registered_capital: Optional[str] = Field(None, description="注册资本 (registeredCapital)")
    institution_description: Optional[str] = Field(None, description="机构简介 (institutionDescription)")
    corporation_id_type: Optional[str] = Field(None, description="法人证件类型: 0-居民身份证, 1-港澳台证件, 2-护照 (corporationIdType/idType)")
    corporation_id_number: Optional[str] = Field(None, description="法人证件号 (corporationIdNumber/idNumber)")
    is_authorization: Optional[bool] = Field(None, description="是否授权管理账号 (isAuthorization)")
    phone: Optional[str] = Field(None, description="企业联系手机号 (phone)")
    email: Optional[str] = Field(None, description="企业联系邮箱 (email)")
    business_license: Optional[str] = Field(None, description="营业执照文件ID或Base64 (businessLicense)")
    id_photo: Optional[str] = Field(None, description="证件照文件ID或Base64 (idPhoto)")

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized: Dict[str, Any] = {}
        for target_field, aliases in _ENTERPRISE_APPROVED_ALIASES.items():
            val = _pick_alias(data, aliases)
            if val is not None:
                normalized[target_field] = val
        return normalized

    @field_validator(
        "portal_user_id",
        "company_name",
        "credit_code",
        "company_code",
        "legal_person_name",
        "subject_type",
        "institution_type",
        "registered_address",
        "business_address",
        "fixed_telephone_or_fax",
        "business_scope",
        "registered_capital",
        "institution_description",
        "corporation_id_number",
        "phone",
        "email",
        "business_license",
        "id_photo",
        mode="before",
    )
    @classmethod
    def coerce_optional_str(cls, v: Any) -> Optional[str]:
        if v is None or isinstance(v, bool):
            return None if v is None else (_ for _ in ()).throw(ValueError("字符串字段不能传布尔值"))
        if isinstance(v, (dict, list)):
            raise ValueError("字段类型错误，不能为对象或数组")
        s = str(v).strip()
        return s if s != "" else None

    @field_validator("industry", mode="before")
    @classmethod
    def parse_industry(cls, v: Any) -> Optional[int]:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("industry 必须为整数编码")
        if isinstance(v, int):
            return v
        if isinstance(v, str):
            s = v.strip()
            if s == "":
                return None
            return int(s)
        raise ValueError("industry 必须为整数编码")

    @field_validator("business_term_start", mode="before")
    @classmethod
    def validate_term_start(cls, v: Any) -> Optional[str]:
        return _validate_date_str(v, "businessTermStart", allow_long_term=False)

    @field_validator("business_term_end", mode="before")
    @classmethod
    def validate_term_end(cls, v: Any) -> Optional[str]:
        return _validate_date_str(v, "businessTermEnd", allow_long_term=True)

    @field_validator("registered_time", mode="before")
    @classmethod
    def validate_registered_time(cls, v: Any) -> Optional[str]:
        return _validate_date_str(v, "registeredTime", allow_long_term=False)

    @field_validator("is_permanent", mode="before")
    @classmethod
    def parse_is_permanent(cls, v: Any) -> Optional[bool]:
        return _parse_bool_flag(v, allow_long_term=True)

    @field_validator("is_authorization", mode="before")
    @classmethod
    def parse_is_authorization(cls, v: Any) -> Optional[bool]:
        return _parse_bool_flag(v, allow_long_term=False)

    @field_validator("corporation_id_type", mode="before")
    @classmethod
    def parse_corporation_id_type(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("corporationIdType 仅支持 0/1/2")
        s = str(v).strip()
        if s == "":
            return None
        if s not in {"0", "1", "2"}:
            raise ValueError("corporationIdType 仅支持 0(居民身份证)/1(港澳台证件)/2(护照)")
        return s


class EnterpriseApprovedResp(BaseModel):
    tenant_id: str
    tenant_type: str
    tenant_name: str
    cert_level: int
    cert_status: int
    credit_code: Optional[str] = None
    has_enterprise_ext: bool = False


class PortalSubAccountSyncReq(BaseModel):
    portal_user_id: str = Field(..., description="门户系统子账号用户ID（用于幂等及SSO映射）")
    master_portal_user_id: Optional[str] = Field("", description="所属企业主账号在门户的 user_id（与 tenant_id 二选一）")
    tenant_id: Optional[str] = Field("", description="所属企业租户ID（可选，与 master_portal_user_id 二选一）")
    parent_portal_user_id: Optional[str] = Field("", description="直接上级在门户的 user_id（选填，默认挂在主账号下）")
    username: str = Field(..., description="子账号登录名")
    display_name: str = Field(..., description="子账号显示名/员工姓名")
    phone: Optional[str] = Field(None, description="手机号")
    email: Optional[str] = Field(None, description="邮箱")
    password: Optional[str] = Field(None, description="初始密码（选填，门户管理密码时可留空）")
    workspace_ids: Optional[List[str]] = Field(None, description="初始授权的工作空间ID列表（不传默认授权企业默认空间）")
    role_code: str = Field("TENANT_VIEWER", description="初始租户标准角色，默认 TENANT_VIEWER")
    allowed_modules: Optional[List[str]] = Field(None, description="研发模块准入白名单，不传默认 ['*']")
    status: int = Field(1, description="账号状态: 1-正常, 2-冻结")
    company_code: Optional[str] = Field(None, description="所属企业唯一编码（主账号未同步时可凭此自动创建企业租户）")
    company_id: Optional[str] = Field(None, description="所属企业唯一ID（company_code 兼容别名）")
    company_name: Optional[str] = Field(None, description="所属企业名称（自动创建企业租户时使用）")


class PortalSubAccountSyncResp(BaseModel):
    user_id: str
    portal_user_id: str
    username: str
    display_name: str
    tenant_id: str
    account_type: str
    parent_user_id: str
    tree_path: str
    depth_level: int
    workspaces: List[str]
    role_code: str
    allowed_modules: List[str]
    status: int
    is_new_user: bool


class SubLoginReq(BaseModel):
    username: str = Field(..., description="子账号登录名")
    password: str = Field(..., description="密码")


class SubLoginResp(BaseModel):
    user_id: str
    tenant_id: str
    tenant_name: str
    account_type: str
    roles: List[str]
    default_workspace_id: str


class QueryUserInfoReq(BaseModel):
    """国家中试基地数智中台 2.4.3 用户信息查询入参"""
    USER_ID: Optional[str] = Field(None, description="基地入驻用户/机构全局唯一业务编号")
    user_id: Optional[str] = Field(None, description="用户ID")
    portal_user_id: Optional[str] = Field(None, description="门户系统用户ID")
    QUERY_TYPE: Optional[str] = Field("DETAIL", description="查询类型")


class QueryUserInfoResp(BaseModel):
    """国家中试基地数智中台 2.4.3 用户信息查询出参"""
    BIZ_CODE: str = Field("0000", description="业务应答码")
    BIZ_MSG: str = Field("查询成功", description="业务描述")
    USER_ID: str = Field(..., description="基地用户全局唯一标识")
    USER_NAME: str = Field(..., description="用户/机构名称")
    PROVINCE_CODE: str = Field("32", description="归属省份代码 (江苏32)")
    EPARCHY_CODE: str = Field("3205", description="归属地市代码 (苏州3205)")
    STATUS: str = Field("ACTIVE", description="用户状态")


class PortalUserPermContextReq(BaseModel):
    """门户核销 Ticket 时聚合查询用户全量权限上下文请求"""
    portal_user_id: Optional[str] = Field(None, description="门户系统用户ID（与 user_id 二选一）")
    user_id: Optional[str] = Field(None, description="用户中心全局用户ID（与 portal_user_id 二选一）")
    workspace_id: Optional[str] = Field(None, description="指定工作空间ID（选填，不传取默认或首个授权空间）")
    target_platform: Optional[str] = Field(None, description="目标平台编码（选填，传入则按平台过滤模块白名单）")


class PortalUserPermContextResp(BaseModel):
    """门户核销 Ticket 聚合返回的精简用户、租户、当前空间与角色权限上下文"""
    user_id: str
    username: str
    master_user_id: str
    account_type: str
    tenant_id: str
    tenant_name: str
    tenant_type: str
    cert_level: int
    active_workspace_id: str
    active_workspace_name: str
    role_code: str
    allowed_modules: List[str]
    has_platform_access: bool = True
    platform_access_map: Dict[str, bool] = Field(default_factory=dict)
    perm_token: str = ""


class PermTokenVerifyReq(BaseModel):
    """子平台间互调时核验 perm_token 的请求参数（支持与 Authorization: Bearer 二选一）"""
    perm_token: Optional[str] = Field(None, description="门户透传给子平台的 perm_token 凭证")
    token: Optional[str] = Field(None, description="perm_token 兼容别名")
    workspace_id: Optional[str] = Field(None, description="可选校验目标工作空间ID（默认使用 Token 内绑定的空间）")
    target_platform: Optional[str] = Field(None, description="调用方子平台编码，如 CAICT_DATA_ENG、MODEL_ENGINE")
    enforce_access: bool = Field(False, description="为 true 时，若用户无 target_platform 权限直接返回 HTTP 403")


class PermTokenVerifyResp(BaseModel):
    """子平台间互调鉴权校验结果与实时租户/空间权限上下文"""
    valid: bool = True
    caller_platform: Optional[str] = None
    user_id: str
    username: str
    master_user_id: str
    account_type: str
    tenant_id: str
    tenant_name: str
    tenant_type: str
    cert_level: int
    active_workspace_id: str
    active_workspace_name: str
    role_code: str
    allowed_modules: List[str]
    has_platform_access: bool = True
    platform_access_map: Dict[str, bool] = Field(default_factory=dict)


_ENTERPRISE_INFO_QUERY_ALIASES: Dict[str, tuple[str, ...]] = {
    "tenant_id": ("tenant_id", "tenantId"),
    "portal_user_id": ("portal_user_id", "portalUserId", "userId"),
    "user_id": ("user_id",),
    "unified_code": ("unified_code", "unifiedCode", "unifiedCreditCode", "credit_code"),
    "company_code": ("company_code", "companyCode", "company_id", "companyId"),
    "include_attachments": ("include_attachments", "includeAttachments"),
}


class EnterpriseInfoQueryReq(BaseModel):
    """可信数据流通平台/子平台查询企业实名与资质信息请求参数"""
    model_config = ConfigDict(extra="ignore")

    tenant_id: Optional[str] = Field(None, description="用户中心租户ID (tenantId)")
    portal_user_id: Optional[str] = Field(None, description="门户系统用户ID (portalUserId/userId)")
    user_id: Optional[str] = Field(None, description="用户中心全局用户ID (user_id)")
    unified_code: Optional[str] = Field(None, description="统一社会信用代码 (unifiedCode/credit_code)")
    company_code: Optional[str] = Field(None, description="门户企业编码 (companyCode/companyId)")
    include_attachments: bool = Field(True, description="是否返回营业执照与证件照 Base64 附件 (includeAttachments)")

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        normalized: Dict[str, Any] = {}
        for target_field, aliases in _ENTERPRISE_INFO_QUERY_ALIASES.items():
            val = _pick_alias(data, aliases)
            if val is not None:
                normalized[target_field] = val
        return normalized

    @field_validator("tenant_id", "portal_user_id", "user_id", "unified_code", "company_code", mode="before")
    @classmethod
    def coerce_opt_str(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, (bool, dict, list)):
            raise ValueError("查询参数类型错误")
        s = str(v).strip()
        return s if s != "" else None

    @field_validator("include_attachments", mode="before")
    @classmethod
    def parse_include_attachments(cls, v: Any) -> bool:
        parsed = _parse_bool_flag(v, allow_long_term=False)
        return True if parsed is None else parsed


class EnterpriseInfoResp(BaseModel):
    """企业实名与可信流通资质查询出参（含租户基础状态与可信驼峰资质字段）"""
    tenant_id: str
    tenant_type: str
    cert_level: int
    cert_status: int
    has_enterprise_ext: bool = False
    companyCode: Optional[str] = None
    type: Optional[str] = None
    institutionType: Optional[str] = None
    organizationName: Optional[str] = None
    unifiedCode: Optional[str] = None
    registeredAddress: Optional[str] = None
    businessAddress: Optional[str] = None
    fixedTelephoneOrFax: Optional[str] = None
    industry: Optional[int] = None
    businessScope: Optional[str] = None
    businessTermStart: Optional[str] = None
    businessTermEnd: Optional[str] = None
    isPermanent: Optional[str] = None
    registeredTime: Optional[str] = None
    registeredCapital: Optional[str] = None
    institutionDescription: Optional[str] = None
    corporationName: Optional[str] = None
    corporationIdType: Optional[str] = None
    corporationIdNumber: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    isAuthorization: Optional[str] = None
    businessLicense: Optional[str] = None
    idPhoto: Optional[str] = None
