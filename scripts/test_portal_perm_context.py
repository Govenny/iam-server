"""
Verification test for Option 4: GET/POST /api/v1/sync/user-perm-context
used by the Portal during existing Ticket verification.
"""
import sys
import os

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.models.tenant import UcTenant
from app.models.user_profile import UcUserProfile
from app.models.workspace import PermTenantWorkspace
from app.models.role_binding import PermUserRoleWorkspace

engine = create_engine(
    "sqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base.metadata.create_all(bind=engine)

def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()

app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)

def setup_data():
    db = TestingSessionLocal()
    t = UcTenant(
        tenant_id="ten_p_9001",
        org_name="org_9001",
        tenant_code="code_9001",
        tenant_name="昆山数智制造科技有限公司",
        tenant_type="ENTERPRISE",
        cert_level=2,
        cert_status=2,
    )
    db.add(t)

    ws_def = PermTenantWorkspace(
        workspace_id="ws_default_p_9001",
        tenant_id="ten_p_9001",
        workspace_name="默认工作空间",
        is_default=1,
        k8s_namespace="ns-default-9001",
        status=1,
    )
    ws_prj = PermTenantWorkspace(
        workspace_id="ws_prj_vision",
        tenant_id="ten_p_9001",
        workspace_name="视觉大模型项目空间",
        is_default=0,
        k8s_namespace="ns-prj-vision",
        status=1,
    )
    db.add_all([ws_def, ws_prj])

    master = UcUserProfile(
        user_id="usr_p_9001",
        portal_user_id="p_9001",
        casdoor_user_id="zhangsan_ceo",
        tenant_id="ten_p_9001",
        account_type="MASTER",
        tree_path="/usr_p_9001/",
        status=1,
    )
    sub = UcUserProfile(
        user_id="usr_sub_p_sub_01",
        portal_user_id="p_sub_01",
        casdoor_user_id="dev_lisi",
        tenant_id="ten_p_9001",
        account_type="SUB",
        parent_user_id="usr_p_9001",
        tree_path="/usr_p_9001/usr_sub_p_sub_01/",
        depth_level=2,
        status=1,
    )
    db.add_all([master, sub])

    # Sub-account is TENANT_DEVELOPER in default ws (MODEL_ENGINE + COMPUTE), TENANT_VIEWER in ws_prj_vision
    b1 = PermUserRoleWorkspace(
        tenant_id="ten_p_9001",
        user_id="usr_sub_p_sub_01",
        workspace_id="ws_default_p_9001",
        role_code="TENANT_DEVELOPER",
        allowed_modules=["platform:model_engine:module:*", "platform:compute:module:k8s"],
    )
    b2 = PermUserRoleWorkspace(
        tenant_id="ten_p_9001",
        user_id="usr_sub_p_sub_01",
        workspace_id="ws_prj_vision",
        role_code="TENANT_VIEWER",
        allowed_modules=["*"],
    )
    db.add_all([b1, b2])
    db.commit()
    db.close()

setup_data()

