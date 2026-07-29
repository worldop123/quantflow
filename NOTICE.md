# NOTICE — 第三方开源依赖许可证声明

本文件声明本项目(`cc`,加密货币全自动 AI 交易 SaaS 平台)直接依赖的开源项目
及其许可证。所有依赖均通过 `backend/pyproject.toml` 显式声明,版本下界见对应
`>=` 约束。

## 许可证合规策略

1. **优先选择宽松许可证**:本平台所有新增依赖均采用 MIT / BSD / Apache-2.0 等
   许可证,允许商业闭源使用,无传染性义务。
2. **GPL / LGPL 隔离使用**:若必须引入 GPL/LGPL 组件(本平台当前未直接引入),
   采用"独立进程隔离"方式调用(子进程 / RPC / REST),不与本平台代码静态或动态
   链接,以规避传染性义务。本平台目前**未直接依赖任何 GPL/LGPL 组件**。
3. **规避已废弃项目**:以下项目因长期未维护 / 已废弃 / 已知 bug,本平台**不使用**,
   改用维护活跃的等价替代:
   - `pandas-ta`:已停止维护(2022 年起无更新),改用 `ta`(活跃维护,纯 Python);
   - `finta`:维护停滞,改用 `ta`;
   - `pyfolio`:已被 Quantopian 官方废弃,改用 `quantstats`;
   - `empyrical`:同上,改用 `quantstats` 内置指标计算;
   - `cryptofeed`:聚合行情接入维护不活跃,本平台使用 `ccxt` + 自研行情总线
     (`backend/market_data/`)替代;
   - `ta-lib`(C 库版):需编译 C 依赖,部署门槛高,本平台不强制,以 `ta`
     (纯 Python)作为默认实现;`ta-lib-python`(Python 绑定)仅在用户自行安装时
     可选启用,不作为本平台的硬依赖。
4. **适配层封装**:所有第三方库调用均通过 `backend/common/` 下的适配层封装
   (`indicators.py` / `performance.py` / `onchain.py`),业务代码不直接 import
   第三方库,便于后续替换或升级。

## 直接依赖清单

### 核心框架

