from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field


class WorkspaceCreateReq(BaseModel):
    workspace_name: str = Field(..., description="工作空间显示名称")
    k8s_namespace: Optional[str] = Field("", description="映射K8s Namespace")
    model_project_id: Optional[str] = Field("", description="映射模型工程平台项目ID")
    agent_space_id: Optional[str] = Field("", description="映射Agent沙箱ID")
    caict_workspace_id: Optional[str] = Field("", description="映射信通院空间ID")
    quota_config_json: Optional[Dict[str, Any]] = Field(default_factory=dict, description="配额配置")


class WorkspaceResp(BaseModel):
    workspace_id: str
    tenant_id: str
    workspace_name: str
    is_default: bool
    k8s_namespace: str
    model_project_id: str
    agent_space_id: str
    caict_workspace_id: str
    quota_config_json: Dict[str, Any]
    status: int
    member_count: int = 0


class WorkspaceMemberResp(BaseModel):
    user_id: str
    username: str
    display_name: str
    account_type: str
    status: int
    role_code: str
    allowed_modules: List[str] = Field(default_factory=list)


class WorkspaceMemberAssignReq(BaseModel):
    user_id: str = Field(..., description="目标用户ID")
    role_code: str = Field(..., description="工作空间角色编码")
    allowed_modules: List[str] = Field(default_factory=list, description="准入模块白名单")


class ModulesAndRolesResp(BaseModel):
    user_id: str
    tenant_id: str
    workspace_id: str
    role_code: str
    allowed_modules: List[str]


class SubPlatformItemResp(BaseModel):
    """接入子平台配置响应"""
    id: int
    platform_code: str
    platform_name: str
    module_prefix: str
    default_scope: str
    description: str = ""
    sort_order: int = 100
    status: int = 1
    created_at: str = ""
    updated_at: str = ""


class SubPlatformCreateReq(BaseModel):
    """新增接入子平台请求（仅需编码与名称，无需配置目标URL）"""
    platform_code: str = Field(..., description="唯一平台编码，如 MODEL_ENGINE、DATA_LABEL")
    platform_name: str = Field(..., min_length=1, max_length=128, description="子平台展示名称")
    description: Optional[str] = Field("", max_length=255, description="能力描述")
    sort_order: int = Field(100, description="排序权重（升序）")
    status: int = Field(1, description="状态: 1-启用, 0-停用")


class SubPlatformUpdateReq(BaseModel):
    """编辑接入子平台请求（支持修改默认平台编码 platform_code）"""
    platform_code: Optional[str] = Field(None, description="新的子平台唯一编码（支持修改）")
    platform_name: Optional[str] = Field(None, min_length=1, max_length=128, description="子平台展示名称")
    description: Optional[str] = Field(None, max_length=255, description="能力描述")
    sort_order: Optional[int] = Field(None, description="排序权重（升序）")
    status: Optional[int] = Field(None, description="状态: 1-启用, 0-停用")
