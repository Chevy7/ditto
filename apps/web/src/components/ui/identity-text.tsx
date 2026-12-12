import { useState } from "react";
import { shortIdentity } from "@/lib/short-identity";

export function IdentityText({
	value,
	label = shortIdentity(value),
}: {
	readonly value: string;
	readonly label?: string;
}) {
	const [openValue, setOpenValue] = useState<string>();
	const [copyStatus, setCopyStatus] = useState("");
	const revealed = openValue === value;
	if (label === value) {
		return value.startsWith("lake-v2:") ? <span title={value}>{value}</span> : value;
	}

	return (
		<span className="whitespace-normal break-all">
			<button
				type="button"
				className="max-w-full cursor-pointer break-all text-left underline decoration-dotted underline-offset-2 focus-visible:outline-2"
				title={value}
				aria-expanded={revealed}
				onClick={(event) => {
					event.stopPropagation();
					setOpenValue(revealed ? undefined : value);
					setCopyStatus("");
				}}
			>
				{label}
			</button>
			{revealed && (
				<span className="block">
					<code className="block select-all break-all">{value}</code>
					<button
						type="button"
						className="cursor-pointer underline underline-offset-2 focus-visible:outline-2"
						onClick={async (event) => {
							event.stopPropagation();
							try {
								await navigator.clipboard.writeText(value);
								setCopyStatus("已复制");
							} catch {
								setCopyStatus("可选中完整标识后复制");
							}
						}}
					>
						复制完整标识
					</button>
					<span role="status" className="ml-2">
						{copyStatus}
					</span>
				</span>
			)}
		</span>
	);
}
