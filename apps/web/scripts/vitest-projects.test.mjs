import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { stripVTControlCharacters } from "node:util";
import { describe, expect, it } from "vitest";
import vitestConfig, { UNIT_NODE_TESTS } from "../vitest.config.ts";
import { parseVitestSetupFiles } from "./related-unit-tests.mjs";
import { summarizeShardFailures } from "./summarize-web-shard-failures.mjs";
import {
	recordShardManifest,
	selectHighestAttemptShards,
	verifyMergedCoverageDenominator,
	verifyShardManifests,
} from "./verify-web-shards.mjs";

const webRoot = path.resolve(import.meta.dirname, "..");

function walkFiles(dir, out = []) {
	for (const entry of readdirSync(dir, { withFileTypes: true })) {
		const full = path.join(dir, entry.name);
		if (entry.isDirectory()) walkFiles(full, out);
		else out.push(path.relative(webRoot, full).replace(/\\/g, "/"));
	}
	return out;
}

function writeVitestResults(targetPath, { files = 2, passed = 5, failed = 0, success = true } = {}) {
	mkdirSync(path.dirname(targetPath), { recursive: true });
	const testResults = Array.from({ length: files }, (_, idx) => ({
		name: `src/feature-${idx}.test.tsx`,
		status: failed > 0 && idx === 0 ? "failed" : "passed",
		assertionResults: [
			{
				fullName: `suite-${idx} > case`,
				title: "case",
				status: failed > 0 && idx === 0 ? "failed" : "passed",
				failureMessages: failed > 0 && idx === 0 ? ["AssertionError: expected ok"] : [],
			},
		],
	}));
	writeFileSync(
		targetPath,
		JSON.stringify({
			success,
			numTotalTestSuites: files,
			numPassedTestSuites: failed > 0 ? Math.max(0, files - 1) : files,
			numFailedTestSuites: failed > 0 ? 1 : 0,
			numTotalTests: passed + failed,
			numPassedTests: passed,
			numFailedTests: failed,
			testResults,
		}),
		"utf8",
	);
	return targetPath;
}

