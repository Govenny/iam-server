"""
Verification test for dynamic sub-platform catalog:
1. Initial seeding of 4 default sub-platforms when empty
2. Non-staff cannot access /api/v1/admin/platforms
3. Admin can edit an initially seeded platform's platform_code (e.g., CAICT_DATA_ENG -> DATA_SPACE)
   with automatic migration of existing allowed_modules prefixes and no re-seeding of old code
4. Admin can create a 5th dynamic platform, assign it to a sub-account, verify platform_access_map
   and has_platform_access in /sync/user-perm-context & /auth/verify-token
5. Disabling a platform immediately revokes admission (has_platform_access=False)
6. Deleting a platform & checking /ui/admin/platforms route
"""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.api.v1.admin_ops as admin_mod
import app.api.v1.sub_account as sub_mod
import app.api.v1.workspace_perm as ws_mod
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.platform_catalog import ensure_default_platforms
from app.main import app
from app.models.role_binding import PermUserRoleWorkspace
from app.models.tenant import UcTenant
from app.models.user_profile import UcUserProfile
from app.models.workspace import PermTenantWorkspace


class MockRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, val):
        self.store[key] = val
        return True

    def delete(self, *keys):
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed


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


mock_redis = MockRedis()
admin_mod.get_redis_client = lambda: mock_redis
sub_mod.get_redis_client = lambda: mock_redis
ws_mod.get_redis_client = lambda: mock_redis
settings.PORTAL_SSO_BASE_URL = ""
settings.PORTAL_USERINFO_URL = ""

app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)


def setup_data():
    db = TestingSessionLocal()
    db.add_all([
        UcTenant(
            tenant_id="ten_adm",
            org_name="org_adm",
            tenant_code="code_adm",
            tenant_name="数智中台运营中心",
            tenant_type="ENTERPRISE",
            cert_level=2,
            cert_status=2,
        ),
        UcTenant(
            tenant_id="ten_ent_1",
            org_name="org_ent_1",
            tenant_code="code_ent_1",
            tenant_name="昆山测试企业",
            tenant_type="ENTERPRISE",
            cert_level=2,
            cert_status=2,
        ),
    ])
    db.add_all([
        PermTenantWorkspace(
            workspace_id="ws_adm",
            tenant_id="ten_adm",
            workspace_name="运营空间",
            is_default=1,
            k8s_namespace="ns-adm",
            status=1,
        ),
        PermTenantWorkspace(
            workspace_id="ws_ent_1",
            tenant_id="ten_ent_1",
            workspace_name="默认工作空间",
            is_default=1,
            k8s_namespace="ns-ent-1",
            status=1,
        ),
    ])
    db.add_all([
        UcUserProfile(
            user_id="usr_adm",
            portal_user_id="p_adm",
            casdoor_user_id="ops_admin",
            tenant_id="ten_adm",
            account_type="MASTER",
            tree_path="/usr_adm/",
            status=1,
        ),
        UcUserProfile(
            user_id="usr_sub_1",
            portal_user_id="p_sub_1",
            casdoor_user_id="dev_wang",
            tenant_id="ten_ent_1",
            account_type="SUB",
            parent_user_id="usr_ent_master",
            tree_path="/usr_ent_master/usr_sub_1/",
            depth_level=2,
            status=1,
        ),
    ])
    db.add_all([
        PermUserRoleWorkspace(
            tenant_id="ten_adm",
            user_id="usr_adm",
            workspace_id="ws_adm",
            role_code="PLATFORM_ADMIN",
            allowed_modules=["*"],
        ),
        PermUserRoleWorkspace(
            tenant_id="ten_ent_1",
            user_id="usr_sub_1",
            workspace_id="ws_ent_1",
            role_code="TENANT_DEVELOPER",
            allowed_modules=["platform:caict_data:module:*"],
        ),
    ])
    db.commit()
    db.close()


setup_data()

H_ADMIN = {"X-Portal-User-Id": "usr_adm", "X-Portal-Tenant-Id": "ten_adm"}
H_SUB = {"X-Portal-User-Id": "usr_sub_1", "X-Portal-Tenant-Id": "ten_ent_1"}


