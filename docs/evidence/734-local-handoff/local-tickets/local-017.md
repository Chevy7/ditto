# 本地票 local-017：tushare 集成测试缺 token 时 error 而非 skip

状态：待实施｜来源：local-002/local-003 验证记录（5 例预存 setup error，2026-11-14 在 main 复核定性）｜优先级：低

## What to build

`packages/data/tests/integration/sources/tushare/test_bond_yield.py` 的 5 例集成测试直连真实 api.tushare.pro：环境无 token 注入时以 `SourceAuthenticationError: 您的token不对` 在 setup 阶段 **error**（非 fail 也非 skip），污染测试结果信号。对照组 FRED 集成测试已有 `FRED_API_KEY not set` 的 skip 守卫（packages/data/tests/integration/sources/fred/test_rate_ingestion.py:14），tushare 侧应对齐：

1. tushare 集成测试统一加「token 未注入即 skip」守卫（按该目录既有 fixture/守卫惯例实现，覆盖 bond_yield 及其他同类直连测试——先 grep 清点）。
2. 有 token 时行为不变（仍真实调用）。

## Acceptance criteria

- [ ] 无 token 环境：tushare 集成测试 skip 且给出明确原因，套件 exit 0。
- [ ] 有 token 环境：真实调用行为不变。
