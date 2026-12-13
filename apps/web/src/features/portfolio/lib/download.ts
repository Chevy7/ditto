/** 导出物统一落盘方式：内存 Blob → 一次性对象 URL → 下载后立即回收（与回测/研究导出同款）。 */
export function triggerBlobDownload(filename: string, blob: Blob): void {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = filename;
	anchor.click();
	URL.revokeObjectURL(url);
}

export function downloadTextBlob(content: string, filename: string, type = "text/csv;charset=utf-8"): void {
	triggerBlobDownload(filename, new Blob([content], { type }));
}
