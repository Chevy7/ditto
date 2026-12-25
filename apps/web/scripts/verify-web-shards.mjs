#!/usr/bin/env node

import { createHash } from "node:crypto";
import {
	copyFileSync,
	existsSync,
	lstatSync,
	mkdirSync,
	readdirSync,
	readFileSync,
	realpathSync,
	renameSync,
	rmSync,
	writeFileSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { WEB_COVERAGE_EXCLUDE, WEB_COVERAGE_INCLUDE } from "../vitest-coverage-scope.mjs";

export const SCHEMA = "ditto.web-shard.v2";
const ATTEMPT_DIR_RE = /^web-shard-(debug-)?(\d+)-(\d+)-a(\d+)$/;

function sha256RegularFile(filePath, label) {
	if (!existsSync(filePath)) {
		throw new Error(`missing ${label}: ${filePath}`);
	}
	const st = lstatSync(filePath);
	if (st.isSymbolicLink() || !st.isFile()) {
		throw new Error(`${label} must be a regular non-symlink file: ${filePath}`);
	}
	const bytes = readFileSync(filePath);
	if (bytes.length === 0) {
		throw new Error(`empty ${label}: ${filePath}`);
	}
	return createHash("sha256").update(bytes).digest("hex");
}

function readJsonRegularFile(filePath, label) {
	if (!existsSync(filePath)) {
		throw new Error(`missing ${label}: ${filePath}`);
	}
	const st = lstatSync(filePath);
	if (st.isSymbolicLink() || !st.isFile()) {
		throw new Error(`${label} must be a regular non-symlink file: ${filePath}`);
	}
	let parsed;
	try {
		parsed = JSON.parse(readFileSync(filePath, "utf8"));
	} catch (err) {
		throw new Error(`malformed ${label} (${filePath}): ${err.message}`);
	}
	if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
		throw new Error(`${label} must be a JSON object: ${filePath}`);
	}
	return parsed;
}

