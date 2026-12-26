# EvoQuant 量化研究与选股平台

EvoQuant 围绕单股择时与组合持仓开展策略研究，支持版本对照、模拟成交回放和锁定策略模拟信号查询。股票池覆盖美股和 A 股。

## 双策略研究工作台

[单股持续研究](docs/单股持续研究.md)由本机 Codex 跨批次选择方向。默认计划每天最多 10 批、每批 20 轮。用 `uv run python tools/run_timing_campaign.py show --id timing-continuous-01` 查看状态。运行 `uv run python tools/install_timing_campaign.py` 会注册当前 macOS 用户的定时任务并开始消耗研究额度。网页研究总览可暂停和引导计划，自动研究不能发布策略。

组合专项的[三组试跑与复核](docs/组合多目标探索与三组实验.md)使用固定训练池。运行 `uv run python tools/run_portfolio_exploration.py --plan configs/lab/portfolio-l3.json` 续跑。新课题调用已登录的 Codex，消耗模型额度。已结束的原计划只校验组内归档。三组结束后用 `uv run python tools/audit_portfolio_exploration.py --stress` 检查调仓起点敏感性和随机选股对照。

[组合调仓专项](docs/组合调仓与跨起点评价.md)固定选股规则，比较分批、事件、趋势延留与混合调仓。用 `uv run python tools/run_portfolio_rebalance.py` 接续，三组完成后运行 `uv run python tools/audit_portfolio_rebalance.py` 复核。用 `uv run python tools/diagnose_portfolio_rebalance.py` 独立复算代表方案的单项机制。新批次须另设计划编号，使用本机 Codex 调用额度。

网页有四个一级菜单，分别是研究中心、单股择时、组合持仓和系统管理。系统管理下设数据中心和仅管理员可用的用户管理。Codex 可按预算自动提假设、写公式、回放、复盘，管理员可随时指导、暂停和终止。独立评审与发布决定单独备案。新实验不会替换现有机器人。

