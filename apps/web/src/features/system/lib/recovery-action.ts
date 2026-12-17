import type { TriggerWaveActionRequest } from "../api/system-v2";

export type WaveId = TriggerWaveActionRequest["wave"];

export type ParsedRecoveryAction =
	| {
			kind: "trigger_wave";
			wave: WaveId;
			buttonLabel: string;
			description: string;
			rawAction: string;
	  }
	| {
			kind: "refetch";
			datasetKey: string;
			buttonLabel: string;
			description: string;
			rawAction: string;
	  }
	| {
			kind: "restore_primary";
			buttonLabel: string;
			description: string;
			rawAction: string;
	  }
	| {
			kind: "readonly";
			buttonLabel: null;
			description: string;
			rawAction: string;
	  };

const VALID_WAVES: ReadonlySet<string> = new Set(["wave4", "wave1", "wave2", "wave3", "weekly", "monthly"]);

function isWaveId(value: string): value is WaveId {
	return VALID_WAVES.has(value);
}

export function parseRecoveryAction(raw: string | null | undefined): ParsedRecoveryAction | null {
	if (!raw) return null;
	const action = raw.trim();
	if (!action) return null;

	if (action === "bootstrap_lake") {
		return {
			kind: "trigger_wave",
			wave: "wave1",
			buttonLabel: "一键拉取 Wave 1",
			description: "首次初始化请运行 ditto data bootstrap --start-year 2020，或立即执行 Wave 1 拉取核心行情",
			rawAction: action,
		};
	}

	if (action === "restore_primary_source") {
		return {
			kind: "restore_primary",
			buttonLabel: "一键切回主源 Tushare",
			description: "当前处于 Fuyao 应急降级源，建议恢复主源 Tushare",
			rawAction: action,
		};
	}

	if (action.startsWith("trigger_wave:")) {
		const wave = action.slice("trigger_wave:".length).trim();
		if (isWaveId(wave)) {
			return {
				kind: "trigger_wave",
				wave,
				buttonLabel: `一键执行 ${wave}`,
				description: `触发 ${wave} 补齐缺失数据集`,
				rawAction: action,
			};
		}
	}

	if (action.startsWith("refetch:")) {
		const datasetKey = action.slice("refetch:".length).trim();
		if (datasetKey) {
			return {
				kind: "refetch",
				datasetKey,
				buttonLabel: `一键重拉 ${datasetKey}`,
				description: `定点重拉异常表 ${datasetKey}`,
				rawAction: action,
			};
		}
	}

	return {
		kind: "readonly",
		buttonLabel: null,
		description: action,
		rawAction: action,
	};
}
