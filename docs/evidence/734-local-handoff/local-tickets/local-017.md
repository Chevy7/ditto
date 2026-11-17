# 本地票 local-017：tushare 集成测试缺 token 时 error 而非 skip

> 2026-11-17 归整：依据票内已交付记录纠正滞后的验收勾选，未重新运行产品验证；历史测试结果不代表本轮 HEAD 的新验收。

状态：已实施（2026-11-15，分支 local-017-integration-token-skip）｜来源：local-002/local-003 验证记录（5 例预存 setup error，2026-11-14 在 main 复核定性）｜优先级：低

## 实施与实测（2026-11-15）

- **根因重定性**（复现于 main）：keyring token 可解析但测试默认直连 `api.tushare.pro` → 代理 token 必报「您的token不对」。用户裁定（2026-11-15）：本仓 tushare 访问**全部走代理 URL+代理 token**，直连无有效 token——「有 token 行为不变」据此解释为「仍真实调用」，transport 统一代理（HTTP_BASE_URL 可覆盖）。
- token 解析（env→keyring，keyring 无后端/异常视同未配置）与代理 settings 收敛到目录级 `conftest.py` 单源实现；无 token 环境 runtime skip、套件 exit 0（fail-backend 实测 11 skip+1 pass）；有 token 全套真实调用（实测 7 passed+5 skipped，yc_cb 权限拒按措辞「请联系管理员」正确 skip）。
- 顺带清偿（同根因的预存失效）：stock/etf basic 与 daily schema 期望对齐现行 mapping（symbol→ticker、list_status/delist_date、knowledge_date——测试自早期以来从未跑到过断言）；stock_basic 多调用一致性容忍代理分页 ±2 行抖动（5913/5914 实测），抖动时断言较小侧为较大侧子集——真丢行（非子集）仍会失败。

## Acceptance criteria

- [x] 无 token 环境：tushare 集成测试 skip 且给出明确原因，套件 exit 0。
- [x] 有 token 环境：真实调用行为不变（transport=代理，用户裁定）。

## What to build

`packages/data/tests/integration/sources/tushare/test_bond_yield.py` 的 5 例集成测试直连真实 api.tushare.pro：环境无 token 注入时以 `SourceAuthenticationError: 您的token不对` 在 setup 阶段 **error**（非 fail 也非 skip），污染测试结果信号。对照组 FRED 集成测试已有 `FRED_API_KEY not set` 的 skip 守卫（packages/data/tests/integration/sources/fred/test_rate_ingestion.py:14），tushare 侧应对齐：

1. tushare 集成测试统一加「token 未注入即 skip」守卫（按该目录既有 fixture/守卫惯例实现，覆盖 bond_yield 及其他同类直连测试——先 grep 清点）。
2. 有 token 时行为不变（仍真实调用）。

## Acceptance criteria

- [x] 无 token 环境：tushare 集成测试 skip 且给出明确原因，套件 exit 0。
- [x] 有 token 环境：真实调用行为不变。
