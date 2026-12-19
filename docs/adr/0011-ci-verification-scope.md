# 0011 - 分层验证与 CI 证明范围

**状态**：Amended by [ADR 0022](0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) & [ADR 0023](0023-delivery-reliability-closure-and-merge-freeze-retirement.md)（工具链已切换 `Node 24 + pnpm 10`，远端升级为 PR 并行 `CI gate` + `Deep CI gate` 与 `ditto-main` Ruleset，停用 merge queue）。

普通 PR 采用可解释的粗粒度检查范围：纯 Web 保留 Web、契约和真实双栈验收；普通后端保留全后端测试、契约、真实双栈和平台敏感行为。根工具链、锁、公共契约、安全/发布配置、高风险业务与未知范围运行全套。main、merge queue、定期与正式发布保留完整证明；普通 PR 10–15 分钟是测量目标，不能通过降低阈值或吞掉失败实现。

本地日常验证以当前包测试与静态检查为主，跨包和高风险运行完整入口。CI 是权威合并门；本地成功、缓存命中、报告上传成功都不能替代当前提交的测试证明。

后端可在隔离 runner 分片，标记 serial 的用例在各自 runner 单进程执行。合并前必须验证所有分片的提交、相同完整收集清单、无遗漏的确定性分配和覆盖率数据摘要，再按合并结果执行原有全局、敏感包与 changed-code 阈值。选择器和汇总门对未知、失败、取消、缺失与错误跳过均 fail closed。

相较每次运行两栈全部检查，此决策缩短普通变更反馈；代价是必须维护分类器反例及完整回归。本地范围选择自 #317-C 起采用包级影响闭包（见下），PR CI 的后端完整 coverage 集合不裁剪。验证结果不作跨提交缓存，复用制品必须验证当前提交与契约身份。

2026-09-28 补充（#340，验证体系决议（`cosmos-arc/ditto#339`） 阶段 A）：本地 pre-push 只保留推送身份/范围核对与显式验证提示，pytest、全量类型、PIT 与 system 退出同步 push 路径；同一阶梯由送审前显式入口 `task verify-push` 执行，缺历史与模式异常在该计划内 fail-closed 为全量门。通用 0.5s/5s 时长阈值转为消费同次分片 junit 证据的报告，不再作为合并阻断；功能失败、挂死超时与产品性能合同仍由分片/capacity/PIT 阻断。轻量 push 通过不等于已通过完整验证，PR CI 权威门与 main 证据要求不变。

2026-09-28 补充（#330 阶段 B1，同决议）：目录到测试层级的映射收敛为单一规则（`tooling/quality/pytest_layering.py`，经仓库根 conftest 注册，单文件/owner/全仓/分片入口一致），近端 conftest 不再修改外国 owner 的标记（旧路径钩子移除）；`integration` 目录附带 `serial` 的 blanket 资源策略保留至串行审计（#226）逐组解除。fast 车道表达式去层级化（按 slow/serial/e2e/snapshot/sandbox_live/capacity 资源维度单源选择），低成本真实集成可进入快速反馈。导入期全局替换（backend unit 的 Prefect mock）改为经 layering 插件注册的树作用域 bracket，跨 owner 全局 autouse 状态在 teardown 恢复。入口一致性以 `task entry-consistency` 逐 nodeid 核验；tooling 测试（含 tooling/release）统一进 `task tooling-test`。

2026-09-28 补充（#317 阶段 C，依据 影响范围决议 #338（`cosmos-arc/ditto#338`））：本地后端范围选择从"直接 owner 直测"升级为共享影响事实层（`tooling/agent_harness/impact_scope.py`）——包级**声明生产反向闭包**（各 owner pyproject）∪ **测试使用关系**（AST 扫描哪些 owner 的测试 import 受影响生产代码；只加测试责任、不回灌生产传播）∪ 直接测试责任；非代码输入按路径归属扩大。清单不可解析、未映射 `ditto_*` 导入或直接 owner 无测试树时 fail-closed 全量；manifest 变化保持全量门（base/head 图并集的保守等价）。fast 合并调用的 per-owner 非空证明改由**该次运行的 junit 证据**承担（去掉独立预收集探针）。仓内测试钉住 #338 记录的闭包表与四族测试使用边，并核验生产跨包 import 不超出声明依赖；`python -m tooling.agent_harness.impact_scope report --base B --head H` 提供历史回放对照。PR CI 的后端完整 coverage（全 6 分片 + capacity + 全局阈值）不变，CI 不因本地闭包裁剪任何 job。

