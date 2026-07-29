"""admin 路由子模块包(QF-P3-3c 拆分)。

原 ``admin/routes.py``(3510 行 / 56 端点)按资源域拆分为 12 个子模块 +
``_shared.py`` 共享层。聚合点 ``admin/routes.py`` 通过 ``include_router``
挂载全部子模块,保持 ``from admin.routes import admin_router`` 签名不变。
"""
