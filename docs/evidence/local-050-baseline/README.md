# local-050：迭代 0 首批装载基线

2026-11-17。规格：[local-050](../734-local-handoff/local-tickets/local-050.md)。
基线代码 `5a9098532385a54b958099681a89888cdd68c308`，分支 `codex/local-050-baseline`。
**本文件保留迭代 0 的物理布局与完整性实验。后续已实现的发布与消费链、仍未完成的验收，以 [local-050 当前进度](../734-local-handoff/local-tickets/local-050.md) 为准；不能把本实验当作完整产品验收。**
用户在实施中明确不承担旧方案兼容、旧产物和多版本历史保留成本；以票面新增裁决为准。

## 本批结论

- 年分区暂作首版候选：本次所有非空装载样本均满足票面相对时间预算，年布局文件更少，
  全窗略快；月布局把股票短窗完整校验读取从 33.49 MB 降到 6.26 MB。最终布局仍须经
  发布数据、P1 和单日更新验收，不能从这次纯装载实验推导整个产品已达标。
- 首次消费可采用 `read_bytes → SHA-256 → scan_parquet(同一 bytes) → collect`。
  哈希与解析固定同一字节对象，避免校验路径后重新打开文件；完整校验开销已纳入时间。
  不需要先增加一个缓存系统：本次首次完整校验耗时也低于同进程重复装载预算。
  先按请求持有物化输入；只有正式消费证据显示有必要时才增加有界跨请求缓存。
- 现有 payload 逻辑校验的主要成本是 Python 列表转换和 JSON 序列化。
  规范数据的逻辑认证应在发布阶段做，运行侧不重新计算整帧逻辑摘要。
- 未上线项目直接替换旧调用方；保留当前完成版本与在途输入的安全性、PIT 业务修订证据，
  不实施旧接口双轨兼容、历史运行环境恢复或长期历史产物引用管理。

## 输入、身份与测量条件

Apple M1 / 8 逻辑核 / 16 GiB RAM，macOS 26.6.2，Python 3.13.14，Polars 1.43.2，
`POLARS_MAX_THREADS=4`。代码/脚本/uv.lock 摘要在 [逐次测量](load-measurements.json)。
数据与实测均在独立 worktree；真实根仅只读，不下载、不写账本、不清理旧数据。
已有 Prefect 常驻服务未停，OS 文件缓存未控制。复审重跑开始时另有一次短定位测试
（14 例，pytest 报告 4.17 秒）重叠，不声称独占机器。**新进程不等于冷磁盘**。

原始路径见 [capture-config.json](capture-config.json)；按数组顺序读取每个文件一次，
复制到 `.cache/local-050/layout-1/inputs/<dataset>/<index>.parquet` 后固定；
[输入清单](input-manifest.json) 的 `files` 保存这些固定副本的 SHA-256/字节数，
`layouts` 保存实验年/月文件摘要、行数、范围和 schema。测量清单 SHA-256 为
`47584c1972197cb82aa4e3015e64fb5384c8572b106ea40a40dc5a82784fd15f`。
清单的 `source_config_sha256` 记录首次准备配置；随后只将 ETF 短窗成员从无事件的
510050.SH 改为有事件的 510180.SH，实际测量以清单内 `queries` 为准。

| 数据 | 固定输入 | 行数 | 性质与边界 |
| --- | --- | ---: | --- |
| 股票日线 | 2013–2026 年文件，14 个 | 13,084,716 | 当前 canonical 字节副本；不是已发布的 PIT 规范版本 |
| ETF 日线 | 2013–2026 年文件，14 个 | 1,638,167 | 同上；不是含公司行为的完整 ETF 策略输入 |
| income_statement | 69 个留存 payload | 1,064,964 | 保留重复/修订行，不做最终值裁决，也不认证历史可知性 |
| ETF 分红 | 16 个不同内容 payload | 126 | 只测事件物理装载；全窗内 102 行，不代表 102 个独立事件 |

实验仅按声明日期排序/分区，旧字段缺失以 null 对齐，不做业务标准化、身份重映射、
去重、覆盖证明或源许可升级。`etf_dividend` 旧载荷存在 20/22 列差异；这里的 null
对齐只使 I/O 实验保留原行，不建立产品兼容机制。

全窗读取 2013-01-01…2026-11-16（包括 2013 准备窗）；短窗读取
2026-09-01…2026-10-31、一个成员、身份/日期/值三列。短窗行数依次 38/38/16/2。
这个显式窗口仅测试物理裁剪，**不是已经证明策略所需 warmup 或披露前历史完整**。

## 装载结果

每种数据 × 全/短窗 × 年/月 × direct/verified/reuse 各五次，共 240 个新进程样本；
每轮反转模式顺序。direct 是原生 Polars 文件扫描，verified 先读完整固定字节并校验，
两者在计时内均 `collect`；计时和 RSS 采样后对结果逐值/类型/顺序比较，失败即中止。
reuse 只计已验证物化帧的 `clone`，首次加载时间另列；不声称它是已交付的产品缓存。
五次样本只报中位数和极差，不报 p95。

下表为中位秒；原始每次值、中位数、最小/最大值和 RSS 全部保留在 JSON。

