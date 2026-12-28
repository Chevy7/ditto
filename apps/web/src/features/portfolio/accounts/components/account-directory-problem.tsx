import { Button } from "@/components/ui/button";
import { ActionDiagnostic } from "@/lib/error-boundary";

export function AccountDirectoryProblem({
	name,
	error,
	retry,
	pending,
}: {
	readonly name: "实盘" | "模拟" | "会话";
	readonly error: unknown;
	readonly retry: () => void;
	readonly pending: boolean;
}) {
	return (
		<div className="flex flex-wrap items-center gap-2 border-l-2 border-(--status-danger-fg) px-3 py-1.5 text-xs">
			<span role="alert">{name}目录暂不可用。请重试以核实列表，已选内容保留。</span>
			<Button type="button" size="xs" variant="outline" disabled={pending} onClick={retry}>
				重试读取{name}目录
			</Button>
			<ActionDiagnostic operation="account" error={error} />
		</div>
	);
}
