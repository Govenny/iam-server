# 模块一：门户同步与单点登录（SSO）接口规范

本文档详述对外运营服务门户与用户与权限中心（`iam-service`）之间的用户状态同步、企业实名升级、前端 iframe 免密会话置换、企业子账号门户登录兜底及标准 OIDC 认证接口。

---

## 1. 业务全景与交互时序

```mermaid
sequenceDiagram
    autonumber
    actor User as 用户/企业
    participant Portal as 对外运营门户
    participant IAM as 用户中心 (iam-service:8001)
    participant Casdoor as Casdoor底座 (:8000)
    participant DB as MySQL casdoor库

    User->>Portal: 1. 注册/登录门户 (个人游客)
    Portal->>IAM: 2. POST /api/v1/sync/user (静默同步)
    IAM->>Casdoor: 3. 同步创建 Casdoor 原生账号
    IAM->>DB: 4. 初始化 uc_tenant (PERSONAL), 默认工作空间, MASTER 主账号
    IAM-->>Portal: 5. 返回全局 user_id, tenant_id, default_workspace_id

    User->>Portal: 6. 提报企业实名认证材料并经审核通过
    Portal->>IAM: 7. POST /api/v1/sync/enterprise-approved
    IAM->>DB: 8. 升级 uc_tenant (ENTERPRISE, cert_level=2)，解锁子账号能力
    IAM-->>Portal: 9. 升级成功确认

    User->>Portal: 10. 打开嵌入页面 (iframe: 8001/ui/members)
    Portal->>IAM: 11. GET /api/v1/sso/exchange-iframe-session?portal_token=xxx
    IAM->>IAM: 12. 校验或 JIT 兜底建档，签发 24h 内部访问 JWT
    IAM-->>Portal: 13. 返回 JWT Token 及租户当前上下文
```

---

## 2. 接口列表清单

| 接口名称 | HTTP Method | 接口路由 | 鉴权方式 | 详细功能说明 |
| :--- | :---: | :--- | :--- | :--- |
| **门户用户静默同步** | `POST` | `/api/v1/sync/user` | `X-Internal-Secret`（可开关） | 门户注册/登录时双写建档，具有天然幂等性 |
| **企业认证通过回调** | `POST` | `/api/v1/sync/enterprise-approved`| `X-Internal-Secret`（可开关） | 门户审核通过企业实名后升级租户与解锁子账号 |
| **子账号审核通过同步** | `POST` | `/api/v1/sync/sub-account` | `X-Internal-Secret`（可开关） | 门户子账号申请通过后同步至权限中心与 Casdoor（幂等） |
| **门户核销聚合查权** | `GET` / `POST` | `/api/v1/sync/user-perm-context` | `X-Internal-Secret`（可开关） | 门户沿用自身 Ticket 核销时，实时拉取角色、空间清单及模块白名单 |
| **iframe 免密换票** | `GET` | `/api/v1/sso/exchange-iframe-session`| Portal Token / SessionId | 供嵌入页面加载时置换内部 JWT 会话凭据 |
| **子账号登录兜底 (已废弃)** | `POST` | `/api/v1/sso/sub-login` | 账号密码 | [已废弃] 子账号已统一在门户侧申请建档与登录鉴权，无需透传验密 |
| **OIDC 凭证换取/刷新**| `POST` | `/api/v1/sso/oauth/token` | Basic / Client Secret | 标准 OAuth 2.0 授权码换 Token 与 Refresh Token |

> **门户同步/查权接口鉴权说明（`/api/v1/sync/*`）**：
> - 请求头传 `X-Internal-Secret: <PORTAL_SYNC_API_SECRET>`（兼容 `Authorization: Bearer <secret>`）；
> - 通过 `.env` 中 `PORTAL_SYNC_AUTH_ENABLED` 控制：`false` 时不传放行、传错返回 `401`（便于测试过渡）；`true` 时强制必传，缺失或错误均返回 `401`。

---

## 3. 接口详细定义

### 3.1 门户注册/登录静默双写同步 (`POST /api/v1/sync/user`)

