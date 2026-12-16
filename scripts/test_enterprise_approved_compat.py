import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.main import app
from app.models import (
    PermUserRoleWorkspace,
    UcTenant,
    UcTenantEnterpriseExt,
)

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
    orig_auth = settings.PORTAL_SYNC_AUTH_ENABLED
    settings.PORTAL_SSO_BASE_URL = ""
    settings.PORTAL_USERINFO_URL = ""
    settings.PORTAL_SYNC_AUTH_ENABLED = False
    try:
        _run_test_cases()
    finally:
        settings.PORTAL_SSO_BASE_URL = orig_base
        settings.PORTAL_USERINFO_URL = orig_userinfo
        settings.PORTAL_SYNC_AUTH_ENABLED = orig_auth


def _run_test_cases():
    print("=" * 64)
    print("开始运行 /api/v1/sync/enterprise-approved 企业字段兼容与落库测试")
    print("=" * 64)

    # 用例 1：旧版 4 字段 snake_case 向前兼容
    print("\n[用例 1] 旧版 4 字段 snake_case 调用向前兼容...")
    r_sync1 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_legacy_1",
            "username": "legacy_user_1",
            "display_name": "李雷",
            "phone": "13800000001",
        },
    )
    assert r_sync1.status_code == 200, r_sync1.text

    r_app1 = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portal_user_id": "p_legacy_1",
            "company_name": "旧版兼容科技有限公司",
            "credit_code": "91320583MA27LEGACY",
            "legal_person_name": "李雷",
        },
    )
    assert r_app1.status_code == 200, r_app1.text
    d1 = r_app1.json()["data"]
    assert d1["tenant_type"] == "ENTERPRISE"
    assert d1["tenant_name"] == "旧版兼容科技有限公司"
    assert d1["cert_level"] == 2
    assert d1["cert_status"] == 2
    assert d1["credit_code"] == "91320583MA27LEGACY"
    assert d1["has_enterprise_ext"] is True
    assert "role_code" not in d1
    print("  [PASS] 旧版 4 字段调用通过")

    # 用例 2：完整企业资质报文 + 多余非企业字段（clientId/roleId/roleName/userName）静默忽略 + 不覆盖内部角色
    print("\n[用例 2] 企业资质落库 + 多余非企业/角色字段静默忽略...")
    r_sync2 = client.post(
        "/api/v1/sync/user",
        json={
            "portal_user_id": "p_trusted_2",
            "username": "zhangsan",
            "display_name": "张三",
            "phone": "13800000000",
            "email": "zhangsan@example.com",
        },
    )
    assert r_sync2.status_code == 200, r_sync2.text

    trusted_payload = {
        # 多余的非企业字段：应被 extra="ignore" 静默忽略，不落扩展表、不覆盖角色
        "clientId": "YHQXZX-202611271520",
        "userName": "zhangsan",
        "roleId": "PORTAL_ROLE_001",
        "roleName": "管理员",
        # 核心与企业资质字段（含与个人账号不同的企业联系手机号/邮箱）
        "portalUserId": "p_trusted_2",
        "phone": "13800009999",
        "email": "ent@example.com",
        "type": "法人",
        "institutionType": "企业",
        "organizationName": "示例科技有限公司",
        "unifiedCode": "91320000MA1XXXXX1X",
        "registeredAddress": "江苏省苏州市某某路 1 号",
        "businessAddress": "江苏省苏州市某某路 2 号",
        "fixedTelephoneOrFax": "0512-12345678",
        "industry": 1,
        "businessScope": "软件开发；人工智能基础软件开发",
        "businessTermStart": "2020-01-01",
        "businessTermEnd": "2050-01-01",
        "isPermanent": "否",
        "registeredTime": "2020-01-01",
        "registeredCapital": "1000万",
        "institutionDescription": "机构简介内容",
        "corporationName": "张三",
        "corporationIdType": "0",
        "corporationIdNumber": "320500199001011234",
        "isAuthorization": "是",
        "businessLicense": "license_file_001",
        "idPhoto": "idphoto_file_001",
    }
    r_app2 = client.post("/api/v1/sync/enterprise-approved", json=trusted_payload)
    assert r_app2.status_code == 200, r_app2.text
    d2 = r_app2.json()["data"]
    assert d2["tenant_name"] == "示例科技有限公司"
    assert d2["credit_code"] == "91320000MA1XXXXX1X"

    with TestingSessionLocal() as db:
        t2 = db.query(UcTenant).filter_by(tenant_id=d2["tenant_id"]).first()
        assert t2 is not None
        assert t2.trusted_data_synced == 0, "仅落库不外推，trusted_data_synced 应保持 0"
        assert t2.credit_code == "91320000MA1XXXXX1X"
        assert t2.legal_person_name == "张三"

        ext2 = db.query(UcTenantEnterpriseExt).filter_by(tenant_id=d2["tenant_id"]).first()
        assert ext2 is not None
        assert ext2.subject_type == "法人"
        assert ext2.institution_type == "企业"
        assert ext2.organization_name == "示例科技有限公司"
        assert ext2.unified_code == "91320000MA1XXXXX1X"
        assert ext2.registered_address == "江苏省苏州市某某路 1 号"
        assert ext2.business_address == "江苏省苏州市某某路 2 号"
        assert ext2.fixed_telephone_or_fax == "0512-12345678"
        assert ext2.industry == 1
        assert ext2.business_scope == "软件开发；人工智能基础软件开发"
        assert ext2.business_term_start == "2020-01-01"
        assert ext2.business_term_end == "2050-01-01"
        assert ext2.is_permanent == 0
        assert ext2.registered_time == "2020-01-01"
        assert ext2.registered_capital == "1000万"
        assert ext2.institution_description == "机构简介内容"
        assert ext2.corporation_name == "张三"
        assert ext2.corporation_id_type == "0"
        assert ext2.corporation_id_number == "320500199001011234"
        assert ext2.is_authorization == 1
        assert ext2.phone == "13800009999"
        assert ext2.email == "ent@example.com"
        assert ext2.business_license == "license_file_001"
        assert ext2.id_photo == "idphoto_file_001"

        binding = db.query(PermUserRoleWorkspace).filter_by(tenant_id=d2["tenant_id"]).first()
        assert binding is not None
        assert binding.role_code == "TENANT_ADMIN", "角色必须沿用用户中心标准角色，不得被门户 roleName 覆盖"
    print("  [PASS] 企业字段落库、多余字段忽略与角色解耦校验通过")

    # 用例 3：别名与容错格式、以及非法格式拦截
    print("\n[用例 3] 可信文档别名/拼写容错/多态值校验...")
    r_app3 = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_trusted_2",
            "enterprise": "别名兼容研究院",
            "unifiedCreditCode": "91320000MA1ALIAS02",
            "instiutionType": "事业单位",
            "telephone": "0512-87654321",
            "registerTime": "2021-05-01 10:30:00",
            "businessTermStart": "2021-05-01 00:00:00",
            "businessTermEnd": "长期",
            "isPermanent": "长期",
            "name": "王五",
            "idType": 2,
            "idNumber": "E12345678",
            "isAuthorization": 0,
            "industry": "12",
        },
    )
    assert r_app3.status_code == 200, r_app3.text
    with TestingSessionLocal() as db:
        ext3 = db.query(UcTenantEnterpriseExt).filter_by(tenant_id=d2["tenant_id"]).first()
        assert ext3.institution_type == "事业单位"
        assert ext3.fixed_telephone_or_fax == "0512-87654321"
        assert ext3.registered_time == "2021-05-01 10:30:00"
        assert ext3.business_term_end == "长期"
        assert ext3.is_permanent == 1
        assert ext3.corporation_name == "王五"
        assert ext3.corporation_id_type == "2"
        assert ext3.corporation_id_number == "E12345678"
        assert ext3.is_authorization == 0
        assert ext3.industry == 12

    assert client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_trusted_2",
            "organizationName": "A",
            "unifiedCode": "91320000MA1XXXXX1X",
            "industry": "not_int",
        },
    ).status_code == 422
    assert client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_trusted_2",
            "organizationName": "A",
            "unifiedCode": "91320000MA1XXXXX1X",
            "corporationIdType": "9",
        },
    ).status_code == 422
    assert client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_trusted_2",
            "organizationName": "A",
            "unifiedCode": "91320000MA1XXXXX1X",
            "registeredTime": "2020/01/01",
        },
    ).status_code == 422
    print("  [PASS] 拼写容错/多态值与 422 参数校验通过")

    # 用例 4：unifiedCode 与 companyCode 严格分离 + 超 18 位证号保护
    print("\n[用例 4] unifiedCode 与 companyCode 严格隔离及超 18 位证号保护...")
    r_only_cmp = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_legacy_1",
            "organizationName": "隔离测试企业",
            "companyCode": "CMP_ONLY_999",
        },
    )
    assert r_only_cmp.status_code == 422, f"仅传 companyCode 未传 unifiedCode 应拦截: {r_only_cmp.text}"

    long_unified = "ORG_SPECIAL_123456789012"
    r_both = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_legacy_1",
            "organizationName": "分离验证企业",
            "unifiedCode": long_unified,
            "companyCode": "CMP_CODE_888",
        },
    )
    assert r_both.status_code == 200, r_both.text
    d4 = r_both.json()["data"]
    assert d4["credit_code"] == long_unified
    with TestingSessionLocal() as db:
        t4 = db.query(UcTenant).filter_by(tenant_id=d4["tenant_id"]).first()
        ext4 = db.query(UcTenantEnterpriseExt).filter_by(tenant_id=d4["tenant_id"]).first()
        assert t4.credit_code == long_unified[:18]
        assert ext4.unified_code == long_unified
        assert ext4.company_code == "CMP_CODE_888"
    print("  [PASS] unifiedCode 与 companyCode 严格分离且超长保护正常")

    # 用例 5：大 Base64 附件落库与后续精简回调不覆盖扩展字段
    print("\n[用例 5] 大 Base64 (>100KB) 落库及增量更新保护...")
    big_license = "data:image/png;base64," + ("A" * 120_000)
    big_photo = "data:image/jpeg;base64," + ("B" * 110_000)
    r_big = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_legacy_1",
            "organizationName": "附件企业",
            "unifiedCode": "91320583MA27LEGACY",
            "registeredAddress": "昆山高新区测试路 88 号",
            "businessScope": "精密制造",
            "isPermanent": True,
            "isAuthorization": True,
            "businessLicense": big_license,
            "idPhoto": big_photo,
        },
    )
    assert r_big.status_code == 200, r_big.text

    r_thin = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portal_user_id": "p_legacy_1",
            "company_name": "附件企业（更名后）",
            "credit_code": "91320583MA27LEGACY",
            "legal_person_name": "赵六",
        },
    )
    assert r_thin.status_code == 200, r_thin.text
    with TestingSessionLocal() as db:
        ext5 = db.query(UcTenantEnterpriseExt).filter_by(tenant_id=d4["tenant_id"]).first()
        assert ext5.organization_name == "附件企业（更名后）"
        assert ext5.corporation_name == "赵六"
        assert ext5.registered_address == "昆山高新区测试路 88 号"
        assert ext5.business_scope == "精密制造"
        assert ext5.is_permanent == 1
        assert ext5.is_authorization == 1
        assert ext5.business_license == big_license
        assert ext5.id_photo == big_photo
    print("  [PASS] 大 Base64 落库回读完整，增量更新不覆盖历史扩展字段")

    # 用例 6：未同步用户必须返回 404（即使用户传了多余 userName 也保持用户/企业接口解耦）
    print("\n[用例 6] 未先同步用户返回 404 校验...")
    r_missing_404 = client.post(
        "/api/v1/sync/enterprise-approved",
        json={
            "portalUserId": "p_nonexistent_user",
            "userName": "should_be_ignored",
            "organizationName": "未建档企业",
            "unifiedCode": "91320000MA1NOUSER1",
        },
    )
    assert r_missing_404.status_code == 404, r_missing_404.text
    print("  [PASS] 未同步用户返回 404 校验通过")

    print("\n[SUCCESS] 所有 /api/v1/sync/enterprise-approved 兼容性测试全部通过！")


if __name__ == "__main__":
    run_tests()
