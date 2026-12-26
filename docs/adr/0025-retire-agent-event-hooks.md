# 0025 - 退役 Ditto 自建宿主事件钩子

**状态**：Accepted

**日期**：2026-12-26

## 背景

[ADR 0023 第 2 节](0023-delivery-reliability-closure-and-merge-freeze-retirement.md)要求跟踪 PreToolUse 的绕过与误拦。实际加载取决于宿主、信任状态和工作树来源。连续编辑之间的自动格式化还会改动下一次补丁依赖的文本。旧日志只能说明事件发生过，不能证明保护覆盖每次操作或量化用户等待。

## 决策

退役 Ditto 的 PreToolUse、PostToolUse 和 Stop 注册、处理程序及专属测试。停止以 PreToolUse 的绕过和误拦数衡量现行保护。其余度量和远端门禁保持。按[本次验收](../tasks/tickets/local-235.md#testing-decisions)核对项目文件、新会话实际发现来源、现存门禁正反例和人工操作风险。

## 后果

编辑者显式整理本批改动。保留 Git 三阶段检查、范围选择、验证遥测和远端双门。危险命令、包管理器误用与受保护写入失去这层事前拦截，会话结束也不再提醒。执行前依[安全说明](../../SECURITY.md)核对授权、目标和恢复依据。受保护路径写前核对[单写者身份](../engineering/agent-harness.md#integrator-单写者-lease)，仍有差异时运行 `task check-changed`。事后检查无法证明历史写入者或挽回本地损失。

## 替代方案

仅停自动排版会保留对特定宿主与信任设置的依赖。逐条命令手动复刻事件检查会重复维护规则，仍无法覆盖宿主之外的写入。两者均未采用。
