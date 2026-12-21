import { useQuery } from "@tanstack/react-query";
import { IdentityText } from "@/components/ui/identity-text";
import { describeApiError } from "@/lib/api-error-text";
import { fetchAccountReview } from "../api/account-reviews";

/**
 * 复盘→研究验证回程条（票 778）：从复盘「进入研究验证」进入回测比较
 * 视图时展示原期间与证据身份，并提供返回原复盘的入口；来源身份不合法
 * 或复盘已不存在时如实说明，不虚构返回目标。
 */
export function AccountReviewReturnStrip({ reviewId }: { readonly reviewId: string }) {
	const valid = /^account-review:sha256:[0-9a-f]{64}$/u.test(reviewId.trim());
	const review = useQuery({
		queryKey: ["account-period-review", reviewId.trim()],
		queryFn: () => fetchAccountReview(reviewId.trim()),
		enabled: valid,
		retry: false,
	});
	if (!valid) {
		return (
			<div
				data-testid="review-return-strip"
				className="border-b border-(--color-border-subtle) bg-(--color-interaction-hover-subtle-bg) px-3 py-2 text-xs leading-5"
			>
				<span className="font-medium text-(--color-foreground)">复盘验证入口</span>
				<span className="ml-2 break-all text-(--color-foreground-tertiary)">来源复盘身份不合法，无返回目标。</span>
			</div>
		);
	}
	if (review.isError) {
		return (
			<div
				data-testid="review-return-strip"
				className="flex items-center justify-between gap-3 border-b border-(--color-border-subtle) bg-(--color-interaction-hover-subtle-bg) px-3 py-2 text-xs leading-5"
			>
				<span className="break-all text-(--color-foreground-tertiary)">
					复盘读取失败：{describeApiError(review.error)}
				</span>
				<button type="button" className="underline" onClick={() => void review.refetch()}>
					重试
				</button>
			</div>
		);
	}
	const data = review.data;
	return (
		<div
			data-testid="review-return-strip"
			className="border-b border-(--color-border-subtle) bg-(--color-interaction-hover-subtle-bg) px-3 py-2 text-xs leading-5"
		>
			<div className="flex flex-wrap items-center gap-x-4 gap-y-1">
				<span className="font-medium text-(--color-foreground)">复盘验证入口</span>
				{data && (
					<span className="text-(--color-foreground-secondary)">
						原期间 {data.accountKind}/{data.accountId}
						{data.sessionId !== null ? ` · 会话 ${data.sessionId}` : ""} · {data.startDate} ~ {data.endDate} ·{" "}
						{data.evidenceIds.length} 条证据
					</span>
				)}
				<a
					href={`/portfolio/review?id=${encodeURIComponent(reviewId.trim())}`}
					className="font-medium text-(--color-accent) underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-offset-2"
				>
					返回复盘
				</a>
			</div>
			{data && (
				<p className="mt-1 break-all font-mono text-(--color-foreground-tertiary)">
					{data.evidenceIds.map((id, index) => (
						<span key={id}>
							{index > 0 && " · "}
							<IdentityText value={id} />
						</span>
					))}
				</p>
			)}
		</div>
	);
}