#### 业务说明
当用户在门户完成注册或登录时，门户后台异步或同步调用此接口（**完全向后兼容老报文，测试/存量接口无需强制改动即可平滑过渡**）：
- **首次调用（新用户）**：自动在 Casdoor 创建用户，在 `uc_tenant` 创建或复用租户，在 `perm_tenant_workspace` 创建或复用默认工作空间，在 `uc_user_profile` 建档并绑定初始角色：
  - **个人 / 企业主账号（`account_type="MASTER"`，默认）**：未传 `company_code`/`company_id` 时沿用 `ten_{portal_user_id}` 建个人或企业租户；传入 `company_code`/`company_id` 时按企业唯一编码幂等锚定同一企业租户（`ten_ent_{company_code}`），默认分配 `TENANT_ADMIN` 角色；主账号随后同步时，会自动将同企业下此前先登录的无上级子账号回挂到主账号物化路径树下；
  - **企业子账号（`account_type="SUB"`）**：支持子账号先于企业主账号登录——若企业租户尚未创建，凭 `company_code`/`company_id` 自动初始化企业租户壳与默认工作空间并挂载为 `SUB`（不传 `role_code` 时**默认分配只读访客角色 `TENANT_VIEWER`**，避免未授权前越权操作，后续由企业主账号提权或传指定角色）。
- **后续调用（老用户）**：按 `portal_user_id` 保持强幂等性，不重复建号，直接返回已关联的全局实体 ID；若老企业主账号补充传入 `company_code`，会自动回填旧租户 `tenant_code` 并触发同企业孤儿子账号归树。

#### 请求参数

**Path & Method**: `POST /api/v1/sync/user`  
**Headers**: `Content-Type: application/json`

**Body 字段定义**:
| 字段名 | 类型 | 必填 | 默认值 | 示例值 | 说明 |
| :--- | :--- | :---: | :---: | :--- | :--- |
| `portal_user_id` | `string` | 是 | 无 | `"p_9001"` | 门户系统中的用户物理标识 |
| `username` | `string` | 是 | 无 | `"zhangsan_ceo"` | 登录用户名 |
| `display_name` | `string` | 是 | 无 | `"张三"` | 用户姓名或显示名称 |
| `phone` | `string` | 否 | `null` | `"13800138000"` | 手机号 |
| `email` | `string` | 否 | `null` | `"zhangsan@sz.ai"` | 邮箱 |
| `is_platform_admin` | `boolean` | 否 | `false` | `false` | 是否为数智底座超级平台管理员 |
| `is_enterprise` | `boolean` | 否 | `false` | `false` | 是否注册即为企业用户（若为 true 初始化为企业租户） |
| `company_name` | `string` | 否 | `""` | `"苏州数智科技有限公司"` | 企业名称（若为企业用户建议传） |
| `company_code` | `string` | 否 | `null` | `"CMP_9001"` | **新增可选**：企业唯一编码（用于同企业主子账号锚定归并至同一租户；与 `company_id` 等价） |
| `company_id` | `string` | 否 | `null` | `"CMP_9001"` | **新增可选**：企业唯一 ID（`company_code` 兼容别名） |
| `account_type` | `string` | 否 | `"MASTER"` | `"SUB"` | **新增可选**：账号主子属性（`MASTER`-主账号 / `SUB`-企业子账号） |
| `master_portal_user_id` | `string` | 否 | `null` | `"p_9001"` | **新增可选**：所属企业主账号在门户的用户 ID（子账号可选传，用于直接/预建主子树关联） |
| `role_code` | `string` | 否 | 主:`TENANT_ADMIN`<br/>子:`TENANT_VIEWER` | `"TENANT_VIEWER"` | **新增可选**：初始租户标准角色；未传时主账号默认 `TENANT_ADMIN`，子账号默认 `TENANT_VIEWER` |
| `allowed_modules` | `string[]` | 否 | `["*"]` | `["platform:model_engine:module:*"]` | **新增可选**：研发模块准入白名单（仅 `role_code=TENANT_DEVELOPER` 时生效） |

#### 请求报文示例（双模兼容）`

**1. 中台统一报文模式**：
```json
{
  "SYS_HEAD": {
    "APP_ID": "APP_SZ_PILOT_001",
    "TIMESTAMP": "2026-11-17 14:10:00 128",
    "TRANS_ID": "20261117141000128000111",
    "TOKEN": "57d603a52f7867f94a68c478e79d07ba",
    "RESERVED": []
  },
  "SYS_BODY": {
    "_SYNC_USER_REQ": {
      "PORTAL_USER_ID": "p_9001",
      "USERNAME": "zhangsan_ceo",
      "DISPLAY_NAME": "张三",
      "PHONE": "13800138000",
      "IS_ENTERPRISE": false
    }
  },
  "SYS_ATTACHED": {
    "MEDIA_INFO": ""
  }
}
```

