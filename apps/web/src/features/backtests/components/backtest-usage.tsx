import { IdentityText } from "@/components/ui/identity-text";
import { useStudyMembers } from "@/entities/query-clock";
import { type BacktestReport, legacyBacktestUsage } from "../types";
import { BacktestEvidence } from "./backtest-evidence";

export function BacktestUsage({ report }: { readonly report: BacktestReport | undefined }) {
	const scope = report?.usageContext ?? legacyBacktestUsage;
	const inputs = scope.samplePool === "recorded_input_union" ? scope.inputInstrumentIds : null;
	const { digest } = useStudyMembers(inputs);
	return (
		<aside
			aria-label="回测使用边界"
			className="shrink-0 border-b border-(--color-border-subtle) bg-(--color-surface-strip) px-4 py-2 text-xs"
		>
			<p className="font-medium text-(--color-risk-warning-fg)">
				{scope.intendedUse === "research_protocol" ? "严格研究流程产物（资格另验）" : "受限历史研究"}
				{" · 严格历史可得性未认证"}
			</p>
			<p className="mt-1 text-(--color-foreground-secondary)">
				完成仅表示执行结束；结果不自动授予策略晋级、信号启用或 Paper 授权。
			</p>
			<details className="mt-1">
				<summary className="cursor-pointer text-(--color-foreground-secondary)">样本范围、来源与已知限制</summary>
				<div key={report?.runId} className="mt-2 max-h-48 space-y-2 overflow-auto text-(--color-foreground-secondary)">
					<p>
						实际区间：{report?.periodStart || "未记录"} → {report?.periodEnd || "未记录"}
					</p>
					{inputs?.length ? (
						<>
							<p>
								区间输入并集 {inputs.length} 只 · 不能据此判断逐日成员相同
								{digest && (
									<>
										{" "}
										· <IdentityText value={digest} label="输入并集摘要" />
									</>
								)}
							</p>
							<details>
								<summary className="cursor-pointer">查看输入标的编号</summary>
								<p className="break-all">{inputs.join("、")}</p>
							</details>
						</>
					) : (
						<p>{inputs ? "运行期间的输入标的并集未记录。" : "样本池语义未记录，不能推定为历史全市场。"}</p>
					)}
					<ul className="list-inside list-disc">
						{scope.limitations.map((limitation) => (
							<li key={limitation}>{limitation}</li>
						))}
					</ul>
					<p>原报告策略版本、来源与成本记录</p>
					<BacktestEvidence fields={report?.strategyPromotion} />
					<p>原报告时间守卫（不代表来源认证）</p>
					<BacktestEvidence fields={report?.pitPolicy} />
				</div>
			</details>
		</aside>
	);
}
