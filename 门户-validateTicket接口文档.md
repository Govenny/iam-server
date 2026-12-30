# 获取用户信息接口文档（`validateTicket`）

- **接口名称**：获取用户信息（票据核销与权限上下文聚合）
- **后端测试地址**：`http://10.213.10.228:7301`
- **请求方式**：`GET`
- **请求地址**：`/api/sso/validateTicket`
- **版本说明**：在门户原有 `validateTicket` 返回基础上，已并入用户与权限中心的租户隔离、工作空间及标准角色上下文；门户原有字段保持不变，确保向后兼容。

---

## 一、请求参数

| 名称 | 类型 | 是否必填 | 示例值 | 描述 |
| :--- | :--- | :---: | :--- | :--- |
| `ticket` | String | 是 | `a7f6b7a6d8cc4fdc95156c46c2db32d2` | 获取用户信息的票据凭证（20 秒内有效） |
| `clientId` | String | 是 | `test-client` | 子平台标识（认证平台发放） |

**请求示例**

```http
GET /api/sso/validateTicket?clientId=test-client&ticket=a7f6b7a6d8cc4fdc95156c46c2db32d2 HTTP/1.1
Host: 10.213.10.228:7301
```

---

## 二、返回参数说明

为避免子平台在众多字段中迷失，返回字段按**使用优先级**分为 5 组。

### 2.1 外层统一结构

| 名称 | 类型 | 示例值 | 描述 |
| :--- | :--- | :--- | :--- |
| `code` | Int | `200` | 状态码，`200` 表示成功 |
| `message` | String | `"Operation is successful."` | 响应描述信息 |
| `total` | Int | `1` | 数据条数 |
| `data` | Object | `{...}` | 用户与权限上下文详情对象 |

### 2.2 权限隔离与角色透传核心字段（子平台必接）

| 名称 | 类型 | 示例值 | 描述 |
| :--- | :--- | :--- | :--- |
| `tenant_id` | String | `"ten_2092439866783703042"` | **一级隔离边界（租户 ID）**。个人账号独享一个，企业主/子账号共享同一个；子平台**必须落库并参与业务数据查询过滤** |
| `active_workspace_id` | String | `"ws_default_2092439866783703042"` | **二级隔离边界（当前工作空间 ID）**。当前阶段全员默认使用默认工作空间，**建议业务表同步落库预留** |
| `user_id` | String | `"usr_2092439866783703042"` | 用户中心全局用户 ID，用于记录资源创建人、个人私有数据归属及审计日志 |
| `role_code` | String | `"TENANT_ADMIN"` | **标准角色编码（单值）**。子平台菜单、按钮及读写权限以此为准（详见第四节角色码表） |
| `tenant_type` | String | `"PERSONAL"` | 租户主体类型：`PERSONAL`（个人）/ `ENTERPRISE`（企业） |
| `cert_level` | Int | `0` | 实名等级：`0`-未实名，`1`-个人实名，`2`-企业实名 |

### 2.3 门户原生基础字段

| 名称 | 类型 | 示例值 | 描述 |
| :--- | :--- | :--- | :--- |
| `userId` | String | `"2092439866783703042"` | 门户系统用户 ID |
| `userName` | String | `"govenny"` | 登录用户名 |
| `nickName` | String / null | `null` | 用户昵称 |
| `email` | String / null | `"457561524@qq.com"` | 用户邮箱 |
| `phone` | String / null | `"19941649793"` | 用户手机号 |
| `companyId` | String / null | `null` | 门户所属企业 ID（个人账号为 `null`） |
| `companyCode` | String / null | `null` | 门户所属企业编码（个人账号为 `null`） |
| `companyName` | String / null | `null` | 门户所属企业名称（个人账号为 `null`） |
| `position` | String / null | `null` | 职位 |
| `redirectUrl` | String / null | `null` | 子系统退出时返回指定页面（如 `http://36.137.72.139:20029/home`） |
| `roleId` | Int / null | `null` | 门户原生角色 ID（**当前为空，角色判断请以 `role_code` 为准**） |
| `roleName` | String / null | `null` | 门户原生角色名称（**当前为空，中文名可参考第四节码表映射**） |
| `token` | String | `"eyJhbGciOiJIUzUxMiJ9..."` | 门户登录态 Token（用于调门户 `/api/sso/validateToken` 或注销接口） |

### 2.4 展示、跨平台与按需扩展字段

| 名称 | 类型 | 示例值 | 描述 |
| :--- | :--- | :--- | :--- |
| `tenant_name` | String | `"govenny的个人空间"` | 租户展示名称（企业名称或个人空间名），用于页面展示 |
| `active_workspace_name` | String | `"默认工作空间"` | 当前工作空间展示名称，用于页面展示 |
| `perm_token` | String | `"eyJhbGciOiJIUzI1NiIs..."` | 用户中心签发的权限上下文 JWT（有效期 24 小时），**仅子平台 A 调子平台 B 互调鉴权时透传**，接收方调用 `POST /api/v1/auth/verify-token` 核验 |
| `allowed_modules` | String[] | `["*"]` | 当前空间允许访问的模块白名单（`["*"]` 表示全量放行；编码对齐前可暂不强校验） |
| `has_platform_access` | Boolean | `true` | 当前用户对目标子平台是否具备准入权限 |
| `platform_access_map` | Object | `{"MODEL_ENGINE": true, ...}` | 各已启用子平台编码到准入状态（`true`/`false`）的映射 |
| `account_type` | String | `"MASTER"` | 账号主子类型：`MASTER`（主账号）/ `SUB`（企业子账号） |
| `master_user_id` | String | `"usr_2092439866783703042"` | 所属主账号用户 ID（**仅计费扣主账本或强制映射主账号的老系统按需使用，普通子平台无需关注**） |