**2. 标准 RESTful 平铺模式**：
```json
{
  "portal_user_id": "p_9001",
  "username": "zhangsan_ceo",
  "display_name": "张三",
  "phone": "13800138000",
  "is_enterprise": false
}
```

#### 响应报文示例
```json
{
  "SYS_HEAD": {
    "APP_ID": "APP_SZ_PILOT_001",
    "TIMESTAMP": "2026-11-17 14:10:00 256",
    "TRANS_ID": "20261117141000128000111",
    "RESP_CODE": "00000",
    "RESP_DESC": "Success",
    "RESERVED": []
  },
  "SYS_BODY": {
    "_PORTAL_USER_SYNC_RSP": {
      "BIZ_CODE": "0000",
      "BIZ_MSG": "success",
      "user_id": "usr_p_9001",
      "tenant_id": "ten_p_9001",
      "tenant_type": "PERSONAL",
      "default_workspace_id": "ws_default_p_9001",
      "is_new_user": true,
      "account_type": "MASTER",
      "role_code": "TENANT_ADMIN"
    }
  },
  "SYS_ATTACHED": {
    "MEDIA_INFO": ""
  },
  "code": 200,
  "message": "success",
  "data": {
    "user_id": "usr_p_9001",
    "tenant_id": "ten_p_9001",
    "tenant_type": "PERSONAL",
    "default_workspace_id": "ws_default_p_9001",
    "is_new_user": true,
    "account_type": "MASTER",
    "role_code": "TENANT_ADMIN"
  }
}
```

---

### 3.2 门户后台企业认证通过回调 (`POST /api/v1/sync/enterprise-approved`)

#### 业务说明
当企业在门户提交营业执照、法人信息等工商资料并经后台运营专家审核通过后，门户调用本接口触发租户升级。
- 租户类型升级为 `ENTERPRISE`；
- 实名等级提升至 `cert_level = 2`，状态变更为 `cert_status = 2`；
- 更新统一社会信用代码与法定代表人姓名；
- **解锁创建多级企业子账号树权限**。

#### 请求参数
**Path & Method**: `POST /api/v1/sync/enterprise-approved`  
**Headers**: `Content-Type: application/json`

| 字段名 | 类型 | 必填 | 示例值 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `portal_user_id` | `string` | 是 | `"p_9001"` | 申请认证的门户用户标识 |
| `company_name` | `string` | 是 | `"昆山数字智能科技有限公司"` | 企业工商全称 |
| `credit_code` | `string` | 是 | `"91320583MA27XXXXXX"` | 18 位统一社会信用代码 |
| `legal_person_name` | `string` | 是 | `"张三"` | 法定代表人姓名 |

