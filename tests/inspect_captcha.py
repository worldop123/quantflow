"""临时脚本:检查 captcha SVG 格式,确认算术题解析方式。"""
import json
import urllib.request
import base64

BASE = "http://localhost:8000"


def main():
    req = urllib.request.Request(BASE + "/api/auth/captcha")
    r = urllib.request.urlopen(req)
    d = json.loads(r.read())
    print("captcha_id:", d.get("captcha_id"))
    print("captcha_type:", d.get("captcha_type"))
    print("enabled:", d.get("enabled"))
    svg_b64 = d.get("svg_base64", "")
    if svg_b64:
        svg = base64.b64decode(svg_b64).decode("utf-8")
        print("svg length:", len(svg))
        print("svg preview (first 800 chars):")
        print(svg[:800])
        # 提取所有 <text> 内容
        import re
        texts = re.findall(r"<text[^>]*>([^<]*)</text>", svg)
        print("\ntext elements:", texts)


if __name__ == "__main__":
    main()
