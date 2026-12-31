import { useEffect, useRef, useState } from "react";
import { ApiError } from "@/api/errors";
import { PageAction } from "@/api/operation-result";
import { describeApiError } from "@/lib/api-error-text";
import type { ManualAccountReceipt } from "../../api/manual-accounts";

export type ManualPostingOutcome = "confirmed" | "rejected" | "unknown" | { readonly rejectedField: string };

type Outcome = "ready" | "replayed" | "rejected" | "unknown";
interface Feedback {
	readonly text: string;
	readonly postedId?: string;
	readonly isConflict?: boolean;
	readonly failure?: { readonly error: unknown };
	readonly measurement?: { readonly action: PageAction; readonly outcome: Outcome };
}

/** Lifetime is one account, date and phase. The local key never leaves the component or enters a measurement. */
export function usePostingFeedback() {
	const [message, updateMessage] = useState<Feedback>();
	const current = useRef<{ key: string; action: PageAction } | null>(null);
	function beginPosting(key: string) {
		if (current.current?.key === key) current.current.action.retry("verify");
		else current.current = { key, action: new PageAction("posting") };
		return current.current.action;
	}
	useEffect(() => {
		if (!message?.measurement) return;
		const { action, outcome } = message.measurement;
		action.visible(outcome, message.postedId ? "usable" : "failed");
	}, [message]);
	function setMessage(text: string) {
		updateMessage({ text });
	}
	function showReceipt(action: PageAction, status: ManualAccountReceipt["status"], text: string, postedId: string) {
		updateMessage({ text, postedId, measurement: { action, outcome: status === "replayed" ? "replayed" : "ready" } });
	}
	function showPostingFailure(action: PageAction, error: unknown): ManualPostingOutcome {
		if (error instanceof ApiError && [400, 401, 403, 404, 409, 422].includes(error.status)) {
			const isConflict = error.status === 409;
			const reminder = isConflict
				? " 本次动作未写入账本。请先核对最新账本并重新生成预览后再提交，系统不会自动重发。"
				: "";
			updateMessage({
				text: (error.detail ?? describeApiError(error)) + reminder,
				isConflict,
				measurement: { action, outcome: "rejected" },
			});
			const field =
				error.status === 422
					? error.validationIssues[0]?.location.findLast((part) => typeof part === "string")
					: undefined;
			return field ? { rejectedField: field } : "rejected";
		}
		const text =
			error instanceof ApiError ||
			error instanceof TypeError ||
			(error instanceof Error && error.name === "ApiTimeoutError")
				? "入账结果未知，请先核对流水和原回执。"
				: describeApiError(error);
		updateMessage({ text, failure: { error }, measurement: { action, outcome: "unknown" } });
		return "unknown";
	}
	return { message, beginPosting, setMessage, showReceipt, showPostingFailure };
}