describe("vitest unit/unit-node project split & opt-in MSW hygiene", () => {
	it("keeps setup-base and setup-dom free of MSW and preserves strict 5s testTimeout + coverage floors", () => {
		const vitestSrc = readFileSync(path.join(webRoot, "vitest.config.ts"), "utf8");
		expect(parseVitestSetupFiles(vitestSrc)).toEqual(["src/test/setup-base.ts", "src/test/setup-dom.ts"]);
		expect(vitestSrc).toContain("vitest-coverage-scope.mjs");
		expect(vitestConfig.test?.testTimeout).toBe(5_000);
		expect(vitestConfig.test?.coverage?.thresholds).toMatchObject({
			statements: 90,
			branches: 80,
			functions: 88,
			lines: 92,
			"src/api/**/*.{ts,tsx}": { branches: 90 },
			"src/entities/*/api/**/*.{ts,tsx}": { branches: 90 },
			"src/features/*/api.{ts,tsx}": { branches: 90 },
			"src/features/*/api/**/*.{ts,tsx}": { branches: 90 },
			"src/features/portfolio/api/paper-accounts.ts": { branches: 90 },
		});

		for (const rel of ["src/test/setup-base.ts", "src/test/setup-dom.ts"]) {
			const body = readFileSync(path.join(webRoot, rel), "utf8");
			expect(body).not.toContain("@/mocks/server");
			expect(body).not.toContain("workbench-fixtures");
			expect(body).not.toContain("msw");
		}
		const setupDomBody = readFileSync(path.join(webRoot, "src/test/setup-dom.ts"), "utf8");
		expect(setupDomBody).toContain("asyncUtilTimeout: 2_500");
	});

	it("ensures UNIT_NODE_TESTS patterns are live and partition unit tests disjointly with zero drops", () => {
		const allUnitTests = walkFiles(path.join(webRoot, "src"))
			.filter((rel) => /\.(?:test\.tsx?|type-test\.ts)$/.test(rel) && !rel.includes(".browser.test."))
			.sort();
		expect(allUnitTests.length).toBeGreaterThan(200);

		for (const pattern of UNIT_NODE_TESTS) {
			const matched = allUnitTests.filter((rel) => path.matchesGlob(rel, pattern));
			expect(matched.length, `stale UNIT_NODE_TESTS pattern: ${pattern}`).toBeGreaterThan(0);
		}

		const nodeFiles = allUnitTests.filter((rel) => UNIT_NODE_TESTS.some((pat) => path.matchesGlob(rel, pat)));
		const domFiles = allUnitTests.filter((rel) => !UNIT_NODE_TESTS.some((pat) => path.matchesGlob(rel, pat)));
		expect(nodeFiles.length).toBeGreaterThanOrEqual(45);
		expect(domFiles.length).toBeGreaterThanOrEqual(150);
		expect([...nodeFiles, ...domFiles].sort()).toEqual(allUnitTests);
		const overlap = nodeFiles.filter((rel) => domFiles.includes(rel));
		expect(overlap).toEqual([]);
	});

	it("ensures zero unit tests bypass setup-msw by importing @/mocks/server directly", () => {
		const offenders = walkFiles(path.join(webRoot, "src"))
			.filter((rel) => /\.(?:test\.tsx?|type-test\.ts)$/.test(rel) && !rel.includes(".browser.test."))
			.filter((rel) => {
				const body = readFileSync(path.join(webRoot, rel), "utf8");
				return body.includes('"@/mocks/server"') || body.includes("'@/mocks/server'");
			});
		expect(offenders).toEqual([]);
	});

	it("records, verifies non-zero test counts, and fails closed on missing/stale/tampered/stray/symlink shard blobs and coverage drops", () => {
		const scratch = mkdtempSync(path.join(tmpdir(), "ditto-web-shards-"));
		try {
			const blobsDir = path.join(scratch, "blobs");
			const manifestsDir = path.join(scratch, "manifests");
			const resultsDir = path.join(scratch, "results");
			mkdirSync(blobsDir, { recursive: true });
			mkdirSync(manifestsDir, { recursive: true });

			for (let i = 1; i <= 3; i++) {
				writeFileSync(path.join(blobsDir, `blob-${i}-3.json`), `{"shard":${i}}\n`, "utf8");
				const resultsFile = writeVitestResults(path.join(resultsDir, `res-${i}.json`), {
					files: i + 1,
					passed: i * 4,
				});
				recordShardManifest({
					blobsDir,
					manifestsDir,
					resultsFile,
					index: String(i),
					count: "3",
					commit: "abc123",
					runAttempt: "1",
				});
			}
			expect(verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toHaveLength(3);

			// Zero executed tests or failed Vitest JSON results must be rejected at record time.
			const zeroResults = writeVitestResults(path.join(resultsDir, "zero.json"), { files: 0, passed: 0 });
			expect(() =>
				recordShardManifest({
					blobsDir,
					manifestsDir,
					resultsFile: zeroResults,
					index: "1",
					count: "3",
					commit: "abc123",
					runAttempt: "1",
				}),
			).toThrow(/zero tests/);

			const failedResults = writeVitestResults(path.join(resultsDir, "failed.json"), {
				files: 2,
				passed: 3,
				failed: 1,
				success: false,
			});
			expect(() =>
				recordShardManifest({
					blobsDir,
					manifestsDir,
					resultsFile: failedResults,
					index: "1",
					count: "3",
					commit: "abc123",
					runAttempt: "1",
				}),
			).toThrow(/clean passing shard/);

			// Shared directory for blobs and manifests must be rejected.
			const okRes = path.join(resultsDir, "res-1.json");
			expect(() =>
				recordShardManifest({
					blobsDir,
					manifestsDir: blobsDir,
					resultsFile: okRes,
					index: "1",
					count: "3",
					commit: "abc123",
				}),
			).toThrow(/distinct directories/);
			expect(() => verifyShardManifests({ blobsDir, manifestsDir: blobsDir, count: "3", commit: "abc123" })).toThrow(
				/distinct directories/,
			);

			// Invalid coordinates / counts / attempts fail closed.
			for (const bad of [
				{ index: "0", count: "3", runAttempt: "1" },
				{ index: "4", count: "3", runAttempt: "1" },
				{ index: "1", count: "0", runAttempt: "1" },
				{ index: "-1", count: "3", runAttempt: "1" },
				{ index: "1", count: "3", runAttempt: "0" },
			]) {
				expect(() =>
					recordShardManifest({ blobsDir, manifestsDir, resultsFile: okRes, ...bad, commit: "abc123" }),
				).toThrow(/invalid/);
			}
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "0", commit: "abc123" })).toThrow(/invalid/);

			// Stale commit fails closed.
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "other" })).toThrow(
				/stale|invalid/,
			);

			// 1-byte tamper of same-size blob fails closed.
			writeFileSync(path.join(blobsDir, "blob-2-3.json"), '{"shard":9}\n', "utf8");
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toThrow(/tampered/);

			// 0-byte empty blob fails closed.
			writeFileSync(path.join(blobsDir, "blob-2-3.json"), "", "utf8");
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toThrow(/empty/);
			writeFileSync(path.join(blobsDir, "blob-2-3.json"), '{"shard":2}\n', "utf8");

			// Stray file or subdirectory in blobsDir fails closed (protects Vitest readBlobs()).
			writeFileSync(path.join(blobsDir, "stray.json"), "{}\n", "utf8");
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toThrow(
				/blob set mismatch/,
			);
			rmSync(path.join(blobsDir, "stray.json"));

			mkdirSync(path.join(blobsDir, "nested"));
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toThrow(
				/blob set mismatch/,
			);
			rmSync(path.join(blobsDir, "nested"), { recursive: true });

			// Symlink blob fails closed.
			const targetBlob = path.join(scratch, "real-blob.json");
			writeFileSync(targetBlob, '{"shard":2}\n', "utf8");
			rmSync(path.join(blobsDir, "blob-2-3.json"));
			symlinkSync(targetBlob, path.join(blobsDir, "blob-2-3.json"));
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toThrow(
				/regular non-symlink/,
			);
			rmSync(path.join(blobsDir, "blob-2-3.json"));
			writeFileSync(path.join(blobsDir, "blob-2-3.json"), '{"shard":2}\n', "utf8");

			// Missing shard manifest fails closed.
			rmSync(path.join(manifestsDir, "shard-3-3.json"));
			expect(() => verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toThrow(
				/manifest set mismatch/,
			);

			// Merged coverage denominator completeness fails closed if even one untouched source file is dropped.
			const fakeWeb = path.join(scratch, "web");
			mkdirSync(path.join(fakeWeb, "src/lib"), { recursive: true });
			mkdirSync(path.join(fakeWeb, "src/test"), { recursive: true });
			writeFileSync(path.join(fakeWeb, "src/lib/a.ts"), "export const a = 1;\n", "utf8");
			writeFileSync(path.join(fakeWeb, "src/lib/untouched.ts"), "export const u = 2;\n", "utf8");
			writeFileSync(path.join(fakeWeb, "src/lib/a.test.ts"), "export {};\n", "utf8");
			writeFileSync(path.join(fakeWeb, "src/main.tsx"), "export {};\n", "utf8");
			writeFileSync(path.join(fakeWeb, "src/test/helper.ts"), "export {};\n", "utf8");

			const covOk = path.join(scratch, "cov-ok.json");
			writeFileSync(
				covOk,
				JSON.stringify({
					[path.join(fakeWeb, "src/lib/a.ts")]: { s: { 0: 1 } },
					[path.join(fakeWeb, "src/lib/untouched.ts")]: { s: { 0: 0 } },
				}),
				"utf8",
			);
			expect(verifyMergedCoverageDenominator({ coverageFile: covOk, webRoot: fakeWeb })).toEqual({
				expected: 2,
				covered: 2,
			});

			const covDrop = path.join(scratch, "cov-drop.json");
			writeFileSync(
				covDrop,
				JSON.stringify({
					[path.join(fakeWeb, "src/lib/a.ts")]: { s: { 0: 1 } },
				}),
				"utf8",
			);
			expect(() => verifyMergedCoverageDenominator({ coverageFile: covDrop, webRoot: fakeWeb })).toThrow(
				/dropped 1 included source file.*src\/lib\/untouched\.ts/,
			);
		} finally {
			rmSync(scratch, { recursive: true, force: true });
		}
	});

	it("selects highest run_attempt (1@a2, 2@a1, 3@a1), blocks fallback when highest attempt fails, and emits failure summary", () => {
		const scratch = mkdtempSync(path.join(tmpdir(), "ditto-web-attempts-"));
		try {
			const attemptsDir = path.join(scratch, "attempts");
			const stagedBlobs = path.join(scratch, "staged-blobs");
			const stagedManifests = path.join(scratch, "staged-manifests");
			const resultsDir = path.join(scratch, "results");
			mkdirSync(attemptsDir, { recursive: true });

			function stageAttempt(index, attempt, { blobPayload, commit = "sha230", statusOverride = null }) {
				const dir = path.join(attemptsDir, `web-shard-${index}-51700-${`a${attempt}`}`);
				const bDir = path.join(dir, ".vitest-reports");
				const mDir = path.join(dir, ".vitest-manifests");
				mkdirSync(bDir, { recursive: true });
				mkdirSync(mDir, { recursive: true });
				writeFileSync(path.join(bDir, `blob-${index}-3.json`), blobPayload, "utf8");
				const resFile = writeVitestResults(path.join(resultsDir, `r-${index}-${attempt}.json`), {
					files: 3,
					passed: 10 + attempt,
				});
				recordShardManifest({
					blobsDir: bDir,
					manifestsDir: mDir,
					resultsFile: resFile,
					index: String(index),
					count: "3",
					commit,
					runAttempt: String(attempt),
				});
				if (statusOverride !== null) {
					const mp = path.join(mDir, `shard-${index}-3.json`);
					const doc = JSON.parse(readFileSync(mp, "utf8"));
					Object.assign(doc, statusOverride);
					writeFileSync(mp, `${JSON.stringify(doc, null, 2)}\n`, "utf8");
				}
				return dir;
			}

			// Symmetric nested directory guard rejects attemptsDir inside stagedBlobs before rmSync.
			const nestedAttempts = path.join(stagedBlobs, "nested-attempts");
			mkdirSync(nestedAttempts, { recursive: true });
			writeFileSync(path.join(nestedAttempts, "keep.txt"), "alive", "utf8");
			expect(() =>
				selectHighestAttemptShards({
					attemptsDir: nestedAttempts,
					blobsDir: stagedBlobs,
					manifestsDir: stagedManifests,
					count: "3",
					commit: "sha230",
					maxAttempt: "2",
				}),
			).toThrow(/distinct non-nested directories/);
			expect(readFileSync(path.join(nestedAttempts, "keep.txt"), "utf8")).toBe("alive");
			rmSync(stagedBlobs, { recursive: true, force: true });

			// E2 Primary Example: shard 2 & 3 at attempt 1; shard 1 has failed debug attempt 1 + passing attempt 2.
			const s1DebugA1 = path.join(attemptsDir, "web-shard-debug-1-51700-a1");
			mkdirSync(s1DebugA1, { recursive: true });
			writeFileSync(path.join(s1DebugA1, "failed-attempt-1-a1.txt"), "failed\n", "utf8");
			stageAttempt(1, 2, { blobPayload: '{"attempt":2,"ok":true}\n' });
			stageAttempt(2, 1, { blobPayload: '{"shard":2,"attempt":1}\n' });
			stageAttempt(3, 1, { blobPayload: '{"shard":3,"attempt":1}\n' });

			const picked = selectHighestAttemptShards({
				attemptsDir,
				blobsDir: stagedBlobs,
				manifestsDir: stagedManifests,
				count: "3",
				commit: "sha230",
				maxAttempt: "2",
			});
			expect(picked.selectedAttempts).toEqual({ 1: 2, 2: 1, 3: 1 });
			expect(readFileSync(path.join(stagedBlobs, "blob-1-3.json"), "utf8")).toBe('{"attempt":2,"ok":true}\n');

			// 1. Realistic CI failed debug directory at attempt 2 blocks fallback to passing attempt 1!
			const s2DebugA2 = path.join(attemptsDir, "web-shard-debug-2-51700-a2");
			mkdirSync(s2DebugA2, { recursive: true });
			writeFileSync(path.join(s2DebugA2, "failed-attempt-2-a2.txt"), "failed\n", "utf8");
			expect(() =>
				selectHighestAttemptShards({
					attemptsDir,
					blobsDir: stagedBlobs,
					manifestsDir: stagedManifests,
					count: "3",
					commit: "sha230",
					maxAttempt: "2",
				}),
			).toThrow(/highest attempt 2 for shard 2\/3 failed/);
			rmSync(s2DebugA2, { recursive: true, force: true });

			// 2. Gate directory at attempt 2 with failed status blocks fallback to attempt 1.
			stageAttempt(2, 2, { blobPayload: '{"shard":2,"attempt":2}\n', statusOverride: { status: "failed" } });
			expect(() =>
				selectHighestAttemptShards({
					attemptsDir,
					blobsDir: stagedBlobs,
					manifestsDir: stagedManifests,
					count: "3",
					commit: "sha230",
					maxAttempt: "2",
				}),
			).toThrow(/stale or invalid shard manifest/);

			// 3. Stale commit on highest attempt 2 blocks fallback to attempt 1.
			rmSync(path.join(attemptsDir, "web-shard-2-51700-a2"), { recursive: true, force: true });
			stageAttempt(2, 2, { blobPayload: '{"shard":2,"attempt":2}\n', commit: "wrong-sha" });
			expect(() =>
				selectHighestAttemptShards({
					attemptsDir,
					blobsDir: stagedBlobs,
					manifestsDir: stagedManifests,
					count: "3",
					commit: "sha230",
					maxAttempt: "2",
				}),
			).toThrow(/stale or invalid shard manifest/);

			// 4. Incomplete gate directory (missing .vitest-manifests) at attempt 2 blocks fallback to attempt 1.
			rmSync(path.join(attemptsDir, "web-shard-2-51700-a2/.vitest-manifests"), {
				recursive: true,
				force: true,
			});
			expect(() =>
				selectHighestAttemptShards({
					attemptsDir,
					blobsDir: stagedBlobs,
					manifestsDir: stagedManifests,
					count: "3",
					commit: "sha230",
					maxAttempt: "2",
				}),
			).toThrow(/unexpected entries in .*web-shard-2-51700-a2/);

			// Failure summary extracts exact test file, line, test name, assertion, and repro command.
			const failJson = path.join(scratch, "vitest-fail.json");
			const summaryMd = path.join(scratch, "step-summary.md");
			const repoRoot = path.resolve(webRoot, "../..");
			writeFileSync(
				failJson,
				JSON.stringify({
					success: false,
					numTotalTestSuites: 1,
					numFailedTestSuites: 1,
					numTotalTests: 2,
					numPassedTests: 1,
					numFailedTests: 1,
					testResults: [
						{
							name: path.join(webRoot, "src/features/portfolio/components/risk-scenario-covariance.test.tsx"),
							status: "failed",
							assertionResults: [
								{
									fullName: "RiskPage > keeps custom scenario VaR & stress honestly '未重算'",
									title: "keeps custom scenario VaR & stress honestly '未重算'",
									status: "failed",
									failureMessages: [
										'\u001b[31mTestingLibraryElementError: Unable to find an element by: [data-testid="risk-scenario-recompute-panel"]\u001b[39m\n' +
											"    at src/features/portfolio/components/risk-scenario-covariance.test.tsx:295:42",
									],
								},
							],
						},
					],
				}),
				"utf8",
			);
			const diag = summarizeShardFailures({
				resultsFile: failJson,
				index: "1",
				count: "3",
				runAttempt: "1",
				summaryPath: summaryMd,
				repoRoot,
			});
			expect(diag.failures).toHaveLength(1);
			expect(diag.failures[0]).toMatchObject({
				file: "apps/web/src/features/portfolio/components/risk-scenario-covariance.test.tsx",
				line: 295,
			});
			const writtenSummary = readFileSync(summaryMd, "utf8");
			expect(writtenSummary).toContain("risk-scenario-covariance.test.tsx:295");
			expect(writtenSummary).toContain("risk-scenario-recompute-panel");
			expect(writtenSummary).toContain(
				"pnpm --dir apps/web exec vitest run src/features/portfolio/components/risk-scenario-covariance.test.tsx",
			);
			expect(diag.annotations[0]).toContain(
				"::error file=apps/web/src/features/portfolio/components/risk-scenario-covariance.test.tsx,line=295,",
			);
		} finally {
			rmSync(scratch, { recursive: true, force: true });
		}
	});

	it("executes real 2-shard Vitest default+blob+json + attempt selection + --merge-reports seam end-to-end", () => {
		const scratch = mkdtempSync(path.join(tmpdir(), "ditto-vitest-merge-seam-"));
		const vitestBin = path.join(webRoot, "node_modules/.bin/vitest");
		const verifier = path.join(webRoot, "scripts/verify-web-shards.mjs");
		const attemptsDir = path.join(scratch, "attempts");
		const mergedBlobsDir = path.join(scratch, "merged-blobs");
		const mergedManifestsDir = path.join(scratch, "merged-manifests");
		mkdirSync(attemptsDir, { recursive: true });
		try {
			const files = ["src/lib/quant-decimal.test.ts", "src/lib/utils.test.ts"];
			for (const [idx, attempt] of [
				[1, 2],
				[2, 1],
			]) {
				const attDir = path.join(attemptsDir, `web-shard-${idx}-99001-a${attempt}`);
				const bDir = path.join(attDir, ".vitest-reports");
				const mDir = path.join(attDir, ".vitest-manifests");
				const resJson = path.join(scratch, `results-${idx}-a${attempt}.json`);
				mkdirSync(bDir, { recursive: true });
				mkdirSync(mDir, { recursive: true });

				const shardRun = spawnSync(
					vitestBin,
					[
						"run",
						"--project",
						"unit-node",
						`--shard=${idx}/2`,
						"--reporter=default",
						"--reporter=blob",
						"--reporter=json",
						`--outputFile.blob=${path.join(bDir, `blob-${idx}-2.json`)}`,
						`--outputFile.json=${resJson}`,
						...files,
					],
					{ cwd: webRoot, encoding: "utf8" },
				);
				expect(shardRun.status, `${shardRun.stdout}\n${shardRun.stderr}`).toBe(0);
				expect(stripVTControlCharacters(shardRun.stdout)).toContain("passed");

				const rec = spawnSync(
					"node",
					[
						verifier,
						"record",
						"--blobs-dir",
						bDir,
						"--manifests-dir",
						mDir,
						"--results-file",
						resJson,
						"--index",
						String(idx),
						"--count",
						"2",
						"--commit",
						"seamsha",
						"--run-attempt",
						String(attempt),
					],
					{ cwd: webRoot, encoding: "utf8" },
				);
				expect(rec.status, rec.stderr).toBe(0);
			}

			const ver = spawnSync(
				"node",
				[
					verifier,
					"verify-shards",
					"--attempts-dir",
					attemptsDir,
					"--blobs-dir",
					mergedBlobsDir,
					"--manifests-dir",
					mergedManifestsDir,
					"--count",
					"2",
					"--commit",
					"seamsha",
					"--max-attempt",
					"2",
				],
				{ cwd: webRoot, encoding: "utf8" },
			);
			expect(ver.status, ver.stderr).toBe(0);
			expect(JSON.parse(ver.stdout)).toEqual({
				verified: 2,
				selectedAttempts: { 1: 2, 2: 1 },
			});

			// Real Vitest --merge-reports reads mergedBlobsDir cleanly without tripping over manifestsDir.
			const mergeRun = spawnSync(vitestBin, ["run", "--project", "unit-node", `--merge-reports=${mergedBlobsDir}`], {
				cwd: webRoot,
				encoding: "utf8",
			});
			expect(mergeRun.status, `${mergeRun.stdout}\n${mergeRun.stderr}`).toBe(0);
			expect(stripVTControlCharacters(mergeRun.stdout)).toContain("2 passed (2)");
		} finally {
			rmSync(scratch, { recursive: true, force: true });
		}
	}, 30_000);
});
