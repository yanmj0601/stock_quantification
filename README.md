# EvoQuant

EvoQuant 管理美股和 A 股行情，供 Codex 研究和团队讨论使用。

[文档中心](docs/README.md) · [平台使用指南](docs/平台使用指南.md) · [数据仓库指南](docs/数据仓库指南.md) · [项目开发规范](AGENTS.md#development)

## 策略运行

[模拟账户](https://quant.yanyx.cn/#/paper)使用同一个后台和行情库。管理员可按策略启停，登录用户可按交易日查看持仓、成交、指令和收益。新版本默认暂停，不会操作真实资金。参见[账户口径](docs/平台使用指南.md#策略运行)和[发布步骤](docs/NAS部署指南.md#发布模拟策略)。

## 开始研究

1. 管理员在「研究中心」创建课题，说明要解决的问题与已有证据。
2. 点击「复制给 Codex」，将内容发送到本项目的 Codex 会话。主会话决定下一步研究方向，按需分工。
3. 在后台查看记录的方案、发现和结论。管理员可回复具体记录，Codex 下次读取课题时查看留言。

网页负责协作，不自动启动模型。接续课题、使用命令或定位进度不同步时，参见 [Codex 自主研究与后台协作](docs/Codex自主研究与后台协作.md)。

按策略从仓库导出研究日线可用 `uv run python tools/replay_strategy.py freeze --help`，再用 `replay` 离线复算。重要实验可用 `uv run python tools/experiments.py` 保存输入、脚本摘要和报告。研究中心可对照收益、回撤及典型交易。模拟账户可用 `uv run python tools/research_log.py feedback 策略编号` 查看近期情况，用 `uv run python tools/replay_strategy.py verify 策略编号` 只读复核。详见[实验管理与一致性验证](docs/实验管理与一致性验证.md)。

## 本地启动

需要 Python 3.11 及以上版本、`uv`、Node.js 20 及以上版本，以及已配置的 PostgreSQL 数据库。

**本机使用共享业务库，写入会直接影响线上数据。** 测试请使用下方独立测试环境。数据库账号与环境文件见[项目数据库配置](../项目数据库配置.md)。新库还需准备[初始管理员配置](docs/NAS部署指南.md#环境与首次启动)。

在项目根目录加载数据库环境并启动后端。

```bash
# 配置文件包含私密信息，不提交到版本库
set -a
source ../.secrets/stock_quantification.env
set +a
uv sync --extra dev
uv run uvicorn evoquant.api:create_app --factory --host 127.0.0.1 --port 8000 --reload
```

前端使用 React、TypeScript 和 Vite，样式由项目 CSS 提供。另开终端安装依赖并启动前端。

```bash
cd frontend
npm install
npm run dev -- --port 5173 --strictPort
```

- 管理台地址：[http://127.0.0.1:5173](http://127.0.0.1:5173)
- 后端接口地址：[http://127.0.0.1:8000](http://127.0.0.1:8000)

源码不会自动加载环境文件。本机只启动接口。共享库中的排程仅由 NAS 持有，生产入口也要求 NAS 部署环境显式指定调度角色。不要把 NAS 的调度角色复制到本机。每日全市场扫描、盘前复核及十年历史补录都在 NAS 执行。

## 测试与检查

本机快速测试用 `uv run --extra dev pytest -q`。未配置独立 `EVOQUANT_TEST_DB_URL` 时，依赖数据库的用例会跳过。全量验证在 NAS 的隔离容器中创建临时 PostgreSQL，首次准备见 [NAS 测试](docs/NAS部署指南.md#后端全量测试)。

```bash
uv run tools/run_nas_tests.py
(cd frontend && npm run typecheck && npm run build && node --test --test-concurrency=1 tests/*.test.mjs)
uv run python tools/export_openapi.py --check
git diff --check
```

## 发布与恢复

发布目标是 NAS，入口为 [quant.yanyx.cn](https://quant.yanyx.cn)。本机构建镜像后上传，按[部署指南](docs/NAS部署指南.md)核对配置、更新容器和验收。查看早期材料请按[历史资料索引](docs/NAS部署指南.md#查找历史资料)定位，原始行情与实验数据不在 Git 中。
