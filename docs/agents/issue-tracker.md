# 任务记录约定（`docs/tasks/` 仓内规格台账）

## 当前权威模式（2026-12-19 收敛定案）

项目采用仓库内轻量 Markdown 台账 [`docs/tasks/`](../tasks/README.md) 作为开发任务规格、执行顺序、依赖与交接的唯一事实源，与代码、契约及 ADR 同仓版本化演进：

- **索引总表**：[`docs/tasks/README.md`](../tasks/README.md) 只保留当前活跃主线与待裁决候选池，不堆叠已完结历史地质层。
- **票面目录**：`docs/tasks/tickets/local-NNN.md`。新建票面前核对 [`docs/tasks/README.md`](../tasks/README.md) 登记的当前编号水位并顺延递增，禁止复用已退役编号。
- **生命周期**：任务全部批次合入 `main` 并完成验收后，在总表核销并将已完结历史票面退出工作树（由 Git 提交历史永久留存可查），保持 `docs/tasks/` 极高信噪比。
- **知识分离**：长期有效的设计规范、数据手册、运维手册与架构取舍分别写入 `docs/architecture/`、`docs/adr/`、`docs/design/`、`docs/runbooks/` 与包级文档；任务票只记录本批实施规格、验收判据与裁决，不复制长期维护的知识正文。

## 票面字段与标签约定

每张票面顶部记录：

- 本地 ID（`local-NNN`）、状态、标签（映射见 [triage-labels.md](triage-labels.md)）、负责人
- 父票/子票/关联文档、`Blocked by` 阻塞依赖、创建与更新日期

关键语义：

- `ready-for-agent` 表示规格与测试边界已定稿可交接实施，不代表已实现或已验收；
- **Frontier** 为当前活跃主线中开放、无未决 `Blocked by`、未认领的首张实施票；
- 同一任务跨会话交接时，在对应票面末尾按日期追加简短交接记录（当前分支、基线/HEAD SHA、PR 链接、已跑验证命令与未决阻塞），不另建平行进度文件。

## GitHub 协作分工

目标远端仓库为 [`Chevy7/ditto`](https://github.com/Chevy7/ditto)：

- **Pull Requests 与服务端门禁**：所有代码与文档交付均通过独立分支发起 GitHub PR，由服务端 `ditto-main` Ruleset 强制等待 `CI gate` 与适用 `Deep CI gate` 全绿及评审线程闭合后由维护者合并（详见 [交付约定](../engineering/development-workflow.md) 与 [Actions 治理](../../.github/workflows/README.md)）。
- **PR 与任务关联**：PR 标题与正文显式注明对应 `local-NNN` 编号及逐项验证证据。PR 本身不替代任务规格（**PRs as a request surface: no**）。
- **GitHub Issues（可选辅助）**：日常内部研发以 `docs/tasks/` 为权威入口；未来若需对外跟踪社区反馈或公开里程碑，可按需使用 `gh issue`（在仓库内运行自动绑定 `Chevy7/ditto`，标签同 [triage-labels.md](triage-labels.md)）。