| 工作负载 | 年：direct / verified | 月：direct / verified | 年/月验证读取 MB |
| --- | ---: | ---: | ---: |
| 股票全窗宽表 | 0.3474 / 0.5736 | 0.3606 / 0.6434 | 348.87 / 353.29 |
| 股票短窗窄列单成员 | 0.0039 / 0.0230 | 0.0038 / 0.0074 | 33.49 / 6.26 |
| ETF 全窗宽表 | 0.0463 / 0.0697 | 0.0584 / 0.0872 | 39.58 / 43.78 |
| ETF 短窗窄列单成员 | 0.0034 / 0.0078 | 0.0029 / 0.0039 | 7.90 / 1.59 |
| 财报全窗宽表 | 0.0269 / 0.0380 | 0.0398 / 0.0552 | 17.94 / 20.04 |
| 财报短窗窄列单成员 | 0.0032 / 0.0061 | 0.0034 / 0.0038 | 3.00 / 0.53 |
| ETF 分红全窗 | 0.0031 / 0.0039 | 0.0062 / 0.0057 | 0.108 / 0.317 |
| ETF 分红短窗 | 0.0028 / 0.0028 | 0.0024 / 0.0022 | 0.008 / 0.007 |

股票全窗 verified 最大 RSS 约 1.84 GiB；这是单数据集进程高水位，不能作为组合输入、
因子或引擎的内存预算。目录绑定只测实验 JSON 清单，尚无正式目录 p95 证据。

`verified_read_bytes` 是实际 `read_bytes()` 得到的字节总数；`selected_file_bytes`
是选中文件尺寸。原生 Rust scanner 的实际读取字节、物理磁盘字节未被仪表捕获，
以 `null` 表示，不能拿文件尺寸冒充实际 I/O。完整文件哈希要求读全选中文件：
日期分区减少读取字节，列/成员下推减少解析/物化，**不声称完整校验仍有列级磁盘裁剪**。
正式消费者要在同等输入与缓存条件下补齐 P0/P1 和 I/O 证据。

## 重排与热点

同一固定输入完整重做实验年/月布局三次，墙钟 14.545 / 13.504 / 14.158 秒，
中位 14.158 秒、极差 1.041 秒；每次所有分区 SHA-256、行数和范围与第一次相同。
[逐次布局结果](layout-rebuilds.json) 单列各数据集写入+校验时间。
这仅包括复制、读取、排序、重分区和 round-trip 校验，**不是 raw→规范发布全量构建**，
不据此宣布十五分钟构建或五分钟日更目标已通过。

现有 `FilesystemProviderPayloadStore.read_payload` 的五轮对照如下。每类固定选择
本次只读 catalog 中行数最多的一份非空 payload，复制字节及 `.schema` 后再测；
snapshot ID、输入 SHA-256、实际行数、逐次值和单次 cProfile 热点见
[payload-profiles.json](payload-profiles.json)。这些是读取局部 profile，不是全冻结占比。

| payload | 行数 | 原生读取 / 现有逻辑校验 / 固定字节校验（中位秒） |
| --- | ---: | ---: |
| stock_daily | 127,053 | 0.0082 / 0.0820 / 0.0103 |
| stock_status | 127,322 | 0.0021 / 0.0297 / 0.0018 |
| income_statement | 50,002 | 0.0066 / 0.0508 / 0.0091 |
| balance_sheet | 49,356 | 0.0043 / 0.0408 / 0.0059 |
| etf_dividend | 18 | 0.0003 / 0.0006 / 0.0004 |

大样本单次 profile 的 self time 主要在 `PySeries.to_list` 和 `orjson.dumps`。
源码链为 `SnapshotReadService.read → FilesystemProviderPayloadStore.read_payload →
ChecksumCompute.from_dataframe`。另已核对 `BacktestRuntimeBuilder._build_data_feed`
按 `asset_class == stock` 无条件打开财务加载；`FrozenHistoryProvider._merge_financial_payloads`
遍历可见载荷重复读、校验、映射，再 concat/unique/sort。尚未取得它们在实际全窗
应用运行中的分段占比，旧七十分钟报告不能替代这项证据。

## 复跑

保留工作目录 `/Users/chevy/Desktop/code/ditto-local-050/.cache/local-050`，
真实数据不会提交仓库。实验脚本使用现有 Polars 和标准库，没有新增依赖。

```bash
# source.json 的文件来自 capture-config.json；要复跑同一身份，必须用已固定副本，
# 原始 canonical 文件日更后的新内容只能成为另一次实验，不能冒充本次输入。
POLARS_MAX_THREADS=4 uv run --no-sync python scripts/evidence/versioned_parquet_baseline.py \
  prepare .cache/local-050/pinned-source.json .cache/local-050/new-layout
POLARS_MAX_THREADS=4 uv run --no-sync python scripts/evidence/versioned_parquet_baseline.py \
  measure .cache/local-050/new-layout/manifest.json .cache/local-050/new-measurements.json
```

复审修复后又完整重跑 240 样本；JSON 中代码 SHA 是运行开始时的 Git 基线，
另用逐 worker 固定脚本 SHA 绑定当时尚未提交的身份修复。

`prepare` 固定一次读取的配置字节并保留 `source.json`，拒绝覆盖既有目录；`measure` 拒绝少于五轮或空结果，逐样本检查清单身份，
读取固定文件内容。测试以真实 Parquet 覆盖跨年准备窗、窄列/成员裁剪、原文件变化后
固定副本稳定、clone 修改隔离、同大小替换和截断拒绝。空事件样本曾造成初次基准
不充分；增加失败反例后修复并完整重跑，本目录只交付非空最终测量。

## 未闭合项与下一批