2026-12-08 补充（用户裁决，CI/CD 与测试效率优化）：本地范围选择从包级闭包细化为**模块级导入闭包**（`tooling/agent_harness/module_graph.py`）。`task verify-push` 与 `check-changed` 默认运行：改动模块的全部（传递）导入方（含被删除或改名模块的导入方、测试树内经 `conftest.py` `sys.path` 导入的辅助模块）、改动过的测试、`conftest.py` 变动下的整棵子树，以及测试的各级 `conftest.py`（含仓库根 `conftest.py`）所导入的模块和测试以字符串指名或在另起的进程里 import 的模块；导入子模块会先执行祖先包，所以改一个包的 `__init__.py` 选中所有导入其子模块的测试。非代码输入（SQL/schema/fixture）按路径归属放大到整棵 owner 测试树。lint/format 与架构味道检查整仓照跑；类型检查查改动模块及其全部导入方（测试侧含 `conftest.py`、测试辅助模块与 `tests/system/fixtures/*.py`，源文件超过 80 个退回 `type-all`）；`lint-imports` 只在改动的生产模块 import 语句有变化时运行。选中文件分快车道与其余 PIT 用例两路：静态检查与 PIT 车道同时开始，快车道与 Web 相关单测在静态检查结束后开始，避免争用触发每用例超时上限及 `routeTree.gen.ts` 读写竞态；结尾汇总各步耗时。

执行完整性的口径随之明确：选中的测试路径一个用例都没执行时点名报告（慢、串行与端到端用例留给 CI），不再按包级阶梯的 owner 升级；junit 证据读不到，或快车道一个用例都没选中时，仍升级 `task check`（PIT 车道因无非快车道 PIT 用例合法退出码 5 时不屏蔽快车道的完整性核验）。读不到目标的动态导入或另起进程的代码：测试侧每次常选，生产侧被改动触及时退回全量门；工作区任意 Python 文件不可读或不可解析时同样 fail closed 退回全量门；根配置、`tooling/`（含 harness）、`config/`、`scripts/`、包清单、文件模式异常与缺历史保持完整阶梯。Web `apps/web/src` 改动按 dependency-cruiser 依赖图选单测；触及 `vitest.config.ts` 的全局 `setupFiles`、`apps/web/src/routes/`、图外文件或缺少 `routeTree.gen.ts` 时退回完整 `check-web`。`task verify-push --full` 保留完整阶梯。PR CI 合并前仍全量（全部用例、PIT 证据、OpenAPI、覆盖率地板、gitleaks/OSV 一条不减），本地阶梯只消除与 CI 的重复支付。唯一缓存是按文件内容哈希保存的 import 解析结果，不缓存任何验证结论。验收口径：`python -m tooling.agent_harness.replay --since <sha>` 回放最近 30 个改了后端源码的已合并提交，只凭源码改动的导入关系去够作者同提交改过的测试文件（阶梯本来就会跑改动过的测试，只有这样才能看出漏选），够不到的逐个报告并以非零退出。

2026-12-09 补充（local-166，缺陷修复）：选中文件里位于 `tooling/` 下的测试不在 pytest 默认 `testpaths` 内，不再并入快车道，改走单独一条**工具链车道**（`pytest <文件> -m "<快车道表达式> or pit" -q -n0 --no-cov`）：用例范围等于快车道与 PIT 两条车道合起来会选的集合，慢、串行与端到端的非 PIT 用例同样留给 CI；只是串行、不套每用例 10 秒上限，一个用例都没选中时是合法结果。它与 PIT 车道同时开始，并写入自己的 junit 证据。原因：快车道的 10 秒上限对两条本来就要 15–23 秒的工具链用例必现超时（被测脚本含真实的 5 秒重试等待、嵌套启动 pytest），使受影响阶梯与全量门结论不一致。根目录 `tests/` 不在此次调整内（由 `test-system` 编排）。