准备好[十年窗口的四份行情输入](docs/系统架构设计文档.md#冻结行情和代码对照)后，在仓库根目录运行以下命令。网页与命令行默认共享 `var/lab`，可通过 `EVOQUANT_LAB_ROOT` 配置。第一条无需额外模型调用。第二条需要已登录的 Codex CLI，真实模型研究会消耗账号额度。

```bash
uv run python tools/run_research_study.py run --plan configs/lab/timing.json
uv run python tools/run_research_study.py auto --plan configs/lab/codex-portfolio.json --rounds 1
uv run python tools/run_research_study.py list
```

[L3+ 单股三组实验](docs/单股L3探索与三组实验.md)使用同一训练起点、V2 准入和独立分派。运行 `uv run python tools/run_timing_exploration.py` 接续，研究中心可比较研究效率、分支、成交重合与回撤。新实验需复制计划并更换编号。

在研究中心查看[评价体系研究员的 V2 审计与 V3 候选重评](docs/单股评价体系V3候选与审计.md)。运行 `uv run python tools/run_evaluation_agent.py` 由 Codex 提案，追加 `--plan configs/lab/evaluation-v3.json` 可离线复验。仅输出对照报告，不切换课题规则。

[九个角色与人工引导](docs/研究智能体分工与任务书.md) · [研究架构](docs/多智能体研究架构.md) · [本轮验收与限制](docs/双策略研究验收.md)

[动态仓位与历史数据复核](docs/动态仓位与历史数据复核.md)记录两轮 Codex 实验和四组机制对照。在研究中心查找 `recovery-codex` 或 `recovery-pairs`。离线运行 `uv run python tools/run_recovery_study.py` 和 `uv run python tools/compare_recovery_accounts.py --record` 可生成对照与逐股复核摘要。组合线另有[训练池审计](docs/训练股票池覆盖审计.md)和 [SEC 申报核对](docs/历史成分资料来源.md)。

在研究中心搜索 `staged-recovery` 查看[分阶段恢复仓位与数据影响](docs/分阶段恢复仓位与数据影响.md)。运行 `uv run python tools/run_staged_recovery.py` 可复验四组策略。[训练数据核查](docs/训练数据修复队列.md)只列候选，不回填行情。

历史成分清单通过 `uv run python tools/universe_history.py check 文件.jsonl --market US` 预检，另有 import 和 export 两个子命令。先核对[数据格式与已知日](docs/数据库设计文档.md#universe-history)。缺历史资料的组合只能做固定股票池诊断。用 `uv run python tools/plan_training_repairs.py --audit-history` 生成[历史资料缺口报告](docs/历史资料缺口核验.md)，可指定成分、事件、行情旁证和到账文件逐项核对。

用 `uv run python tools/evaluate_studies_v2.py` 对[历史训练版本做 V2 离线重评](docs/单股评价体系V2与历史重评.md)，生成跨课题比较表和逐版本能力档案，保留研究中心原有准入和锁定。

单股任务书可选 `"evaluation": "v2"`。用[试跑任务与命令](docs/研究智能体分工与任务书.md#让-v2-驱动单股迭代)先复现对照，再按六项能力和硬门槛自动迭代。实验只锁定供审阅的版本。

[V2 四轮试跑结果及复验步骤](docs/单股V2分阶段恢复试跑.md) · [桌面接续方式](docs/研究智能体分工与任务书.md#桌面会话接续)

## 主要功能

- **单股择时**　比较各版的建仓、加减仓与退出决策。逐股回放使用所选版本的训练成交，股票池使用已选用的模拟策略。
- **组合持仓**　按选定课题和版本查看组合选股、持仓、调仓计划、净值与回撤。
- **股票池**　在「单股择时 → 股票池与每日信号」按市场、自选、收藏、关键词或收盘信号筛选股票，点击「买卖点」回看模拟策略的成交和 K 线。池内股票直接加入共享自选，池外股票校验行情后入池。星标仅影响自己的收藏。
- **课题回放**　按研究课题和版本核对训练股的逐笔成交、账户净值、组合持仓与收益归因。
- **数据管理**：同步行情、检查覆盖率和缺口，查看任务进度、心跳、取消及重试记录。
- **用户管理**：提供登录、会话和角色管理，管理员可以维护普通用户。

本地美股默认模拟策略已选用 `trend-participation-10` 第 10 轮 `7f0414a7a01cbc3188c8`。States 87 仍用于训练对照。规则和参数见[策略与指标](docs/策略与指标.md)。

机器人信号用于研究，回测仓位为模拟结果。平台不接入券商交易接口、不自动下单，基本面数据和支撑压力分析尚待补建。

## 本地启动

需要 Python 3.11 及以上版本、`uv`、Node.js 20 及以上版本，以及已配置的 PostgreSQL 数据库。

在项目根目录加载私密数据库配置并启动后端：

```bash
# 配置文件包含私密信息，不提交到版本库
set -a
source ../.secrets/stock_quantification.env
set +a
uv sync --extra dev
uv run uvicorn evoquant.api:create_app --factory --host 127.0.0.1 --port 8000 --reload
```

另开终端启动前端：

```bash
cd frontend
npm install
npm run dev -- --port 5173 --strictPort
```

- 管理台地址：[http://127.0.0.1:5173](http://127.0.0.1:5173)
- 后端接口地址：[http://127.0.0.1:8000](http://127.0.0.1:8000)

源码启动不会自动读取环境文件，启动前需按上述步骤加载配置。数据库账号和配置方式见[项目数据库配置](../项目数据库配置.md)。

本地开发使用应用工厂启动，自动调度由 NAS 负责。开发环境连接 NAS 业务库，写操作会同步反映在线上。全量测试在 NAS 临时容器中运行，使用独立测试库。

## NAS 容器部署

日常开发直接运行源码。正式发布时从当前项目目录构建前后端镜像，上传到 NAS，再使用 [NAS Compose 配置](deploy/部署配置.yml) 更新应用容器。线上访问 [quant.yanyx.cn](https://quant.yanyx.cn)。构建、上传、验收和回滚见 [NAS 部署指南](docs/NAS部署指南.md)。

## 行情来源

美股日线依次尝试 Yahoo Finance、长桥和 Tiingo（长桥需配置 OpenAPI 凭据）；A 股主要使用 BaoStock，Yahoo Finance 作为备用。安装、同步和日常操作见[平台使用指南](docs/平台使用指南.md)。

## 研究输入和正式机器人

默认窗口为 `var/research/windows/us-10y-available`，其 `inputs/` 下需要 `manifest.json`、`us-repaired.csv`、`vix-research.csv` 和 `etf-benchmarks.csv`。研究中心只读取 `var/lab` 课题，不需要单独生成实验基线。窗口与策略决定快照，执行协议另行校验。已完成课题仍可回放，协议变更后使用新课题编号运行。

用 `uv run python tools/refresh_study_signals.py --check-locked --replay` 离线核对普通及 V2 锁定模型的训练成交与目标。使用 `uv run python tools/refresh_study_signals.py --daily` 跟踪已选定的模拟版本。macOS 可用 `uv run python tools/install_daily_signals.py` 安装独立任务。模拟快照默认在 `var/research/published.json`。参见[预览与发布](docs/平台使用指南.md#正式机器人预览与发布)和[快照索引](docs/策略与指标.md#正式机器人快照索引)。研究和人工审批不会自动发布。

## 外部智能体调用

外部智能体按课题提交公式，网页提供过程、训练回放及管理员控制。接入方式见[智能体调用指南](docs/接口设计文档.md#agent-api)。

## 测试与检查

本机运行 `uv run tools/run_nas_tests.py`，在 NAS 上执行当前源码的全部后端测试。无需在本机启动 PostgreSQL，也无需给本机配置测试库密码。首次或依赖变更时需要本机 Docker，准备步骤见 [NAS 测试](docs/NAS部署指南.md#后端全量测试)。仅在本机执行 `uv run --extra dev pytest -q` 时，未配置独立测试库的用例会跳过。

```bash
uv run tools/run_nas_tests.py
(cd frontend && node --test --test-concurrency=1 tests/*.test.mjs && npm run typecheck && npm run build)
uv run python tools/export_openapi.py --check
git diff --check
```

## 项目文档

从[文档中心](docs/README.md)查看现行说明，包括平台使用、系统架构、数据库、接口、策略与指标以及 NAS 部署。开发约定见[项目开发规范](AGENTS.md#development)。