- **CODE**：仅交付实验脚本；规范发布、按需财务加载、统一消费、撤销与恢复尚未实施。
- **TEST**：专项与最终验证结果见 local-050 交接；存储实验不证明应用端到端行为。
- **CONTRACT**：正式清单和用途矩阵尚未落实现有公共流程；本清单不作为生产格式。
- **PERFORMANCE**：已取得装载和物理布局证据；P1、必要 PIT/特征、引擎/结果落盘、
  全冻结 profile、正式日更/全构建、原生读取字节与并发 RSS 尚缺。
- **LIVE**：未重提旧全窗研究，未宣称有成交的完整回放或五交易日连续更新已完成。

下一批先完成迭代 0 的应用 P1 与冻结/财务分段 profile，并固定最小发布/请求匹配合同；
再实施价格垂直链。不要以本次不到一秒的装载替代整 run 性能，也不要把裸财报/事件
拼接实验接入严格研究。后续生产方案按用户最新裁决直接替换旧路径。

## 辅助实验的完整复跑命令

以下命令复用上述固定输入，计时范围与已记录实验一致。原运行的被测生产源码是
`5a9098532385a54b958099681a89888cdd68c308`；重排驱动消费的实验脚本摘要见
`layout-rebuilds.json.script_sha256`。重排比较整个分区记录（含 SHA-256、行数、
范围、字节数）；下例还将比较对象的清单摘要显式写入新输出。

```bash
POLARS_MAX_THREADS=4 uv run --no-sync python - <<'PY'
import tempfile
import time
from pathlib import Path
from scripts.evidence.versioned_parquet_baseline import (
    digest, prepare, read_json, write_json,
)
root = Path('.cache/local-050')
manifest = root / 'layout-2/manifest.json'
expected = read_json(manifest)
runs = []
for repeat in range(3):
    with tempfile.TemporaryDirectory(prefix='layout-repeat-', dir=root) as temp:
        started = time.perf_counter()
        actual = read_json(prepare(root / 'pinned-source.json', Path(temp) / 'prepared'))
        elapsed = time.perf_counter() - started
        for name, dataset in actual['datasets'].items():
            assert dataset['rows'] == expected['datasets'][name]['rows']
            for layout in ['year', 'month']:
                assert dataset['layouts'][layout]['files'] == (
                    expected['datasets'][name]['layouts'][layout]['files']
                )
        runs.append({
            'repeat': repeat, 'prepare_wall_s': elapsed,
            'datasets': {name: {layout: data['layouts'][layout]['layout_write_verify_s']
                               for layout in ['year', 'month']}
                         for name, data in actual['datasets'].items()},
        })
write_json(root / 'layout-rebuilds-recheck.json', {
    'expected_manifest_sha256': digest(manifest.read_bytes()), 'runs': runs,
})
PY
```

Payload 原测量先从只读 catalog 各选一份最大非空 payload，复制 Parquet 与 `.schema`；
每个选择的 snapshot ID 与完整 `ProviderPayloadArtifact` 已写入 `payload-profiles.json`。
复跑直接消费记录的身份，不重新选择当前 catalog 的最大载荷。下面输入根仍为原实验
固定副本；如副本已失，可按 JSON 的 `artifact.uri` 从留存档案恢复，并通过已记录
SHA-256 验证，不能以相同日期的新数据顶替。

```bash
POLARS_MAX_THREADS=4 uv run --no-sync python - <<'PY'
import cProfile
import json
import pstats
import time
from pathlib import Path
import polars as pl
from loguru import logger
from ditto_data.catalog.provider_payload import (
    FilesystemProviderPayloadStore, ProviderPayloadArtifact,
)
from scripts.evidence.versioned_parquet_baseline import digest, write_json
logger.remove()
root = Path('.cache/local-050/profile-inputs')
source = Path('docs/evidence/local-050-baseline/payload-profiles.json')
results = []
for recorded in json.loads(source.read_bytes()):
    artifact = ProviderPayloadArtifact(**recorded['artifact'])
    path = root / artifact.uri
    assert digest(path.read_bytes()) == recorded['file_sha256']
    store = FilesystemProviderPayloadStore(root)
    samples = []
    for repeat in range(5):
        modes = ['native', 'logical', 'bytes']
        if repeat % 2:
            modes.reverse()
        for mode in modes:
            started = time.perf_counter()
            if mode == 'native':
                frame = pl.read_parquet(path)
            elif mode == 'logical':
                frame = store.read_payload(artifact)
            else:
                payload = path.read_bytes()
                assert digest(payload) == recorded['file_sha256']
                frame = pl.read_parquet(payload)
            samples.append({'mode': mode, 'repeat': repeat,
                            'elapsed_s': time.perf_counter() - started,
                            'rows': frame.height})
    profile = cProfile.Profile()
    profile.runcall(store.read_payload, artifact)
    stats = pstats.Stats(profile)
    hottest = sorted(stats.stats.items(), key=lambda item: item[1][2], reverse=True)[:12]
    hotspots = [{'file': Path(key[0]).name, 'line': key[1], 'function': key[2],
                 'calls': value[1], 'self_s': value[2], 'cumulative_s': value[3]}
                for key, value in hottest]
    results.append({**recorded, 'samples': samples, 'profile': hotspots})
write_json(Path('.cache/local-050/payload-profiles-recheck.json'), results)
PY
```

## 最终验证与评审

实现首审提交 `a47ccdb7a`，集中修复提交 `136e01b82`；下列记录不代表远端 CI。