| 项目 | 版本下界 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [fastapi](https://github.com/tiangolo/fastapi) | 0.115.5 | MIT | Web 框架 |
| [uvicorn](https://github.com/encode/uvicorn) | 0.32.1 | BSD-3-Clause | ASGI 服务器 |
| [pydantic](https://github.com/pydantic/pydantic) | 2.10.2 | MIT | 数据校验 |
| [pydantic-settings](https://github.com/pydantic/pydantic-settings) | 2.6.1 | MIT | 配置管理 |
| [sqlalchemy](https://github.com/sqlalchemy/sqlalchemy) | 2.0.36 | MIT | ORM |
| [asyncpg](https://github.com/MagicStack/asyncpg) | 0.30.0 | Apache-2.0 | PostgreSQL 异步驱动 |
| [alembic](https://github.com/sqlalchemy/alembic) | 1.14.0 | MIT | 数据库迁移 |
| [redis](https://github.com/redis/redis-py) | 5.2.0 | MIT | Redis 客户端 |
| [httpx](https://github.com/encode/httpx) | 0.27.2 | BSD-3-Clause | HTTP 客户端 |

### 交易 / 行情 / 数据

| 项目 | 版本下界 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [ccxt](https://github.com/ccxt/ccxt) | 4.4.42 | MIT | 交易所统一接口 |
| [aiokafka](https://github.com/aio-libs/aiokafka) | 0.11.0 | Apache-2.0 | Kafka 异步客户端 |

### 数据质量 / 技术指标 / 绩效 / 通知 / 链上(Task 25 / 26 新增)

| 项目 | 版本下界 | 许可证 | 用途 | 适配层 |
| --- | --- | --- | --- | --- |
| [pandera](https://github.com/unionai-oss/pandera) | 0.20 | MIT | DataFrame schema 校验(K 线字段类型+范围) | `backend/data_quality/cleaner.py` |
| [pyod](https://github.com/yzhao062/pyod) | 2.0 | BSD-2-Clause | 异常检测(价格突刺 / 量为负,ECOD / IQR) | `backend/data_quality/cleaner.py` |
| [ta](https://github.com/bukosabino/ta) | 0.11 | MIT | 纯 Python 技术指标(RSI / MACD / EMA / SMA / BOLL / ATR / STOCH / ADX) | `backend/common/indicators.py` |
| [quantstats](https://github.com/ranaroussi/quantstats) | 0.0.62 | MIT | 绩效报告(HTML / PDF,替代手写绩效) | `backend/common/performance.py` |
| [apprise](https://github.com/caronc/apprise) | 1.8 | MIT | 100+ 通知渠道抽象层(邮件 / Telegram / Webhook / 飞书 等) | `backend/notifications/`(后续接入) |
| [web3.py](https://github.com/ethereum/web3.py) | 6.0 | MIT | 链上数据(大额转账 / 链上指标) | `backend/common/onchain.py` |
| [pandas](https://github.com/pandas-dev/pandas) | 2.2.0 | BSD-3-Clause | DataFrame(pandera / quantstats 间接依赖,显式声明版本下界) | 多处使用 |

### 算法 / 强化学习 / 进化

| 项目 | 版本下界 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [gymnasium](https://github.com/Farama-Foundation/Gymnasium) | 0.29.1 | MIT | RL 环境 API |
| [stable-baselines3](https://github.com/DLR-RM/stable-baselines3) | 2.3.0 | MIT | RL 算法实现 |
| [deap](https://github.com/DEAP/deap) | 1.4.0 | LGPL-3.0-or-later | 遗传算法框架 |

#### LGPL 组件隔离使用说明

`deap`(LGPL-3.0-or-later)是本平台**唯一**直接依赖的弱传染性许可证组件。
LGPL 允许通过"动态链接 / 独立进程 / 标准导入"方式使用而无需开源本平台代码,
但需满足以下条件:

1. **保持 deap 独立**:本平台仅以 Python `import deap` 方式调用,未对 deap
   源码进行修改;deap 作为独立的第三方包通过 pip / uv 安装,与本平台代码物理隔离;
2. **提供 deap 源码与许可证**:用户可自行通过 `pip show deap` 获取源码位置,
   deap 仓库地址 https://github.com/DEAP/deap ;
3. **允许独立升级 / 替换**:用户可自行升级或替换 deap 版本,本平台仅在
   `backend/ai/evolution/ga_optimizer.py` 中调用其公开 API,无硬绑定;
4. **未静态 / 动态链接到本平台二进制**:Python 解释器在运行时按需加载 deap,
   不构成"链接"关系。

如未来希望完全规避 LGPL,可替换为 `geneticalgorithm`(MIT)或自研轻量 GA。

### 安全 / 鉴权

| 项目 | 版本下界 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [python-jose](https://github.com/mpdavis/python-jose) | 3.3.0 | MIT | JWT |
| [passlib](https://github.com/excitedleigh/passlib) | 1.7.4 | BSD-3-Clause | 密码哈希 |
| [bcrypt](https://github.com/pyca/bcrypt) | 4.0 | Apache-2.0 | bcrypt 哈希后端 |
| [cryptography](https://github.com/pyca/cryptography) | 43.0.0 | Apache-2.0 OR BSD-3-Clause | 加密原语 |
| [email-validator](https://github.com/JoshData/python-email-validator) | 2.2.0 | Unlicense | 邮箱校验 |

### 可观测性 / 工具

| 项目 | 版本下界 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [prometheus-client](https://github.com/prometheus/client_python) | 0.21.0 | Apache-2.0 | 指标采集 |
| [python-multipart](https://github.com/Kludex/python-multipart) | 0.0.17 | Apache-2.0 | 表单解析 |

### 开发依赖(`dev` group)

| 项目 | 版本下界 | 许可证 | 用途 |
| --- | --- | --- | --- |
| [ruff](https://github.com/astral-sh/ruff) | 0.7.4 | MIT | Linter / Formatter |
| [mypy](https://github.com/python/mypy) | 1.13.0 | MIT | 类型检查 |
| [pytest](https://github.com/pytest-dev/pytest) | 8.3.3 | MIT | 测试框架 |
| [pytest-asyncio](https://github.com/pytest-dev/pytest-asyncio) | 0.24.0 | MIT | 异步测试 |
| [pip-audit](https://github.com/pypa/pip-audit) | 2.7.0 | Apache-2.0 | 依赖 CVE 扫描 |
| [safety](https://github.com/pyupio/safety) | 3.2.0 | MIT | 依赖漏洞扫描备选 |
| [bandit](https://github.com/PyCQA/bandit) | 1.7.10 | Apache-2.0 | SAST 静态安全扫描 |
| [locust](https://github.com/locustio/locust) | 2.31.0 | MIT | 压测引擎 |
| [websockets](https://github.com/python-websockets/websockets) | 13.0 | BSD-3-Clause | WS 压测 |

## 替代关系映射(规避已废项目)

| 已规避项目 | 原因 | 本平台替代方案 |
| --- | --- | --- |
| `pandas-ta` | 长期停止维护(2022 起无更新),已知 bug 未修 | `ta`(活跃维护)+ `backend/common/indicators.py` 适配层,辅以 `backend/ai/rules/base_strategy.py` 纯 Python 兜底 |
| `finta` | 维护停滞,文档少 | 同上,使用 `ta` |
| `pyfolio` | Quantopian 已解散,官方废弃 | `quantstats` + `backend/common/performance.py` 适配层 |
| `empyrical` | 同上(Quantopian 生态) | `quantstats` 内置指标计算,封装于 `compute_metrics()` |
| `cryptofeed` | 聚合行情维护不活跃,配置复杂 | `ccxt` + 自研行情总线 `backend/market_data/` |
| `ta-lib`(C 库) | 需编译 C 依赖,部署门槛高 | `ta`(纯 Python);用户可自行安装 `ta-lib-python` 可选启用 |

## 许可证文本

各依赖的完整许可证文本请查阅对应项目仓库的 `LICENSE` 文件。本平台在分发时
将在最终发布包中附带所有直接依赖的许可证副本(通过 `pip-licenses` 工具生成)。

生成命令(开发环境):

```bash
cd backend && pip-licenses --format=markdown --output-file=THIRD_PARTY_LICENSES.md
```

---

最后更新:2026-07-23
