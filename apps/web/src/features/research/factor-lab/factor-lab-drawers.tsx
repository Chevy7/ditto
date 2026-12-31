import { useMemo, useState } from "react";
import {
	DittoTable,
	type DittoTableColumn,
	InstrumentAutocomplete,
	type InstrumentAutocompleteOption,
} from "@/components/data";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useInstrumentSearchOptions } from "@/entities/instrument";
import { apiErrorDetail, describeApiError } from "@/lib/api-error-text";
import type { FactorCatalogItem } from "../api/factor-catalog";
import type { UniverseDefinition } from "../api/universes";
import { useFactorCatalog } from "../hooks/use-factor-catalog";
import { useUniverseReadIssue } from "../hooks/use-universe-readiness";
import { useUniverseCommands, useUniverseMembers, useUniverses } from "../hooks/use-universes";

export interface FactorUniverseDrawerProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly selectedUniverseId: string | null;
	readonly originalPool?: string | null;
	readonly asOfDate: string;
	readonly onSelectUniverse: (universe: UniverseDefinition | null) => void;
}

export function FactorUniverseDrawer({
	open,
	onOpenChange,
	selectedUniverseId,
	originalPool,
	asOfDate,
	onSelectUniverse,
}: FactorUniverseDrawerProps) {
	const universesQuery = useUniverses();
	const membersQuery = useUniverseMembers(selectedUniverseId ?? "", asOfDate);
	const commands = useUniverseCommands();
	const [deleteId, setDeleteId] = useState<string | null>(null);
	const [newId, setNewId] = useState("");
	const [newName, setNewName] = useState("");
	const [memberPick, setMemberPick] = useState<InstrumentAutocompleteOption | null>(null);
	const [memberFeedback, setMemberFeedback] = useState<string | null>(null);
	const instrumentSearch = useInstrumentSearchOptions(memberPick ? [memberPick] : [], open);

	const rows = universesQuery.data ?? [];
	const selectedUniverse = useMemo(
		() => rows.find((r) => r.universeId === selectedUniverseId) ?? null,
		[rows, selectedUniverseId],
	);
	const isSelectedCustom = selectedUniverse !== null && selectedUniverse.universeType === "custom";

	const readIssue = useUniverseReadIssue(selectedUniverseId, universesQuery, membersQuery);
	const membersLocked = Boolean(readIssue) || commands.update.isPending || commands.remove.isPending;
	const retryPool = () => {
		setDeleteId(null);
		void universesQuery.refetch();
		if (selectedUniverseId) void membersQuery.refetch();
	};
	const handleAddMember = () => {
		if (membersLocked || !selectedUniverse || !memberPick) return;
		const existing = (membersQuery.data ?? []).map((m) => String(m.instrumentId));
		const nextCode = String(memberPick.instrumentId);
		if (existing.includes(nextCode)) {
			setMemberFeedback(`${memberPick.tsCode} 已在当前资产池中`);
			return;
		}
		setDeleteId(null);
		setMemberFeedback(null);
		commands.update.mutate(
			{
				universeId: selectedUniverse.universeId,
				name: selectedUniverse.name,
				description: selectedUniverse.description,
				effectiveDate: asOfDate,
				members: [...existing, nextCode],
			},
			{
				onSuccess: () => {
					setMemberFeedback(`已添加 ${memberPick.tsCode} ${memberPick.name}（生效日 ${asOfDate}）`);
					setMemberPick(null);
				},
			},
		);
	};

	const handleRemoveMember = (instrumentId: number) => {
		if (membersLocked || !selectedUniverse) return;
		const nextMembers = (membersQuery.data ?? [])
			.filter((m) => m.instrumentId !== instrumentId)
			.map((m) => String(m.instrumentId));
		if (!nextMembers.length) return;
		setDeleteId(null);
		setMemberFeedback(null);
		commands.update.mutate(
			{
				universeId: selectedUniverse.universeId,
				name: selectedUniverse.name,
				description: selectedUniverse.description,
				effectiveDate: asOfDate,
				members: nextMembers,
			},
			{
				onSuccess: () => {
					setMemberFeedback(`已从 ${selectedUniverse.name} 移除标的 #${instrumentId}`);
				},
			},
		);
	};

	const columns = useMemo<readonly DittoTableColumn<UniverseDefinition>[]>(
		() => [
			{
				id: "name",
				header: "资产池",
				alwaysVisible: true,
				sortable: true,
				sortKey: "name",
				render: (r) => (
					<div>
						<div className="font-medium text-(--color-foreground)">{r.name}</div>
						<div className="font-mono text-xs text-(--color-foreground-secondary)">{r.universeId}</div>
					</div>
				),
			},
			{
				id: "type",
				header: "类型",
				sortable: true,
				sortKey: "universeType",
				render: (r) => <span>{r.universeType}</span>,
			},
			{
				id: "action",
				header: "应用",
				alwaysVisible: true,
				render: (r) => {
					const active = selectedUniverseId === r.universeId;
					return (
						<Button
							type="button"
							size="xs"
							variant={active ? "default" : "outline"}
							onClick={() => {
								setDeleteId(null);
								if (active) {
									onSelectUniverse(null);
								} else {
									onSelectUniverse(r);
									onOpenChange(false);
								}
							}}
						>
							{active ? "已选（点取消）" : "选用"}
						</Button>
					);
				},
			},
		],
		[onOpenChange, onSelectUniverse, selectedUniverseId],
	);

	return (
		<Sheet
			open={open}
			onOpenChange={(next) => {
				setDeleteId(null);
				onOpenChange(next);
			}}
		>
			<SheetContent side="right" className="w-full max-w-lg overflow-y-auto p-4">
				<SheetHeader className="pr-8">
					<SheetTitle>研究资产池</SheetTitle>
					<SheetDescription>按评估截止日 {asOfDate} 取成员。编辑会修改自定义池，换池会改变试算样本。</SheetDescription>
				</SheetHeader>

				<div className="mt-4 space-y-4">
					{originalPool && (
						<p className="text-sm">
							<strong className="block">{originalPool}</strong>
							{selectedUniverseId
								? "请核对池编号与成员，匹配结果见研究月表上方。"
								: "保留原研究。请补齐原池后返回月表重查，新建同名池无法恢复成员。"}
						</p>
					)}
					{selectedUniverseId && (
						<div className="space-y-2 rounded-(--radius-sm) border border-(--brand-accent) bg-(--color-surface-1) px-3 py-2 text-xs">
							<div className="flex flex-wrap items-center justify-between gap-2">
								<span>
									当前池 <strong className="font-mono">{selectedUniverseId}</strong>
									{readIssue
										? ` · ${readIssue}`
										: membersQuery.data
											? ` · 成员 ${membersQuery.data.length} 只（截至 ${asOfDate}）`
											: ""}
								</span>
								<div className="flex items-center gap-1.5">
									{isSelectedCustom && (
										<Button
											type="button"
											size="xs"
											variant="destructive"
											data-testid="factor-universe-delete-btn"
											disabled={membersLocked}
											onClick={() => {
												if (membersLocked) return;
												if (deleteId !== selectedUniverseId) {
													setDeleteId(selectedUniverseId);
													return;
												}
												setDeleteId(null);
												setMemberFeedback(null);
												commands.remove.mutate(selectedUniverseId, {
													onSuccess: (deleted) => {
														if (deleted) onOpenChange(false);
													},
												});
											}}
										>
											{deleteId === selectedUniverseId ? `确认删除 ${selectedUniverseId}` : "删除此池"}
										</Button>
									)}
									{deleteId === selectedUniverseId && (
										<Button type="button" size="xs" variant="outline" onClick={() => setDeleteId(null)}>
											取消删除
										</Button>
									)}
									<Button
										type="button"
										size="xs"
										variant="outline"
										onClick={() => {
											setDeleteId(null);
											onSelectUniverse(null);
										}}
									>
										清除过滤
									</Button>
								</div>
							</div>

							{(commands.remove.isError || commands.remove.data === false) && (
								<p role="alert">
									删除未确认。{readIssue ? "请先重查目录。" : "已重新读取，请核对当前目录。"}
									{commands.remove.isError && apiErrorDetail(commands.remove.error)}
								</p>
							)}
							{commands.update.isError && (
								<p role="alert">
									成员修改未确认。{readIssue ? "重查成功后再操作。" : "已重新读取，请核对当前成员。"}
									{apiErrorDetail(commands.update.error)}
								</p>
							)}
							{(membersQuery.isError || membersQuery.isPaused) && (
								<Button type="button" size="xs" variant="outline" onClick={retryPool}>
									重查成员
								</Button>
							)}
							{isSelectedCustom && (
								<div
									data-testid="factor-universe-member-editor"
									className="space-y-2 border-t border-(--border-subtle) pt-2"
								>
									<div className="flex flex-wrap items-end gap-1.5">
										<div className="min-w-48 flex-1">
											<InstrumentAutocomplete
												label="添加池成员（代码/名称/拼音）"
												placeholder="搜索 600519 / 茅台 / gzmt"
												options={instrumentSearch.options}
												value={memberPick}
												isLoading={instrumentSearch.isLoading}
												onQueryChange={instrumentSearch.setQuery}
												onSelect={setMemberPick}
												testId="factor-universe-member-autocomplete"
											/>
										</div>
										<Button
											type="button"
											size="xs"
											data-testid="factor-universe-add-member-btn"
											disabled={!memberPick || membersLocked}
											onClick={handleAddMember}
										>
											加入成员
										</Button>
									</div>
									{!membersQuery.isError && membersQuery.data && membersQuery.data.length > 0 && (
										<div className="flex flex-wrap gap-1">
											{membersQuery.data.slice(0, 24).map((m) => (
												<span
													key={m.instrumentId}
													className="inline-flex items-center gap-1 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 font-data"
												>
													#{m.instrumentId}
													<button
														type="button"
														disabled={membersLocked || membersQuery.data?.length === 1}
														aria-label={`移除成员 ${m.instrumentId}`}
														data-testid={`factor-universe-remove-member-${m.instrumentId}`}
														onClick={() => handleRemoveMember(m.instrumentId)}
														className="text-(--text-tertiary) hover:text-(--status-danger-fg)"
													>
														×
													</button>
												</span>
											))}
										</div>
									)}
									{!membersLocked && membersQuery.data?.length === 1 && (
										<p>不能移除最后一名成员。请先加入替代标的，再移除原成员。</p>
									)}
									{!membersLocked && memberFeedback && (
										<p role="status" className="text-(--status-ok-fg)">
											{memberFeedback}
										</p>
									)}
								</div>
							)}
						</div>
					)}

					{universesQuery.isError ? (
						<div
							role="alert"
							data-testid="factor-universe-error"
							className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-risk-critical-fg) bg-(--color-surface-1) p-3 text-xs text-(--color-risk-critical-fg)"
						>
							<span>资产池目录读取失败：{describeApiError(universesQuery.error)}</span>
							<Button type="button" size="xs" variant="outline" onClick={retryPool}>
								重试
							</Button>
						</div>
					) : (
						<DittoTable
							tableId="factor-lab-universes"
							caption="可用资产池"
							rows={rows}
							columns={columns}
							getRowKey={(r) => r.universeId}
							emptyMessage={universesQuery.isLoading ? "正在读取资产池…" : "暂无资产池定义。"}
						/>
					)}

					<form
						className="space-y-2 rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-1) p-3"
						onSubmit={(e) => {
							e.preventDefault();
							if (!newId.trim() || !newName.trim()) return;
							commands.create.mutate(
								{ universeId: newId.trim(), name: newName.trim() },
								{
									onSuccess: () => {
										setNewId("");
										setNewName("");
									},
								},
							);
						}}
					>
						<div className="text-xs font-semibold text-(--color-foreground)">新建自定义资产池</div>
						<div className="grid grid-cols-2 gap-2">
							<input
								type="text"
								placeholder="池 ID（如 custom_etf）"
								value={newId}
								onChange={(e) => setNewId(e.target.value)}
								className="h-8 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 text-xs"
							/>
							<input
								type="text"
								placeholder="名称（如 核心宽基池）"
								value={newName}
								onChange={(e) => setNewName(e.target.value)}
								className="h-8 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2 text-xs"
							/>
						</div>
						{commands.create.isError && (
							<p role="alert" className="text-xs text-(--color-risk-critical-fg)">
								创建资产池失败：{apiErrorDetail(commands.create.error)}
							</p>
						)}
						<Button type="submit" size="xs" disabled={commands.create.isPending}>
							{commands.create.isPending ? "创建中…" : "创建资产池"}
						</Button>
					</form>
				</div>
			</SheetContent>
		</Sheet>
	);
}

