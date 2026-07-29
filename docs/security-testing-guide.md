# 安全测试与渗透测试指南

> 任务来源:QF-P3-6(2026-07-26)
> 覆盖范围:captcha 三种模式配置 + OWASP ZAP DAST 扫描方法 + OWASP Top 10 静态测试方法
> 关联文件:`backend/saas/captcha_service.py` / `scripts/zap_dast_scan.py` /
> `scripts/penetration_test.py` / `tests/security/test_owasp_top10.py`
> `.github/workflows/security-dast.yml` / `.github/workflows/security.yml`

---

## 目录

1. [Captcha 三种 Provider 模式](#1-captcha-三种-provider-模式)
2. [OWASP ZAP DAST 动态扫描](#2-owasp-zap-dast-动态扫描)
3. [OWASP Top 10 静态安全测试](#3-owasp-top-10-静态安全测试)
4. [基础渗透测试脚本](#4-基础渗透测试脚本)
5. [CI/CD 集成](#5-cicd-集成)
6. [漏洞处置流程](#6-漏洞处置流程)

---

## 1. Captcha 三种 Provider 模式

### 1.1 概述

系统支持三种 captcha provider,通过 ``settings.captcha_provider`` 切换(默认 ``arithmetic``,
向后兼容 solo-018 行为)。三种模式可平滑切换,无需改业务代码:

| Provider | 实现方式 | 抗机器人强度 | 外部依赖 | 适用场景 |
|---|---|---|---|---|
| ``arithmetic`` | 本地 SVG 算术(2+3=?)+ Redis hash 校验(solo-018) | 弱(对 OCR 脚本有效,对定向 ML 攻击弱) | 无 | 默认 / 开发 / 小规模 SaaS |
| ``hcaptcha`` | hCaptcha siteverify API(https://api.hcaptcha.io/siteverify) | 强(行为分析 + 视觉挑战) | hCaptcha 账户(免费层 1000 次/月) | 公开注册 / 反爬严格场景 |
| ``turnstile`` | Cloudflare Turnstile siteverify API(https://challenges.cloudflare.com/turnstile/v0/siteverify) | 强(Cloudflare 风控 + 无感挑战) | Cloudflare 账户(免费无限次) | 已用 Cloudflare / 追求用户体验(无挑战) |

### 1.2 配置字段(``backend/common/config.py`` ↔ ``.env``)

| settings 字段 | .env 变量 | 类型 | 默认 | 说明 |
|---|---|---|---|---|
| ``captcha_enabled`` | ``CAPTCHA_ENABLED`` | bool | ``true`` | 总开关;false 时前端不渲染 CaptchaWidget,后端 ``verify_captcha`` 直接返回 True |
| ``captcha_provider`` | ``CAPTCHA_PROVIDER`` | Literal["arithmetic","hcaptcha","turnstile"] | ``"arithmetic"`` | provider 路由(QF-P3-6) |
| ``captcha_type`` | ``CAPTCHA_TYPE`` | Literal["arithmetic","image"] | ``"arithmetic"`` | arithmetic 模式下的子类型(算术 / 4 位字母数字) |
| ``captcha_length`` | ``CAPTCHA_LENGTH`` | int | 4 | image 模式字符数 |
| ``captcha_ttl_sec`` | ``CAPTCHA_TTL_SEC`` | int | 300 | arithmetic 模式 Redis hash TTL |
| ``hcaptcha_site_key`` | ``HCAPTCHA_SITE_KEY`` | str | "" | hCaptcha site key(嵌入前端 widget) |
| ``hcaptcha_secret_key`` | ``HCAPTCHA_SECRET_KEY`` | str | "" | hCaptcha secret(后端 siteverify 用) |
| ``turnstile_site_key`` | ``TURNSTILE_SITE_KEY`` | str | "" | Turnstile site key |
| ``turnstile_secret_key`` | ``TURNSTILE_SECRET_KEY`` | str | "" | Turnstile secret |

### 1.3 切换示例

#### 1.3.1 默认(arithmetic,开箱即用)

```env
CAPTCHA_ENABLED=true
CAPTCHA_PROVIDER=arithmetic
CAPTCHA_TYPE=arithmetic
```

#### 1.3.2 切到 hCaptcha

1. 申请:https://dashboard.hcaptcha.com/signup(免费层 1000 次/月)
2. 在 hCaptcha 后台创建 site,获得 site_key + secret_key
3. 配置 ``.env``:

   ```env
   CAPTCHA_ENABLED=true
   CAPTCHA_PROVIDER=hcaptcha
   HCAPTCHA_SITE_KEY=<your-site-key>
   HCAPTCHA_SECRET_KEY=<your-secret-key>
   ```

4. **前端适配**(本任务未改,留作后续任务):
   - ``frontend/components/auth/captcha-widget.tsx`` 需新增 hCaptcha widget 渲染分支
     (基于 ``captcha_provider === "hcaptcha"`` 走 hCaptcha JS SDK,提交 ``hcaptcha_response`` token)
   - ``frontend/lib/api.ts`` 的 ``authApi.login/register`` 需把 captcha_answer 字段改为 hCaptcha token

#### 1.3.3 切到 Cloudflare Turnstile

1. 申请:https://dash.cloudflare.com/?to=/:/turnstile/(免费无限次,Cloudflare 账户即可)
2. 创建 Turnstile widget,获得 site_key + secret_key
3. 配置 ``.env``:

   ```env
   CAPTCHA_ENABLED=true
   CAPTCHA_PROVIDER=turnstile
   TURNSTILE_SITE_KEY=<your-site-key>
   TURNSTILE_SECRET_KEY=<your-secret-key>
   ```

4. **前端适配**:同 1.3.2,改用 Turnstile JS SDK,提交 ``cf-turnstile-response`` token

### 1.4 后端校验流程(``backend/saas/captcha_service.py``)

``verify_captcha(captcha_id, answer)`` 按 ``settings.captcha_provider`` 路由:

```python
if not settings.captcha_enabled:
    return True  # 降级放行

provider = settings.captcha_provider
if provider == "hcaptcha":
    return await verify_hcaptcha(answer)         # answer = hCaptcha token
if provider == "turnstile":
    return await verify_turnstile(answer)         # answer = Turnstile token
# 默认 arithmetic
return _verify_local(captcha_id, answer)          # Redis hash 校验 + 单次使用
```

**降级策略**:
- ``captcha_enabled=False`` → 返回 True(不阻断注册)
- ``provider=hcaptcha/turnstile`` 但 secret 未配置 → 返回 False(**明确拒绝,不静默放行**)
- 第三方 siteverify 网络异常 → 返回 False(避免被外部 API 拖死时静默放行)
- ``provider=arithmetic`` Redis 不可用 → 返回 True(与 oauth state 同款降级,不阻断注册)

### 1.5 申请地址汇总

| Provider | 申请地址 | 免费层额度 | 备注 |
|---|---|---|---|
| hCaptcha | https://dashboard.hcaptcha.com/signup | 1000 次/月 | 行为分析 + 视觉挑战;付费层可定制 |
| Cloudflare Turnstile | https://dash.cloudflare.com/?to=/:/turnstile/ | 无限次 | Cloudflare 账户即可;无感挑战(无视觉谜题) |

---

## 2. OWASP ZAP DAST 动态扫描

### 2.1 概述

DAST(Dynamic Application Security Testing)对运行中的应用发实际 HTTP 请求,
探测 SQL 注入 / XSS / 路径穿越 / 命令注入等漏洞。本系统用 OWASP ZAP 实现:

- 脚本:``scripts/zap_dast_scan.py``
- CI workflow:``.github/workflows/security-dast.yml``(manual trigger only)
- 报告输出:``tests/security/reports/zap-report-{timestamp}.html`` + ``.json``

### 2.2 前置条件

- **ZAP 二进制** 或 **Docker**(任选其一):
  - 本地装 ZAP:https://www.zaproxy.org/download/(macOS:`brew install --cask zap`)
  - 或装 Docker:用镜像 ``owasp/zap2docker-stable``
- **httpx**(脚本依赖):backend venv 已含(``uv sync`` 自动装)
- **目标已运行**:
  - 本地:``docker compose up -d``(cc-backend:8000 + cc-frontend:3000)
  - staging:已部署到 ``https://staging.example.com``

### 2.3 本地运行

```bash
# 默认:扫描前端 3000 + 后端 8000/api/v1,5min,报告到 tests/security/reports/
python scripts/zap_dast_scan.py

# 自定义 target + 时长 + 报告目录
python scripts/zap_dast_scan.py \
  --target http://localhost:3000 \
  --target http://localhost:8000/api/v1 \
  --duration 600 \
  --report-dir tests/security/reports

# 强制用 Docker 镜像(本地未装 zap.sh 时)
python scripts/zap_dast_scan.py --use-docker

# 查看完整参数
python scripts/zap_dast_scan.py --help
```

**输出示例**:

```
============================================================
OWASP ZAP DAST 扫描报告
============================================================
执行时间: 2026-07-26T10:00:00+00:00
ZAP 模式: docker(port=8090)
扫描时长: 312s
目标数: 2
告警总数: 8(其中 High 风险: 1)
HTML 报告: tests/security/reports/zap-report-20260726T100000Z.html
JSON 报告: tests/security/reports/zap-report-20260726T100000Z.json
结论: OK
------------------------------------------------------------
[OK] http://localhost:3000 —— spider=finished ascan=finished alerts=3(high=0)
[OK] http://localhost:8000/api/v1 —— spider=finished ascan=finished alerts=5(high=1)
============================================================
请打开 HTML 报告查看完整漏洞清单与修复建议;
高风险漏洞应在生产发布前修复或确认误报。
```

### 2.4 CI/CD 触发(GitHub Actions manual trigger)

DAST 不在 PR/push 触发(耗时长,且需访问 staging)。手动触发:

1. GitHub 仓库 → Actions → 选 ``Security DAST (OWASP ZAP)`` workflow
2. 点击 ``Run workflow``
3. 填入:
   - ``target_url``:staging URL(如 ``https://staging.example.com``)
   - ``scan_duration``:扫描秒数(默认 600=10min)
   - ``include_api``:是否同时扫描 ``/api/v1``(默认 true)
4. workflow 会:
   - 拉 ``owasp/zap2docker-stable`` 镜像
   - 跑 ``scripts/zap_dast_scan.py --use-docker``
   - 上传 HTML + JSON + ZAP daemon 日志为 artifact(保留 30 天)
   - 在 PR summary 展示告警总数 + 高风险数

**Secret 配置**(staging 需鉴权时):
- ``DAST_AUTH_TOKEN``:staging 的 Bearer token(workflow 中已预留 env)

### 2.5 漏洞分类(ZAP 默认规则集)

ZAP 默认 active scan 规则覆盖 OWASP Top 10:

| 类别 | 检测规则示例 |
|---|---|
| SQL 注入 | SQLi / Blind SQLi / Time-based SQLi |
| XSS | Reflected / Stored / DOM XSS |
| 路径穿越 | Path Traversal / LFI / RFI |
| 命令注入 | OS Command Injection |
| SSRF | Server-Side Request Forgery |
| 反序列化 | Insecure Deserialization |
| 信息泄露 | Directory Listing / Source Code Disclosure / Error Page |
| 弱认证 | Session ID in URL / Cookie without HttpOnly / Weak Cookie |
| CSRF | Missing CSRF token / CSRF Token in URL |
| 头部安全 | Missing X-Frame-Options / X-Content-Type-Options / CSP |
| 组件版本 | Server header version disclosure / Library version disclosure |

---

## 3. OWASP Top 10 静态安全测试

### 3.1 测试套件位置

``tests/security/test_owasp_top10.py``(QF-P3-1 创建,40 case)

```bash
# 在 backend venv 运行
cd backend
uv run pytest tests/security/test_owasp_top10.py -v

# 只跑某类(A01=Broken Access Control)
uv run pytest tests/security/test_owasp_top10.py -v -k "A01"

# 输出 JUnit XML(CI 集成用)
uv run pytest tests/security/test_owasp_top10.py --junitxml=tests/security/reports/owasp-top10.xml
```

### 3.2 覆盖范围(OWASP Top 10 2021)

| 代号 | 类别 | 测试 case 数 | 测试方式 |
|---|---|---|---|
| A01 | Broken Access Control | 5 | 跨租户访问 / 未授权访问受保护端点 / IDOR |
| A02 | Cryptographic Failures | 4 | JWT 弱密钥 / TLS 配置 / 敏感数据明文传输 |
| A03 | Injection | 6 | SQLi / NoSQLi / 命令注入 / LDAP / XPath / Header |
| A04 | Insecure Design | 3 | 业务逻辑漏洞 / 速率限制 / 防重放 |
| A05 | Security Misconfiguration | 4 | 默认凭证 / 错误页信息泄露 / 调试模式 / CORS |
| A06 | Vulnerable Components | 3 | 已知漏洞依赖(pip-audit) |
| A07 | Identification & Auth Failures | 5 | 弱密码 / 用户枚举 / 暴力破解 / 会话固定 |
| A08 | Software & Data Integrity Failures | 3 | 反序列化 / CI/CD 管道完整性 |
| A09 | Security Logging & Monitoring Failures | 4 | 关键事件日志 / 审计日志 / 告警 |
| A10 | SSRF | 3 | URL fetch / DNS rebinding / 内网探测 |

### 3.3 CI 集成

``.github/workflows/security.yml`` 在 push/PR/schedule 触发:

- **dependency-scan**:pip-audit 扫描依赖漏洞
- **sast-bandit**:Bandit SAST 静态扫描(只报 MEDIUM+)
- **secret-scan**:gitleaks 扫描密钥泄露
- **project-vuln-scan**:``backend/security/vuln_scan.py`` 项目内置扫描

**注意**:OWASP Top 10 测试套件(``tests/security/test_owasp_top10.py``)需运行中的后端
(注册 / 登录 / 跨租户访问),不在 CI 跑;本地或 staging 手动跑。

---

## 4. 基础渗透测试脚本

### 4.1 脚本位置

``scripts/penetration_test.py``(QF-P3-1 创建,5 类)

### 4.2 测试范围

| 类别 | 测试方式 | 通过条件 |
|---|---|---|
| SQL 注入 | 注册 slug 注入 ``' OR 1=1 --`` 等 payload | 响应 400/409/422,无 500 / 无 SQL 错误泄露 |
| XSS | API Key label 注入 ``<script>`` payload | 响应不 500,payload 作为字符串处理 |
| 越权 | 租户 A 的 token 访问租户 B 资源 | 403 / 404(拒绝) |
| JWT 篡改 | 篡改签名 / payload 段 | 401 |
| 速率限制 | 超频请求限流端点 | 出现 429 |

### 4.3 运行

```bash
# 默认扫描 http://localhost:8000
python scripts/penetration_test.py

# 自定义后端地址
python scripts/penetration_test.py --base-url http://staging.example.com
```

---

## 5. CI/CD 集成

### 5.1 自动触发(push/PR/schedule)

``.github/workflows/security.yml``:
- **依赖漏洞扫描**(pip-audit):每次 push/PR + 每日 03:00 UTC
- **SAST**(bandit):每次 push/PR,只报 MEDIUM+
- **密钥泄露**(gitleaks):每次 push/PR,扫描全历史
- **项目内置漏洞扫描**(``vuln_scan.py``):每次 push/PR

### 5.2 手动触发(DAST)

``.github/workflows/security-dast.yml``(QF-P3-6 新增):
- **OWASP ZAP DAST**:仅 ``workflow_dispatch``,扫描 staging
- 不在 PR/push 触发(耗时长,需访问 staging)

### 5.3 本地手测(不在 CI)

- ``tests/security/test_owasp_top10.py``:需运行中的后端
- ``scripts/penetration_test.py``:需运行中的后端

---

## 6. 漏洞处置流程

### 6.1 漏洞等级(ZAP 默认)

| 等级 | 处置时限 | 处置方式 |
|---|---|---|
| **High** | 发布前必修 | 立即修复 / 或确认误报并记录理由 |
| **Medium** | 1 个迭代内修复 | 修复 / 加白名单 / 记录跟踪 |
| **Low** | 2 个迭代内修复 | 修复 / 接受风险(记录) |
| **Informational** | 不必修 | 评估是否有信息泄露价值 |

### 6.2 误报处理

ZAP 可能误报(如对 JSON API 的 XSS 检测)。处理方式:
1. 在 HTML 报告中找到误报项
2. 核对请求 / 响应证据
3. 确认误报后在 ``tests/security/reports/false-positive.md`` 记录理由
4. 若 ZAP 规则误报率高,可在 ``scripts/zap_dast_scan.py`` 中调 ``ascan`` 时排除特定规则 ID

### 6.3 漏洞修复闭环

1. 在内部 issue tracker 创建 issue(标注 ZAP report 路径 + alert ID)
2. 修复 → 在 staging 重跑 DAST 验证已消除
3. 关闭 issue 时附 DAST 报告对比(修复前 vs 修复后)

---

## 7. 变更历史

| 日期 | 任务 | 变更 |
|---|---|---|
| 2026-07-26 | QF-P3-6 | 初版:captcha 三模式文档 + ZAP DAST 脚本与 CI workflow + OWASP Top 10 测试方法 + 渗透测试方法 + 漏洞处置流程 |
