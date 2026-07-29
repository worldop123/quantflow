"""获取登录 cookie 供 Playwright 注入。"""
import urllib.request, json, sys

data = json.dumps({"email": "xloin888@163.com", "password": "QuantFlow2026!"}).encode()
req = urllib.request.Request(
    "http://localhost:8000/api/auth/login",
    data=data,
    headers={"Content-Type": "application/json"},
)
try:
    resp = urllib.request.urlopen(req)
    cookies = resp.headers.get_all("Set-Cookie")
    for c in cookies:
        if c.startswith("cc_auth="):
            # 提取 cc_auth=xxx 部分
            token = c.split(";")[0]
            print(token)
            sys.exit(0)
    print("ERROR: no cc_auth cookie", file=sys.stderr)
    sys.exit(1)
except Exception as e:
    print(f"ERROR: {e}", file=sys.stderr)
    sys.exit(1)