| 实际检查 | 结果与范围 |
| --- | --- |
| `task verify-push`（base `5a9098532`，HEAD `a47ccdb7a`） | 选择 `task check`；环境、Ruff lint/format、`task type-all` 源码/测试均通过；fast 套件 17,467 passed / 17 skipped / 4 failed，324.27 秒，随后中止 |
| 修复后专项 `pytest apps/backend/tests/unit/scripts/test_versioned_parquet_baseline_unit.py -q -n0 --no-cov` | 2 passed；两个新身份反例已先失败后通过，首审/复审均实际执行 |
| 修复后脚本 `basedpyright`、Ruff lint/format 与提交 hooks | 通过；测试类型检查由 changed-files hook 再验 |
| `task arch-check` | 失败：`ditto_apps.cli.commands.query.market → ditto_data.services.preflight_axes` 违反现有 import-linter 边界；生产文件与基线一致 |
| `task check-web` | 失败：web-lint 23 errors / 196 warnings / 5 infos；在 main 起始提交执行 `task web-lint` 同样复现；后续 Web 测试未执行 |
| `task check-contract` | 通过：static、4 项 OpenAPI conformance 和 compatibility 检查 |
| `task harness-check` | 通过：validator、148 tests + 116 subtests、270 tooling tests、2 Bun tests、harness 类型检查 |
| 测量产物核验 | 脚本/清单/uv.lock SHA 一致；240 样本均非空、每个 worker 同一脚本身份；全部摘要独立重算一致 |

完整 fast 失败段见 [verification-failures.txt](verification-failures.txt)。三项在起始
main `5a9098532` 单独复现：`test_apps_non_registry_code_does_not_import_forbidden_data_barrels`、
`test_production_plr0913_suppressions_are_bounded_typer_callbacks`、
`test_current_preflight_accepts_both_refreshed_live_profiles`。第四项
`test_memory_watermark_guard_fails_closed_with_progress` 单跑通过、所属文件 14 项通过；
额外预分配/释放内存的探针也通过，未复现全库失败，保留未归因状态。
未通过的门没有跳过、放宽或改写为绿；本批未修改触发这些失败的生产文件和既有测试。

首审范围 `5a9098532…a47ccdb7a`：Standards 2 项（配置/测量身份、辅助实验复跑），
Spec 1 项（同一复跑缺口）。集中修复后按 `a47ccdb7a…136e01b82` 独立复审：
**Standards 原 2 项闭合，新增 0；Spec 原 1 项闭合，新增 0。**
这是修复复审，不把两个轴无发现解释成全库绿、可合并或迭代 0 完成。


## 2026-11-18 正式读取服务配对测量

固定实现 `3b82de587547906fb33f4e55569b71d8ea826bf0`，正式 `CanonicalDataService` 与直接 Polars Parquet scanner 读取同一组已发布对象、同日期/列/成员，计时至实际物化。复用既有 layout-2 的已固定真实输入，共15,787,973行；每个源文件先验其既有SHA。股票/ETF保留原稳定ID，财务/分红按这些原ID映射；693个无法映射的财务源代码共60,055行仍完整保留，ID为null，不缩小原始数据量。额外的来源摘要及行序号只用于这个存储工作负载。它不是正式历史准备、全市场覆盖或PIT资格发布。

复跑（输出目录须不存在，命令均在仓库根执行）：

```sh
uv run --no-sync python -m scripts.evidence.canonical_read_baseline prepare .cache/local-050/layout-2/manifest.json .cache/local-050/reader-baseline-2
uv run --no-sync python -m scripts.evidence.canonical_read_baseline measure .cache/local-050/reader-baseline-2/config.json .cache/local-050/reader-baseline-2/measurements.json
```

八个工作负载×三种模式×五组交替配对，120样本均非空、逐帧相等；[完整逐次记录](canonical-reader-pairs-2026-11-18.json)包含工具/读取器/lock/config摘要、精确发布ID、行列数、实际校验读取字节和RSS；[工作负载准备记录](canonical-reader-inputs-2026-11-18.json)记录输入摘要与未解析行数。机器仍为Apple M1/16GiB、Polars八线程。每个样本新进程，OS文件缓存未控制；repeat在同进程一次正式加载后再请求，保持生产256MiB默认预算。

| 工作负载 | 直接P0（秒） | 首次含完整性校验（秒） | 同进程再请求（秒） |
| --- | ---: | ---: | ---: |
| prices_full | 0.219364 | 0.451263 | 0.438702 |
| prices_short | 0.003023 | 0.021344 | 0.000205 |
| etf_prices_full | 0.031055 | 0.069369 | 0.064592 |
| etf_prices_short | 0.003026 | 0.008057 | 0.000223 |
| income_statement_full | 0.029675 | 0.071423 | 0.000369 |
| income_statement_short | 0.004387 | 0.017504 | 0.000225 |
| etf_dividend_full | 0.002891 | 0.010412 | 0.000206 |
| etf_dividend_short | 0.001815 | 0.002530 | 0.000201 |

目录绑定120次p95为0.000592秒。所有首次及重复装载均满足票面相对/绝对组合预算；股票全窗最大RSS为2,319,351,808字节。股票和ETF全窗超过缓存预算，repeat确实重新读取完整所选对象；其余六类工作负载repeat的对象读取字节均为0。没有为全窗缓存抬高内存预算。

已验证读取字节按实际`Path.read_bytes`返回的对象缓冲精确累加；原生scanner逻辑读取字节和物理磁盘字节仍未测。两类字节不能用分区大小替代。当前只验收存储装载预算，不宣称应用P1、全源构建、全市场成功回放、真正冷磁盘或连续运行通过。工具两个真实文件反例测试通过，覆盖投影/非空/内容相等、冷读损坏、物化复用字节及未解析原始行保留。


## 财务回调配对测量

