import urllib.request, json

data = json.dumps({"email": "xloin888@163.com", "password": "QuantFlow2026!"}).encode()
req = urllib.request.Request(
    "http://localhost:8000/api/auth/login",
    data=data,
    headers={"Content-Type": "application/json"},
)
try:
    resp = urllib.request.urlopen(req)
    print("status:", resp.status)
    print("set-cookie:", resp.headers.get_all("Set-Cookie"))
    print("body:", resp.read().decode()[:300])
except urllib.error.HTTPError as e:
    print("HTTPError:", e.code, e.read().decode()[:300])
