USE casdoor;

-- 6. 对外服务订阅凭证表（能力商店 API Key）
CREATE TABLE IF NOT EXISTS `perm_api_key` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `key_id` varchar(64) NOT NULL COMMENT '内部管理唯一标识',
  `tenant_id` varchar(64) NOT NULL COMMENT '所属租户ID',
  `created_by_uid` varchar(64) NOT NULL COMMENT '创建人user_id',
  `key_name` varchar(128) NOT NULL COMMENT '凭证助记名称',
  `access_key` varchar(64) NOT NULL COMMENT '外部公开调用Key，如 ak-prod-xxx',
  `secret_key_hash` char(64) NOT NULL COMMENT '私密密钥加盐摘要哈希(SM3/SHA256)',
  `salt` varchar(32) NOT NULL COMMENT '加盐随机串',
  `status` varchar(32) NOT NULL DEFAULT 'ACTIVE' COMMENT '状态: ACTIVE/ROTATING/DISABLED/REVOKED',
  `allowed_scopes` json NOT NULL COMMENT '允许访问的服务URI白名单数组',
  `ip_whitelist` varchar(512) NOT NULL DEFAULT '' COMMENT '客户端IP白名单CIDR',
  `qps_limit` int unsigned NOT NULL DEFAULT '100' COMMENT '每秒调用限流上限',
  `daily_call_limit` bigint unsigned NOT NULL DEFAULT '100000' COMMENT '每日最大调用频次',
  `expire_at` datetime(3) NOT NULL COMMENT '凭证失效时间',
  `grace_period_end` datetime(3) DEFAULT NULL COMMENT '双Key轮换过渡期截止时间',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `is_deleted` tinyint(1) NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_key_id` (`key_id`),
  UNIQUE KEY `uk_access_key` (`access_key`),
  KEY `idx_tenant_status` (`tenant_id`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='对外服务订阅凭证表';

-- 7. 服务订阅与数据交易授权关系表（可信流通契约回调）
CREATE TABLE IF NOT EXISTS `perm_service_subscription_grant` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `grant_id` varchar(64) NOT NULL COMMENT '授权业务流水号',
  `tenant_id` varchar(64) NOT NULL COMMENT '被授权买方租户ID',
  `source_type` varchar(32) NOT NULL COMMENT '来源: STORE_SUBSCRIPTION / TRUSTED_DATA_CONTRACT',
  `source_contract_id` varchar(64) NOT NULL COMMENT '关联订单号或可信流通契约编号',
  `resource_uri` varchar(255) NOT NULL COMMENT '被授权的目标资产URI',
  `granted_actions` varchar(64) NOT NULL DEFAULT 'READ' COMMENT '授权动作集合，如 READ,EXECUTE',
  `grant_status` varchar(32) NOT NULL DEFAULT 'EFFECTIVE' COMMENT '状态: EFFECTIVE/EXPIRED/TERMINATED',
  `valid_from` datetime(3) NOT NULL COMMENT '生效起始时间',
  `valid_to` datetime(3) NOT NULL COMMENT '授权终止时间',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `is_deleted` tinyint(1) NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_grant_id` (`grant_id`),
  KEY `idx_tenant_source` (`tenant_id`,`source_type`),
  KEY `idx_contract` (`source_contract_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='服务订阅与数据交易授权关系表';

-- 8. 动态可配置接入子平台字典表（支持在线新增与修改 platform_code）
CREATE TABLE IF NOT EXISTS `perm_sub_platform` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `platform_code` varchar(64) NOT NULL COMMENT '子平台唯一编码（与门户对齐，可编辑）',
  `platform_name` varchar(128) NOT NULL COMMENT '子平台展示名称',
  `module_prefix` varchar(128) NOT NULL COMMENT '权限白名单模块前缀',
  `default_scope` varchar(128) NOT NULL COMMENT '默认勾选授予的权限项',
  `description` varchar(255) NOT NULL DEFAULT '' COMMENT '子平台能力说明',
  `sort_order` int NOT NULL DEFAULT '100' COMMENT '展示排序（升序）',
  `status` tinyint(1) NOT NULL DEFAULT '1' COMMENT '1-启用, 0-停用',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_platform_code` (`platform_code`),
  KEY `idx_status_sort` (`status`,`sort_order`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='动态接入子平台字典表';

-- 9. 企业实名与可信流通资质扩展表（1:1 关联 uc_tenant）
CREATE TABLE IF NOT EXISTS `uc_tenant_enterprise_ext` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT COMMENT '自增物理主键',
  `tenant_id` varchar(64) NOT NULL COMMENT '关联 uc_tenant.tenant_id',
  `company_code` varchar(64) DEFAULT NULL COMMENT '门户企业编码（与统一社会信用代码严格区分）',
  `subject_type` varchar(32) DEFAULT NULL COMMENT '申报主体类型，如 法人',
  `institution_type` varchar(64) DEFAULT NULL COMMENT '机构类型：政府/事业单位/机关单位/企业/律所等',
  `organization_name` varchar(255) NOT NULL COMMENT '单位名称',
  `unified_code` varchar(64) NOT NULL COMMENT '统一社会信用代码（完整原值）',
  `registered_address` varchar(512) DEFAULT NULL COMMENT '注册地址',
  `business_address` varchar(512) DEFAULT NULL COMMENT '经营地址',
  `fixed_telephone_or_fax` varchar(64) DEFAULT NULL COMMENT '固定电话或传真',
  `industry` int DEFAULT NULL COMMENT '所属行业整数编码',
  `business_scope` text DEFAULT NULL COMMENT '经营范围',
  `business_term_start` varchar(32) DEFAULT NULL COMMENT '经营期限开始',
  `business_term_end` varchar(32) DEFAULT NULL COMMENT '经营期限结束',
  `is_permanent` tinyint(1) DEFAULT NULL COMMENT '经营期限是否长期: 1-是/长期, 0-否',
  `registered_time` varchar(32) DEFAULT NULL COMMENT '注册时间',
  `registered_capital` varchar(64) DEFAULT NULL COMMENT '注册资本',
  `institution_description` text DEFAULT NULL COMMENT '机构简介',
  `corporation_name` varchar(64) DEFAULT NULL COMMENT '法人姓名',
  `corporation_id_type` varchar(16) DEFAULT NULL COMMENT '法人证件类型: 0-居民身份证, 1-港澳台证件, 2-护照',
  `corporation_id_number` varchar(128) DEFAULT NULL COMMENT '法人证件号',
  `is_authorization` tinyint(1) DEFAULT NULL COMMENT '是否授权管理账号: 1-是, 0-否',
  `phone` varchar(64) DEFAULT NULL COMMENT '企业联系手机号（可与个人账号手机号不同）',
  `email` varchar(128) DEFAULT NULL COMMENT '企业联系邮箱（可与个人账号邮箱不同）',
  `business_license` longtext DEFAULT NULL COMMENT '营业执照文件ID或Base64编码',
  `id_photo` longtext DEFAULT NULL COMMENT '证件照文件ID或Base64编码',
  `created_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  `updated_at` datetime(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  `is_deleted` tinyint(1) NOT NULL DEFAULT '0',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_tenant_id` (`tenant_id`),
  KEY `idx_company_code` (`company_code`),
  KEY `idx_unified_code` (`unified_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin COMMENT='企业实名与可信流通资质扩展表';