固定 `d77213c7`，512 个标的、每个端点 32,768 行，走真实 DataFeed 回调完成 80 次查询。五组配对校验值一致，中位耗时从 0.5942 秒降到 0.3099 秒。输入为合成数据，完整引擎 P1 另行测量。[逐次耗时及校验值](financial-lazy-pairs-2026-11-17.json)

## 普通回测与预选 Parquet 清单的整程配对

2026-11-18 在 `c652e69e`、macOS arm64 的隔离状态副本中，三个样本各运行五组。每次使用新 Python 进程，同组交替先后顺序。普通入口显式绑定版本，对照在计时前取得同一不可变清单。两条路径都经过生产读取、完整性校验、PIT、真实成交、费用与报告落盘，耗时从调用策略门面起算到报告返回。操作系统文件缓存未清空。

| 发布范围与实际回测窗 | 交易日 / 成交 | 普通中位秒 | 对照中位秒 | 预算秒 | 每次对象读取字节 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 5 只股票，含财务，2014-10-13 至 10-31 | 15 / 55 | 0.353 | 0.348 | 3.348 | 124296 |
| 13 只 ETF，2026-06-01 至 06-30 | 21 / 131 | 0.591 | 0.559 | 3.559 | 166665 |
| 13 只 ETF，2025-12-01 至 2026-01-30 | 43 / 263 | 1.622 | 1.619 | 4.619 | 314189 |

各样本的十个进程均绑定同一请求字节、代码和环境，同一样本的对象读取清单、经济结果摘要完全一致。验证回读实际报告和 Parquet，并逐日核对完整账户状态。第三个样本实际经历 5 次分红、20 条权益流水。原始逐次计时、峰值 RSS、文件摘要、字节及输入版本见[配对记录](ordinary-run-pairs-2026-11-18.json)。样本覆盖和交易日限定于表中范围。全市场发布与连续日更另行验收。

## DuckDB 直接读取规范分区

规范对象是 Zstandard 压缩的 Apache Parquet。Polars 的 Arrow 内存布局可随切片或回读改变。发布器在内存中编码一次无压缩 Parquet 来比较规范内容，清单的 `sha256` 仍对应磁盘上压缩对象的实际字节。研究导出选择 Feather 时才走单独的 Arrow IPC 写入路径。

在只读副本绑定确切的发布 ID，从该清单的单个数据集取 `files[].sha256`，将 `objects/<sha256>.parquet` 复制到本次核验独占的临时目录，在副本上逐项校验摘要及物理 schema 后，把同一份固定文件列表传给 DuckDB 的 `read_parquet([...], hive_partitioning=false)`。对象目录同时容纳多个版本和不同数据集，通配整个目录会混入其他版本。直接 SQL 用于已选发布的独立核验；正式消费的撤销、截止时间、用途和 PIT 校验在 Ditto 运行路径执行。

用 DuckDB CLI 1.5.4 与 Polars 1.43.2 对照。对每个数据集验证完整行数及逐列非空数，对每个分区起止日期匹配的全行验证列类型、空值及精确值。存储基线覆盖四个数据集、61 个分区、15,787,973 行，其中 126,055 行逐值比较。另验证五股财报发布和两个 ETF 发布，包含布尔状态、日期、字符串、整数、价格和复权数据。逐发布结果见[实测记录](duckdb-parquet-2026-11-18.json)。

从仓库根目录复查任意本地发布，参数为规范存储目录与完整版本 ID。探针使用已安装的独立 CLI，只在临时目录写对照结果。

```sh
uv run --no-sync python scripts/evidence/check_duckdb_parquet.py "$canonical_root" "$data_version_id"
```

