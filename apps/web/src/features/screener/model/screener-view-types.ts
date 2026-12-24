export interface ScreenerManualAccountOption {
	readonly accountId: string;
	readonly accountName: string;
}

export type ScreenerChangeFilter = "all" | "added" | "exited";
export type ScreenerViewTab = "changes" | "run";