export interface FactorCatalogDrawerProps {
	readonly open: boolean;
	readonly onOpenChange: (open: boolean) => void;
	readonly onDeriveFactor: (item: FactorCatalogItem) => void;
}

export function FactorCatalogDrawer({ open, onOpenChange, onDeriveFactor }: FactorCatalogDrawerProps) {
	const catalogQuery = useFactorCatalog();
	const [query, setQuery] = useState("");

	const filtered = useMemo(() => {
		const q = query.trim().toLowerCase();
		return (catalogQuery.data ?? []).filter(
			(item) => !q || item.factorId.toLowerCase().includes(q) || item.lanes.some((l) => l.toLowerCase().includes(q)),
		);
	}, [catalogQuery.data, query]);

	const columns = useMemo<readonly DittoTableColumn<FactorCatalogItem>[]>(
		() => [
			{
				id: "factorId",
				header: "内置因子 ID",
				alwaysVisible: true,
				sortable: true,
				sortKey: "factorId",
				render: (r) => <span className="font-mono text-xs text-(--color-foreground)">{r.factorId}</span>,
			},
			{
				id: "lookback",
				header: "回看",
				render: (r) => <span className="font-data text-xs tabular-nums">{r.lookback}</span>,
			},
			{
				id: "ic",
				header: "预览 IC",
				numeric: true,
				sortable: true,
				accessor: (r) => r.diagnosticPreview?.rankIc ?? null,
				render: (r) => (
					<span className="font-data text-xs tabular-nums">
						{r.diagnosticPreview?.rankIc !== null && r.diagnosticPreview?.rankIc !== undefined
							? r.diagnosticPreview.rankIc.toFixed(3)
							: "—"}
					</span>
				),
			},
			{
				id: "derive",
				header: "载入编辑器",
				alwaysVisible: true,
				render: (r) => (
					<Button
						type="button"
						size="xs"
						variant="outline"
						onClick={() => {
							onDeriveFactor(r);
							onOpenChange(false);
						}}
					>
						派生试算
					</Button>
				),
			},
		],
		[onDeriveFactor, onOpenChange],
	);

	return (
		<Sheet open={open} onOpenChange={onOpenChange}>
			<SheetContent side="right" className="w-full max-w-xl overflow-y-auto p-4">
				<SheetHeader className="pr-8">
					<SheetTitle>内置因子库浏览与派生</SheetTitle>
					<SheetDescription>
						筛选仓库已注册因子（含 ETF 专属动量/折溢价/份额流因子）并一键派生至编辑器。
					</SheetDescription>
				</SheetHeader>
				<div className="mt-4 space-y-3">
					<input
						type="search"
						aria-label="筛选因子库"
						placeholder="按因子 ID 或赛道筛选…"
						value={query}
						onChange={(e) => setQuery(e.target.value)}
						className="h-8 w-full rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-0) px-2.5 text-xs"
					/>
					{catalogQuery.isError ? (
						<div
							role="alert"
							data-testid="factor-catalog-error"
							className="flex items-center justify-between gap-2 rounded-(--radius-sm) border border-(--color-risk-critical-fg) bg-(--color-surface-1) p-3 text-xs text-(--color-risk-critical-fg)"
						>
							<span>内置因子目录读取失败：{describeApiError(catalogQuery.error)}</span>
							<Button type="button" size="xs" variant="outline" onClick={() => void catalogQuery.refetch()}>
								重试
							</Button>
						</div>
					) : (
						<DittoTable
							tableId="factor-lab-catalog"
							caption="内置因子目录"
							rows={filtered}
							columns={columns}
							getRowKey={(r) => r.factorId}
							emptyMessage={catalogQuery.isLoading ? "正在加载因子目录…" : "未匹配到内置因子。"}
						/>
					)}
				</div>
			</SheetContent>
		</Sheet>
	);
}
