import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.casdoor_client import casdoor_client
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.portal_client import portal_client
from app.main import app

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
    orig_enabled = settings.PORTAL_SYNC_AUTH_ENABLED
    orig_secret = settings.PORTAL_SYNC_API_SECRET
    orig_sso_base = settings.PORTAL_SSO_BASE_URL
    orig_userinfo = settings.PORTAL_USERINFO_URL
    orig_casdoor_create = casdoor_client.create_user
    orig_list_comp = portal_client.list_auth_companies
    orig_list_user = portal_client.list_user_info

    # Avoid slow external network calls during unit tests
    casdoor_client.create_user = lambda *args, **kwargs: {"status": "ok", "msg": "mock"}
    settings.PORTAL_SSO_BASE_URL = ""
    settings.PORTAL_USERINFO_URL = ""
    settings.PORTAL_SYNC_API_SECRET = "test_sync_secret_2026"

    try:
        # =====================================================================
        # 1. 关闭开关模式 (PORTAL_SYNC_AUTH_ENABLED = False)
        #    不传放行；传对放行；传错返回 401
        # =====================================================================
        settings.PORTAL_SYNC_AUTH_ENABLED = False

        r_no_hdr = client.post(
            "/api/v1/sync/user",
            json={
                "portal_user_id": "p_auth_1",
                "username": "auth_user_1",
                "display_name": "鉴权测试主账号",
                "is_enterprise": True,
                "company_code": "CMP_AUTH_1",
                "company_name": "鉴权测试有限公司",
            },
        )
        assert r_no_hdr.status_code == 200, r_no_hdr.text

        r_ok_hdr = client.get(
            "/api/v1/sync/user-perm-context?portal_user_id=p_auth_1",
            headers={"X-Internal-Secret": "test_sync_secret_2026"},
        )
        assert r_ok_hdr.status_code == 200, r_ok_hdr.text

        r_ok_bearer = client.get(
            "/api/v1/sync/user-perm-context?portal_user_id=p_auth_1",
            headers={"Authorization": "Bearer test_sync_secret_2026"},
        )
        assert r_ok_bearer.status_code == 200, r_ok_bearer.text

        r_bad_hdr = client.get(
            "/api/v1/sync/user-perm-context?portal_user_id=p_auth_1",
            headers={"X-Internal-Secret": "wrong_secret"},
        )
        assert r_bad_hdr.status_code == 401, r_bad_hdr.text

        r_bad_bearer = client.post(
            "/api/v1/sync/user-perm-context",
            json={"portal_user_id": "p_auth_1"},
            headers={"Authorization": "Bearer wrong_secret"},
        )
        assert r_bad_bearer.status_code == 401, r_bad_bearer.text
        print("[PASS] 1. 开关关闭模式 (PORTAL_SYNC_AUTH_ENABLED=False): 不传/传对放行，传错拒绝(401)")

        # =====================================================================
        # 2. 开启开关模式 (PORTAL_SYNC_AUTH_ENABLED = True)
        #    不传/传空/传错均返回 401；传正确密钥全部 200
        # =====================================================================
        settings.PORTAL_SYNC_AUTH_ENABLED = True

        # 准备 mock 目录拉取
        settings.PORTAL_SSO_BASE_URL = "http://mock-portal.local"
        portal_client.list_auth_companies = lambda client_id=None: []
        portal_client.list_user_info = lambda client_id=None: []

        endpoints_calls = [
            (
                "POST /sync/user",
                lambda hdrs: client.post(
                    "/api/v1/sync/user",
                    json={
                        "portal_user_id": "p_auth_2",
                        "username": "auth_user_2",
                        "display_name": "测试主账号2",
                    },
                    headers=hdrs,
                ),
            ),
            (
                "POST /sync/enterprise-approved",
                lambda hdrs: client.post(
                    "/api/v1/sync/enterprise-approved",
                    json={
                        "portal_user_id": "p_auth_2",
                        "company_name": "测试升级企业有限公司",
                        "credit_code": "91320583MA27AUTH01",
                        "legal_person_name": "测试法人",
                    },
                    headers=hdrs,
                ),
            ),
            (
                "POST /sync/sub-account",
                lambda hdrs: client.post(
                    "/api/v1/sync/sub-account",
                    json={
                        "portal_user_id": "p_auth_sub_2",
                        "master_portal_user_id": "p_auth_2",
                        "username": "auth_sub_2",
                        "display_name": "测试子账号2",
                    },
                    headers=hdrs,
                ),
            ),
            (
                "POST /sync/pull-from-portal",
                lambda hdrs: client.post("/api/v1/sync/pull-from-portal", headers=hdrs),
            ),
            (
                "GET /sync/user-perm-context",
                lambda hdrs: client.get(
                    "/api/v1/sync/user-perm-context?portal_user_id=p_auth_1",
                    headers=hdrs,
                ),
            ),
            (
                "POST /sync/user-perm-context",
                lambda hdrs: client.post(
                    "/api/v1/sync/user-perm-context",
                    json={"portal_user_id": "p_auth_1"},
                    headers=hdrs,
                ),
            ),
        ]

        for name, call_fn in endpoints_calls:
            # 缺失 header -> 401
            r_miss = call_fn({})
            assert r_miss.status_code == 401, f"{name} missing header expected 401, got {r_miss.status_code}: {r_miss.text}"
            # 空值 header -> 401
            r_empty = call_fn({"X-Internal-Secret": ""})
            assert r_empty.status_code == 401, f"{name} empty header expected 401, got {r_empty.status_code}: {r_empty.text}"
            # 错误 header -> 401
            r_wrong = call_fn({"X-Internal-Secret": "wrong_secret"})
            assert r_wrong.status_code == 401, f"{name} wrong header expected 401, got {r_wrong.status_code}: {r_wrong.text}"
            # 正确 X-Internal-Secret -> 200
            r_pass = call_fn({"X-Internal-Secret": "test_sync_secret_2026"})
            assert r_pass.status_code == 200, f"{name} valid X-Internal-Secret expected 200, got {r_pass.status_code}: {r_pass.text}"

        # 验证 Bearer 方式在开启模式下同样有效
        r_bearer_on = client.get(
            "/api/v1/sync/user-perm-context?portal_user_id=p_auth_2",
            headers={"Authorization": "Bearer test_sync_secret_2026"},
        )
        assert r_bearer_on.status_code == 200, r_bearer_on.text
        print("[PASS] 2. 开关开启模式 (PORTAL_SYNC_AUTH_ENABLED=True): 全量 6 个 /sync/* 接口缺/空/错均 401，正确密钥全部 200")

        # =====================================================================
        # 3. 验证 iframe 会话换票接口不受门户后端共享密钥拦截
        # =====================================================================
        settings.PORTAL_SSO_BASE_URL = ""
        r_iframe = client.get("/api/v1/sso/exchange-iframe-session?portal_token=token_p_auth_1")
        assert r_iframe.status_code == 200, r_iframe.text
        print("[PASS] 3. iframe 换票接口 (/sso/exchange-iframe-session) 不受影响")

        print("\n>>> [ALL PASS] 门户同步与查权接口共享密钥鉴权及开关测试全部通过！")
    finally:
        settings.PORTAL_SYNC_AUTH_ENABLED = orig_enabled
        settings.PORTAL_SYNC_API_SECRET = orig_secret
        settings.PORTAL_SSO_BASE_URL = orig_sso_base
        settings.PORTAL_USERINFO_URL = orig_userinfo
        casdoor_client.create_user = orig_casdoor_create
        portal_client.list_auth_companies = orig_list_comp
        portal_client.list_user_info = orig_list_user


if __name__ == "__main__":
    run_tests()
