#!/usr/bin/env python3
"""
实时联调验证脚本（纯 Python 标准库，零第三方依赖，可单独复制到任意服务器运行）：
门户 iframe 嵌入跳转 & 两步免密换票全链路测试

用法示例：
  1) 用真实 sessionId 测用户中心（可在无项目代码的机器上直接运行）：
     python verify_portal_iframe_live.py --iam-base http://10.214.131.6:8001 --session-id <门户sessionId>

  2) 同时直连门户排查原始返回，并测试全量同步与跨平台跳传票据：
     python verify_portal_iframe_live.py --iam-base http://10.214.131.6:8001 --portal-url http://10.213.10.228:7301 --client-id <正式clientId> --session-id <门户sessionId> --probe-portal --check-sync --check-jump

  3) 用内置 Mock 凭证测试全链路（无需真实 sessionId）：
     python verify_portal_iframe_live.py --iam-base http://10.214.131.6:8001 --mock --check-jump
"""
import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional, Tuple


def load_env_file() -> Dict[str, str]:
    """纯标准库读取当前目录或脚本上级目录的 .env（若单独复制脚本运行且无 .env 则返回空）。"""
    env_map: Dict[str, str] = {}
    candidates = [
        os.path.join(os.getcwd(), ".env"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    for line in f:
                        s = line.strip()
                        if not s or s.startswith("#") or "=" not in s:
                            continue
                        k, v = s.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip('"').strip("'")
                        if k and k not in env_map:
                            env_map[k] = v
                break
            except Exception:
                pass
    return env_map


def http_request(
    method: str,
    url: str,
    params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 8.0,
) -> Tuple[int, str]:
    """纯标准库 urllib 发起 HTTP 请求，兼容 HTTP 4xx/5xx 响应体读取。"""
    if params:
        qs = urllib.parse.urlencode(params)
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{qs}"

    req_headers = dict(headers or {})
    data: Optional[bytes] = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace") if e.fp else str(e)
        return e.code, body


def pretty(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def try_json(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return text


def print_header(title: str) -> None:
    print(f"\n{'=' * 60}")
    print(f" {title}")
    print(f"{'=' * 60}")


def probe_portal_direct(
    portal_base: str, client_id: str, salt: str, session_id: str, check_sync: bool = False
) -> None:
    """直连门户接口打印原始响应，便于快速定位门户侧报错或字段差异。"""
    base = portal_base.rstrip("/")
    print_header("直连门户接口诊断 (/api/sso/login -> /api/sso/validateTicket)")
    if not base:
        print("[SKIP] 未配置 --portal-url / PORTAL_SSO_BASE_URL，跳过直连门户。")
        return

    login_url = f"{base}/api/sso/login"
    print(f"-> GET {login_url}?clientId={client_id}&sessionId={session_id}")
    try:
        code1, text1 = http_request("GET", login_url, params={"clientId": client_id, "sessionId": session_id})
        print(f"   HTTP {code1}")
        body1 = try_json(text1)
        print("   响应原文:", pretty(body1) if isinstance(body1, (dict, list)) else str(body1)[:500])
    except Exception as e:
        print(f"[FAIL] 调用门户 /api/sso/login 异常: {e}")
        return

    data1 = body1.get("data") if isinstance(body1, dict) and body1.get("data") is not None else body1
    ticket = data1.get("ticket") if isinstance(data1, dict) else None
    if not ticket:
        print("[WARN] 门户返回 ticket 为空，说明该 sessionId 未登录、已过期或格式不对。")
    else:
        val_url = f"{base}/api/sso/validateTicket"
        print(f"\n-> GET {val_url}?clientId={client_id}&ticket={ticket}")
        try:
            code2, text2 = http_request("GET", val_url, params={"clientId": client_id, "ticket": str(ticket)})
            print(f"   HTTP {code2}")
            body2 = try_json(text2)
            print("   响应原文:", pretty(body2) if isinstance(body2, (dict, list)) else str(body2)[:500])
        except Exception as e:
            print(f"[FAIL] 调用门户 /api/sso/validateTicket 异常: {e}")

    if check_sync:
        sign = hashlib.md5(f"{client_id}{salt}".encode("utf-8")).hexdigest()
        for ep in ("/api/user/listUserInfoList", "/api/company/listAuthCompanyList"):
            sync_url = f"{base}{ep}"
            print(f"\n-> GET {sync_url}?clientId={client_id}&authentication={sign}")
            try:
                cs, ts = http_request("GET", sync_url, params={"clientId": client_id, "authentication": sign})
                print(f"   HTTP {cs}")
                sjson = try_json(ts)
                items = sjson.get("data") if isinstance(sjson, dict) and "data" in sjson else sjson
                if isinstance(items, list):
                    print(f"   返回条数: {len(items)} | 首条样例: {pretty(items[:1])}")
                else:
                    print(f"   响应原文: {pretty(sjson) if isinstance(sjson, dict) else str(sjson)[:400]}")
            except Exception as e:
                print(f"[FAIL] 调用 {ep} 异常: {e}")


def run_verify(args: argparse.Namespace) -> int:
    env_file = load_env_file()
    get_cfg = lambda k, d="": os.environ.get(k) or env_file.get(k) or d

    app_port = get_cfg("APP_PORT", "8001")
    iam_base = (args.iam_base or f"http://127.0.0.1:{app_port}").rstrip("/")
    portal_base = (
        args.portal_url if args.portal_url is not None else get_cfg("PORTAL_SSO_BASE_URL", "")
    ).rstrip("/")
    client_id = args.client_id or get_cfg("PORTAL_SSO_CLIENT_ID", "test-client")
    salt = args.salt or get_cfg("PORTAL_AUTH_SALT", "4c4a1c7d52")

    print_header("步骤 0：当前联调参数（纯标准库模式）")
    md5_sign = hashlib.md5(f"{client_id}{salt}".encode("utf-8")).hexdigest()
    print(f"用户中心地址 (iam-base)    : {iam_base}")
    print(f"门户认证地址 (PORTAL_SSO)  : {portal_base or '(本地未传，将按服务端自身 .env 配置执行)'}")
    print(f"应用标识 (clientId)        : {client_id}")
    print(f"全量拉取签名 (MD5)         : {md5_sign}")

    if args.mock:
        token_param_name = "portal_token"
        credential = args.mock_token
        print(f"当前运行模式               : Mock 调试模式 ({credential})")
    else:
        session_id = args.session_id
        if not session_id:
            session_id = input("\n请输入从门户获取的 sessionId: ").strip()
        if not session_id:
            print("[ERROR] 未提供 sessionId。如需模拟测试请加 --mock。")
            return 2
        token_param_name = "sessionId"
        credential = session_id
        print(f"当前运行模式               : 真实会话模式 (sessionId={credential})")

    # 1. 检查 4 个 iframe 菜单嵌入页面路由是否正常返回 HTML
    print_header("步骤 1：验证 4 个门户菜单 iframe 页面路由 (/ui/*)")
    ui_paths = [
        ("门户控制台 - 成员与权限", "/ui/members"),
        ("门户控制台 - 工作空间管理", "/ui/workspaces"),
        ("后端管理端 - 用户与租户管理", "/ui/admin/users"),
        ("后端管理端 - 权限与免密审计", "/ui/admin/audit"),
    ]
    for label, path in ui_paths:
        full_ui_url = f"{iam_base}{path}?{token_param_name}={urllib.parse.quote(credential)}"
        try:
            code, html = http_request("GET", f"{iam_base}{path}")
            ok = code == 200 and "parseRouteIntent" in html
            tag = "PASS" if ok else f"FAIL(HTTP {code})"
            print(f"[{tag}] {label:<24} -> {full_ui_url}")
            if not ok:
                print("   提示：请确认服务端已更新为最新版 web_dist/index.html 且服务已重启。")
                return 1
        except Exception as e:
            print(f"[FAIL] 无法访问用户中心 {iam_base}{path}: {e}")
            return 1

    # 2. 模拟 iframe 页面加载后自动发起的换票接口调用
    print_header("步骤 2：测试 iframe 免密换票接口 (/api/v1/sso/exchange-iframe-session)")
    ex_url = f"{iam_base}/api/v1/sso/exchange-iframe-session"
    ex_params: Dict[str, str] = {token_param_name: credential}
    if args.client_id:
        ex_params["clientId"] = client_id
    print(f"-> GET {ex_url}?{urllib.parse.urlencode(ex_params)}")

    try:
        ex_code, ex_text = http_request("GET", ex_url, params=ex_params)
    except Exception as e:
        print(f"[FAIL] 请求用户中心失败: {e}")
        return 1

    print(f"   HTTP {ex_code}")
    payload = try_json(ex_text)
    if not isinstance(payload, dict):
        print("   非 JSON 响应:", str(payload)[:500])
        return 1

    if ex_code != 200 or payload.get("code") != 200:
        print("[FAIL] 换票失败，用户中心返回:")
        print(pretty(payload))
        if portal_base and not args.mock:
            print("\n正在直连门户接口排查原因...")
            probe_portal_direct(portal_base, client_id, salt, credential, check_sync=args.check_sync)
        return 1

    data = payload["data"]
    jwt_token = data["token"]
    ws_id = data.get("default_workspace_id") or ""
    print("[PASS] 换票成功！用户上下文信息：")
    print(f"  - user_id       : {data.get('user_id')}")
    print(f"  - username      : {data.get('username')}")
    print(f"  - account_type  : {data.get('account_type')}")
    print(f"  - role_code     : {data.get('role_code')}")
    print(f"  - tenant_id     : {data.get('tenant_id')} ({data.get('tenant_name')})")
    print(f"  - default_ws_id : {ws_id}")
    print(f"  - internal JWT  : {jwt_token[:32]}...")

    headers = {"Authorization": f"Bearer {jwt_token}"}

    # 3. 验证用换得的内部 JWT 能否正常拉取页面初始化数据
    print_header("步骤 3：验证页面初始化数据接口（工作空间 & 成员树）")
    ws_code, ws_text = http_request("GET", f"{iam_base}/api/v1/perm/workspace/list", headers=headers)
    print(f"-> GET /api/v1/perm/workspace/list : HTTP {ws_code}")
    if ws_code == 200:
        ws_json = try_json(ws_text)
        ws_list = (ws_json.get("data") or []) if isinstance(ws_json, dict) else []
        print(f"   [PASS] 共有工作空间 {len(ws_list)} 个")
        if not ws_id and ws_list:
            ws_id = ws_list[0].get("workspace_id", "")
    else:
        print("   [FAIL]", ws_text[:400])
        return 1

    tree_code, tree_text = http_request("GET", f"{iam_base}/api/v1/uc/sub-account/tree", headers=headers)
    print(f"-> GET /api/v1/uc/sub-account/tree : HTTP {tree_code}")
    if tree_code != 200:
        print("   [FAIL]", tree_text[:400])
        return 1
    print("   [PASS] 企业成员与角色树拉取成功")

    # 4. 可选：验证跨平台免密跳传票据签发
    if args.check_jump:
        print_header("步骤 4：验证跨平台免密跳传票据签发 (/api/v1/auth/jump-ticket/issue)")
        if not ws_id:
            print("[SKIP] 当前用户无默认工作空间 ID，跳过跳传票据测试。")
        else:
            j_code, j_text = http_request(
                "POST",
                f"{iam_base}/api/v1/auth/jump-ticket/issue",
                headers=headers,
                json_body={"target_platform": args.target_platform, "workspace_id": ws_id},
            )
            print(f"-> POST /api/v1/auth/jump-ticket/issue : HTTP {j_code}")
            if j_code == 200:
                j_json = try_json(j_text)
                j_data = (j_json.get("data") or {}) if isinstance(j_json, dict) else {}
                ticket_str = j_data.get("jump_ticket", "")
                print(f"   [PASS] 跳传票据签发成功 (有效期 {j_data.get('expires_in')}s): {ticket_str[:36]}...")
            else:
                print("   [WARN] 跳传票据签发返回:", j_text[:400])

    if args.probe_portal and portal_base and not args.mock:
        probe_portal_direct(portal_base, client_id, salt, credential, check_sync=args.check_sync)

    print_header("验收总结")
    print("[ALL PASS] iframe 页面路由、门户会话换票及页面核心数据接口全部通过！")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="测试门户 iframe 嵌入跳转与会话换票全链路（纯标准库）")
    parser.add_argument("--iam-base", default="", help="用户中心服务地址，默认 http://127.0.0.1:8001")
    parser.add_argument("--session-id", default="", help="门户真实登录后的 sessionId")
    parser.add_argument("--portal-url", default=None, help="门户认证中心地址（直连排障时用，如 http://10.213.10.228:7301）")
    parser.add_argument("--client-id", default="", help="应用标识 clientId")
    parser.add_argument("--salt", default="", help="MD5 固定盐值，默认 4c4a1c7d52")
    parser.add_argument("--probe-portal", action="store_true", help="直连门户接口打印原始返回（需配 --portal-url 或 .env）")
    parser.add_argument("--check-sync", action="store_true", help="连同测试门户全量用户/企业同步接口")
    parser.add_argument("--check-jump", action="store_true", help="连同测试跨平台 jump_ticket 签发")
    parser.add_argument("--target-platform", default="MODEL_ENGINE", help="跳传测试目标平台编码")
    parser.add_argument("--mock", action="store_true", help="使用本地 Mock token 测试（无需真实 sessionId）")
    parser.add_argument("--mock-token", default="token_p_9001_zhangsan", help="Mock 模式使用的测试凭证")
    args = parser.parse_args()
    return run_verify(args)


if __name__ == "__main__":
    sys.exit(main())