function atomicWriteJson(targetPath, payload) {
	mkdirSync(path.dirname(targetPath), { recursive: true });
	const tmpPath = `${targetPath}.${process.pid}.tmp`;
	writeFileSync(tmpPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
	renameSync(tmpPath, targetPath);
}

function parseIntArg(raw, name) {
	if (!/^\d+$/.test(String(raw ?? ""))) {
		throw new Error(`invalid integer for ${name}: ${raw}`);
	}
	return Number.parseInt(String(raw), 10);
}

function parsePositiveIntArg(raw, name) {
	const value = parseIntArg(raw, name);
	if (value < 1) {
		throw new Error(`invalid positive integer for ${name}: ${raw}`);
	}
	return value;
}

function assertCleanDirectory(dir, label) {
	if (!existsSync(dir)) {
		throw new Error(`${label} does not exist: ${dir}`);
	}
	const st = lstatSync(dir);
	if (st.isSymbolicLink() || !st.isDirectory()) {
		throw new Error(`${label} must be a real directory: ${dir}`);
	}
}

function isNestedOrSamePath(left, right) {
	const relLR = path.relative(left, right);
	if (!relLR || (!relLR.startsWith("..") && !path.isAbsolute(relLR))) {
		return true;
	}
	const relRL = path.relative(right, left);
	return !relRL || (!relRL.startsWith("..") && !path.isAbsolute(relRL));
}

function assertDisjointNonSymlinkDirs(dirPaths, message) {
	for (const rawDir of dirPaths) {
		if (existsSync(rawDir) && lstatSync(rawDir).isSymbolicLink()) {
			throw new Error(`directory path must not be a symlink: ${rawDir}`);
		}
	}
	const resolved = dirPaths.map((p) => path.resolve(p));
	for (let i = 0; i < resolved.length; i++) {
		for (let j = i + 1; j < resolved.length; j++) {
			if (isNestedOrSamePath(resolved[i], resolved[j])) {
				throw new Error(message);
			}
		}
	}
	return resolved;
}

function extractVerifiedResultsCounts(resultsFile) {
	if (!resultsFile || typeof resultsFile !== "string" || !resultsFile.trim()) {
		throw new Error("--results-file is required to verify non-zero test execution");
	}
	const doc = readJsonRegularFile(resultsFile, "Vitest JSON results");
	if (
		doc.success !== true ||
		(doc.numFailedTestSuites ?? 0) !== 0 ||
		(doc.numFailedTests ?? 0) !== 0 ||
		!Array.isArray(doc.testResults)
	) {
		throw new Error(
			`Vitest results do not prove a clean passing shard (success=${doc.success}, failedSuites=${doc.numFailedTestSuites}, failedTests=${doc.numFailedTests})`,
		);
	}
	if (doc.testResults.some((suite) => !suite || suite.status === "failed")) {
		throw new Error("Vitest results contain a failed test suite");
	}
	const testFiles = doc.testResults.length;
	const testCases = Number.isInteger(doc.numPassedTests) ? doc.numPassedTests : 0;
	if (testFiles <= 0 || testCases <= 0) {
		throw new Error(`shard executed zero tests (test_files=${testFiles}, test_cases=${testCases})`);
	}
	return { testFiles, testCases };
}

/**
 * Record a tamper-evident manifest in ``manifestsDir`` for a Vitest blob in ``blobsDir``.
 * Keeping manifests strictly outside ``blobsDir`` prevents Vitest ``--merge-reports``
 * (which feeds every file in ``blobsDir`` to flatted.parse) from choking on manifests.
 */
export function recordShardManifest({
	blobsDir,
	manifestsDir,
	resultsFile,
	index,
	count,
	commit,
	runAttempt = process.env.GITHUB_RUN_ATTEMPT || "1",
}) {
	const idx = parseIntArg(index, "--index");
	const total = parseIntArg(count, "--count");
	const attempt = parsePositiveIntArg(runAttempt, "--run-attempt");
	if (idx < 1 || idx > total || total < 1) {
		throw new Error(`invalid shard coordinates: ${idx}/${total}`);
	}
	if (!commit || typeof commit !== "string" || !commit.trim()) {
		throw new Error("--commit must be a non-empty string");
	}
	assertDisjointNonSymlinkDirs([blobsDir, manifestsDir], "blobsDir and manifestsDir must be distinct directories");
	const { testFiles, testCases } = extractVerifiedResultsCounts(resultsFile);
	const blobName = `blob-${idx}-${total}.json`;
	const blobPath = path.join(blobsDir, blobName);
	const digest = sha256RegularFile(blobPath, "shard blob");
	const manifest = {
		schema: SCHEMA,
		commit: commit.trim(),
		run_attempt: attempt,
		status: "passed",
		index: idx,
		count: total,
		test_files: testFiles,
		test_cases: testCases,
		blob: blobName,
		blob_sha256: digest,
	};
	const manifestPath = path.join(manifestsDir, `shard-${idx}-${total}.json`);
	atomicWriteJson(manifestPath, manifest);
	return manifest;
}

function validateOneShardManifest(parsed, { expectedCommit, index, total, expectedAttempt = null, manifestName }) {
	const expectedBlob = `blob-${index}-${total}.json`;
	const valid =
		parsed &&
		typeof parsed === "object" &&
		!Array.isArray(parsed) &&
		parsed.schema === SCHEMA &&
		parsed.commit === expectedCommit &&
		parsed.status === "passed" &&
		Number.isInteger(parsed.run_attempt) &&
		parsed.run_attempt >= 1 &&
		(expectedAttempt === null || parsed.run_attempt === expectedAttempt) &&
		parsed.index === index &&
		parsed.count === total &&
		Number.isInteger(parsed.test_files) &&
		parsed.test_files > 0 &&
		Number.isInteger(parsed.test_cases) &&
		parsed.test_cases > 0 &&
		parsed.blob === expectedBlob &&
		typeof parsed.blob_sha256 === "string";
	if (!valid) {
		throw new Error(`stale or invalid shard manifest: ${manifestName}`);
	}
	return expectedBlob;
}

/**
 * Fail closed unless ``blobsDir`` contains exclusively expected blobs and
 * ``manifestsDir`` contains exclusively matching, non-stale, untampered manifests
 * with non-zero test execution counts.
 */
export function verifyShardManifests({ blobsDir, manifestsDir, count, commit }) {
	const total = parseIntArg(count, "--count");
	if (total < 1) throw new Error(`invalid --count: ${total}`);
	if (!commit || typeof commit !== "string" || !commit.trim()) {
		throw new Error("--commit must be a non-empty string");
	}
	assertDisjointNonSymlinkDirs([blobsDir, manifestsDir], "blobsDir and manifestsDir must be distinct directories");
	const expectedCommit = commit.trim();
	assertCleanDirectory(blobsDir, "blobs directory");
	assertCleanDirectory(manifestsDir, "manifests directory");

	const expectedBlobs = new Set();
	const expectedManifests = new Set();
	for (let i = 1; i <= total; i++) {
		expectedBlobs.add(`blob-${i}-${total}.json`);
		expectedManifests.add(`shard-${i}-${total}.json`);
	}
	const actualBlobs = readdirSync(blobsDir).sort();
	const actualManifests = readdirSync(manifestsDir).sort();
	if (actualManifests.length !== total || actualManifests.some((name) => !expectedManifests.has(name))) {
		throw new Error(
			`shard manifest set mismatch: expected ${[...expectedManifests].sort().join(", ")}; found ${actualManifests.join(", ")}`,
		);
	}
	if (actualBlobs.length !== total || actualBlobs.some((name) => !expectedBlobs.has(name))) {
		throw new Error(
			`shard blob set mismatch: expected ${[...expectedBlobs].sort().join(", ")}; found ${actualBlobs.join(", ")}`,
		);
	}

	const verified = [];
	for (let i = 1; i <= total; i++) {
		const manifestName = `shard-${i}-${total}.json`;
		const manifestPath = path.join(manifestsDir, manifestName);
		const parsed = readJsonRegularFile(manifestPath, `manifest ${manifestName}`);
		const expectedBlob = validateOneShardManifest(parsed, {
			expectedCommit,
			index: i,
			total,
			manifestName,
		});
		const blobPath = path.join(blobsDir, expectedBlob);
		const actualSha = sha256RegularFile(blobPath, `shard blob ${expectedBlob}`);
		if (actualSha !== parsed.blob_sha256) {
			throw new Error(`tampered shard blob digest mismatch: ${expectedBlob}`);
		}
		verified.push(parsed);
	}
	return verified;
}

function resolveShardArtifactFiles(attemptDir, index, total) {
	assertCleanDirectory(attemptDir, `attempt artifact directory ${attemptDir}`);
	const topEntries = readdirSync(attemptDir).sort();
	const expectedBlob = `blob-${index}-${total}.json`;
	const expectedManifest = `shard-${index}-${total}.json`;
	let reportsSubdir = path.join(attemptDir, ".vitest-reports");
	let manifestsSubdir = path.join(attemptDir, ".vitest-manifests");
	if (topEntries.length === 1 && topEntries[0] === "apps") {
		const appsDir = path.join(attemptDir, "apps");
		assertCleanDirectory(appsDir, "attempt apps directory");
		if (readdirSync(appsDir).join(",") !== "web") {
			throw new Error(`unexpected entries under ${appsDir}`);
		}
		const webDir = path.join(appsDir, "web");
		assertCleanDirectory(webDir, "attempt apps/web directory");
		const webEntries = readdirSync(webDir).sort();
		if (webEntries.join(",") !== ".vitest-manifests,.vitest-reports") {
			throw new Error(`unexpected entries in ${webDir}: ${webEntries.join(", ")}`);
		}
		reportsSubdir = path.join(webDir, ".vitest-reports");
		manifestsSubdir = path.join(webDir, ".vitest-manifests");
	} else if (topEntries.join(",") !== ".vitest-manifests,.vitest-reports") {
		throw new Error(`unexpected entries in ${attemptDir}: ${topEntries.join(", ")}`);
	}
	assertCleanDirectory(reportsSubdir, `attempt reports directory (${attemptDir})`);
	assertCleanDirectory(manifestsSubdir, `attempt manifests directory (${attemptDir})`);
	const reportEntries = readdirSync(reportsSubdir);
	const manifestEntries = readdirSync(manifestsSubdir);
	if (reportEntries.length !== 1 || reportEntries[0] !== expectedBlob) {
		throw new Error(`attempt ${attemptDir} expected sole blob ${expectedBlob}, found [${reportEntries.join(", ")}]`);
	}
	if (manifestEntries.length !== 1 || manifestEntries[0] !== expectedManifest) {
		throw new Error(
			`attempt ${attemptDir} expected sole manifest ${expectedManifest}, found [${manifestEntries.join(", ")}]`,
		);
	}
	return {
		blobPath: path.join(reportsSubdir, expectedBlob),
		manifestPath: path.join(manifestsSubdir, expectedManifest),
	};
}

/**
 * Deterministically select strictly the highest ``run_attempt`` artifact directory per shard
 * (including recognizing ``web-shard-debug-<i>-<run_id>-a<attempt>`` failure artifacts so a failed
 * higher attempt immediately fails closed instead of falling back to an older passing attempt),
 * stage them into clean ``blobsDir`` and ``manifestsDir``, and verify completeness.
 */
export function selectHighestAttemptShards({ attemptsDir, blobsDir, manifestsDir, count, commit, maxAttempt = null }) {
	const total = parseIntArg(count, "--count");
	if (total < 1) throw new Error(`invalid --count: ${total}`);
	if (!commit || typeof commit !== "string" || !commit.trim()) {
		throw new Error("--commit must be a non-empty string");
	}
	const ceiling =
		maxAttempt === null || maxAttempt === undefined ? null : parsePositiveIntArg(maxAttempt, "--max-attempt");
	const expectedCommit = commit.trim();
	const [, resolvedBlobs, resolvedManifests] = assertDisjointNonSymlinkDirs(
		[attemptsDir, blobsDir, manifestsDir],
		"attemptsDir, blobsDir, and manifestsDir must be distinct non-nested directories",
	);
	assertCleanDirectory(attemptsDir, "attempts directory");

	const byShard = new Map();
	let expectedRunId = null;
	for (const entryName of readdirSync(attemptsDir).sort()) {
		const fullDir = path.join(attemptsDir, entryName);
		const st = lstatSync(fullDir);
		if (st.isSymbolicLink() || !st.isDirectory()) {
			throw new Error(`unexpected non-directory or symlink in attemptsDir: ${entryName}`);
		}
		const match = ATTEMPT_DIR_RE.exec(entryName);
		if (!match) {
			throw new Error(`unrecognized shard attempt artifact directory: ${entryName}`);
		}
		const kind = match[1] ? "debug" : "gate";
		const idx = Number.parseInt(match[2], 10);
		const runId = match[3];
		const attempt = Number.parseInt(match[4], 10);
		if (idx < 1 || idx > total) {
			throw new Error(`out-of-range shard index ${idx} (count=${total}) in ${entryName}`);
		}
		if (attempt < 1 || (ceiling !== null && attempt > ceiling)) {
			throw new Error(`invalid run_attempt ${attempt} (max=${ceiling ?? "unbounded"}) in ${entryName}`);
		}
		if (expectedRunId === null) {
			expectedRunId = runId;
		} else if (runId !== expectedRunId) {
			throw new Error(`mixed workflow run_ids in attemptsDir: ${expectedRunId} vs ${runId}`);
		}
		if (!byShard.has(idx)) {
			byShard.set(idx, new Map());
		}
		const attemptsForShard = byShard.get(idx);
		if (attemptsForShard.has(attempt)) {
			throw new Error(`duplicate attempt ${attempt} for shard ${idx}`);
		}
		attemptsForShard.set(attempt, { kind, fullDir, entryName });
	}

	const selected = [];
	const selectedAttempts = {};
	for (let i = 1; i <= total; i++) {
		const attemptsForShard = byShard.get(i);
		if (!attemptsForShard || attemptsForShard.size === 0) {
			throw new Error(`missing shard ${i}/${total} in attemptsDir`);
		}
		// Pick strictly the highest attempt BEFORE inspecting contents — never fall back to lower attempts.
		const highestAttempt = Math.max(...attemptsForShard.keys());
		const chosen = attemptsForShard.get(highestAttempt);
		if (chosen.kind !== "gate") {
			throw new Error(
				`highest attempt ${highestAttempt} for shard ${i}/${total} failed (${chosen.entryName}); refusing fallback to older attempt`,
			);
		}
		const { blobPath, manifestPath } = resolveShardArtifactFiles(chosen.fullDir, i, total);
		const manifestName = `shard-${i}-${total}.json`;
		const parsed = readJsonRegularFile(manifestPath, `manifest ${manifestName}`);
		const expectedBlob = validateOneShardManifest(parsed, {
			expectedCommit,
			index: i,
			total,
			expectedAttempt: highestAttempt,
			manifestName,
		});
		const actualSha = sha256RegularFile(blobPath, `shard blob ${expectedBlob}`);
		if (actualSha !== parsed.blob_sha256) {
			throw new Error(`tampered shard blob digest mismatch in attempt ${highestAttempt}: ${expectedBlob}`);
		}
		selected.push({ index: i, attempt: highestAttempt, blobPath, manifestPath, expectedBlob, manifestName });
		selectedAttempts[String(i)] = highestAttempt;
	}

	rmSync(resolvedBlobs, { recursive: true, force: true });
	rmSync(resolvedManifests, { recursive: true, force: true });
	mkdirSync(resolvedBlobs, { recursive: true });
	mkdirSync(resolvedManifests, { recursive: true });
	for (const item of selected) {
		copyFileSync(item.blobPath, path.join(resolvedBlobs, item.expectedBlob));
		copyFileSync(item.manifestPath, path.join(resolvedManifests, item.manifestName));
	}
	const verified = verifyShardManifests({
		blobsDir: resolvedBlobs,
		manifestsDir: resolvedManifests,
		count: total,
		commit,
	});
	return { verified, selectedAttempts };
}

/**
 * Enumerate every source file matching the shared vitest-coverage-scope include/exclude.
 */
export function collectExpectedCoverageFiles(webRoot) {
	const srcRoot = path.join(webRoot, "src");
	const out = [];
	function walk(current) {
		for (const entry of readdirSync(current, { withFileTypes: true })) {
			if (entry.name.startsWith(".")) continue;
			const full = path.join(current, entry.name);
			if (entry.isDirectory()) {
				walk(full);
			} else if (entry.isFile()) {
				const rel = path.relative(webRoot, full).replace(/\\/g, "/");
				const included = WEB_COVERAGE_INCLUDE.some((pat) => path.matchesGlob(rel, pat));
				const excluded = WEB_COVERAGE_EXCLUDE.some((pat) => path.matchesGlob(rel, pat));
				if (included && !excluded) {
					out.push(rel);
				}
			}
		}
	}
	walk(srcRoot);
	return out.sort();
}

function normalizeCoverageKey(key, resolvedWeb, realWeb) {
	const norm = key.replace(/\\/g, "/");
	if (path.isAbsolute(key)) {
		const resolvedKey = path.resolve(key);
		for (const base of [resolvedWeb, realWeb]) {
			const rel = path.relative(base, resolvedKey).replace(/\\/g, "/");
			if (!rel.startsWith("..") && !path.isAbsolute(rel)) return rel;
		}
		if (existsSync(resolvedKey)) {
			try {
				const realKey = realpathSync(resolvedKey);
				const rel = path.relative(realWeb, realKey).replace(/\\/g, "/");
				if (!rel.startsWith("..") && !path.isAbsolute(rel)) return rel;
			} catch {
				// Fall through to anchor extraction below.
			}
		}
	}
	const marker = "/apps/web/";
	const idx = norm.indexOf(marker);
	return idx >= 0 ? norm.slice(idx + marker.length) : norm.replace(/^\.\//, "");
}

/**
 * Fail closed if merged coverage-final.json drops any untouched included source file.
 */
export function verifyMergedCoverageDenominator({ coverageFile, webRoot }) {
	const raw = readJsonRegularFile(coverageFile, "merged coverage JSON");
	const resolvedWeb = path.resolve(webRoot);
	const realWeb = existsSync(resolvedWeb) ? realpathSync(resolvedWeb) : resolvedWeb;
	const coveredKeys = new Set(Object.keys(raw).map((key) => normalizeCoverageKey(key, resolvedWeb, realWeb)));
	const expectedFiles = collectExpectedCoverageFiles(resolvedWeb);
	if (expectedFiles.length === 0) {
		throw new Error(`no included source files found under ${resolvedWeb}/src`);
	}
	const missing = expectedFiles.filter((file) => !coveredKeys.has(file));
	if (missing.length > 0) {
		const sample = missing.slice(0, 15).join(", ");
		throw new Error(`merged coverage dropped ${missing.length} included source file(s) from denominator: ${sample}`);
	}
	return { expected: expectedFiles.length, covered: coveredKeys.size };
}

function parseFlags(argv) {
	const flags = {};
	for (let i = 0; i < argv.length; i++) {
		const token = argv[i];
		if (!token.startsWith("--")) {
			throw new Error(`unexpected positional argument: ${token}`);
		}
		const key = token.slice(2);
		const value = argv[i + 1];
		if (value === undefined || value.startsWith("--")) {
			throw new Error(`missing value for --${key}`);
		}
		flags[key] = value;
		i++;
	}
	return flags;
}

function runCli() {
	const [mode, ...rest] = process.argv.slice(2);
	const defaultWebRoot = path.resolve(import.meta.dirname, "..");
	try {
		const flags = parseFlags(rest);
		if (mode === "record") {
			const manifest = recordShardManifest({
				blobsDir: flags["blobs-dir"] ?? path.join(defaultWebRoot, ".vitest-reports"),
				manifestsDir: flags["manifests-dir"] ?? path.join(defaultWebRoot, ".vitest-manifests"),
				resultsFile: flags["results-file"],
				index: flags.index,
				count: flags.count,
				commit: flags.commit,
				runAttempt: flags["run-attempt"] ?? process.env.GITHUB_RUN_ATTEMPT ?? "1",
			});
			process.stdout.write(`${JSON.stringify(manifest)}\n`);
			return;
		}
		if (mode === "verify-shards") {
			const blobsDir = flags["blobs-dir"] ?? path.join(defaultWebRoot, ".vitest-reports");
			const manifestsDir = flags["manifests-dir"] ?? path.join(defaultWebRoot, ".vitest-manifests");
			if (flags["attempts-dir"]) {
				const { verified, selectedAttempts } = selectHighestAttemptShards({
					attemptsDir: flags["attempts-dir"],
					blobsDir,
					manifestsDir,
					count: flags.count,
					commit: flags.commit,
					maxAttempt: flags["max-attempt"] ?? null,
				});
				process.stdout.write(`${JSON.stringify({ verified: verified.length, selectedAttempts })}\n`);
				return;
			}
			const verified = verifyShardManifests({
				blobsDir,
				manifestsDir,
				count: flags.count,
				commit: flags.commit,
			});
			process.stdout.write(`${JSON.stringify({ verified: verified.length })}\n`);
			return;
		}
		if (mode === "verify-coverage") {
			const res = verifyMergedCoverageDenominator({
				coverageFile: flags.coverage ?? path.join(defaultWebRoot, "coverage/coverage-final.json"),
				webRoot: flags["web-root"] ?? defaultWebRoot,
			});
			process.stdout.write(`${JSON.stringify(res)}\n`);
			return;
		}
		throw new Error(`unknown mode '${mode ?? ""}' (expected record | verify-shards | verify-coverage)`);
	} catch (err) {
		process.stderr.write(`verify-web-shards failed: ${err.message}\n`);
		process.exit(1);
	}
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	runCli();
}