#### 响应报文示例
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "tenant_id": "ten_p_9001",
    "tenant_type": "ENTERPRISE",
    "tenant_name": "昆山数字智能科技有限公司",
    "cert_level": 2,
    "cert_status": 2
  }
}
```

---

### 3.2.1 门户子账号申请审核通过同步 (`POST /api/v1/sync/sub-account`)

#### 业务说明
当门户侧发起企业子账号申请并审核通过后，由门户后台回调本接口同步子账号信息（用户中心前端页面不再提供直接新建子账号入口）：
- 支持通过 `master_portal_user_id`、`tenant_id` 或 `company_code`（`company_id`）定位所属已实名企业租户；若企业主账号尚未同步但传入了 `company_code`/`company_id`，将自动创建企业租户壳并先行挂载子账号，待主账号后续同步时自动回挂到主账号物化路径树下；
- 按 `portal_user_id` 实现强幂等：重复回调不会重复建号，直接返回已有子账号档案；
- 自动写入物化路径树（`uc_user_profile`）并同步至 Casdoor，同时绑定初始工作空间与角色（未指定工作空间时默认授权至企业默认主空间，未指定 `role_code` 时**默认赋予只读角色 `TENANT_VIEWER`**）；
- 同步完成后，企业主账号/管理员可在用户中心页面对该子账号的角色、模块白名单、工作空间及状态进行调整。

#### 请求参数
**Path & Method**: `POST /api/v1/sync/sub-account`  
**Headers**: `Content-Type: application/json`

| 字段名 | 类型 | 必填 | 默认值 | 示例值 | 说明 |
| :--- | :--- | :---: | :---: | :--- | :--- |
| `portal_user_id` | `string` | 是 | 无 | `"p_sub_9001_01"` | 门户系统该子账号的用户 ID（幂等键与 SSO 映射键） |
| `master_portal_user_id` | `string` | 条件必填 | `""` | `"p_9001"` | 所属企业主账号在门户的用户 ID（与 `tenant_id` / `company_code` 三选一） |
| `tenant_id` | `string` | 条件必填 | `""` | `"ten_p_9001"` | 所属企业租户 ID（与 `master_portal_user_id` / `company_code` 三选一） |
| `company_code` | `string` | 条件必填 | `null` | `"CMP_9001"` | **新增可选**：所属企业唯一编码（主账号未同步时可凭此自动创建企业租户壳） |
| `company_id` | `string` | 否 | `null` | `"CMP_9001"` | **新增可选**：所属企业唯一 ID（`company_code` 兼容别名） |
| `company_name` | `string` | 否 | `null` | `"昆山数字智能科技有限公司"` | **新增可选**：所属企业全称（自动创建企业租户壳时使用） |
| `parent_portal_user_id` | `string` | 否 | `""` | `""` | 直接上级门户用户 ID（选填，不传默认挂在主账号下） |
| `username` | `string` | 是 | 无 | `"li_dev_01"` | 子账号登录名 |
| `display_name` | `string` | 是 | 无 | `"李工"` | 员工姓名 / 显示名 |
| `phone` | `string` | 否 | `null` | `"13900001111"` | 手机号 |
| `email` | `string` | 否 | `null` | `"li@sz.ai"` | 邮箱 |
| `password` | `string` | 否 | `null` | `null` | 初始密码（门户管理密码时可不传） |
| `workspace_ids` | `string[]` | 否 | `null` | `["ws_default_p_9001"]` | 初始授权工作空间列表（不传默认授权企业默认空间） |
| `role_code` | `string` | 否 | `"TENANT_VIEWER"` | `"TENANT_VIEWER"` | 初始标准角色（默认 `TENANT_VIEWER`）：`TENANT_ADMIN` / `TENANT_DEVELOPER` / `TENANT_FINANCE` / `TENANT_VIEWER` |
| `allowed_modules` | `string[]` | 否 | `["*"]` | `["platform:model_engine:module:*"]` | 研发模块准入白名单 |
| `status` | `int` | 否 | `1` | `1` | 账号状态：`1-正常`，`2-冻结` |

#### 请求报文示例
```json
{
  "portal_user_id": "p_sub_9001_01",
  "master_portal_user_id": "p_9001",
  "username": "li_dev_01",
  "display_name": "李工",
  "phone": "13900001111",
  "role_code": "TENANT_DEVELOPER"
}
```

#### 响应报文示例
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "user_id": "usr_sub_p_sub_9001_01",
    "portal_user_id": "p_sub_9001_01",
    "username": "li_dev_01",
    "display_name": "李工",
    "tenant_id": "ten_p_9001",
    "account_type": "SUB",
    "parent_user_id": "usr_p_9001",
    "tree_path": "/usr_p_9001/usr_sub_p_sub_9001_01/",
    "depth_level": 2,
    "workspaces": ["ws_default_p_9001"],
    "role_code": "TENANT_DEVELOPER",
    "allowed_modules": ["*"],
    "status": 1,
    "is_new_user": true
  }
}
```

---

### 3.3 iframe 嵌入页面免密换票 (`GET /api/v1/sso/exchange-iframe-session`)

#### 业务说明
供 `8001/ui/*`（成员与角色管理、工作空间管理、API Key 管理）在作为 iframe 嵌入到门户中打开时自动发起调用。
1. 前端获取 URL 参数中的 `portal_token` 并传给后端；
2. 后端反查门户用户信息（若配置 `PORTAL_USERINFO_URL`）或执行本地安全解析；
3. **执行 JIT 懒加载建档**：若此用户尚未在 `iam-service` 建档，自动完成建号与租户初始化；
4. 签发有效期为 24 小时的内部访问 JWT Token，支持无感单点登录。

#### 请求参数
**Path & Method**: `GET /api/v1/sso/exchange-iframe-session`  
**Query Parameters**:
| 参数名 | 类型 | 必填 | 示例值 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `portal_token` | `string` | 是 | `"token_p_9002_jit_user"` | 门户颁发给当前用户的登录 Token |

