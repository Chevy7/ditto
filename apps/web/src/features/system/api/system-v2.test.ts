import { describe, expect, it } from "vitest";
import {
	backupSystemSqlite,
	fetchSystemDataHealth,
	runSystemDoctor,
	toggleFallbackSource,
	triggerSystemRefetch,
	triggerSystemWave,
} from "./system-v2";

describe("system-v2 api", () => {
	it("fetches data health summary with 4 waves, watermarks, anomalies, drift logs, and upstream sources", async () => {
		const health = await fetchSystemDataHealth();
		expect(health.overall_status).toBe("degraded");
		expect(health.current_clock.as_of_date).toBe("2026-10-16");
		expect(health.waves).toHaveLength(4);
		expect(health.datasets.length).toBeGreaterThan(0);
		expect(health.anomalies.length).toBeGreaterThan(0);
		expect(health.drift_logs.length).toBeGreaterThan(0);
		expect(health.upstream_sources.length).toBeGreaterThan(0);
		expect(health.scheduler?.alive).toBe(true);
		expect(health.latest_backup?.profile).toBe("core");
		expect(health.databases).toHaveLength(3);
	});

	it("triggers manual wave runs via /actions/trigger-wave", async () => {
		const receipt = await triggerSystemWave({ wave: "wave3", target_date: "2026-10-16" });
		expect(receipt.ok).toBe(true);
		expect(receipt.wave).toBe("wave3");
		expect(receipt.backup_created).toBe(true);
		expect(receipt.backup_status).toBe("completed");
	});

	it("validates and executes real refetch requests", async () => {
		expect(() => triggerSystemRefetch({ dataset_key: "   " })).toThrow("dataset_key 不能为空");
		expect(() =>
			triggerSystemRefetch({
				dataset_key: "equity_daily",
				start_date: "2026-10-16",
				end_date: "2026-10-10",
			}),
		).toThrow("重拉结束日期不能早于开始日期");

		const receipt = await triggerSystemRefetch({
			dataset_key: "equity_daily",
			target_date: "2026-10-16",
			wave: "wave1",
		});
		expect(receipt.ok).toBe(true);
		expect(receipt.dataset_key).toBe("equity_daily");

		const rangeReceipt = await triggerSystemRefetch({
			dataset_key: "etf_daily",
			start_date: "2026-10-14",
			end_date: "2026-10-16",
		});
		expect(rangeReceipt.ok).toBe(true);
		expect(rangeReceipt.dataset_key).toBe("etf_daily");
	});

	it("executes doctor, sqlite backup, and fallback-source actions", async () => {
		const doctor = await runSystemDoctor();
		expect(doctor.ok).toBe(true);
		expect(doctor.sqlite_integrity).toBe("ok");
		expect(doctor.checks.length).toBeGreaterThan(0);

		const backup = await backupSystemSqlite();
		expect(backup.ok).toBe(true);
		expect(backup.integrity_ok).toBe(true);

		const enabled = await toggleFallbackSource({ enabled: true, reason: "tushare timeout" });
		expect(enabled.ok).toBe(true);
		expect(enabled.enabled).toBe(true);
		expect(enabled.active_source).toBe("fuyao");

		const disabled = await toggleFallbackSource({ enabled: false });
		expect(disabled.ok).toBe(true);
		expect(disabled.enabled).toBe(false);
		expect(disabled.active_source).toBe("tushare");
	});
});
