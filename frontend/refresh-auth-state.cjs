/* 通过 API 真实登录,刷新 auth-state.json(Playwright storageState 格式)。
 * 用法: node refresh-auth-state.cjs
 * 凭据取自 login-body.json;token 同时注入 localStorage 与 cc_auth cookie(与前端中间件一致)。
 */
const fs = require("fs");
const http = require("http");

const CREDS = JSON.parse(fs.readFileSync("login-body.json", "utf-8"));

function post(url, body) {
    return new Promise((resolve, reject) => {
        const u = new URL(url);
        const req = http.request(
            {
                hostname: u.hostname,
                port: u.port,
                path: u.pathname,
                method: "POST",
                headers: { "Content-Type": "application/json" },
                timeout: 30000,
            },
            (res) => {
                let data = "";
                res.on("data", (c) => (data += c));
                res.on("end", () => {
                    try {
                        resolve({ status: res.statusCode, json: JSON.parse(data) });
                    } catch (e) {
                        reject(new Error(`bad json (${res.statusCode}): ${data.slice(0, 200)}`));
                    }
                });
            }
        );
        req.on("error", reject);
        req.on("timeout", () => req.destroy(new Error("timeout")));
        req.write(JSON.stringify(body));
        req.end();
    });
}

async function main() {
    const res = await post("http://127.0.0.1:8000/api/auth/login", CREDS);
    if (!res.json.access_token) {
        throw new Error(`login failed: ${JSON.stringify(res.json).slice(0, 300)}`);
    }
    const { access_token, refresh_token } = res.json;
    // access token 30 分钟有效;cookie 过期时间对齐 refresh(7 天),浏览器会话内由前端刷新
    const cookieExpires = Math.floor(Date.now() / 1000) + 7 * 24 * 3600;
    const state = {
        cookies: [
            {
                name: "cc_auth",
                value: access_token,
                domain: "localhost",
                path: "/",
                expires: cookieExpires,
                httpOnly: true,
                secure: false,
                sameSite: "Lax",
            },
        ],
        origins: [
            {
                origin: "http://localhost:3000",
                localStorage: [
                    { name: "access_token", value: access_token },
                    { name: "refresh_token", value: refresh_token || "" },
                    { name: "qf_theme", value: "dark-trader" },
                ],
            },
        ],
    };
    fs.writeFileSync("auth-state.json", JSON.stringify(state, null, 2));
    console.log("auth-state.json refreshed, access_token len:", access_token.length);
}

main().catch((e) => {
    console.error("refresh failed:", e.message);
    process.exit(1);
});
