# 本地票 local-010：复盘证据身份类型校验（已实施合并）

状态：**已实施合并 main**（2026-11-14，merge 见 local-005-010）｜来源：#778 留档｜优先级：低

## What to build

AccountPeriodReview.evidence_ids 只对 research-judgment: 前缀做存在性校验，其他身份（paper-history:/manual-history:/model-history: 等 result_id）按字符串原样冻结，伪造/失效身份会被保存，重开视图只显示字符串不报错。按前缀族补格式/存在性校验。

## Acceptance criteria

- [x] 已知前缀族（history result_id/judgment id/backtest run id）格式校验；不可校验存在性的前缀明确留档其边界。
- [x] 失效/伪造身份在保存或重开时明确报错，不静默显示。
- [x] 「引用方负责真实性」语义若保留部分前缀，逐前缀留档理由。

## 实施记录（2026-11-14）

**六族白名单**（域记录 `AccountPeriodReview` 单一权威，保存与重开同口径）：`research-judgment:sha256:`/`manual-history:sha256:`/`paper-history:sha256:`/`model-history:sha256:`/`selection-run:sha256:`（64 位小写 hex 摘要）+ `research-run-<64hex>`（裸摘要，与 deterministic_backtest_run_id 铸形一致）。截断/大写/未知前缀/自由文本一律 ValueError；存储 `_decode` 走同一构造器→重开与列表读取 fail-closed（AccountPeriodReviewIntegrityError）。

**逐族边界留档**（reviews.py 注释）：judgment 有持久存储，存在性由保存路径校验（既有 `_require_saved_judgment_evidence`）；三 history result_id 为确定性重放身份、无持久行可查存在性；selection-run/research-run 存储读取口未接入复盘链——后五族保留「引用方负责真实性」的格式校验边界。

**错误映射**：记录流程把领域 ValueError 收敛为 422 AppCommandError（reason=review_material_invalid，两轴修复后语义如实）；组合根把 IntegrityError 翻译为 AppQueryError/AppCommandError（account_review_integrity_invalid）——毒行重开/列表明确 422 而非未分类 500。arch 豁免登记表补 `ditto_analysis.errors`。

**对抗轴留档**：存量「历史合法」自由文本行的暴露窗口=功能落地（2026-11-13）至本票（次日）；升级时点真实库 account_period_review 零行已核，shortcut 注明不做静默迁移，decode 拒收语义有回归钉死。

**验证**：域存储 33（六族接受+截断/大写/未知/裸 hex 短位拒绝+毒行重开+存量形状行）+流程 24+查询 5+review API 8（伪造/截断 422+毒行重开 422）+架构门 17 全绿；ruff 全绿。
