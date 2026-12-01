from datetime import datetime
from sqlalchemy import BigInteger, Integer, SmallInteger, String, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from app.core.database import Base


class PermSubPlatform(Base):
    """动态可配置接入子平台字典表（使用自增 id 为主键，支持在线编辑 platform_code）"""

    __tablename__ = "perm_sub_platform"

    id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    platform_code: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, comment="子平台唯一编码（与门户对齐，可编辑）"
    )
    platform_name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="子平台展示名称"
    )
    module_prefix: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="权限白名单模块前缀，如 platform:model_engine:"
    )
    default_scope: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="默认勾选授予的权限项，如 platform:model_engine:module:*"
    )
    description: Mapped[str] = mapped_column(
        String(255), default="", nullable=False, comment="子平台能力说明"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, default=100, nullable=False, comment="展示排序（升序）"
    )
    status: Mapped[int] = mapped_column(
        SmallInteger, default=1, nullable=False, comment="1-启用, 0-停用"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=datetime.utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
