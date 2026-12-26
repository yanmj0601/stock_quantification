# Agent 项目开发规范与文档按需延迟加载索引 (AGENTS.md)

本文件是 Agent 访问本工程（`stock_quantification`）的首要入口与路由中心。
遵循**按需延迟加载（Lazy Loading）**原则：Agent **无需**一次性通读全部文档，而应在接到具体任务时，根据下述索引表的「适用场景与触发条件」精确定位并按需读取（`view_file`）对应文档，避免上下文过载。

---

## 1. 核心约定与维护规范

- **沟通语言**：默认使用中文与用户沟通、编写代码注释及技术文档。
- **文档维护规范**：修改产品流程、架构、数据结构（DDL）、API、策略算法或前端页面时，必须在同一变更中更新 `docs/` 下对应现行文档及 `docs/openapi.json`、`docs/sql/初始化.sql` 等生成契约。具体映射规则见 [docs/开发规范文档.md](#development)。
- **通用开发部署流程**：遵循父目录 [统一开发部署流程](../统一开发部署流程.md) 的统一标准（本地开发 → 本地测试 → 本地构建镜像 → 上传部署主机 → 容器更新验收）。本工程特有配置见 [docs/NAS部署指南.md](docs/NAS部署指南.md)。
- **核心技术栈与命令**：
  - 后端：Python 3.11+ / FastAPI / psycopg2 (PostgreSQL) / uv
  - 前端：React / TypeScript / Vite / TailwindCSS
  - 运行与测试命令：
    - 后端依赖同步：`uv sync --extra dev`
    - 后端全量测试：`uv run tools/run_nas_tests.py`，本机快速检查用 `uv run --extra dev pytest -q`，未配置独立测试库时会跳过数据库集成用例
    - 导出/校验 API 契约：`uv run python tools/export_openapi.py --check`
    - 前端构建与测试：`cd frontend && npm install && npm run build`

---

## 2. 文档按需延迟加载索引 (Lazy-Loading Documentation Index)

请根据当前任务的具体领域，按需加载（`view_file`）下述相对路径文档：

### 2.1 核心架构与系统设计（必读契约类）

| 相对路径 | 适用场景与触发条件 (When to load) | 核心摘要 |
|---|---|---|
| [docs/README.md](docs/README.md) | 了解工程全局概貌、线上 NAS 访问地址、近期版本动态及文档全景导航 | 文档中心总览，提供各角色文档索引、线上 NAS/PostgreSQL 集中库地址及近期更新概要。 |
| [docs/系统架构设计文档.md](docs/系统架构设计文档.md) | 涉及技术选型调整、服务间依赖拓扑、后台任务调度流程、网络连接或部署架构 | 描述系统架构拓扑、FastAPI 后端与 React 前端全栈分层、PostgreSQL 单一存储约定、调度机制及容器化部署拓扑。 |
| [docs/数据库设计文档.md](docs/数据库设计文档.md) | 涉及数据表新增/修改、字段与约束调整、索引设计、存储约定及数据持久化排查 | 记录当前 19 张业务与支撑表结构、字段含义与 SQL 定义、主键复合索引、时间/JSON/数值存储约定、连接池及测试 schema 隔离。 |
| [docs/接口设计文档.md](docs/接口设计文档.md) | 涉及前后端接口联调、API 路由新增/调整、参数校验及错误码排错 | 详细定义 REST API 路由全集（认证、行情同步、标的搜索与分页、研究课题、每日信号、训练回放等）、请求响应 Payload 及 HTTP 状态码。 |

### 2.2 用户管理与专项业务

| 相对路径 | 适用场景与触发条件 (When to load) | 核心摘要 |
|---|---|---|
| [docs/平台使用指南.md](docs/平台使用指南.md) | 编写用户说明、指导业务操作、核对前端交互流程或排查业务使用问题 | 面向研究员和运营人员的平台操作手册，覆盖安装启动、各页面操作（行情监控、股票池、训练回放、每日信号、个股买卖点）与常见问题解答。 |

| [docs/策略与指标.md](docs/策略与指标.md) | 策略配置、趋势规则及机器人诊断 | 汇总当前策略与指标说明。 |

### 2.3 运维、部署与环境配置

| 相对路径 | 适用场景与触发条件 (When to load) | 核心摘要 |
|---|---|---|
| [docs/NAS部署指南.md](docs/NAS部署指南.md) | 容器镜像构建、上传部署至绿联 NAS、Docker 网络配置、环境变量设置或发布排错 | 说明 NAS 环境架构、本地 linux/amd64 镜像构建命令、SFTP 上传流程、Docker 容器管理及公网 Cloudflare 隧道接入要点。 |
| [../NAS登录信息.md](../NAS登录信息.md) | **私密运维文档**（Git 忽略）：执行 SSH/SFTP 脚本需读取 NAS 主机内网 IP、端口与账号时 | 包含 NAS 内网 IP (`192.168.124.24`)、SSH 端口、用户名、PostgreSQL 端口配置，仅限本机运维脚本按需读取，禁止泄露至日志或版本库。 |

### 2.4 机器契约与数据库初始化脚本

| 相对路径 | 适用场景与触发条件 (When to load) | 核心摘要 |
|---|---|---|
| [docs/sql/初始化.sql](docs/sql/初始化.sql) | 执行全新数据库建表、验证 DDL 结构一致性或排查字段定义 | 包含完整 PostgreSQL 建表 DDL、主键约束与增量迁移语句，支持事务幂等执行。 |
| [docs/openapi.json](docs/openapi.json) | 自动生成客户端 SDK、类型定义检查或前后端 API 契约自动化测试 | 由 FastAPI 自动导出的 OpenAPI 3.1 规范机器描述文件，反映当前后端所有端点与 Schema。 |


## 数据库专用账号

NAS 容器与本地源码均使用 `stock_quantification_app` 连接 `evoquant`，不再以超级用户运行。凭据、权限范围、回滚与新项目规则见 [项目数据库配置](../项目数据库配置.md)。直接运行源码前加载私密环境文件；默认 DSN 不含密码。生产库不能作为破坏性测试库。

## 公共数据库配置入口

- 本项目仅使用数据库 `evoquant` 与账号 `stock_quantification_app`。
- 本机连接参数及密码按需读取公共私密文件 [本项目数据库环境配置](../.secrets/stock_quantification.env)，不得复制到子项目文档、源码或提交记录。
- 公共配置目录 `.secrets/` 已被 Git 忽略；权限及使用规则见 [项目数据库配置](../项目数据库配置.md)。当前采用本地文件管理配置，不是在线配置服务；换机器需单独安全准备这些文件。

<a id="development"></a>

## 项目开发规范


### 1. 环境与目录职责

- `src/evoquant/domain.py`：无基础设施依赖的领域类型和枚举。
- `src/evoquant/providers/`：外部行情适配，统一返回 Provider 数据类。
- `src/evoquant/services/`：业务规则、数据库读写和计算。
- `src/evoquant/api.py`：应用组装、鉴权挂载、跨域与调度。
- `src/evoquant/routes/`：按策略、回测、行情、扫描与任务拆分 HTTP 路由；`schemas.py` 定义请求模型，`dependencies.py` 提供共享依赖。
- `frontend/src/pages/`：页面；`frontend/src/api.ts`：统一 HTTP 客户端。
- `tests/`：pytest 测试；`docs/`：现行设计与生成契约。

本地日常开发直接运行源码，固定前端 5173、后端 8000，本地应用工厂不启用自动调度。容器发布目标为 NAS。

开发安装：`uv sync --extra dev`；前端安装：`cd frontend && npm install`。旧版临时发布和运维脚本已移出项目；部署以 [NAS 部署指南](docs/NAS部署指南.md) 和 `deploy/` 中的配置为准。

### 2. 命名和代码风格

- 面向团队和用户阅读的 Markdown 文档、手工维护的 SQL 脚本使用清晰的中文文件名，例如 `平台使用指南.md`、`sql/初始化.sql`。
- 工具链约定或机器读取的文件保留标准名称，例如 `README.md`、`Dockerfile`、`pyproject.toml`、`package.json`、`openapi.json`；Python、TypeScript 源文件及模块路径也遵循对应语言和生态的英文命名约定，避免破坏导入、构建和部署。
- 项目内新增或修改的代码注释、模块文档字符串使用中文。标识符、协议名、API 路径、SQL 关键字及无法准确翻译的技术名词可以保留英文。
- 注释解释业务原因、边界或不直观的实现选择，不逐行复述代码；代码变化后必须同步更新或删除失效注释。
- Python 使用 PEP 8：模块、函数和变量用 `snake_case`，类用 `PascalCase`，常量用 `UPPER_SNAKE_CASE`。公共函数和服务方法写类型标注。
- TypeScript 组件和类型用 `PascalCase`，函数和变量用 `camelCase`，页面组件默认导出；共享请求统一经过 `api.ts`。
- 数据库表和字段用 `snake_case`；业务 ID 使用 `new_id("前缀")`，不要依赖数据库自增。
- API 路径使用小写复数名词和连字符，如 `/api/strategies`、`/api/data-sync/bar-jobs`；动作路由只用于 approve、cancel、submit、retry 等状态转换。
- 保持文件职责单一，优先复用既有 service/provider 模式；不要在页面复制后端规则。

### 3. 日志规范

- 使用 `logging.getLogger(__name__)` 或统一的 `evoquant` logger，禁止用 `print` 记录服务运行信息。
- 正常生命周期和可恢复业务事件用 `INFO`，外部数据退化用 `WARNING`，请求无法完成且需排查时用 `ERROR/exception`。
- 异常日志包含任务 ID、市场、provider 等定位字段；使用参数化日志，避免拼接大型对象。
- 不记录数据库连接串、API key、密码、完整个人数据或不受限的第三方响应。
- API 的预期 4xx 不需要堆栈；后台线程未预期异常使用 `LOGGER.exception` 保留堆栈。

### 4. 异常处理

- 领域/service 对无效输入抛 `ValueError`，非法状态转换或风控阻断抛 `RuntimeError`，资源不存在抛 `KeyError`。
- API 层把 `KeyError` 映射为 404，把可预期 `ValueError/RuntimeError` 映射为 400；Pydantic 校验失败由 FastAPI 返回 422。
- 不使用宽泛 `except Exception: pass`。批量行情同步允许捕获单标的异常，但必须把 symbol 和原因写入任务 failures。
- 数据库写操作放在 `store.connection()` 中；异常必须回滚。跨多个连接的业务动作当前不是原子事务，修改时需显式评估一致性。
- 外部请求必须设置超时；只有明确可重试的限流或瞬时错误才重试，并设置次数上限。

### 5. 数据库规范

- 运行时只支持 PostgreSQL。新增/修改表时同步修改代码 DDL、[初始化 SQL](docs/sql/初始化.sql) 和 [数据库设计](docs/数据库设计文档.md)。
- SQL 参数使用 `?` 占位，由 wrapper 转换为 psycopg2 格式；不要拼接用户输入、表名或字段名。
- JSON 字段通过 `dumps/loads` 读写；日期和时间沿用 ISO 8601 字符串约定。
- 常用过滤或排序路径新增索引前，先用实际查询说明收益；将索引写入代码 DDL和初始化 SQL。
- 测试必须显式配置 `EVOQUANT_TEST_DB_URL`。fixture 为每个测试创建随机 schema，禁止指向生产数据库。

### 6. API 与前端契约

- 新路由应定义明确 Pydantic 请求模型、成功状态码及可预期错误映射。
- 修改路由、字段、枚举或状态码时，同步更新前端调用、[API 文档](docs/接口设计文档.md) 和 OpenAPI：

```bash
uv run python tools/export_openapi.py
uv run python tools/export_openapi.py --check
```

- 前端必须处理非 2xx 响应并显示后端 `detail`；不要吞掉网络异常。
- 改页面后至少运行 `npm run typecheck` 和 `npm run build`。

### 7. 测试规范

- 修复缺陷先写可重现的失败测试，再做最小修复；测试应验证可观察行为，不绑定内部实现。
- 纯计算尽量不依赖数据库；集成测试使用临时 schema，不能创建、清空或删除共享数据库。
- 默认验证命令：

```bash
uv run tools/run_nas_tests.py
(cd frontend && npm run typecheck && npm run build)
uv run python tools/export_openapi.py --check
git diff --check
```

- 外部行情测试使用固定 fixture/provider，常规测试不得依赖公网或真实 API key。

### 8. Git 提交与评审

- 分支默认使用 `codex/<主题>` 或团队约定的 feature/fix 分支，不直接在共享主分支堆叠未验证改动。
- 提交消息使用 `type: 简短祈使描述`，推荐类型：`feat`、`fix`、`docs`、`test`、`refactor`、`chore`。
- 每个提交保持一个可解释目的；相关代码、测试和文档放在同一提交，不提交 `.env`、数据库文件、构建产物或凭据。
- PR 描述说明触发场景、改动后的行为、验证命令和已知限制。评审重点检查人工审批/真实交易边界、数据库破坏性操作、外部调用和文档契约。

### 9. 文档维护

| 变化 | 必须同步的文档 |
|---|---|
| 用户流程、业务规则、产品范围 | `平台使用指南.md` |
| 技术选型、模块、部署或数据流 | `系统架构设计文档.md` |
| 表、字段、约束或索引 | `数据库设计文档.md`、`sql/初始化.sql` |
| API 路由、请求、响应、状态码 | `接口设计文档.md`、`openapi.json` |
| 开发流程或工具链 | 根 `AGENTS.md`、`README.md` |

历史设计稿用于追溯，不回写为当前事实；现行文档有冲突时，以代码和自动生成契约核验后修正文档或实现。

### 项目数据库账号与本地环境

当前业务连接使用非超级用户 `stock_quantification_app`，凭据通过 `EVOQUANT_DB_URL` 与 `PGPASSWORD` 加载。源码启动不自动读取 `.env`，先按 README 加载私密配置。NAS Compose 使用 `EVOQUANT_DB_USER`、`EVOQUANT_DB_PASSWORD`，本地源码启动前加载公共 `.secrets/stock_quantification.env` 中的连接参数。生产账号不能连接独立测试库，NAS 全量测试使用独立临时实例和自动创建的非超级用户，本机单独运行数据库测试需另行配置授权的测试账号，不要把生产库填入 `EVOQUANT_TEST_DB_URL`。账号权限、私密文件入口及验收见 [项目数据库配置](../项目数据库配置.md)。

生产前端默认使用同源API（经Nginx代理），禁止把本机127.0.0.1:8000作为生产默认值；只有Vite开发模式默认直连8000。显式VITE_API_BASE用于指定其他后端。发布应验证登录请求实际发送到部署入口。


### 研究输入与正式机器人

当前工作台只使用 `var/research/windows/us-10y-available/inputs` 下的行情清单、个股日线、VIX 与 ETF 基准四份输入，以及可选时点成分资料。按现行 States 87 规则从训练行情逐日计算对照。无需旧批次、基线文件和报告索引，不要为启动工作台生成旧实验数据。保持双策略研究的输入指纹与执行协议校验。缺口重置指标，持仓冻结并承担恢复交易的价差，禁止倒签平仓。决策只使用当时可知的信息，禁止用验证股训练。训练股的成交后窗口仅在回放结束后用于诊断。

`tools/refresh_study_signals.py --check-locked --replay` 仅用训练资料复验普通版与 V2 锁定完整模型，不生成预览。`tools/refresh_study_signals.py --daily` 只续算已选定的锁定模拟版。更换版本前需用户明确指定，预览和选用见[平台使用指南](docs/平台使用指南.md#正式机器人预览与发布)。`tools/install_daily_signals.py` 安装 macOS 独立任务。`tools/refresh_timing_payoff_robot.py` 仅用于独立预览或明确要求恢复 States 87。可用 `uv run python tools/index_timing_publication.py` 重建正式快照查询索引。参见[策略与指标](docs/策略与指标.md)和[平台使用指南](docs/平台使用指南.md)。四状态、五档信号、保护等独立离线研发与工作台隔离。

### 双策略研究工作台

新任务先读 [研究智能体分工与任务书](docs/研究智能体分工与任务书.md) 与对应研究线。九个职责为研究负责人、市场环境研究员、单股择时研究员、行业与选股研究员、组合管理研究员、策略工程师、实验分析师、独立评审员和评价体系研究员。CLI 与网页默认共享 `var/lab`。优先使用 `uv run python tools/run_research_study.py list` 和 `show --id 课题编号` 接续工作。命令 `run --plan 计划.json` 重放已有公式，`auto --plan 计划.json` 使用已登录 Codex 按预算迭代。已终止课题不可覆盖。

新实验通过 `src/evoquant/lab/` 中的因果公式语言与独立账户引擎运行。不以旧协议或已公开验证记录指导研究。引导与复制摘要只用训练资料，独立审阅只通过 `tools/review_study.py` 与管理员审阅界面进行。无候选时不得自动晋级。研究过程不部署和替换机器人。
使用 `uv run python tools/universe_history.py check 文件.jsonl --market US` 校验时点清单，import 和 export 见[数据库设计](docs/数据库设计文档.md#universe-history)。无时点资料时只允许固定池对照。更新网页后另跑 `cd frontend && node --test --test-concurrency=1 tests/*.test.mjs`。

### 回补对照与资料核对

- `uv run python tools/run_recovery_study.py` 用独立协议登记四组固定诊断，不使用普通公式执行器加载 `recovery(...)`。用 `uv run python tools/compare_recovery_accounts.py` 复核逐股账户，显式加 `--record` 可追加去重摘要。真实自主实验与固定公式复验见[动态仓位与历史数据复核](docs/动态仓位与历史数据复核.md)。
- `tools/audit_timing_reentry.py` 只读训练成交和账户。五日标签、回补价差、异常跳变、持有情景仅用于回放结束后的[事后诊断](docs/卖飞与回补诊断.md)，不得回传信号。
- `tools/audit_training_universe.py` 默认核对冻结组合，`--cash-scenario` 仅复算[期末敏感性](docs/训练股票池覆盖审计.md)。`tools/collect_universe_evidence.py` 只处理本地 [SEC 申报](docs/历史成分资料来源.md)。申报和输出保留在 `var/lab-history/`，不得用 ETF 持仓推填时点指数成分、行业或结算。

### 分阶段恢复与数据敏感性

`uv run python tools/run_staged_recovery.py` 仅运行[四组分阶段回补诊断](docs/分阶段恢复仓位与数据影响.md)。`staged(...)` 是独立协议的方案标识。必须保留 C 组首次入场、实际成交推进、停牌撤单和重新预热。分组筛查、尾部归零和同日止损后表现只在回放后计算。
`tools/plan_training_repairs.py` 创建[修复队列](docs/训练数据修复队列.md)，加 `--audit-history` 可[核验时点名单、公司行动和到账资料](docs/历史资料缺口核验.md)。`tools/audit_industry_evidence.py` 输出[申报行核对](docs/行业证据交叉核对.md)。两者均离线执行，备份和事件仅供人工核查，不作为信号、选优或自动结算依据。

### V2 单股研究

在新单股任务的 ticket 中显式设置 `"evaluation": "v2"`。用 `tools/run_research_study.py run` 复现对照后，可用 `auto --id 课题编号` 继续。桌面 Codex 可用 `auto --desktop --id 课题编号` 逐角色接续并如实记录来源。V2 单独绑定执行协议、评价代码和任务上限。旧课题按原协议处理。后视能力档案与门槛余量只在回放结束后用于训练复盘和提出新公式，不能直接作为交易信号。具体操作见[任务书](docs/研究智能体分工与任务书.md)。

### 训练归档离线重评

运行 `uv run python tools/evaluate_studies_v2.py` 核对所有已完成的双策略课题，见[评价体系 V2](docs/单股评价体系V2与历史重评.md)。只读训练归档，输出到研究目录下的 `evaluations/v2/`。保留历史协议和原始锁定，固定机制不晋级，组合独立核对。后视统计不能传入交易公式或发布流程。

### L3+ 单股探索

[单股持续研究](docs/单股持续研究.md)通过 `tools/run_timing_campaign.py` 和 `configs/lab/timing-campaign.json` 驱动独立的自适应组链路。接续前使用 `show --id timing-continuous-01` 查看已用配额。按北京时间每天最多 10 批、每批 20 轮，跨日续批也计入当日。仅向负责人提供当前计划的训练摘要和指定的锁定起点，保留旧批次与 V2 协议。禁止用普通课题执行器、另开同目标计划或改动账本绕过配额。管理员可引导、暂停、恢复、终止整条计划。只有明确要求开启本机持续任务时才调用 `tools/install_timing_campaign.py`，不得用研究结果自动发布。

`uv run python tools/run_timing_exploration.py --plan configs/lab/l3-timing.json` 在同一训练起点下驱动三组独立 V2 课题，重复命令只接续原组。新批次另设计划编号。参见[三组实验与操作](docs/单股L3探索与三组实验.md)。每组只由单股择时研究员调用 Codex，调度、实验归因与成交重合统计由程序执行。保留组内记忆，禁止将其他组反馈或 V3 观察结果传入迭代。普通课题命令可查看或控制，不能注入候选。全组封存后才能通过现有离线评价命令观察冻结的 V3。

### 评价体系研究员

第九个角色通过 `uv run python tools/run_evaluation_agent.py` 审计训练评分并提出[候选 V3](docs/单股评价体系V3候选与审计.md)。复验用 `--plan configs/lab/evaluation-v3.json`。仅在 `var/lab/evaluations/v3/` 下保存独立报告。禁止把候选权重、排序、模型说明传入研究记忆、交易课题、独立审阅或发布。V2 的准入、评分、锁定和执行协议保持不变。

### 组合多目标探索

`uv run python tools/run_portfolio_exploration.py --plan configs/lab/portfolio-l3.json` 只接续[组合三组诊断](docs/组合多目标探索与三组实验.md)。新批次另设编号。组合管理研究员仅接收同组反馈，固定池数值通过不能锁定。用 `--reassess` 单独重评四份既有组合归档。三组全部完成后运行 `uv run python tools/audit_portfolio_exploration.py --stress` 复核调仓起点与随机对照，不能将事后结果用于当期交易。保持原单股执行协议及另一窗口的课题不变。

### 组合跨起点调仓

`uv run python tools/run_portfolio_rebalance.py --plan configs/lab/portfolio-rebalance.json` 接续[组合调仓专项](docs/组合调仓与跨起点评价.md)。新批次另设编号，每组独立从冻结训练行情复算 A5、A6。每轮完成 20 个起点的常规与双倍成本回放后才能反馈给本组。三组封存后运行 `uv run python tools/audit_portfolio_rebalance.py`，再用 `uv run python tools/diagnose_portfolio_rebalance.py` 单独复算风格代表的机制。不得将跨起点统计作为下单输入，固定池禁止锁定，原组合和单股协议保持不变。
