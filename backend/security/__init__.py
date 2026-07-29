"""安全审计模块:API Key 审计 / 越权检测 / 操作审计中间件 / 依赖漏洞扫描。

子模块:
- ``apikey_audit``:交易所 API Key 加密 / 脱敏 / 权限 / IP 白名单审计。
- ``authz_checker``:请求级越权检测(跨租户访问拦截)。
- ``audit_middleware``:FastAPI 中间件,自动记录写操作审计日志。
- ``vuln_scan``:依赖漏洞扫描(pip-audit / safety)。
"""
