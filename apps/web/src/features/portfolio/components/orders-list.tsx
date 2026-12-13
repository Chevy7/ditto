import { DittoTable, type DittoTableColumn } from "@/components/data";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { StatusBadge } from "@/components/status/status-badge/status-badge";
import { DittoErrorBoundary } from "@/lib/error-boundary";
import type { Order } from "@/types";
import { useOrders } from "../hooks";

const STATUS_VARIANT: Record<string, "healthy" | "warning" | "default" | "degraded"> = {
	pending: "warning",
	submitted: "default",
	partial: "degraded",
	filled: "healthy",
};

interface OrdersListProps {
	readonly onSelectOrder?: (orderId: string) => void;
}

export function OrdersList({ onSelectOrder }: OrdersListProps) {
	const { data, isLoading, refetch } = useOrders();

	const columns: readonly DittoTableColumn<Order>[] = [
		{
			id: "id",
			header: "订单ID",
			sticky: true,
			alwaysVisible: true,
			sortKey: "id",
			render: (order) => (
				<span className="font-data uppercase text-(--color-foreground-secondary)">
					{order.id.startsWith("intent-") ? (
						<>
							<span>{order.id.slice(0, 6)}</span>
							<span>{order.id.slice(6)}</span>
						</>
					) : (
						order.id
					)}
				</span>
			),
		},
		{
			id: "instrument",
			header: "标的",
			alwaysVisible: true,
			sortKey: "instrument",
			render: (order) =>
				onSelectOrder ? (
					<button
						type="button"
						className="w-full py-1 text-left font-medium text-(--color-foreground)"
						aria-label={`查看订单 ${order.instrument}`}
						onClick={() => onSelectOrder(order.id)}
					>
						{order.instrument}
					</button>
				) : (
					<span className="font-medium">{order.instrument}</span>
				),
		},
		{
			id: "side",
			header: "方向",
			sortKey: "side",
			render: (order) => (
				<span
					className={`font-medium ${order.side === "BUY" ? "text-(--color-market-up-fg)" : "text-(--color-market-down-fg)"}`}
				>
					<span aria-hidden="true" className="text-[.7em]">
						{order.side === "BUY" ? "▲ " : "▼ "}
					</span>
					{order.side}
				</span>
			),
		},
		{
			id: "qty",
			header: "数量",
			numeric: true,
			sortable: true,
			sortKey: "qty",
			render: (order) => order.qty.toLocaleString(),
		},
		{
			id: "price",
			header: "委托价",
			numeric: true,
			sortable: true,
			sortKey: "price",
			render: (order) => order.price.toFixed(2),
		},
		{
			id: "fillPrice",
			header: "成交价",
			numeric: true,
			accessor: (order) => (order.filledQty > 0 ? order.price : null),
			render: (order) => (
				<span className="text-(--color-foreground-secondary)">
					{order.filledQty > 0 ? order.price.toFixed(2) : "—"}
				</span>
			),
		},
		{
			id: "type",
			header: "类型",
			sortKey: "type",
			render: (order) => (
				<span className="rounded-sm bg-(--color-surface-panel-elevated) px-1 text-xs leading-[inherit]">
					{order.type === "LIMIT" ? "限价" : "市价"}
				</span>
			),
		},
		{
			id: "status",
			header: "状态",
			sortable: true,
			sortKey: "status",
			render: (order) => (
				<StatusBadge variant={STATUS_VARIANT[order.status] ?? "default"} label={order.status} size="sm" />
			),
		},
		{
			id: "updatedAt",
			header: "时间",
			sortable: true,
			sortKey: "updatedAt",
			render: (order) => <span className="font-data">{order.updatedAt.slice(11, 19)}</span>,
		},
	];

	return (
		<section data-info-level="l1" data-info-unit="orders-list">
			<span className="sr-only">订单台账</span>
			{isLoading && (
				<div className="p-3">
					<LoadingSkeleton variant="table" rows={5} />
				</div>
			)}
			<DittoErrorBoundary fallbackProps={{ onRetry: () => void refetch() }}>
				{data && (
					<DittoTable
						tableId="portfolio-orders-list"
						caption="订单台账"
						tableAriaLabel="订单台账"
						rows={data.items}
						columns={columns}
						getRowKey={(order) => order.id}
						showPresetBar={false}
					/>
				)}
			</DittoErrorBoundary>
		</section>
	);
}
