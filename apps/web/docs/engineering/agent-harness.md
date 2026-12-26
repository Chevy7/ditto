# Web 的 Agent 入口

Web 使用 [根 Harness](../../../../docs/engineering/agent-harness.md)，共享 AGENTS、仓内技能与按改动范围选测的策略。仓库不在编辑时自动改写 Web 文件。提交前按[工具链说明](../../../../docs/engineering/toolchain.md#提交前整理)定向运行 Biome，暂存版本由 Git 检查。

产品与设计知识通过 [Web AGENTS](../../AGENTS.md) 按任务读取。跨栈契约与测试工具作为普通工程 CLI 使用，见 [跨栈契约指南](../../../../contracts/AGENTS.md) 与 [测试说明](testing.md)。