def run_tests():
    # 1. Public & Admin list returns 4 initial seeded platforms
    r_pub = client.get("/api/v1/perm/platforms")
    assert r_pub.status_code == 200, r_pub.text
    plats = r_pub.json()["data"]
    assert [p["platform_code"] for p in plats] == ["MODEL_ENGINE", "COMPUTE", "AGENT", "CAICT_DATA_ENG"]

    # Non-staff blocked from /admin/platforms
    assert client.get("/api/v1/admin/platforms", headers=H_SUB).status_code == 403
    r_adm = client.get("/api/v1/admin/platforms", headers=H_ADMIN)
    assert r_adm.status_code == 200
    assert len(r_adm.json()["data"]) == 4
    print("[PASS] 1. 初始化预置 4 个默认子平台，且非管理员访问管理口被 403 拦截")

    # 2. Edit an initially seeded platform's platform_code (CAICT_DATA_ENG -> DATA_SPACE)
    caict_row = next(p for p in plats if p["platform_code"] == "CAICT_DATA_ENG")
    r_upd = client.put(
        f"/api/v1/admin/platforms/{caict_row['id']}",
        headers=H_ADMIN,
        json={"platform_code": "DATA_SPACE", "platform_name": "可信数据空间"},
    )
    assert r_upd.status_code == 200, r_upd.text
    upd = r_upd.json()["data"]
    assert upd["platform_code"] == "DATA_SPACE"
    assert upd["module_prefix"] == "platform:data_space:"
    assert upd["default_scope"] == "platform:data_space:module:*"

    # Verify ensure_default_platforms does NOT re-insert CAICT_DATA_ENG after rename
    db = TestingSessionLocal()
    ensure_default_platforms(db)
    db.close()
    codes_after = [p["platform_code"] for p in client.get("/api/v1/perm/platforms").json()["data"]]
    assert "CAICT_DATA_ENG" not in codes_after and "DATA_SPACE" in codes_after

    # Verify existing user's allowed_modules migrated automatically and DATA_SPACE access works!
    r_ctx1 = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_1&target_platform=DATA_SPACE")
    assert r_ctx1.status_code == 200, r_ctx1.text
    d1 = r_ctx1.json()["data"]
    assert d1["has_platform_access"] is True
    assert d1["allowed_modules"] == ["platform:data_space:module:*"]
    assert d1["platform_access_map"] == {
        "MODEL_ENGINE": False,
        "COMPUTE": False,
        "AGENT": False,
        "DATA_SPACE": True,
    }
    print("[PASS] 2. 初始子平台支持在线修改 platform_code，存量用户白名单自动迁移且重启不回弹")

    # 3. Create 5th dynamic platform DATA_LABEL (without URL), check access denial before & grant after
    r_add = client.post(
        "/api/v1/admin/platforms",
        headers=H_ADMIN,
        json={"platform_code": "data_label", "platform_name": "数据标注平台", "sort_order": 50},
    )
    assert r_add.status_code == 200, r_add.text
    label_row = r_add.json()["data"]
    assert label_row["platform_code"] == "DATA_LABEL"
    assert label_row["default_scope"] == "platform:data_label:module:*"

    r_ctx_no = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_1&target_platform=DATA_LABEL")
    assert r_ctx_no.status_code == 200
    assert r_ctx_no.json()["data"]["has_platform_access"] is False
    assert r_ctx_no.json()["data"]["platform_access_map"]["DATA_LABEL"] is False

    # Grant DATA_LABEL to sub-account via workspace member assign API
    r_grant = client.post(
        "/api/v1/perm/workspace/ws_ent_1/members",
        headers=H_ADMIN,
        json={
            "user_id": "usr_sub_1",
            "role_code": "TENANT_DEVELOPER",
            "allowed_modules": ["platform:data_space:module:*", "platform:data_label:module:*"],
        },
    )
    assert r_grant.status_code == 200, r_grant.text

    r_ctx_yes = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_1&target_platform=DATA_LABEL")
    d_yes = r_ctx_yes.json()["data"]
    assert d_yes["has_platform_access"] is True
    assert d_yes["platform_access_map"]["DATA_LABEL"] is True

    # Also verify via POST /api/v1/auth/verify-token
    r_vt = client.post(
        "/api/v1/auth/verify-token",
        headers={"Authorization": f"Bearer {d_yes['perm_token']}"},
        json={"target_platform": "DATA_LABEL"},
    )
    assert r_vt.status_code == 200 and r_vt.json()["data"]["has_platform_access"] is True
    assert r_vt.json()["data"]["platform_access_map"]["DATA_LABEL"] is True
    print("[PASS] 3. 新增第 5 个动态子平台 DATA_LABEL 后，准入控制与 platform_access_map 即时生效")

    # 4. Global Users API editing TENANT_DEVELOPER allowed_modules + disabled platform preservation
    r_adm_u = client.put(
        "/api/v1/admin/users/usr_sub_1/status",
        headers=H_ADMIN,
        json={"role_code": "TENANT_DEVELOPER", "allowed_modules": ["platform:data_label:module:*"]},
    )
    assert r_adm_u.status_code == 200, r_adm_u.text
    adm_users = client.get("/api/v1/admin/users?keyword=dev_wang", headers=H_ADMIN).json()["data"]
    assert adm_users[0]["role_code"] == "TENANT_DEVELOPER"
    assert "platform:data_label:module:*" in adm_users[0]["allowed_modules"]

    # Disable DATA_LABEL -> legacy modules-and-roles also returns [], include_disabled returns status=0, default excludes
    r_dis = client.put(
        f"/api/v1/admin/platforms/{label_row['id']}",
        headers=H_ADMIN,
        json={"status": 0},
    )
    assert r_dis.status_code == 200
    r_ctx_dis = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_1&target_platform=DATA_LABEL")
    assert r_ctx_dis.json()["data"]["has_platform_access"] is False
    assert "DATA_LABEL" not in r_ctx_dis.json()["data"]["platform_access_map"]

    r_legacy_dis = client.get(
        "/api/v1/perm/user/modules-and-roles?platform_code=DATA_LABEL&workspace_id=ws_ent_1",
        headers=H_SUB,
    )
    assert r_legacy_dis.status_code == 200
    assert r_legacy_dis.json()["data"]["allowed_modules"] == []

    pub_default = [p["platform_code"] for p in client.get("/api/v1/perm/platforms").json()["data"]]
    pub_all = {p["platform_code"]: p["status"] for p in client.get("/api/v1/perm/platforms?include_disabled=true").json()["data"]}
    assert "DATA_LABEL" not in pub_default
    assert pub_all.get("DATA_LABEL") == 0

    # Edit usr_sub_1 modules while DATA_LABEL is disabled -> DATA_LABEL history preserved and restores on re-enable!
    r_adm_u2 = client.put(
        "/api/v1/admin/users/usr_sub_1/status",
        headers=H_ADMIN,
        json={"role_code": "TENANT_DEVELOPER", "allowed_modules": ["platform:model_engine:module:*"]},
    )
    assert r_adm_u2.status_code == 200
    assert client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_1&target_platform=DATA_LABEL").json()["data"]["has_platform_access"] is False

    client.put(f"/api/v1/admin/platforms/{label_row['id']}", headers=H_ADMIN, json={"status": 1})
    r_restored = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_1&target_platform=DATA_LABEL").json()["data"]
    assert r_restored["has_platform_access"] is True
    assert r_restored["platform_access_map"]["MODEL_ENGINE"] is True
    assert r_restored["platform_access_map"]["DATA_LABEL"] is True

    # Delete DATA_LABEL cleanly
    r_del = client.delete(f"/api/v1/admin/platforms/{label_row['id']}", headers=H_ADMIN)
    assert r_del.status_code == 200 and r_del.json()["data"]["deleted"] is True

    # Check UI routes and admin user module checklist elements
    r_ui = client.get("/ui/admin/platforms")
    assert r_ui.status_code == 200 and "tab-admin-platforms" in r_ui.text
    assert "admin-umodal-module-box" in r_ui.text and "admin-umodal-modules-panel" in r_ui.text
    print("[PASS] 4. 全域用户研发白名单、停用平台软保留及恢复与 UI 校验全部通过")

    print("\n>>> [ALL PASS] 动态子平台字典与门户准入控制测试 100% 通过！")


if __name__ == "__main__":
    run_tests()
