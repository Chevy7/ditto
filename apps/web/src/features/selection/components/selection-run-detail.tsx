import { IdentityText } from "@/components/ui/identity-text";
import { Panel, PanelBody, PanelHeader } from "@/features/shell";
import type { SelectionRun, SelectionRunDiff } from "../api";

function truthLabel(value: boolean, yes: string, no: string): string {
	return value ? yes : no;
}

export function SelectionRunDetail({
	diff,
	run,
}: {
	readonly diff: SelectionRunDiff | null;
	readonly run: SelectionRun | null;
}) {
	return (
		<Panel className="m-4 ml-0 h-[calc(100%-2rem)]" data-info-level="l2" data-info-unit="selection-detail">
			<PanelHeader
				title="SelectionRun 证据"
				subtitle={run ? `${run.asset_kind} · ${run.status}` : "exact run required"}
			/>
			{/* 运行身份常驻面板顶部（不进滚动流）：滚动容器首块在无等待截图下
				有 paint 丢失前科（视觉门 V1'），固定区不受滚动重绘影响。 */}
			{run && (
				<div data-info-unit="selection-identity" className="shrink-0 border-b border-(--color-border-subtle) px-4 py-3">
					<section aria-label="运行身份" className="space-y-2">
						<p className="break-all font-mono text-xs leading-5 text-(--color-foreground-secondary)">
							<IdentityText value={run.run_id} />
						</p>
						<dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
							<dt className="text-(--color-foreground-tertiary)">as of</dt>
							<dd>{new Date(run.as_of).toLocaleString("zh-CN")}</dd>
							<dt className="text-(--color-foreground-tertiary)">spec</dt>
							<dd>
								{run.spec_id} · v{run.spec_version}
							</dd>
							<dt className="text-(--color-foreground-tertiary)">seed</dt>
							<dd className="font-mono">{run.seed}</dd>
							<dt className="text-(--color-foreground-tertiary)">universe</dt>
							<dd className="break-all font-mono">
								<IdentityText value={run.universe_snapshot_id} />
							</dd>
						</dl>
					</section>
				</div>
			)}
			<PanelBody className="space-y-5 overflow-y-auto p-4" reveal={false}>
				{run ? (
					<>
						<section aria-labelledby="selection-lineage" className="pt-1">
							<h3
								id="selection-lineage"
								className="text-xs font-semibold tracking-wide text-(--color-foreground-secondary)"
							>
								LINEAGE
							</h3>
							<ul className="mt-2 space-y-1 font-mono text-[11px] text-(--color-foreground-tertiary)">
								{run.source_snapshot_ids.map((snapshotId) => (
									<li key={snapshotId} className="break-all">
										<IdentityText value={snapshotId} />
									</li>
								))}
							</ul>
						</section>

						<section aria-labelledby="selection-next-actions" className="border-t border-(--color-border-subtle) pt-4">
							<h3
								id="selection-next-actions"
								className="text-xs font-semibold tracking-wide text-(--color-foreground-secondary)"
							>
								下游动作
							</h3>
							<div className="mt-2 grid grid-cols-2 gap-2 text-xs">
								<a
									className="rounded-(--radius-sm) border border-(--color-border-subtle) p-2 hover:bg-(--color-interaction-hover-subtle-bg)"
									href="/research/factors"
								>
									因子实验室
								</a>
								<a
									className="rounded-(--radius-sm) border border-(--color-border-subtle) p-2 hover:bg-(--color-interaction-hover-subtle-bg)"
									href={`/markets/watchlist?selectionRunId=${encodeURIComponent(run.run_id)}`}
								>
									Watchlist
								</a>
								<a
									className="rounded-(--radius-sm) border border-(--color-border-subtle) p-2 hover:bg-(--color-interaction-hover-subtle-bg)"
									href={`/portfolio/model?selectionRunId=${encodeURIComponent(run.run_id)}`}
								>
									Model
								</a>
								<a
									className="rounded-(--radius-sm) border border-(--color-border-subtle) p-2 hover:bg-(--color-interaction-hover-subtle-bg)"
									href={`/portfolio/paper?selectionRunId=${encodeURIComponent(run.run_id)}`}
								>
									Paper
								</a>
							</div>
						</section>
					</>
				) : (
					<p className="text-sm text-(--color-foreground-tertiary)">选择一个已保存运行查看精确证据。</p>
				)}

				{diff && (
					<section aria-labelledby="selection-diff" className="border-t border-(--color-border-subtle) pt-4">
						<h3 id="selection-diff" className="text-xs font-semibold tracking-wide text-(--color-foreground-secondary)">
							运行差异
						</h3>
						<div className="mt-2 grid gap-2 text-xs">
							<p>{truthLabel(diff.data_changed, "数据快照已变化", "数据快照未变化")}</p>
							<p>{truthLabel(diff.industry_rotation_changed, "行业轮动已变化", "行业轮动未变化")}</p>
							<p>{truthLabel(diff.spec_changed, "SelectionSpec 已变化", "SelectionSpec 未变化")}</p>
							<p>
								{diff.added_candidate_ids.length > 0 && (
									<span className="block">
										新增入选 <span className="font-mono">{diff.added_candidate_ids.join("、")}</span>
									</span>
								)}
								{diff.removed_candidate_ids.length > 0 && (
									<span className="block">
										退出候选 <span className="font-mono">{diff.removed_candidate_ids.join("、")}</span>
									</span>
								)}
								{diff.added_candidate_ids.length === 0 && diff.removed_candidate_ids.length === 0 && (
									<span className="text-(--color-foreground-tertiary)">名单未变化</span>
								)}
							</p>
							{diff.exclusion_changes.map((change) => (
								<p key={change.instrument_id} className="font-mono">
									{change.instrument_id} · {change.before_reason ?? "入选"} → {change.after_reason ?? "入选"}
								</p>
							))}
							{diff.rank_changes.map((change) => (
								<p key={change.instrument_id} className="font-mono">
									{change.instrument_id} · {change.before_rank} → {change.after_rank}
								</p>
							))}
						</div>
					</section>
				)}
			</PanelBody>
		</Panel>
	);
}
