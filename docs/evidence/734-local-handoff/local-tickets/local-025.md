# 本地票 local-025：清偿 91 个类型错误 + 类型门本地化

状态：已实施（2026-11-14，用户指示「处理下所有type错误」+「类型这个也还是本地吧，不能留给远程ci」）｜来源：local-019 交付前 `task type-all --clean` 全量体检｜优先级：高

## 根因（为什么类型检查遗漏了修复）

`task type-all --clean` 报 58 个源码 + 33 个测试错误，全部来自 2026-11-09 起的本地合并波
（#749/#750/#765/#785/#804/#766-768 与 local-001..013 族；git blame 归因：最大簇 982a052c1
=34 个）。三层门全部缺席：

1. **远端 CI 从未运行**：本地 main 领先 origin/main 132 个 commit（自 8228d9ae 后未推送），
   `backend-ci` 里的 `type-all` 结构性失效——本地交付模式下推送不会发生。
2. **pre-commit 无类型检查**：`.pre-commit-config.yaml` 明示「Pyright 放在 CI 中运行」，
   提交路径只有 ruff lint/format。
3. **pre-push 只核对身份/范围**（#340 阶段 A 设计如此），且本地合并不经过 push。
4. 工具版本无漂移（basedpyright 1.39.9 由 uv.lock 平台钉住），错误是真实代码回归；
   playbook 必查清单②（`task type -- --tests`）在交付子代理中未被一致执行。

## 修复（91 → 0）

- `run_records.py`（32）：信任边界校验从 isinstance 收紧为 `type(...) is`（邻近行既有惯用法，
  运行时校验保留且更严）；`from_payload` 的 `int/float(object)` 补文件内既有 cast 惯用法。
- `frozen_history.py`（14）：financial 冻结恒 eager 的不变量以 cast 记录；spill 帧追加锚点时
  scratch 根缺失新增 fail-closed 守卫；`part_paths 非空 ⇔ schema 非 None` 不变量入显式守卫；
  `get_schedule` 对 LazyFrame 显式 collect 收窄；三处日志/错误隐式串接改显式 `+`。
- `queries/backtest.py`（3）：报告 JSON 回读的 fee_statement/fills 以 cast 标注产物信任边界。
- `universe_writer.py`（1）：params_list 标注对齐 executemany 形参（list 不变式）。
- `evaluation_run_store.py`（1）：`@contextmanager` 返回类型 Iterator→Generator（新弃用规则）。
- `dividends.py`（2）：`_record_day_rights`/`_record_rights` 收只读集合，参数 list→Sequence（根修）。
- `research_factor_evaluation_routes.py`（2）：view 层 str 到契约 Literal 的投影 cast
  （取值域由 `FactorEvaluationRunRecord.__post_init__` fail-closed 保证）。
- 隐式串接（backtest.py/paper.py/reviews.py，3）：改显式 `+`，字符串值逐位不变
  （contracts/openapi/v1.json 的 description 无漂移）。
- 测试（33）：`_IntentPort`/`_FillPort`/`_ArtifactStore` fake 按真实端口类型化
  （SignalRecord/FillDataPort/Artifact 协议），未触达成员补 AssertionError 桩；
  `importlib` spec 可空收窄；`_suggestions_read_model` 参数改 SuggestionReason Literal。

### 三轴 review 记录（2026-11-14）

- Standards/Spec 双轴：通过；采纳 tests hook 正则补 `tooling/*/tests`。
- 对抗轴（fresh 子代理）：5 发现全批修——F1 正则再补根 `tests/`（pyright.tests.json
  include 覆盖面对齐）；F2 恢复 `fee_statement` 非 dict 运行时守卫（旧契约降级为
  无账单，不再 AttributeError 500）；F3 `factor_id` 改 cast 保留「非 str 即拒」
  原语义（不留 str() 静默 coerce）；F4 `from_payload` except 补 IndexError
  （畸形短序列收敛为 not decodable）+ 回归测试
  `test_from_payload_short_evaluation_period_fails_closed`；F5 注释票号订正。

验证：`basedpyright --warnings` 与 `--project pyright.tests.json` 双双 0 错误；受影响面
183 项单测全绿（run_records/suggestions/backfill-script/cash-dividends/paper-route/
frozen-history×2/backtest-yearly/create-factor-eval/universe/factor-eval-api）。

## 本地类型门（防复发）

`.pre-commit-config.yaml` 新增两个 local hook（提交时按改动文件分流，无匹配文件自动跳过）：

- `basedpyright-src`：`packages/*/src|apps/backend/src` 改动 → `basedpyright --warnings`；
- `basedpyright-tests`：`packages/*/tests|apps/backend/tests` 改动 → `--project pyright.tests.json`。

全量检查仍在 `task type-all`（check-backend/CI 阶梯）。已知边界：按文件检查不覆盖
「A 文件改动破坏 B 文件类型」的跨文件影响，由合并前 `task type-all` 兜底。

## 验收

- [x] `task type-all --clean` 源码+测试 0 错误。
- [x] 受影响单测全绿。
- [x] 两个 pre-commit hook 实测通过（含本票提交本身）。
