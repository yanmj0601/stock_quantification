# NAS 部署指南

[文档中心](README.md) · [本地启动](../README.md#本地启动) · [统一开发部署流程](../../统一开发部署流程.md)

本页记录项目特有的配置、检查与恢复办法。目标环境是 NAS 上的 `evoquant` Compose 项目。域名入口为 [quant.yanyx.cn](https://quant.yanyx.cn)。发布前从运行容器核实镜像、配置文件及顺序，文档中的旧版本号只用于恢复时定位材料。

## 环境与首次启动

| 配置 | 使用位置 |
|---|---|
| [部署配置](../deploy/部署配置.yml) | 后端容器端口 8000，前端由 Nginx 提供，基线映射主机 8080。复用外部网络 `evoquant`。 |
| `EVOQUANT_DB_USER`、`EVOQUANT_DB_PASSWORD` | NAS Compose 通过私密环境文件注入。项目账号与访问范围见[项目数据库配置](../../项目数据库配置.md)。 |
| `EVOQUANT_ADMIN_PASSWORD` | 首次初始化 `admin` 时使用。已有管理员不会因环境变量更新而改密。本机也可用 `EVOQUANT_ADMIN_PASSWORD_FILE` 指定文件，默认 `.auth-admin-password`。 |
| `EVOQUANT_SCHEDULER_OWNER` | 仅在 NAS 部署目录的私密环境配置为 `nas`，由研究工作台覆盖文件传给后端。其他环境默认 `disabled`。本机业务库配置不要包含此角色。 |
| `EVOQUANT_DAILY_POOL` | [研究工作台覆盖](../deploy/研究工作台覆盖.yml) 在后端启用收盘维护。依赖已有长桥环境配置及各市场调度开关。本地开发工厂不启动。 |
| `RELEASE_TAG` | 版本标签由发布环境提供，后加载的配置可能覆盖标签。 |
| `VITE_API_BASE` | 生产构建默认同源，通过 [Nginx](../frontend/nginx.conf) 访问后端。仅在有独立目标时显式设置。 |

初次运行前核对数据库备份和应用账号的建表权限。[业务表](数据库设计文档.md#现行初始化范围)由存储层初始化，认证表独立初始化。研究记录由后台和本机命令通过同一个数据库共享。应用容器无需挂载旧研究目录、冻结窗口或模型凭据。

## 后端全量测试

在本机项目根目录执行。首次使用先按 README 运行 `uv sync --extra dev` 生成本机依赖锁文件，确认 SSH 主机密钥已在本机核验并保存。运行器通过父目录私密登录文件连接 NAS，依赖该账号已有的 Docker 管理权限，不读取业务库密码。

```bash
uv run tools/run_nas_tests.py
```

- 本机按 `uv.lock` 导出带哈希的后端测试依赖。首次运行或依赖变化时，使用本机 Docker 和 `deploy/Dockerfile.test` 构建 linux/amd64 依赖镜像。通过 SSH 上传并校验文件摘要后导入，NAS 需预备 `postgres:18-alpine` 镜像。重复运行复用相同依赖镜像。
- 每次从当前工作目录打包 Python 源码、测试、工具、项目配置和初始化 SQL。排除符号链接、私密环境、行情、课题记录和正式快照。传输使用本次运行独有的临时目录。
- `deploy/run_nas_tests.sh` 启动独立 PostgreSQL 和 pytest 容器，共用仅有回环接口的网络。数据库不映射端口，不挂载业务卷。运行器生成一次性凭据，pytest 使用可创建 schema 的非超级用户。单个测试结束即删除其 schema。
- pytest 失败或存在跳过项均返回非零退出码。NAS 执行上限 10 分钟，结束时清理两个临时容器和上传包。若主机异常中断，按输出的运行标识核查 `evoquant-test-db-`、`evoquant-test-py-` 和 `/tmp/evoquant-test-` 同一批次残留，勿操作正在使用的其他批次或业务容器。

## 每日维护检查

应用调度归属只由部署环境决定。即使本地通过命令行或 `evoquant.api:app` 启动，也不会因连接同一数据库而执行每日扫描、日线任务、历史归档或模拟账户轮询。开发工厂仍保持关闭。市场排程开关存于共享库，不要为阻止本机运行而关闭 NAS 的共享开关。

在 NAS 确认数据中心显示“自动任务由 NAS 执行”。检查 `EVOQUANT_SCHEDULER_OWNER=nas`、`EVOQUANT_DAILY_POOL=1`、美股市场调度开启，以及最近完整复核记录。十年初始存档运行时，可关闭浏览器和本机。首轮或恢复后查看 `us_archive_state` 的最近核对时间、待重试数和失败原因。数据库锁阻止多个进程同时补同一队列。限流暂停后不反复重启容器。

应用升级后登录数据中心，核对两个市场的最近收盘交易日、动态名单观察日与生效日、应核及已核数、失败原因和调度时间。查看数据库 `daily_checks` 中的阶段，确认 `running` 最终转为 `done` 或记录失败。长桥鉴权或第三方目录故障时保留原名单，检查各来源的连通性及授权，不直接清空快照。冷启动可能需要等待旧库近五年统计。

单独暂停新增维护可将最终覆盖中的 `EVOQUANT_DAILY_POOL` 设为 `0` 后重建后端。恢复此前版本时还原备份的覆盖文件和标签，仅重建应用容器。新增表与原表独立，不删表。涉及旧行情修订的恢复须按 `bar_revisions` 对比当前值及后续更新时间，并先在独立实例核查备份。回退应用不会自动撤销数据库的历史修订。

## 构建与发布

1. 核对工作区和依赖，执行[本地验证](../README.md#测试与检查)与独立数据库测试。跨年时检查 `tests/test_kline_completeness.py` 及下一年度收盘边界。交易日历临近上限会发出告警，超出上限时停止推算。
2. 本机选取未使用过的 `RELEASE_TAG`，从仓库根目录构建 `linux/amd64` 镜像。前端以 `frontend/` 为构建上下文。
3. 上传镜像包和校验文件。目标机核对校验和后导入镜像。原配置、私密文件和镜像标签先在受限位置备份。不要将凭据、原始数据或研究文件打入镜像。
4. 核对完整的 Compose 文件列表、加载顺序、项目名及私密环境文件。检查合并后的镜像、网络和挂载。确认没有运行中的行情批次后，仅更新 `backend` 和 `frontend`，不重建数据库、隧道或共享网络。

### 本机构建示例

```bash
: "${RELEASE_TAG:?请先设置唯一版本标签}"
docker build --platform linux/amd64 -t "evoquant-backend:$RELEASE_TAG" .
docker build --platform linux/amd64 -t "evoquant-frontend:$RELEASE_TAG" frontend
mkdir -p var/releases
docker save -o "var/releases/$RELEASE_TAG.tar"   "evoquant-backend:$RELEASE_TAG" "evoquant-frontend:$RELEASE_TAG"
(cd var/releases && shasum -a 256 "$RELEASE_TAG.tar" > "$RELEASE_TAG.tar.sha256")
```

### 核对镜像与覆盖文件

[证券生命周期覆盖](../deploy/证券生命周期覆盖.yml)内有固定版本标签。使用该配置时，确保最终由[研究工作台覆盖](../deploy/研究工作台覆盖.yml)或等价的版本配置指定本次镜像。仅修改基础配置的 `RELEASE_TAG` 可能仍然得到旧镜像。

在部署目录按实际文件顺序运行 `docker compose -p evoquant --env-file .env`，为每份配置追加 `-f 文件名`，先用 `config --images` 检查最终镜像。确认无误后，沿用同一组合执行 `up -d --no-deps --pull never backend frontend`。不要将带私密值的完整渲染结果写入日志。

## 行情服务配置

- **长桥**　后端通过私密配置加载 `LONGBRIDGE_APP_KEY`、`LONGBRIDGE_APP_SECRET`、`LONGBRIDGE_ACCESS_TOKEN`。按网络条件设置 `LONGBRIDGE_HTTP_URL` 与 `NO_PROXY`。凭据缺失时由可用的其他来源接续。
- **Yahoo**　参考 [Yahoo 行情代理覆盖](../deploy/Yahoo行情代理覆盖.yml)。现有覆盖已含代理时不要重复加载。保持后端原网络为默认网关，代理使用专用网络和允许名单，不发布宿主机端口，不改变全局代理。节点目录只读挂载，`EVOQUANT_YAHOO_PROXY` 仅传给后端。需要恢复代理时先检查代理本身，再检查后端的实际行情返回。
- **证券身份核查**　`EVOQUANT_US_LIFECYCLE=1` 启用定时核查，`EVOQUANT_SEC_USER_AGENT` 设置 SEC 请求标识。要暂停新事件发现可关闭开关并更新后端，已确认的归档保护继续生效。

## 发布验收

- 比对运行容器的实际镜像和标签。检查内网与域名入口的首页、静态分包、`/healthz` 和 `/openapi.json`。前端资源返回 403 时核对 Nginx 工作用户的读取权限。
- 核对登录请求实际发往部署入口的 `/api/auth/login`。在授权账号下验证课题列表、股票池、数据中心与退出。创建、留言、并发写入等测试使用隔离库。
- 核对两个市场的目标交易日、行情来源和排程，避免多个副本重复调度。在受限发布目录记录镜像、配置组合、契约、验收结果与回滚点。

## 回滚与数据保护

应用回滚使用变更前备份的完整配置、环境和镜像，仅更新相关容器。回滚镜像不会撤销已写入的行情、公司行动或研究记录。若旧版本没有离池历史保护，恢复兼容性前暂停成分刷新和旧代码同步。

数据库恢复先核对摘要，在隔离实例完成还原和差异比较。确认版本依赖、权限、目标对象和后续写入后，再按授权处理。禁止用旧整库覆盖新增业务数据。

<a id="workbench-release"></a>

### 特殊恢复点

2026-12-26 退役的旧策略、扫描、回测及观察共六张表，其专项备份在 NAS 项目受限目录 `backups/20261226-workbench-194153/`，包括 `retired.dump`、`evoquant.dump` 和 `files.sha256`。当时发布的本机材料在 `var/releases/20261226-workbench-194153/`。这些位置仅用于找回历史资料，不能视为当前库备份或正在运行的版本。

## 发布模拟策略

复用现有前后端、同源入口与 PostgreSQL。`evoquant.api:app` 仅在 `EVOQUANT_SCHEDULER_OWNER=nas` 时默认运行模拟调度，后端环境变量 `EVOQUANT_PAPER_ENABLED=0` 可整体关闭，恢复后从检查点继续。每个账户的启停独立保存在数据库。本地 `create_app` 工厂默认关闭所有自动调度。

1. 用户选定版本后，在 [strategies](../src/evoquant/strategies/) 内编写可信 Python 模块，参考 [pair_v2.py](../src/evoquant/strategies/pair_v2.py)。在 `__init__.py` 追加唯一的策略编号、版本、模块名、市场、固定标的、基准、本金、费用基点和回看交易日数。基准和标的需要完整日线。可通过 `us_security_ids` 将部分美股固定绑定到动态池独立日线，未绑定部分继续读主档。发布前先[冻结日线并回放](实验管理与一致性验证.md#从仓库冻结日线)。策略代码、参数或依赖行为变化使用新编号，禁止把原账户换成另一套策略。
2. `decide(context)` 接收当日 `session`、按标的从旧到新的日线 `history`、当日记账价格 `bars`、持股 `shares`、`cash`、`equity` 和交易单位 `lots`。返回列表，例如 `[{"symbol":"AAPL","quantity":10,"reason":"目标仓位调整"}]`。负数卖出，零变动省略。空列表保持仓位。每股最多一条，禁止读取未来数据、在线下单或写共享状态。
3. 用隔离数据验证缺行情、手续费、涨跌停、重复触发、暂停、重启及异步失败，运行 `uv run tools/run_nas_tests.py`。策略子进程墙钟上限 30 秒，CPU 20 秒，Linux 虚拟内存 1 GiB。子进程与应用共用容器，只运行受审阅代码，不提供不可信代码沙箱。
4. 按[构建与发布](#构建与发布)流程更新镜像。新策略默认暂停，先核对版本、初始成本假设与数据覆盖。由管理员启动后核对首日指令，再在下个交易日验证模拟成交。撤下前暂停账户，保留历史版本账本。回退时一起核对调度开关、配置和数据库快照。
5. 查看运行问题时先看最近检查、行情等待提示与收盘复核，再按策略编号和尝试编号查后端日志。重试从最近成功日接续，不会清空账户。若需处理分拆、改码或长期缺失，先核对原始数据与连续性，避免手工伪造交易。

## 验收实验与提醒

沿用现有前后端服务和业务库。首次升级前确认备份覆盖 `research_experiments`、`paper_day_inputs` 和 `paper_alerts` 的后续写入。应用启动按需建表，无需挂载本机实验目录。逐日输入单独保存，关注大标的集合和长回看窗口带来的存储增长。回滚保留新表，旧程序产生的无输入日报不可追溯核验。

发布后用已有课题检查实验列表与登录权限，用已有账户查看未解除提醒数。若账户从首日起已记录完整输入，可在相同代码版本按[核验流程](实验管理与一致性验证.md)只读复核。演示、异常注入、转课题和重复提交测试只在隔离库进行。

## 查找历史资料

| 要找的内容 | 在哪里查 |
|---|---|
| 历史课题、回放及快照 | 原执行机 `var/lab/` 和 `var/research/`。当前研究中心不自动导入。 |
| 旧研究源码与未提交文件 | 本机 `var/maintenance/before-native-*/` 中的 `恢复说明.md` 和工作区清单。已提交版本可用 Git 查看。 |
| 历史报告、设计稿、旧实库快照与发布记录 | 本机 `var/maintenance/docs-*/归档目录.md` 和同目录的 `整理前完整文档.zip`。先校验 `SHA256SUMS`，再提取到独立目录。 |

`var/` 不随 Git 克隆分发。需要跨机器保存时单独备份，勿将凭据、后台数据和课题材料提交到仓库。