### 2.5 已精简置空字段（子平台直接忽略）

以下字段为门户 VO 历史兼容占位，服务端已精简不再填充，当前固定返回 `null`，**子平台请勿依赖**：

- `authorized_workspaces`
- `roles`
- `perm_token_expires_in`
- `portal_user_id`
- `k8s_namespace`
- `gateway_headers`

---

## 三、返回示例（JSON）

```json
{
  "code": 200,
  "message": "Operation is successful.",
  "total": 1,
  "data": {
    "userId": "2092439866783703042",
    "userName": "govenny",
    "nickName": null,
    "email": "457561524@qq.com",
    "phone": "19941649793",
    "companyId": null,
    "companyCode": null,
    "companyName": null,
    "position": null,
    "redirectUrl": null,
    "roleId": null,
    "roleName": null,
    "token": "eyJhbGciOiJIUzUxMiJ9.eyJzdWIiOiJnb3Zlbm55IiwiY3JlYXRlZCI6MTc5NzM4ODk4MTU4OSwiZXhwIjoxNzk3OTkzNzgxfQ.bbAIasF3iSHl-vzkXpLLFjKFiGxGGOTH9R36D5xwaLCaG55xHYoNwrluPFARqujCbLh_ghqREwGtgcybK5Dhpg",
    "tenant_id": "ten_2092439866783703042",
    "tenant_name": "govenny的个人空间",
    "tenant_type": "PERSONAL",
    "cert_level": 0,
    "active_workspace_id": "ws_default_2092439866783703042",
    "active_workspace_name": "默认工作空间",
    "authorized_workspaces": null,
    "role_code": "TENANT_ADMIN",
    "roles": null,
    "allowed_modules": [
      "*"
    ],
    "perm_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJ0b2tlbl90eXBlIjoicGVybV9jb250ZXh0IiwidXNlcl9pZCI6InVzcl8yMDkyNDM5ODY2NzgzNzAzMDQyIiwicG9ydGFsX3VzZXJfaWQiOiIyMDkyNDM5ODY2NzgzNzAzMDQyIiwidGVuYW50X2lkIjoidGVuXzIwOTI0Mzk4NjY3ODM3MDMwNDIiLCJ3b3Jrc3BhY2VfaWQiOiJ3c19kZWZhdWx0XzIwOTI0Mzk4NjY3ODM3MDMwNDIiLCJyb2xlX2NvZGUiOiJURU5BTlRfQURNSU4iLCJpYXQiOjE3OTc0MDg1MjIsImV4cCI6MTc5NzQ5NDkyMn0.TFm-1nEFCmVtILUH2K2C01MQA3UIf7qNojzol5Cg3vg",
    "perm_token_expires_in": null,
    "user_id": "usr_2092439866783703042",
    "portal_user_id": null,
    "master_user_id": "usr_2092439866783703042",
    "account_type": "MASTER",
    "has_platform_access": true,
    "platform_access_map": {
      "MODEL_ENGINE": true,
      "COMPUTE": true,
      "AGENT": true,
      "CAICT_DATA_ENG": true,
      "ABA_PLATFORM": true
    },
    "k8s_namespace": null,
    "gateway_headers": null
  }
}
```

---

## 四、子平台接入指引

### 1. `tenant_id` 与 `active_workspace_id` 的区别与隔离建议

```text
tenant_id（公司 / 租户：一级强隔离边界）
 ├── active_workspace_id #1：默认工作空间（项目组 / 部门）
 └── active_workspace_id #2：其他项目工作空间（未来多空间扩展）
```

- **`tenant_id`（公司级强隔离）**：不同企业或不同个人拥有完全不同的 `tenant_id`；同一企业的主账号和所有员工子账号共享同一个 `tenant_id`。子平台所有业务表与查询条件**必须**绑定 `tenant_id`，防止跨企业数据越权。
- **`active_workspace_id`（项目级二级隔离）**：同一租户内部可划分多个工作空间。目前阶段默认均为 `ws_default_*` 默认工作空间；建议子平台在建表时**一并落库预留 `workspace_id` 字段**，后续启用多空间隔离时无需改表或洗数据。

### 2. 关于 `master_user_id`

- 普通业务子平台**无需使用** `master_user_id`：数据归属已通过 `tenant_id` 统一，管理权限已通过 `role_code` 区分，直接忽略即可。
- 仅**计费/余额统一扣减主账号账本**或**强制把所有子账号映射至主账号**的老系统按需读取该字段。

### 3. 标准角色编码表（`role_code`）

| 角色编码 (`role_code`) | 中文名称 | 所属层级 | 权限说明 |
| :--- | :--- | :--- | :--- |
| `PLATFORM_ADMIN` | 平台超级管理员 | 平台级 | 全域平台管理、租户治理、用户治理与系统配置 |
| `PLATFORM_OPERATOR` | 平台运营人员 | 平台级 | 平台看板查看、租户审核与运营治理 |
| `PLATFORM_DEMO` | 官方演示账号 | 平台级 | 只读查看平台数据与演示能力 |
| `TENANT_ADMIN` | 企业管理员（主账号） | 租户级 | 企业成员、子账号授权、工作空间与企业资源管理 |
| `TENANT_DEVELOPER` | 研发专家（子账号） | 空间级 | 在授权空间内执行开发、训练、编排等工程操作 |
| `TENANT_FINANCE` | 财务审计员 | 租户级 | 企业费用核对、账单与配额查看 |
| `TENANT_VIEWER` | 只读访客 | 空间级 | 授权空间内只读查看资源，无变更权限 |
