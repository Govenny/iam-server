from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, DateTime, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class UcTenantEnterpriseExt(Base):
    """企业实名与可信流通资质扩展表（1:1 关联 uc_tenant）"""

    __tablename__ = "uc_tenant_enterprise_ext"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, comment="关联 uc_tenant.tenant_id")
    company_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True, comment="门户企业编码（与统一社会信用代码严格区分）")
    subject_type: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="申报主体类型，如法人")
    institution_type: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, comment="机构类型")
    organization_name: Mapped[str] = mapped_column(String(255), nullable=False, comment="单位名称")
    unified_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True, comment="统一社会信用代码（完整原值）")
    registered_address: Mapped[Optional[str]] = mapped_column(String(512), nullable=True, comment="注册地址")
    business_address: Mapped[Optional[str]] = mapped_column(String(512), nullable=True, comment="经营地址")
    fixed_telephone_or_fax: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, comment="固定电话或传真")
    industry: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, comment="所属行业整数编码")
    business_scope: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="经营范围")
    business_term_start: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="经营期限开始")
    business_term_end: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="经营期限结束")
    is_permanent: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True, comment="经营期限是否长期: 1-是/长期, 0-否")
    registered_time: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="注册时间")
    registered_capital: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, comment="注册资本")
    institution_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="机构简介")
    corporation_name: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, comment="法人姓名")
    corporation_id_type: Mapped[Optional[str]] = mapped_column(String(16), nullable=True, comment="法人证件类型: 0-身份证, 1-港澳台, 2-护照")
    corporation_id_number: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, comment="法人证件号")
    is_authorization: Mapped[Optional[int]] = mapped_column(SmallInteger, nullable=True, comment="是否授权管理账号: 1-是, 0-否")
    phone: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, comment="企业联系手机号（可与个人账号手机号不同）")
    email: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, comment="企业联系邮箱（可与个人账号邮箱不同）")
    business_license: Mapped[Optional[str]] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True, comment="营业执照文件ID或Base64")
    id_photo: Mapped[Optional[str]] = mapped_column(Text().with_variant(LONGTEXT, "mysql"), nullable=True, comment="证件照文件ID或Base64")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=False), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    is_deleted: Mapped[int] = mapped_column(SmallInteger, default=0, nullable=False)
