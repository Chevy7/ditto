import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { createBacktestRun } from "@/features/backtests";
import { listStrategies, strategyKeys } from "@/features/strategies";
import { describeApiError } from "@/lib/api-error-text";

interface BacktestCreateFormProps {
	readonly strategyId?: string;
	readonly version?: number;
}

export function BacktestCreateForm({ strategyId: initialStrategyId = "", version = 0 }: BacktestCreateFormProps) {
	const storageKey = `ditto:backtest-draft:${initialStrategyId || "catalog"}`;
	const [saved, setSaved] = useState(() => {
		try {
			return new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
		} catch {
			return new URLSearchParams();
		}
	});
	const strategies = useQuery({
		queryKey: strategyKeys.list(),
		queryFn: () => listStrategies(),
		staleTime: 60_000,
	});
	const queryClient = useQueryClient();
	const [strategyId, setStrategyId] = useState(initialStrategyId || saved.get("strategyId") || "");
	const [strategyVersion, setStrategyVersion] = useState(Number(saved.get("strategyVersion") ?? version));
	const selectedStrategy = (strategies.data ?? []).find((entry) => entry.strategy_id === strategyId);
	const availableVersions = selectedStrategy
		? Array.from({ length: selectedStrategy.version }, (_, idx) => {
				const ver = selectedStrategy.version - idx;
				return {
					version: ver,
					lifecycleState: ver === selectedStrategy.version ? selectedStrategy.state : null,
				};
			})
		: [];
	const [startDate, setStartDate] = useState(saved.get("startDate") ?? "");
	const [endDate, setEndDate] = useState(saved.get("endDate") ?? "");
	const [asOfDate, setAsOfDate] = useState(saved.get("asOfDate") ?? "");
	const [phase, setPhase] = useState<"POST_CLOSE" | "PRE_OPEN">(
		saved.get("phase") === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE",
	);
	const [initialCash, setInitialCash] = useState(saved.get("initialCash") ?? "1000000");
	const [storageError, setStorageError] = useState("");
	const submit = useMutation({
		mutationFn: createBacktestRun,
		onSuccess: (result, input) => {
			try {
				const receipt = new URLSearchParams(sessionStorage.getItem(storageKey) ?? "");
				if (receipt.get("key") === input.idempotencyKey) {
					receipt.set("runId", result.runId);
					persist(receipt);
				}
			} catch {
				setStorageError("本次回测已创建，但浏览器无法保存入口；请从回测列表查找。");
			}
			void queryClient.invalidateQueries({ queryKey: ["backtests", "runs"] });
		},
	});
	function persist(value: URLSearchParams): boolean {
		try {
			sessionStorage.setItem(storageKey, value.toString());
			setSaved(value);
			setStorageError("");
			return true;
		} catch {
			setStorageError("无法保存本次提交记录，请恢复浏览器存储后重试。");
			return false;
		}
	}
	const runId = submit.data?.runId ?? saved.get("runId");
	const parsedCash = Number(initialCash);
	const input = {
		strategyId,
		strategyVersion,
		startDate,
		endDate,
		...(asOfDate ? { asOfDate } : {}),
		phase,
		initialCash: parsedCash,
	};
	const fingerprint = JSON.stringify(input);
	const key = saved.get("fingerprint") === fingerprint ? saved.get("key") : null;
	const validWindow = Boolean(startDate && endDate && startDate <= endDate);
	const validCash = Number.isFinite(parsedCash) && parsedCash > 0;
	const selectable = (strategies.data ?? []).filter((entry) => entry.state !== "archived");
	const fieldClass = "mt-1 w-full rounded-(--radius-sm) border border-(--color-border) bg-(--color-surface-app) p-2";

	return (
		<form
			className="space-y-4 text-sm"
			onSubmit={(event) => {
				event.preventDefault();
				if (
					submit.isPending ||
					runId ||
					!validWindow ||
					!validCash ||
					!strategyId ||
					!Number.isSafeInteger(strategyVersion) ||
					strategyVersion <= 0
				) {
					return;
				}
				const idempotencyKey = key || crypto.randomUUID();
				const attempt = new URLSearchParams({
					strategyId,
					strategyVersion: String(strategyVersion),
					startDate,
					endDate,
					asOfDate,
					phase,
					initialCash,
					fingerprint,
					key: idempotencyKey,
				});
				if (persist(attempt)) {
					submit.mutate({
						...input,
						idempotencyKey,
					});
				}
			}}
		>
			<p className="text-xs text-(--color-foreground-secondary)">
				单轨 5 积木事件驱动异步回测（Track 2）。与策略工作室完整回测共享同一套 StrategyDecisionCore 与 QueryClock 口径。
			</p>
			{strategies.error ? (
				<div role="alert">
					{describeApiError(strategies.error)}{" "}
					<Button type="button" variant="outline" onClick={() => void strategies.refetch()}>
						重试策略目录
					</Button>
				</div>
			) : null}
			<fieldset disabled={submit.isPending || Boolean(runId)} className="space-y-4">
				<label className="block">
					策略
					<select
						className={fieldClass}
						value={strategyId}
						disabled={Boolean(initialStrategyId)}
						onChange={(event) => {
							const next = event.currentTarget.value;
							setStrategyId(next);
							setStrategyVersion(selectable.find((entry) => entry.strategy_id === next)?.version ?? 0);
						}}
						required
					>
						{initialStrategyId ? <option value={initialStrategyId}>{initialStrategyId}</option> : null}
						<option value="">{strategies.isLoading ? "正在加载策略…" : "选择 5 积木策略"}</option>
						{selectable
							.filter((entry) => entry.strategy_id !== initialStrategyId)
							.map((entry) => (
								<option key={entry.strategy_id} value={entry.strategy_id}>
									{entry.name} · v{entry.version}
								</option>
							))}
					</select>
				</label>
				<label className="block">
					策略版本
					<select
						className={fieldClass}
						value={strategyVersion || ""}
						required
						onChange={(event) => setStrategyVersion(Number(event.currentTarget.value))}
					>
						<option value="">选择明确版本</option>
						{strategyVersion > 0 && !availableVersions.some((entry) => entry.version === strategyVersion) ? (
							<option value={strategyVersion}>v{strategyVersion}</option>
						) : null}
						{availableVersions.map((entry) => (
							<option key={entry.version} value={entry.version}>
								{entry.lifecycleState ? `v${entry.version} · ${entry.lifecycleState}` : `v${entry.version}`}
							</option>
						))}
					</select>
				</label>
				{!initialStrategyId && !strategies.isLoading && !strategies.error && selectable.length === 0 ? (
					<p>尚无可用 5 积木策略，请先在策略工作室创建并保存策略。</p>
				) : null}
				<label className="block">
					开始日期
					<input
						type="date"
						className={fieldClass}
						value={startDate}
						max={endDate || undefined}
						onChange={(event) => setStartDate(event.currentTarget.value)}
						required
					/>
				</label>
				<label className="block">
					结束日期
					<input
						type="date"
						className={fieldClass}
						value={endDate}
						min={startDate || undefined}
						onChange={(event) => setEndDate(event.currentTarget.value)}
						required
					/>
				</label>
				<label className="block">
					业务截止日期（选填）
					<input
						type="date"
						className={fieldClass}
						value={asOfDate}
						onChange={(event) => setAsOfDate(event.currentTarget.value)}
					/>
				</label>
				<label className="block">
					业务时相
					<select
						className={fieldClass}
						value={phase}
						onChange={(event) => setPhase(event.currentTarget.value === "PRE_OPEN" ? "PRE_OPEN" : "POST_CLOSE")}
					>
						<option value="POST_CLOSE">盘后结算 · POST_CLOSE</option>
						<option value="PRE_OPEN">盘前截断 · PRE_OPEN</option>
					</select>
				</label>
				<label className="block">
					初始资金（元）
					<input
						type="number"
						className={fieldClass}
						min="0.01"
						step="0.01"
						value={initialCash}
						onChange={(event) => setInitialCash(event.currentTarget.value)}
						required
					/>
				</label>
				<Button
					type="submit"
					disabled={
						!strategyId ||
						strategyVersion <= 0 ||
						!validWindow ||
						!validCash ||
						(!initialStrategyId && (strategies.isError || strategies.isLoading))
					}
				>
					{submit.isPending ? "正在提交…" : "提交回测"}
				</Button>
			</fieldset>
			{storageError ? <p role="alert">{storageError}</p> : null}
			{submit.error ? (
				<p role="alert" className="text-(--color-led-danger)">
					{describeApiError(submit.error)}
				</p>
			) : null}
			{runId ? (
				<p role="status">
					本次回测已创建，状态以运行详情为准。
					<a className="underline" href={`/research/backtests/${encodeURIComponent(runId)}`}>
						查看本次回测
					</a>
				</p>
			) : null}
			{runId ? (
				<Button
					type="button"
					variant="outline"
					onClick={() => {
						if (persist(new URLSearchParams())) submit.reset();
					}}
				>
					开始另一回测
				</Button>
			) : null}
			<p className="text-xs text-(--color-foreground-secondary)">
				失败后输入保留；本标签页刷新或返回后可找回提交。关闭标签页后请从回测列表查找。
			</p>
		</form>
	);
}
