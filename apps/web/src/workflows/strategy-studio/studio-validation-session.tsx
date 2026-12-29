import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import {
	createBacktestRun,
	formatRunTime,
	isBacktestInProgress,
	runOutcome,
	runProgress,
	useBacktestReport,
	useBacktestRun,
} from "@/features/backtests";
import { StrategyStudioPage, type StrategyStudioPageProps, type StudioValidationInputs } from "@/features/strategies";
import { describeApiError } from "@/lib/api-error-text";
import { restoreStudioTicket, type StudioTicket, saveStudioTicket } from "./studio-validation-storage";

type Props = Omit<StrategyStudioPageProps, "validation">;

function useSubmission(strategyId: string) {
	const [restored] = useState(() => restoreStudioTicket(strategyId));
	const [ticket, setTicket] = useState(restored.ticket);
	const [error, setError] = useState<string | null>(restored.error);
	const [sending, setSending] = useState(false);
	const active = useRef<AbortController | null>(null);
	useEffect(() => () => active.current?.abort(), []);

	async function submit(intent: StudioTicket) {
		if (active.current) return;
		const controller = new AbortController();
		active.current = controller;
		setSending(true);
		setError(null);
		try {
			const receipt = await createBacktestRun({
				strategyId,
				strategyVersion: intent.strategyVersion,
				studioSpecHash: intent.expectedSpecHash,
				startDate: intent.startDate,
				endDate: intent.endDate,
				asOfDate: intent.asOfDate,
				phase: intent.phase,
				initialCash: intent.initialCash,
				idempotencyKey: intent.key,
				signal: controller.signal,
			});
			const accepted = { ...intent, runId: receipt.runId };
			setTicket(accepted);
			if (!saveStudioTicket(strategyId, intent, accepted)) {
				setError("任务已受理，本地记录未更新。请保存下方任务链接。");
			}
		} catch (cause) {
			if (controller.signal.aborted) return;
			const rejected =
				cause instanceof ApiError &&
				([400, 403, 404, 422].includes(cause.status) ||
					(cause.status === 409 && cause.errorCode === "BACKTEST_INPUTS_UNAVAILABLE"));
			if (rejected && saveStudioTicket(strategyId, intent, null)) {
				setTicket(null);
				setError(`终验未受理，${describeApiError(cause)}`);
			} else {
				setError(`受理结果待核实，${describeApiError(cause)}`);
			}
		} finally {
			active.current = null;
			setSending(false);
		}
	}
	function start(request: StudioValidationInputs) {
		if (active.current) return null;
		const intent = { ...request, strategyId, key: crypto.randomUUID(), runId: null };
		if (!saveStudioTicket(strategyId, ticket, intent)) {
			setError("本地记录无法保存或已变化，本次未提交。请重新打开并核对原任务。");
			return null;
		}
		setTicket(intent);
		void submit(intent);
		return intent.key;
	}
	return {
		ticket,
		restored,
		sending,
		error,
		start,
		reconcile() {
			if (ticket && !ticket.runId) void submit(ticket);
		},
	};
}

function ValidationSession(props: Props) {
	const { ticket, restored, sending, error, start, reconcile } = useSubmission(props.strategyId);
	const id = ticket?.runId ?? "";
	const detail = useBacktestRun(id, ticket?.key === restored.ticket?.key ? "follow" : "studio");
	const run = detail.data;
	const mismatch =
		run &&
		(run.strategyId !== props.strategyId ||
			run.specHash !== ticket?.expectedSpecHash ||
			run.strategyVersion !== String(ticket?.strategyVersion) ||
			run.engineTrack !== "track2");
	const ready = !mismatch && run?.status === "completed" && run.reportState !== "missing";
	const report = useBacktestReport(ready ? id : "");
	const result = report.data?.validation;
	const verified = ready && result?.runId === id;
	const progress = run && !mismatch ? runProgress(run) : null;
	const deleted = detail.error instanceof ApiError && detail.error.status === 404;
	const pending = !!ticket && !deleted && (!run || isBacktestInProgress(run.status) || (ready && report.isPending));
	const notice =
		ticket || error ? (
			<div
				className="flex flex-wrap items-center gap-2 border-l-2 border-(--border-strong) px-3 py-1.5 text-sm"
				data-testid="studio-validation-run"
			>
				{ticket && (
					<span>
						Track 2 · v{ticket.strategyVersion} · {ticket.startDate} 至 {ticket.endDate}
					</span>
				)}
				{error && (
					<span role="alert" className="text-(--status-danger-fg)">
						{error}
					</span>
				)}
				{(restored.error || detail.isError || mismatch) && (
					<Link className="text-(--brand-accent) underline" to="/research/backtests">
						核对回测目录
					</Link>
				)}
				{ticket &&
					!id &&
					(sending ? (
						<span role="status">正在提交终验</span>
					) : (
						<>
							<span>核对时会沿用原请求，尚未受理时会提交一次</span>
							<Button size="xs" variant="outline" onClick={reconcile}>
								核对原终验
							</Button>
						</>
					))}
				{id && (
					<>
						<Link className="text-(--brand-accent) underline" to="/research/backtests/$id" params={{ id }}>
							查看任务 {id.slice(0, 10)}
						</Link>
						<span role="status">
							{mismatch
								? "任务身份不符，请核对原记录"
								: progress
									? `${progress.stage} · ${progress.detail}`
									: run
										? runOutcome(run)
										: "正在核对任务"}
						</span>
						{detail.isError && (
							<span role="alert">
								任务状态待核实，{describeApiError(detail.error)}
								{detail.dataUpdatedAt > 0
									? ` · 上次读取 ${formatRunTime(new Date(detail.dataUpdatedAt).toISOString())}`
									: ""}
							</span>
						)}
						{run?.errorMessage && !mismatch && <span role="alert">{run.errorMessage}</span>}
						{ready && report.isError && <span role="alert">读取终验报告失败，{describeApiError(report.error)}</span>}
						{ready && report.isSuccess && !verified && <span role="alert">终验报告身份不符，暂不展示结果</span>}
						{(detail.isError ||
							run?.reportState === "missing" ||
							report.isError ||
							(ready && report.isSuccess && !verified)) && (
							<Button
								size="xs"
								variant="outline"
								onClick={() => void (ready && !detail.isError ? report.refetch() : detail.refetch())}
							>
								重新读取
							</Button>
						)}
					</>
				)}
			</div>
		) : null;
	return (
		<StrategyStudioPage
			{...props}
			validation={{
				start,
				notice,
				blocked: pending || sending || !!restored.error,
				initial: restored.ticket,
				completion: verified && ticket ? { request: ticket, report: result } : null,
			}}
		/>
	);
}

export function StrategyStudioSession(props: Props) {
	return <ValidationSession key={props.strategyId} {...props} />;
}