DuckDB 1.5.4 将已物化因子的可知时刻读为 `TIMESTAMP WITH TIME ZONE`，与 Polars 取得相同的 UTC 微秒值。规范文件中的 `BIGINT` 值 `9007199254740993` 也精确相等。直接查询应传入同一版本、同一数据集的文件列表。[DuckDB Parquet 读取接口](https://duckdb.org/docs/stable/data/parquet/overview)

另外在隔离环境用 PyArrow 25.0.1、pandas 3.0.5 和 Polars 1.43.2 回读股票及两份 ETF 发布。三者读取同一份已校验字节，逐列逐值核对全部 40,444 行，包括空值。三份清单引用 52 个分区，其中 42 个为不同内容对象。在含空值的 Int64 反例中，pandas 默认读取会把 `9007199254740993` 转成浮点数并舍入为 `9007199254740992`。使用 `pd.read_parquet(path, engine="pyarrow", dtype_backend="pyarrow")` 可同时保留整数和空值。[pandas 读取参数](https://pandas.pydata.org/docs/reference/api/pandas.read_parquet.html)

## 单日延长与独立全量重建

固定 `1d5d1af5` 和真实五股财务数据，把 2014-10-30 的版本延长至 2014-10-31。三轮各自新建目录，先准备前一版本，再运行增量，最后用独立空目录重建同一最终窗口。三轮全部规范分区、文件摘要、源观察和业务上下文一致。每轮增量回读 293 份源载荷，独立重建回读 556 份；本机中位耗时 7.140 秒与 8.236 秒，范围分别为 6.905–7.399 秒与 7.996–10.539 秒，OS 缓存未控制。来源撤销与跨年类型提升另有回归。逐轮数据见[增量配对记录](source-increment-2026-11-18.json)。

固定 `a2f94ac6` 后，在同一五股发布上运行四种初始资金与五种成交参与率的笛卡尔积。20 次真实回测都读取同样的 8 个规范对象，均有 15 个净值日期和 11–61 笔成交，共产生 6 种不同经济结果。运行期间用断言拦截历史准备和原始载荷回放入口，两者调用次数均为零。每次回读报告与成交、现金、持仓和费用；参数与结果见[逐次记录](ordinary-parameter-variants-2026-11-18.json)。

另用 1–4 日执行延迟检视同一窗口。原引擎按既有期末规则在最后交易日执行未到期信号，4 日延迟会在 15 个交易日产生 19 行净值，其中最后日期出现 5 次。该现象独立于数据版本和 Parquet 读取，延迟样本未计入上述 20 次的逐日对照。

## 全市场停牌与复权因子复查

2013 年预热的 22 只证券共 1,531 格无报价，逐格对齐 44 份发行人公开的暂停、恢复或终止上市材料。记录保留公开日期、有效区间、PDF 地址与 SHA-256。后来的恢复公告只用于回顾核对。原始停复牌接口按六组重新取数，命中 359 个已知停牌对照，原缺口命中 0 格。正式回放还需将公告绑定到稳定证券身份和当时可知的日期。[公告和冻结快照清单](source-gap-review-2026-11-18.json)

最初缺因子的 78 格里，按稳定身份及冻结的摘牌日逐格运行执行行情查询，65 格已退出市场，无新行情。其余 13 只证券均缺 2026-02-03 的估值因子。额外调用 Tushare `stk_factor_pro` 读取原清单中 14 个日期的全市场，118 个原生对照值精确相同，目标格返回 0 个值。13 只证券各自 2 月 2 日和 4 日的原生因子相等，4 日的数值只用于事后核对。[逐证券相邻原值、上市区间与接口结果](source-gap-review-2026-11-18.json)

取上述 15 个稳定证券身份在 2014-01-01 至 2026-06-10 的 661 个源快照，筛选上市期间、源标记停牌且无当日报价的日期。先用最后真实交易日价格和原生因子计算，再与保留的停牌日原生因子比较。无已知分派 944/944 精确相同。有已知现金分派的 93 格仅涉及两只证券的两个停牌区间，理论值与原生因子均相差超过 0.0001。没有送转股盲样，其他公司行为的覆盖和历史原始版本完整性也未认证。正式数据保持 13 格缺失。[输入摘要、盲测和误差实例](heldout-adjustment-factors-2026-11-18.json)

### 受限停牌估值回放

`data-products prepare-history` 的股票请求可显式设置 `"restricted_suspension_valuation": true`。准备窗须覆盖被估值证券最后一次实际交易以及 2026-02-02 的原生因子。只对已核准的 13 格检查证券身份、报价锚、停牌状态来源、公告摘要和当时可知的两个原生因子。原值存在时优先使用原值，事件冲突或证据不符时拒绝。推导值、前次原生值来源与公告摘要记录在执行估值行；原生复权表保持原始观察。

回放时选择历史重建并指定受限发布的完整版本 ID。受限版本单独登记；普通版本的最新指针、Paper 及正式研究输入使用各自原有的资格检查。历史输入记录会注明受限估值用途。


### 受限回放与全市场检查结果

| 真实输入及范围 | 验证结果 |
| --- | --- |
| 2026-02-03 的 13 个已核准估值 | 包括凯德石英在内，13 格均可从当时已知的报价、原生因子与公告重建，推导行单独标记。正式估值仍要求原生因子。 |
| 固定沪深样本，5 只对照及 12 只停牌证券 | 运行 `restricted-050-06a9059dfbeb`，版本 `4054ad099aff686462a77acf6b96545c8715a5cae91b80adeaa5e4fdbe40e478`。2026-01-05 至 02-06 共 25 个交易日、191 笔模拟成交。按成交方向和股数还原，2 月 3 日 12 只停牌证券均有持仓，当天这 12 只成交为零。原生因子表没有这些推导行。 |
| 普通准备、普通回测及 Paper | 同一范围的普通准备因原生因子缺失而被拒。普通回测与 Paper 估值入口显式指定该受限版本，均被拒。 |
| 包含全部 13 只的 18 只证券样本 | 冻结估值成功。北交所凯德石英（920179）的交易规则不在引擎现有覆盖中，执行准备在此停止。 |
| 5,847 个历史成员，2013 年预热，2014 年至 2026-11-06 交易窗 | 在 `e91025cb` 的隔离副本上越过复权检查，388.48 秒后因异常 OHLC 停止，峰值 RSS 6,681,001,984 字节。此次没有发布全市场版本，成功构建的耗时尚待测量。 |

全市场冻结源中有 398 个 OHLC 含零的交易日记录。17 个已有全零停牌识别，其余 381 个分布于 148 只股票、75 个交易日，来自 18 份报价与 6 份状态快照。它们都有独立的停牌记录，开盘价、成交量和成交额均为零，收盘价等于正的前收盘价。380 条最高和最低价为零，另 1 条为秦港股份 2026-10-21，最高、最低和收盘价均为 3.57。重新读取 6 月 10 日、9 月 4 日、10 月 21 日和 11 月 5 日的 Tushare `daily` 及 `suspend_d`，这四天的 14 条逐项吻合。

通过正式冻结与执行行情查询复扫这 148 只股票，包含 16,540 条信号报价和 13,843 条交易窗执行记录。381 条占位报价全部从信号历史移除，381 条执行估值均携带过去实际交易的日期、相同价格和源快照，成交量和金额均为零。独立停牌证据为空的反例保留全部 381 条原始记录供质量检查。冻结窗之前的估值锚、迁码前后报价、摘牌后异常报价分别有回归覆盖。

北交所执行规则还需按生效日期及证券状态绑定。2021 年原规则于开市日生效，2026 年修订中部分条款有单独的生效安排。[北交所 2021 年交易规则](https://www.bse.cn/jygl_list/200010919.html) · [2026 年修订公告](https://www.bse.cn/jygl_list/200028217.html) · [部分条款实施公告](https://www.bse.cn/jygl_list/200029608.html)

检查受限发布时，在上面的 DuckDB 核验命令末尾加 `--historical-valuation` 并传入完整版本 ID。

在 `ac553fde8` 再次独立准备并回放相同沪深样本，成交明细、交易明细、净值及账户统计四张表逐值一致，导出的报告保留受限用途。DuckDB 1.5.4 与 Polars 1.43.2 读取该受限发布的同一批 38 个分区引用，14,650 行所有列逐值一致，含 12 条派生估值及其公告摘要。全市场按原冻结窗口再次扫描，398 条异常原始记录均有独立停牌证据，归一后该项异常为零。[版本、回放、SQL 对读与原生取证](source-gap-review-2026-11-18.json)

对原池 5,847 个历史证券身份逐一调用交易板块分类，361 个尚无相应规则。其中 360 个来自北交所，另一个为 689009.SH。上交所公告将其登记为九号公司境内存托凭证。完整回放还需确定存托凭证在既定股票池中的身份及适用规则。[上交所上市公告](https://www.sse.com.cn/disclosure/announcement/listing/c/c_20201027_5242851.shtml)

### 2013 年预热公告

22 只证券的公告证实了 1,531 个无报价日期。仅作预热时可接受这些日期。逐日检查同时要求日期早于首个执行基准日、已到公告生效日、公告早于该日公开，且原文在本次准备截止前已经取得。恢复或终止的后续公告保留在核对材料中。入选日期与证券身份固定，后续交易日继续执行原来的价格、复权和估值检查。[发行人公告与本地收件记录](source-gap-review-2026-11-18.json)

产品复扫中有 1,219 个日期同时保留供应商的非停牌标志和原状态版本 ID，312 个日期明确记录供应商状态缺失。按完整键读回 `warmup_suspensions` 可区分两者。原 `stock_status`、`stock_daily`、`stock_execution` 和 `adj_factor` 保持各自来源。正式七股样本中，000403.SZ 和 000831.SZ 各有 25 个获准日期，普通准备、固定版本读回和 15 日回测通过，产生 75 笔模拟成交。


全市场从 2014 年首个交易日开始执行，2013-12-31 同时承担首日原生价格和复权校验。该请求有 1,527 格仅作预热（1,215 个供应商标志冲突、312 个缺状态）。另外 4 格属于执行基准，涉及 000751.SZ、000693.SZ、600087.SH、600385.SH。4 只在 12 月 31 日均有原生因子，当天均缺报价。回归已复现只凭公告跳过基准会漏掉首日的公司行为校验，修正后发布拒绝、当前版本指针保持原值。

七股发布在固定提交 `93a82644b` 生成版本 `52a8ca653feec3f288ba811b384ddf9f8dde584bf80da90a2736082925726ff7`，运行 `lookback-050-a00a28b1e99f`。DuckDB 1.5.4 与 Polars 逐列逐值核对全部 16 个分区、15,304 行，包括 50 行公告证据及这 50 日原有的原生复权记录。

同一提交用 5,847 个成员运行 2013–2026 受限数据准备，在活动期报价覆盖检查拒绝发布。最先报错的是上面 4 只证券的 2014-01-02。带 profiler 的失败耗时 602.17 秒，峰值 RSS 5.94 GB。成功全量构建的耗时指标仍待验收。

逐年复核同一池及日历，2014-01-01 至 2026-11-06 有 58 只证券、11,980 个成员日在上市区间内同时缺成交报价和肯定的供应商停牌标志。11,900 格标志为假，80 格缺状态。其中 11,681 格有当天可知的原生复权因子，299 格缺原生因子，涉及 601268.SH 的 242 格与 600680.SH 的 57 格。367 格落在此前已核验的停牌公告区间内。活动期持仓可能需要估值，现有 2013 公告授权仅用于预热。下表文件列明逐年、逐证券数量和逐日键摘要。[活动期全池复扫](active-quote-coverage-2026-11-18.json)

北交所 360 个冻结身份在交易所存续期间有 267,459 个实际成交日。用原始前收盘计算 30% 边界，涨停价向下、跌停价向上取整至分，与 267,168 个成交日的原生上下限逐分吻合。其余 291 天为 289 个新股首日和两个退市整理首日。广道退为 2025-12-11，云创退为 2026-07-09。开市当日 71 只平移股有正的原生上下限，10 只新股的供应商原值均为 99999.99 和 0。这些数字用于核对日线规则，北交所执行能力仍待实现。[北交所开市规则](https://www.bse.cn/jygl_list/200010919.html) · [广道退公告](https://static.cninfo.com.cn/finalpage/2025-12-31/1224914410.PDF) · [云创退公告](https://www.bse.cn/disclosure/2026/2026-07-09/4084018cd2d44205908924bd37453849.pdf)

### 外部行情异常与决策截面

同一份六股真实历史数据在两个独立研究账户中重放。两侧使用相同的正式发布与回测服务，用固定配置的目标持仓控制对 000629.SZ 的暴露。2017-05-05 缺可靠估值，持仓账户保留 176,344 股及最后可信日 5 月 4 日的现金和净值；另一账户完成至 5 月 12 日，共 27 个交易日、27 笔成交。五个有原生复权与可核验价格锚的停牌日仅用于估值，公告已知的停牌资格也覆盖缺估值的日期。[版本及两账户结果](account-gap-2017-05-05.json) · [供应商文档和社区个案](vendor-anomalies-research.md)

普通因子选股使用决策截止时已备齐必需因子的证券。逐日明细保存候选数、可用数和剔除原因；执行日才出现的缺报价保留原目标，已知缺估值的持仓保存最后可信净值。发行人已公告全天暂停期间出现的正成交量打印留作冲突证据，后续估值仍引用公告前的真实成交。

在 fa75142e 的全市场受限准备中，4 只首日基准证券通过了报价覆盖检查，包括 000693.SZ 的 2007-04-27 原生收盘 7.37 元。此轮在北交所 920964 的执行规则处停止，耗时 493.33 秒，峰值 RSS 8.16 GiB。该次未发布全市场版本。

在 `f89c338a`，Python 默认非在线套件 18,433 项通过、71 项跳过。DuckDB 1.5.4 与 Polars 对读两账户样本的 11 个数据集、24 个分区文件，共 4,405 行，抽取 147 个边界行逐值核对，覆盖缺估值记录与 6 条停牌公告记录。

在 `853144bd`，北交所 920964 的真实样本通过正式准备与回测服务。数据版本 `26ec0876405dec7f2bccaeaf34d18451fd53550c65d75fd49eb3ffff315e0b43`，运行 `lookback-050-648e0f4257f3`。2022-04-26 至 05-12 跨过户费调整，共 10 个交易日、18 笔模拟成交，首笔为 19,883 股、每股 3.56 元。该样本用固定目标控制暴露。同一提交的全市场准备在 588.71 秒时发现 920130 的北交所上市日是 2023-11-02，供应商留存了该证券此前的新三板行情。`e4c7a665` 将北交所规则适用期限定为各证券在北交所的上市区间。[北交所原规则](https://www.bse.cn/jygl_list/200010919.html) · [2026 年交易规则](https://www.bse.cn/jygl_list/200028217.html)

在 `e4c7a665`，5,846 只证券均成功绑定交易规则。受限准备在平安银行 2024-06-25 的公司行为对账停止。该日与前一日的价格参考均为 9.98 元，原生因子从 125.050 变为 125.049，发行人披露该年度分红的除息日为 6 月 14 日。对同一份冻结输入按上市区间重放原验证器，共 12,720,503 个证券日。按每行首先遇到的错误统计，公司行为 12,902 格、限价 3,290 格。其中 10,764 个有真实成交的日期和 213 个停牌日同时满足原生因子相差至多 0.001、价格参考未变及冻结分派表当日无事件。该计数仅描述观测条件。[全池逐类统计](execution-conflicts-2026-11-18.json) · [发行人半年报](https://disc.static.szse.cn/disc/disk03/finalpage/2024-08-16/e997ceb0-6558-42dd-9c96-8ce6e16a75ad.PDF)

### 全市场受限价格发布和 DuckDB 复核

固定提交 `1f0462a0` 在隔离副本首次发布全池价格版本 `acca05073a67b2aae3330a3802fa55a247deaded5ca439a9e87442acf153420c`。2013 年预热，2014 年至 2026-11-06 交易窗，耗时 623.30 秒，峰值 RSS 8.70 GiB。操作系统缓存未控制。DuckDB 1.5.4 与 Polars 对 10 个数据集、113 个分区的 66,742,042 行核对总数及各列非空数，另对分区边界的 560,163 行逐列精确比对。该发布不含财报与基准，保留受限用途。[完整清单及复核结果](full-market-prices-2026-11-18.json)

原生行情与分派无法对账的 12,902 格均未进入执行报价。只有限价冲突的 510 格保留真实估值，执行上下限为空，订单记录未成交原因。另有缺价 893 格、停牌日缺原生因子 298 格、异常原始行情 2 格。复权精度差异暂按公司行为冲突隔离。固定提交 `f7c15b5f` 的真实存储回归另外覆盖了卖清后的登记权益，缺乏可信依据时，5,000 股已登记权益保留在断点，模拟账本未产生争议股息的应收或入账。


### 16 GiB 工作站上的长窗回放

全市场构建与回放分开执行。长窗回放按月读取固定版本的执行行情，检查点按日保留账户事实并压缩重复分派声明，报告复用本次运行已经读取的基准收盘。在取得 2019-12-24 检查点的 1,459 日回放中，进程的采样物理峰值为 2.05 GiB。构建同版全市场数据的峰值为 3.55 GiB。macOS 的物理占用、RSS、系统交换空间是不同的量。[构建、账本和监测数据](full-window-progress-2026-11-19.json)

在 16 GiB 机器复跑这组数据时，先在启动工作进程的 shell 设置以下环境。CLI、API 或研究进程从该环境启动后使用同一线程上限。Polars 在进程启动时确定线程池大小。观测限额由实验进程的外部监测器实施。[Polars 线程池说明](https://docs.pola.rs/api/python/stable/reference/api/polars.thread_pool_size.html)

```sh
export POLARS_MAX_THREADS=2 RAYON_NUM_THREADS=2 OPENBLAS_NUM_THREADS=1
uv run --no-sync python -m ditto_apps.cli.main data-products prepare-history request.json
```

`request.json` 是本次研究的数据准备请求，包含历史股票池、资产类别、预热起止日、交易窗起点及需要的基准与财报。规范行情落盘为 Parquet。DuckDB 可直接读取同版清单登记的分区文件。复核脚本使用固定版本、两线程和 256 MB 的 DuckDB 缓冲上限。
