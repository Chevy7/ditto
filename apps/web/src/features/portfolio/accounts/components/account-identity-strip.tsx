import { useState } from "react";

type AccountIdentityKind = "model" | "paper" | "manual";

const KIND_COPY: Record<AccountIdentityKind, { readonly label: string; readonly tone: string }> = {
	model: {
		label: "MODEL",
		tone: "border-(--chart-combo-model) text-(--chart-combo-model)",
	},
	paper: {
		label: "PAPER",
		tone: "border-(--chart-combo-paper) text-(--chart-combo-paper)",
	},
	manual: {
		label: "MANUAL",
		tone: "border-(--chart-combo-manual) text-(--chart-combo-manual)",
	},
};

export function AccountIdentityStrip({
	kind,
	accountId,
	accountName,
}: {
	readonly kind: AccountIdentityKind;
	readonly accountId?: string;
	readonly accountName?: string;
}) {
	const copy = KIND_COPY[kind];
	const [copied, setCopied] = useState(false);

	const handleCopy = () => {
		if (!accountId || !navigator.clipboard?.writeText) return;
		void navigator.clipboard.writeText(accountId).then(() => {
			setCopied(true);
			setTimeout(() => setCopied(false), 1500);
		});
	};

	return (
		<section
			aria-label="组合身份"
			data-account-kind={kind}
			className="flex min-h-7 min-w-0 flex-nowrap items-center gap-x-2 whitespace-nowrap px-1 py-0.5"
		>
			<span
				className={`shrink-0 rounded-full border px-2 py-0.5 font-data text-xs font-semibold tracking-wide ${copy.tone}`}
			>
				{copy.label}
			</span>
			{accountName && (
				<span className="min-w-0 truncate text-sm font-semibold text-(--color-foreground)" title={accountName}>
					{accountName}
				</span>
			)}
			{accountId && (
				<button
					type="button"
					onClick={handleCopy}
					title={`复制账户 ID：${accountId}`}
					aria-label={`复制账户 ID ${accountId}`}
					className="shrink-0 font-data text-xs text-(--color-foreground-tertiary) hover:text-(--color-foreground) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
				>
					{copied ? "已复制" : accountId}
				</button>
			)}
		</section>
	);
}
