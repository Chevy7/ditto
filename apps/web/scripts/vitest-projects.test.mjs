import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { stripVTControlCharacters } from "node:util";
import { describe, expect, it } from "vitest";
import { UNIT_NODE_TESTS } from "../vitest.config.ts";
import { parseVitestSetupFiles } from "./related-unit-tests.mjs";
import { recordShardManifest, verifyMergedCoverageDenominator, verifyShardManifests } from "./verify-web-shards.mjs";

const webRoot = path.resolve(import.meta.dirname, "..");

function walkFiles(dir, out = []) {
	for (const entry of readdirSync(dir, { withFileTypes: true })) {
		const full = path.join(dir, entry.name);
		if (entry.isDirectory()) walkFiles(full, out);
		else out.push(path.relative(webRoot, full).replace(/\\/g, "/"));
	}
	return out;
}

describe("vitest unit/unit-node project split & opt-in MSW hygiene", () => {
	it("keeps setup-base and setup-dom free of MSW and statically parseable by related-unit-tests", () => {
		const vitestSrc = readFileSync(path.join(webRoot, "vitest.config.ts"), "utf8");
		expect(parseVitestSetupFiles(vitestSrc)).toEqual(["src/test/setup-base.ts", "src/test/setup-dom.ts"]);
		expect(vitestSrc).toContain("vitest-coverage-scope.mjs");

		for (const rel of ["src/test/setup-base.ts", "src/test/setup-dom.ts"]) {
			const body = readFileSync(path.join(webRoot, rel), "utf8");
			expect(body).not.toContain("@/mocks/server");
			expect(body).not.toContain("workbench-fixtures");
			expect(body).not.toContain("msw");
		}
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

	it("records, verifies, and fails closed on missing/stale/tampered/stray/symlink shard blobs and coverage drops", () => {
		const scratch = mkdtempSync(path.join(tmpdir(), "ditto-web-shards-"));
		try {
			const blobsDir = path.join(scratch, "blobs");
			const manifestsDir = path.join(scratch, "manifests");
			mkdirSync(blobsDir, { recursive: true });
			mkdirSync(manifestsDir, { recursive: true });

			for (let i = 1; i <= 3; i++) {
				writeFileSync(path.join(blobsDir, `blob-${i}-3.json`), `{"shard":${i}}\n`, "utf8");
				recordShardManifest({ blobsDir, manifestsDir, index: String(i), count: "3", commit: "abc123" });
			}
			expect(verifyShardManifests({ blobsDir, manifestsDir, count: "3", commit: "abc123" })).toHaveLength(3);

			// Shared directory for blobs and manifests must be rejected.
			expect(() =>
				recordShardManifest({ blobsDir, manifestsDir: blobsDir, index: "1", count: "3", commit: "abc123" }),
			).toThrow(/distinct directories/);
			expect(() => verifyShardManifests({ blobsDir, manifestsDir: blobsDir, count: "3", commit: "abc123" })).toThrow(
				/distinct directories/,
			);

			// Invalid coordinates / counts fail closed.
			for (const bad of [
				{ index: "0", count: "3" },
				{ index: "4", count: "3" },
				{ index: "1", count: "0" },
				{ index: "-1", count: "3" },
			]) {
				expect(() => recordShardManifest({ blobsDir, manifestsDir, ...bad, commit: "abc123" })).toThrow(/invalid/);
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

	it("executes real 2-shard Vitest blob + manifest verification + --merge-reports seam end-to-end", () => {
		const scratch = mkdtempSync(path.join(tmpdir(), "ditto-vitest-merge-seam-"));
		const vitestBin = path.join(webRoot, "node_modules/.bin/vitest");
		const verifier = path.join(webRoot, "scripts/verify-web-shards.mjs");
		const blobsDir = path.join(scratch, "blobs");
		const manifestsDir = path.join(scratch, "manifests");
		mkdirSync(blobsDir, { recursive: true });
		mkdirSync(manifestsDir, { recursive: true });
		try {
			const files = ["src/lib/quant-decimal.test.ts", "src/lib/utils.test.ts"];
			for (const idx of [1, 2]) {
				const shardRun = spawnSync(
					vitestBin,
					[
						"run",
						"--project",
						"unit-node",
						`--shard=${idx}/2`,
						"--reporter=blob",
						`--outputFile=${path.join(blobsDir, `blob-${idx}-2.json`)}`,
						...files,
					],
					{ cwd: webRoot, encoding: "utf8" },
				);
				expect(shardRun.status, `${shardRun.stdout}\n${shardRun.stderr}`).toBe(0);

				const rec = spawnSync(
					"node",
					[
						verifier,
						"record",
						"--blobs-dir",
						blobsDir,
						"--manifests-dir",
						manifestsDir,
						"--index",
						String(idx),
						"--count",
						"2",
						"--commit",
						"seamsha",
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
					"--blobs-dir",
					blobsDir,
					"--manifests-dir",
					manifestsDir,
					"--count",
					"2",
					"--commit",
					"seamsha",
				],
				{ cwd: webRoot, encoding: "utf8" },
			);
			expect(ver.status, ver.stderr).toBe(0);

			// Real Vitest --merge-reports reads blobsDir cleanly without tripping over manifestsDir.
			const mergeRun = spawnSync(vitestBin, ["run", "--project", "unit-node", `--merge-reports=${blobsDir}`], {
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