def run_tests():
    # 1. GET without workspace_id & target_platform -> returns active default workspace + slim fields
    r1 = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_01")
    assert r1.status_code == 200, r1.text
    d1 = r1.json()["data"]
    assert d1["user_id"] == "usr_sub_p_sub_01"
    assert d1["master_user_id"] == "usr_p_9001"
    assert d1["active_workspace_id"] == "ws_default_p_9001"
    assert d1["active_workspace_name"] == "默认工作空间"
    assert d1["role_code"] == "TENANT_DEVELOPER"
    assert d1["has_platform_access"] is True
    assert len(d1["allowed_modules"]) == 2
    for removed_key in (
        "authorized_workspaces",
        "roles",
        "gateway_headers",
        "k8s_namespace",
        "perm_token_expires_in",
        "portal_user_id",
    ):
        assert removed_key not in d1, f"Unexpected redundant field {removed_key} in user-perm-context"
    print("[PASS] 1. GET 默认空间及精简平铺权限上下文查询通过")

    # 2. GET with target_platform=MODEL_ENGINE -> filters allowed_modules to model_engine only
    r2 = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_01&target_platform=MODEL_ENGINE")
    assert r2.status_code == 200, r2.text
    d2 = r2.json()["data"]
    assert d2["allowed_modules"] == ["platform:model_engine:module:*"]
    assert d2["has_platform_access"] is True
    print("[PASS] 2. 按目标平台 MODEL_ENGINE 过滤模块白名单成功")

    # 3. GET with target_platform=AGENT (unauthorized platform) -> empty modules & has_platform_access=False
    r3 = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_01&target_platform=AGENT")
    assert r3.status_code == 200, r3.text
    d3 = r3.json()["data"]
    assert d3["allowed_modules"] == []
    assert d3["has_platform_access"] is False
    print("[PASS] 3. 未授权平台 AGENT 自动识别 has_platform_access=False")

    # 4. POST with specific workspace_id=ws_prj_vision -> role switches to TENANT_VIEWER
    r4 = client.post(
        "/api/v1/sync/user-perm-context",
        json={"portal_user_id": "p_sub_01", "workspace_id": "ws_prj_vision"},
    )
    assert r4.status_code == 200, r4.text
    d4 = r4.json()["data"]
    assert d4["active_workspace_id"] == "ws_prj_vision"
    assert d4["active_workspace_name"] == "视觉大模型项目空间"
    assert d4["role_code"] == "TENANT_VIEWER"
    print("[PASS] 4. POST 指定工作空间切换角色及空间名称返回成功")

    # 5. Unauthorized workspace_id -> 403
    r5 = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_01&workspace_id=ws_other_secret")
    assert r5.status_code == 403
    print("[PASS] 5. 未授权工作空间正确拦截 (HTTP 403)")

    # 6. perm_token emitted and verifiable via POST /api/v1/auth/verify-token (JSON body + target_platform)
    perm_token = d1.get("perm_token")
    assert perm_token
    r6 = client.post(
        "/api/v1/auth/verify-token",
        json={"perm_token": perm_token, "target_platform": "MODEL_ENGINE"},
    )
    assert r6.status_code == 200, r6.text
    d6 = r6.json()["data"]
    assert d6["valid"] is True
    assert d6["caller_platform"] == "MODEL_ENGINE"
    assert d6["tenant_id"] == "ten_p_9001"
    assert d6["active_workspace_id"] == "ws_default_p_9001"
    assert d6["has_platform_access"] is True
    assert d6["allowed_modules"] == ["platform:model_engine:module:*"]
    for removed_key in (
        "authorized_workspaces",
        "roles",
        "gateway_headers",
        "k8s_namespace",
        "portal_user_id",
    ):
        assert removed_key not in d6, f"Unexpected redundant field {removed_key} in verify-token"
    print("[PASS] 6. user-perm-context 签发 perm_token 且 POST /auth/verify-token 精简核验通过")

    # 7. Bearer header mode + unauthorized target_platform + enforce_access=True -> 403
    r7 = client.post(
        "/api/v1/auth/verify-token?target_platform=CAICT_DATA_ENG",
        headers={"Authorization": f"Bearer {perm_token}"},
    )
    assert r7.status_code == 200, r7.text
    assert r7.json()["data"]["has_platform_access"] is False
    r7b = client.post(
        "/api/v1/auth/verify-token",
        headers={"Authorization": f"Bearer {perm_token}"},
        json={"target_platform": "CAICT_DATA_ENG", "enforce_access": True},
    )
    assert r7b.status_code == 403
    print("[PASS] 7. Authorization Bearer 传参及 enforce_access 平台准入拦截 (HTTP 403) 通过")

    # 8. Invalid / missing perm_token -> 401
    assert client.post("/api/v1/auth/verify-token").status_code == 401
    assert client.post("/api/v1/auth/verify-token", json={"perm_token": "forged.bad.token"}).status_code == 401
    print("[PASS] 8. 缺失或伪造 perm_token 正确拦截 (HTTP 401)")

    # 9. Frozen account rejected immediately even with valid perm_token -> 403
    db = TestingSessionLocal()
    sub_row = db.query(UcUserProfile).filter_by(user_id="usr_sub_p_sub_01").first()
    sub_row.status = 2
    db.commit()
    db.close()

    r9 = client.post(
        "/api/v1/auth/verify-token",
        headers={"Authorization": f"Bearer {perm_token}"},
    )
    assert r9.status_code == 403
    print("[PASS] 9. 账号冻结后旧 perm_token 实时核验拦截 (HTTP 403) 通过")

    print("\n>>> [ALL PASS] 门户核销聚合上下文与跨平台 perm_token 核验全部通过！")

if __name__ == "__main__":
    run_tests()
