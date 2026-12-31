import type { IChartApi } from "lightweight-charts";
import { readWebBuildMetadata } from "@/api/build-metadata";
import { shortIdentity } from "@/lib/short-identity";
import { buildPngFooterLines, type ChartExportIdentity, toCsvExport, wrapFooterLine } from "./chart-data";
import type { ChartTheme } from "./chart-theme";
import type { ChartCockpitIdentity, ChartCockpitProps, CockpitSeriesSpec } from "./cockpit-types";

export function exportIdentity(
	identity: ChartCockpitIdentity,
	asOf: ChartCockpitProps["asOf"],
	nowMs: number,
): ChartExportIdentity {
	let productVersion = "unknown";
	try {
		productVersion = readWebBuildMetadata().productVersion;
	} catch {
		// 无构建元数据注入的环境（纯静态预览）回落 unknown，不阻断导出。
	}
	return {
		asOf: asOf?.time ?? null,
		asOfIso: identity.asOfIso ?? null,
		snapshotId: identity.snapshotId ?? null,
		calendarSnapshotIds: identity.calendarSnapshotIds ?? null,
		missingSessions: identity.missingSessions ?? [],
		adjustment: identity.adjustment ?? null,
		period: identity.period ?? null,
		knowledgeCutoff: identity.knowledgeCutoff ?? null,
		publicationCutoff: identity.publicationCutoff ?? null,
		dataSourceName: identity.dataSourceName,
		productVersion,
		exportedAtMs: nowMs,
	};
}

// Leave room for the extension, duplicate suffixes and browser temporary names on 255-byte volumes.
const MAX_STEM_BYTES = 180;

async function downloadBlob(blob: Blob, stem: string, extension: "png" | "csv"): Promise<void> {
	const encoder = new TextEncoder();
	const bytes = encoder.encode(stem);
	let name = stem.replace(/[\\/:*?"<>|]/gu, "_");
	if (bytes.length > MAX_STEM_BYTES || name !== stem) {
		const digest = await crypto.subtle.digest("SHA-256", bytes);
		const suffix = Array.from(new Uint8Array(digest, 0, 12), (b) => b.toString(16).padStart(2, "0")).join("");
		const prefix = encoder.encode(shortIdentity(name)).subarray(0, MAX_STEM_BYTES - suffix.length - 1);
		// A streaming decoder discards an incomplete final code point when released.
		name = `${new TextDecoder().decode(prefix, { stream: true })}-${suffix}`;
	}
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = `${name}.${extension}`;
	anchor.click();
	URL.revokeObjectURL(url);
}

export function exportCockpitPng(params: {
	readonly chart: IChartApi | null;
	readonly hostWidth: number;
	readonly identity: ChartCockpitIdentity;
	readonly asOf: ChartCockpitProps["asOf"];
	readonly nowMs: number | undefined;
	readonly theme: ChartTheme;
	readonly chartId: string;
	readonly exportName: string | undefined;
}): void {
	const { chart, hostWidth, identity, asOf, nowMs, theme, chartId, exportName } = params;
	if (!chart) return;
	const shot = chart.takeScreenshot();
	const footerLines = buildPngFooterLines(exportIdentity(identity, asOf, nowMs ?? Date.now()));
	const canvas = document.createElement("canvas");
	const ctx = canvas.getContext("2d");
	if (!ctx) return;
	const dpr = hostWidth > 0 ? Math.max(1, Math.min(3, Math.round(shot.width / hostWidth))) : 1;
	const fontPx = 12 * dpr;
	const lineHeight = 16 * dpr;
	const padX = 6 * dpr;
	const footerFont = `${fontPx}px "Geist Mono", sans-serif`;
	ctx.font = footerFont;
	// footer 行按画布宽换行：多 run 身份可达数百字符，单行绘制会被右缘裁掉
	const wrapped = footerLines.flatMap((line) =>
		wrapFooterLine((text) => ctx.measureText(text).width, line, shot.width - padX * 2),
	);
	const footerHeight = 12 * dpr + wrapped.length * lineHeight;
	canvas.width = shot.width;
	canvas.height = shot.height + footerHeight;
	ctx.fillStyle = theme.background;
	ctx.fillRect(0, 0, canvas.width, canvas.height);
	ctx.drawImage(shot, 0, 0);
	ctx.fillStyle = theme.axisText;
	// 重设 canvas 尺寸会重置 2D 状态（字体/填充），换行测量后须重设
	ctx.font = footerFont;
	wrapped.forEach((line, index) => {
		ctx.fillText(line, padX, shot.height + 14 * dpr + index * lineHeight);
	});
	canvas.toBlob((blob) => {
		if (blob) {
			void downloadBlob(blob, exportName ?? chartId, "png");
		}
	}, "image/png");
}

export function exportCockpitCsv(params: {
	readonly series: readonly CockpitSeriesSpec[];
	readonly identity: ChartCockpitIdentity;
	readonly asOf: ChartCockpitProps["asOf"];
	readonly nowMs: number | undefined;
	readonly chartId: string;
	readonly exportName: string | undefined;
}): void {
	const { series, identity, asOf, nowMs, chartId, exportName } = params;
	const csv = toCsvExport(
		series.map((spec) => ({ id: spec.id, bars: spec.bars })),
		exportIdentity(identity, asOf, nowMs ?? Date.now()),
	);
	void downloadBlob(new Blob([csv], { type: "text/csv;charset=utf-8;" }), exportName ?? chartId, "csv");
}

export async function exportIfAllowed(
	beforeExport: (() => Promise<boolean>) | undefined,
	exportChart: () => void,
): Promise<void> {
	if (!beforeExport || (await beforeExport())) exportChart();
}
