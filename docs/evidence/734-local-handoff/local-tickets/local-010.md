# 本地票 local-010：复盘证据身份类型校验

状态：待立票｜来源：#778 留档｜优先级：低

## What to build

AccountPeriodReview.evidence_ids 只对 research-judgment: 前缀做存在性校验，其他身份（paper-history:/manual-history:/model-history: 等 result_id）按字符串原样冻结，伪造/失效身份会被保存，重开视图只显示字符串不报错。按前缀族补格式/存在性校验。

## Acceptance criteria

- [ ] 已知前缀族（history result_id/judgment id/backtest run id）格式校验；不可校验存在性的前缀明确留档其边界。
- [ ] 失效/伪造身份在保存或重开时明确报错，不静默显示。
- [ ] 「引用方负责真实性」语义若保留部分前缀，逐前缀留档理由。
