import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.portal_client import portal_client
from app.main import app
from app.models.tenant import UcTenant
from app.models.user_profile import UcUserProfile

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


def run_tests():
    orig_base = settings.PORTAL_SSO_BASE_URL
    orig_userinfo = settings.PORTAL_USERINFO_URL
    settings.PORTAL_SSO_BASE_URL = ""
    settings.PORTAL_USERINFO_URL = ""
    try:
        _run_test_cases()
    finally:
        settings.PORTAL_SSO_BASE_URL = orig_base
        settings.PORTAL_USERINFO_URL = orig_userinfo


def _run_test_cases():
    # =========================================================================
    # 用例 1: 老报文 100% 兼容（RESTful 平铺 & 中台 SYS_HEAD/SYS_BODY 大写报文）
    # =========================================================================
    r_p = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_old_per_1",
            "username": "old_per_1",
            "display_name": "老个人用户",
            "is_enterprise": False,
        },
    )
    assert r_p.status_code == 200, r_p.text
    d_p = r_p.json()["data"]
    assert d_p["tenant_id"] == "ten_p_old_per_1"
    assert d_p["tenant_type"] == "PERSONAL"
    assert d_p["account_type"] == "MASTER"
    assert d_p["role_code"] == "TENANT_ADMIN"
    assert d_p["is_new_user"] is True

    r_p_idemp = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_old_per_1",
            "username": "old_per_1",
            "display_name": "老个人用户",
        },
    )
    assert r_p_idemp.status_code == 200, r_p_idemp.text
    assert r_p_idemp.json()["data"]["is_new_user"] is False

    # 中台大写报文模式
    r_std = client.post(
        "/api/v1/sync/user",
        json={
            "SYS_HEAD": {
                "APP_ID": "APP_SZ_PILOT_001",
                "TIMESTAMP": "2026-12-03 09:30:00 100",
                "TRANS_ID": "20261203093000100000001",
                "TOKEN": "mock_tok",
            },
            "SYS_BODY": {
                "_SYNC_USER_REQ": {
                    "PORTAL_USER_ID": "p_old_ent_std",
                    "USERNAME": "old_ent_std",
                    "DISPLAY_NAME": "老企业标准主账号",
                    "IS_ENTERPRISE": True,
                    "COMPANY_NAME": "老企业标准有限公司",
                }
            },
        },
    )
    assert r_std.status_code == 200, r_std.text
    d_std = r_std.json()["data"]
    assert d_std["tenant_id"] == "ten_p_old_ent_std"
    assert d_std["tenant_type"] == "ENTERPRISE"
    assert d_std["account_type"] == "MASTER"
    assert d_std["role_code"] == "TENANT_ADMIN"
    print("[PASS] 1. 老报文 100% 向后兼容 (RESTful 平铺 & 中台 SYS_HEAD/SYS_BODY 大写报文)")

    # =========================================================================
    # 用例 2: 过渡期老企业租户 tenant_code 自愈回填，后续子账号无缝归入原租户
    # =========================================================================
    r_leg1 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_legacy",
            "username": "legacy_master",
            "display_name": "存量老主账号",
            "is_enterprise": True,
            "company_name": "存量过渡制造有限公司",
        },
    )
    assert r_leg1.status_code == 200, r_leg1.text
    assert r_leg1.json()["data"]["tenant_id"] == "ten_p_legacy"

    # 主账号携带 company_code 再次登录，回填旧租户 tenant_code 为 CMP_LEG
    r_leg2 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_legacy",
            "username": "legacy_master",
            "display_name": "存量老主账号",
            "is_enterprise": True,
            "company_code": "CMP_LEG",
            "company_name": "存量过渡制造有限公司",
        },
    )
    assert r_leg2.status_code == 200, r_leg2.text
    assert r_leg2.json()["data"]["tenant_id"] == "ten_p_legacy"
    assert r_leg2.json()["data"]["is_new_user"] is False

    # 同企业子账号携带 company_code="CMP_LEG" 登录，应直接归入原 ten_p_legacy
    r_leg_sub = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_legacy_sub_1",
            "username": "legacy_sub_1",
            "display_name": "存量过渡子账号",
            "company_code": "CMP_LEG",
            "account_type": "SUB",
        },
    )
    assert r_leg_sub.status_code == 200, r_leg_sub.text
    d_leg_sub = r_leg_sub.json()["data"]
    assert d_leg_sub["tenant_id"] == "ten_p_legacy"
    assert d_leg_sub["account_type"] == "SUB"
    assert d_leg_sub["role_code"] == "TENANT_VIEWER"

    with TestingSessionLocal() as db:
        leg_tenants = db.query(UcTenant).filter(UcTenant.tenant_code == "CMP_LEG").all()
        assert len(leg_tenants) == 1
        assert leg_tenants[0].tenant_id == "ten_p_legacy"
        leg_sub_prof = db.query(UcUserProfile).filter_by(portal_user_id="p_legacy_sub_1").first()
        assert leg_sub_prof.parent_user_id == "usr_p_legacy"
        assert leg_sub_prof.tree_path == f"/usr_p_legacy/{leg_sub_prof.user_id}/"
    print("[PASS] 2. 过渡期老企业租户 tenant_code 自愈回填与子账号归并成功")

    # =========================================================================
    # 用例 3: 核心 - 子账号先于主账号通过 /sync/user 登录，主账号后到自动回挂子树
    # =========================================================================
    # 子账号 A 先登录（不传 role_code、不传 master_portal_user_id）
    r_sub_a = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_sub_a",
            "username": "sub_a_user",
            "display_name": "先登录子账号A",
            "company_code": "CMP_001",
            "company_name": "一号先锋科技有限公司",
            "account_type": "SUB",
        },
    )
    assert r_sub_a.status_code == 200, r_sub_a.text
    d_sub_a = r_sub_a.json()["data"]
    assert d_sub_a["tenant_id"] == "ten_ent_CMP_001"
    assert d_sub_a["tenant_type"] == "ENTERPRISE"
    assert d_sub_a["account_type"] == "SUB"
    assert d_sub_a["role_code"] == "TENANT_VIEWER"
    assert d_sub_a["is_new_user"] is True

    # 幂等重入
    r_sub_a2 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_sub_a",
            "username": "sub_a_user",
            "display_name": "先登录子账号A",
            "company_code": "CMP_001",
            "account_type": "SUB",
        },
    )
    assert r_sub_a2.status_code == 200, r_sub_a2.text
    assert r_sub_a2.json()["data"]["is_new_user"] is False
    assert r_sub_a2.json()["data"]["role_code"] == "TENANT_VIEWER"

    with TestingSessionLocal() as db:
        prof_a = db.query(UcUserProfile).filter_by(portal_user_id="p_sub_a").first()
        assert prof_a.parent_user_id == ""
        assert prof_a.depth_level == 2

    # 子账号 B 登录（传 master_portal_user_id 和 TENANT_DEVELOPER）
    r_sub_b = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_sub_b",
            "username": "sub_b_user",
            "display_name": "先登录子账号B",
            "company_code": "CMP_001",
            "account_type": "SUB",
            "master_portal_user_id": "p_m1",
            "role_code": "TENANT_DEVELOPER",
        },
    )
    assert r_sub_b.status_code == 200, r_sub_b.text
    d_sub_b = r_sub_b.json()["data"]
    assert d_sub_b["tenant_id"] == "ten_ent_CMP_001"
    assert d_sub_b["role_code"] == "TENANT_DEVELOPER"

    with TestingSessionLocal() as db:
        prof_b = db.query(UcUserProfile).filter_by(portal_user_id="p_sub_b").first()
        assert prof_b.parent_user_id == "usr_p_m1"

    # 主账号 p_m1 后到登录
    r_m1 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_m1",
            "username": "master_m1",
            "display_name": "一号企业主账号",
            "is_enterprise": True,
            "company_code": "CMP_001",
            "company_name": "一号先锋科技有限公司",
            "account_type": "MASTER",
        },
    )
    assert r_m1.status_code == 200, r_m1.text
    d_m1 = r_m1.json()["data"]
    assert d_m1["tenant_id"] == "ten_ent_CMP_001"
    assert d_m1["default_workspace_id"] == d_sub_a["default_workspace_id"]
    assert d_m1["account_type"] == "MASTER"
    assert d_m1["role_code"] == "TENANT_ADMIN"

    with TestingSessionLocal() as db:
        cmp1_tenants = db.query(UcTenant).filter(UcTenant.tenant_code == "CMP_001").all()
        assert len(cmp1_tenants) == 1
        prof_a_after = db.query(UcUserProfile).filter_by(portal_user_id="p_sub_a").first()
        assert prof_a_after.parent_user_id == "usr_p_m1"
        assert prof_a_after.tree_path == f"/usr_p_m1/{prof_a_after.user_id}/"
        assert prof_a_after.depth_level == 2

    # 主账号通过 iframe session 拿 token 查询组织树 & 验证子账号权限上下文
    r_sso_m1 = client.get("/api/v1/sso/exchange-iframe-session?portal_token=p_m1")
    assert r_sso_m1.status_code == 200, r_sso_m1.text
    tok_m1 = r_sso_m1.json()["data"]["token"]

    r_tree = client.get(
        "/api/v1/uc/sub-account/tree",
        headers={"Authorization": f"Bearer {tok_m1}"},
    )
    assert r_tree.status_code == 200, r_tree.text
    tree_uids = {item["user_id"] for item in r_tree.json()["data"]}
    assert "usr_p_m1" in tree_uids
    assert d_sub_a["user_id"] in tree_uids
    assert d_sub_b["user_id"] in tree_uids

    r_ctx_a = client.get("/api/v1/sync/user-perm-context?portal_user_id=p_sub_a")
    assert r_ctx_a.status_code == 200, r_ctx_a.text
    d_ctx_a = r_ctx_a.json()["data"]
    assert d_ctx_a["master_user_id"] == "usr_p_m1"
    assert d_ctx_a["role_code"] == "TENANT_VIEWER"
    assert d_ctx_a["account_type"] == "SUB"
    print("[PASS] 3. 子账号先登录建企业壳、主账号后到自动回挂子树与默认 TENANT_VIEWER 验证通过")

    # =========================================================================
    # 用例 4: /sync/sub-account 在主账号未同步时凭 company_code 挂载 + 默认 TENANT_VIEWER
    # =========================================================================
    r_sa = client.post(
        "/api/v1/sync/sub-account",
        json={
            "portal_user_id": "p_sub_c2",
            "company_code": "CMP_002",
            "company_name": "二号企业",
            "username": "sub_c2",
            "display_name": "二号子账号",
        },
    )
    assert r_sa.status_code == 200, r_sa.text
    d_sa = r_sa.json()["data"]
    assert d_sa["tenant_id"] == "ten_ent_CMP_002"
    assert d_sa["role_code"] == "TENANT_VIEWER"
    assert d_sa["parent_user_id"] == ""

    r_m2 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_m2",
            "username": "master_m2",
            "display_name": "二号主账号",
            "is_enterprise": True,
            "company_id": "CMP_002",
            "company_name": "二号企业",
        },
    )
    assert r_m2.status_code == 200, r_m2.text
    assert r_m2.json()["data"]["tenant_id"] == "ten_ent_CMP_002"

    with TestingSessionLocal() as db:
        prof_c2 = db.query(UcUserProfile).filter_by(portal_user_id="p_sub_c2").first()
        assert prof_c2.parent_user_id == "usr_p_m2"
        assert prof_c2.tree_path == f"/usr_p_m2/{prof_c2.user_id}/"
    print("[PASS] 4. /sync/sub-account 乱序凭 company_code 建企业壳 + 默认 TENANT_VIEWER + 主账号回挂通过")

    # =========================================================================
    # 用例 5: /sync/pull-from-portal 企业与同企业主子用户归并
    # =========================================================================
    orig_base = settings.PORTAL_SSO_BASE_URL
    orig_list_comp = portal_client.list_auth_companies
    orig_list_user = portal_client.list_user_info
    settings.PORTAL_SSO_BASE_URL = "http://mock-portal.local"
    try:
        portal_client.list_auth_companies = lambda client_id=None: [
            {"companyCode": "CMP_PULL_1", "companyName": "目录归并企业"}
        ]
        # 故意把 SUB 排在 MASTER 前面，验证排序与同租户归并
        portal_client.list_user_info = lambda client_id=None: [
            {
                "userId": "p_pull_sub",
                "userName": "pull_sub_1",
                "name": "拉取子账号",
                "companyCode": "CMP_PULL_1",
                "companyName": "目录归并企业",
                "accountType": "SUB",
                "masterPortalUserId": "p_pull_master",
            },
            {
                "userId": "p_pull_master",
                "userName": "pull_master_1",
                "name": "拉取主账号",
                "companyCode": "CMP_PULL_1",
                "companyName": "目录归并企业",
                "accountType": "MASTER",
            },
        ]
        r_pull = client.post("/api/v1/sync/pull-from-portal")
        assert r_pull.status_code == 200, r_pull.text
        d_pull = r_pull.json()["data"]
        assert d_pull["new_companies_synced"] == 1
        assert d_pull["new_users_synced"] == 2

        with TestingSessionLocal() as db:
            pm = db.query(UcUserProfile).filter_by(portal_user_id="p_pull_master").first()
            ps = db.query(UcUserProfile).filter_by(portal_user_id="p_pull_sub").first()
            assert pm.tenant_id == "ten_ent_CMP_PULL_1"
            assert ps.tenant_id == "ten_ent_CMP_PULL_1"
            assert ps.account_type == "SUB"
            assert ps.parent_user_id == pm.user_id
    finally:
        settings.PORTAL_SSO_BASE_URL = orig_base
        portal_client.list_auth_companies = orig_list_comp
        portal_client.list_user_info = orig_list_user
    print("[PASS] 5. /sync/pull-from-portal 企业与主子账号同租户归并通过")

    # =========================================================================
    # 用例 6: 参数校验
    # =========================================================================
    r_bad_type = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_bad_1",
            "username": "bad_1",
            "display_name": "BadType",
            "account_type": "UNKNOWN",
        },
    )
    assert r_bad_type.status_code == 400

    r_bad_role = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_bad_2",
            "username": "bad_2",
            "display_name": "BadRole",
            "role_code": "INVALID_ROLE",
        },
    )
    assert r_bad_role.status_code == 400

    r_bad_sub = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_bad_3",
            "username": "bad_3",
            "display_name": "NoCompanySub",
            "account_type": "SUB",
        },
    )
    assert r_bad_sub.status_code == 400

    r_bad_sa = client.post(
        "/api/v1/sync/sub-account",
        json={
            "portal_user_id": "p_bad_4",
            "username": "bad_4",
            "display_name": "NoRefSub",
        },
    )
    assert r_bad_sa.status_code == 400
    print("[PASS] 6. 参数校验 (非法 account_type / role_code / 缺失企业标识) 均返回 400")

    print("\n>>> [ALL PASS] 门户乱序同步、企业锚定、自动归树与默认角色验证全部通过！")


if __name__ == "__main__":
    run_tests()