#### 响应报文示例
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
    "user_id": "usr_p_9002",
    "tenant_id": "ten_p_9002",
    "tenant_type": "PERSONAL",
    "default_workspace_id": "ws_default_p_9002",
    "role_code": "TENANT_ADMIN",
    "expires_in": 86400
  }
}
```

---

### 3.4 [已废弃通道] 企业子账号登录门户兜底接口 (`POST /api/v1/sso/sub-login`)

#### 业务说明
> [!NOTE]
> **重要变更说明**：当前架构已明确子账号全生命周期收敛于对外运营服务平台（门户系统）端。子账号由企业在门户申请并通过审核后，由门户调用 `POST /api/v1/sync/sub-account` 统一同步建档；门户本地原生具备子账号记录并自主完成登录鉴权。
> 用户中心前端管理界面不开放独立新建子账号功能，因此**不存在**“门户查无账号转交用户中心兜底验密登录”的逻辑。本接口仅作历史测试兼容，新系统严禁对接。

#### 请求参数
**Path & Method**: `POST /api/v1/sso/sub-login`  
**Headers**: `Content-Type: application/json`

| 字段名 | 类型 | 必填 | 示例值 | 说明 |
| :--- | :--- | :---: | :--- | :--- |
| `username` | `string` | 是 | `"algo_expert_alice"` | 子账号登录用户名 |
| `password` | `string` | 是 | `"Password123!@#"` | 登录密码 |

#### 响应报文示例
```json
{
  "code": 200,
  "message": "success",
  "data": {
    "user_id": "usr_sub_422356f6",
    "tenant_id": "ten_p_9001",
    "tenant_name": "昆山数字智能科技有限公司",
    "account_type": "SUB",
    "roles": ["TENANT_DEVELOPER"],
    "default_workspace_id": "ws_default_p_9001"
  }
}
```

---

### 3.5 OIDC 标准认证与凭证换取规范 (`POST /api/v1/sso/oauth/token`)

#### 业务说明
系统完全遵循 **RFC 6749** 与 **OpenID Connect Core 1.0** 标准，由 Casdoor 原生引擎提供端到端 OAuth 2.0 授权码核销服务。

#### 请求参数
**Path & Method**: `POST /api/v1/sso/oauth/token`  
**Headers**:
- `Content-Type: application/x-www-form-urlencoded`
- `Authorization: Basic base64(client_id:client_secret)`（可选）

**Body 字段**:
| 参数名 | 物理类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `grant_type` | `string` | 是 | 固定值：`authorization_code` 或 `refresh_token` |
| `client_id` | `string` | 是 | 在 Casdoor 注册的应用 Client ID |
| `client_secret` | `string` | 是 | 应用 Client Secret |
| `code` | `string` | 条件 | 授权码（`grant_type=authorization_code` 时必填） |
| `redirect_uri` | `string` | 条件 | 回调 URI，必须与发起授权请求时完全一致 |
| `refresh_token` | `string` | 条件 | 刷新令牌（`grant_type=refresh_token` 时必填） |

#### 响应报文示例
```json
{
  "access_token": "eyJhbGciOiJSUzI1NiIsImtpZCI6...",
  "token_type": "Bearer",
  "expires_in": 7200,
  "refresh_token": "rt_8a9b0c1d2e3f4a5b6c7d",
  "id_token": "eyJhbGciOiJSUzI1NiIs...",
  "scope": "openid profile email"
}
```

---

### 3.6 门户核销聚合查询用户权限上下文 (`GET / POST /api/v1/sync/user-perm-context`)

#### 业务说明
专用于“沿用门户已有 Ticket（方案 4）”的场景：子平台回调门户核销 Ticket 时，门户在内部调用本接口传入 `portal_user_id`（可选传 `workspace_id` 与 `target_platform`），仅返回租户实名、主子账号溯源、**当前激活工作空间**（`active_workspace_id` / `active_workspace_name`）、**单值标准角色**（`role_code`）、模块白名单、`platform_access_map` 及 `perm_token`，合并到门户原有核销响应体中一并返回给子平台（已去除嵌套空间列表与网关头等冗余字段）。

#### 请求参数（GET Query 或 POST Body）
- **Headers**: `X-Internal-Secret: <PORTAL_SYNC_API_SECRET>`（`PORTAL_SYNC_AUTH_ENABLED=true` 时必填，兼容 `Authorization: Bearer <secret>`）

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :---: | :--- |
| `portal_user_id` | `string` | 条件必选 | 门户系统用户 ID（与 `user_id` 二选一） |
| `user_id` | `string` | 条件必选 | 用户中心用户 ID（与 `portal_user_id` 二选一） |
| `workspace_id` | `string` | 否 | 目标工作空间 ID（不传则自动返回默认空间或首个授权空间） |
| `target_platform` | `string` | 否 | 目标平台编码（传入则裁剪 `allowed_modules`，不传返回全量） |
