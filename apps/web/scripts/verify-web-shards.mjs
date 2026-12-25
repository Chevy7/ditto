#!/usr/bin/env node

import { createHash } from "node:crypto";
import {
	appendFileSync,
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
import { stripVTControlCharacters } from "node:util";
import { WEB_COVERAGE_EXCLUDE, WEB_COVERAGE_INCLUDE } from "../vitest-coverage-scope.mjs";

export const SCHEMA = "ditto.web-shard.v2";
const ATTEMPT_DIR_RE = /^web-shard-(\d+)-(\d+)-a(\d+)$/;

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
	if (path.resolve(blobsDir) === path.resolve(manifestsDir)) {
		throw new Error("blobsDir and manifestsDir must be distinct directories");
	}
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
	if (path.resolve(blobsDir) === path.resolve(manifestsDir)) {
		throw new Error("blobsDir and manifestsDir must be distinct directories");
	}
	const expectedCommit = commit.trim();
	assertCleanDirectory(blobsDir, "blobs directory");
	assertCleanDirectory(manifestsDir, "manifests directory");

	const expectedBlobs = new Set();
	const expectedManifests = new Set();
	for (let i = 1; i <= total; i++) {
		expectedBlobs.add(`blob-${i}-${total}.json`);
		expectedManifests.add(`shard-${i}-${total}.json`);
	}
	// Exhaustively validate EVERY entry (no prefix filtering) so stray files or
	// subdirectories cannot smuggle past verification into Vitest readBlobs().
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
	// actions/upload-artifact preserves relative subpaths (.vitest-reports + .vitest-manifests)
	// or apps/web/.vitest-reports + apps/web/.vitest-manifests depending on common ancestor.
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
 * (never falling back to an older passing attempt if the highest attempt is failed/stale/corrupt),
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
	assertCleanDirectory(attemptsDir, "attempts directory");

	const resolvedAttempts = path.resolve(attemptsDir);
	const resolvedBlobs = path.resolve(blobsDir);
	const resolvedManifests = path.resolve(manifestsDir);
	if (
		resolvedBlobs === resolvedManifests ||
		resolvedBlobs === resolvedAttempts ||
		resolvedManifests === resolvedAttempts ||
		resolvedBlobs.startsWith(`${resolvedAttempts}${path.sep}`) ||
		resolvedManifests.startsWith(`${resolvedAttempts}${path.sep}`)
	) {
		throw new Error("attemptsDir, blobsDir, and manifestsDir must be distinct non-nested directories");
	}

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
		const idx = Number.parseInt(match[1], 10);
		const runId = match[2];
		const attempt = Number.parseInt(match[3], 10);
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
		attemptsForShard.set(attempt, fullDir);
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
		const chosenDir = attemptsForShard.get(highestAttempt);
		const { blobPath, manifestPath } = resolveShardArtifactFiles(chosenDir, i, total);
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

function escapeGhaData(value) {
	return String(value ?? "")
		.replace(/%/g, "%25")
		.replace(/\r/g, "%0D")
		.replace(/\n/g, "%0A");
}

function escapeGhaProperty(value) {
	return escapeGhaData(value).replace(/:/g, "%3A").replace(/,/g, "%2C");
}

function truncateCodepoints(text, maxChars) {
	const chars = Array.from(String(text ?? ""));
	return chars.length <= maxChars ? chars.join("") : `${chars.slice(0, maxChars).join("")}…`;
}

function normalizeRepoPath(rawFile, repoRoot) {
	const cleaned = String(rawFile ?? "").trim();
	if (!cleaned) return "apps/web";
	const absRepo = path.resolve(repoRoot);
	const resolved = path.isAbsolute(cleaned) ? path.resolve(cleaned) : path.resolve(absRepo, cleaned);
	const rel = path.relative(absRepo, resolved).replace(/\\/g, "/");
	if (!rel.startsWith("..") && !path.isAbsolute(rel)) return rel;
	const norm = cleaned.replace(/\\/g, "/");
	const idx = norm.indexOf("apps/web/");
	return idx >= 0 ? norm.slice(idx) : norm;
}

function inferFailureLine(assertion, rawMessage, relFile) {
	if (Number.isInteger(assertion?.location?.line) && assertion.location.line > 0) {
		return assertion.location.line;
	}
	const candidates = [relFile, relFile.replace(/^apps\/web\//, ""), path.basename(relFile)].filter(Boolean);
	for (const needle of candidates) {
		const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
		const m = new RegExp(`${escaped}:(\\d+)(?::\\d+)?`).exec(rawMessage);
		if (m) return Number.parseInt(m[1], 10);
	}
	return null;
}

function compactAssertionMessage(rawMessage) {
	const plain = stripVTControlCharacters(String(rawMessage ?? "")).trim();
	if (!plain) return "Test failed without assertion message.";
	const lines = plain
		.split(/\r?\n/)
		.map((ln) => ln.trimEnd())
		.filter((ln) => ln.trim().length > 0);
	return truncateCodepoints(lines.slice(0, 6).join("\n"), 480);
}

/**
 * Emit actionable failure diagnostics (test file, line, full test name, assertion excerpt,
 * and local repro command) to ``$GITHUB_STEP_SUMMARY`` and GitHub Actions ``::error::`` annotations.
 */
export function summarizeShardFailures({
	resultsFile,
	index,
	count,
	runAttempt = process.env.GITHUB_RUN_ATTEMPT || "1",
	summaryPath = process.env.GITHUB_STEP_SUMMARY || "",
	repoRoot = path.resolve(import.meta.dirname, "../../.."),
}) {
	const idx = parseIntArg(index, "--index");
	const total = parseIntArg(count, "--count");
	const attempt = parsePositiveIntArg(runAttempt, "--run-attempt");
	const title = `web-shards (${idx}/${total}, attempt ${attempt})`;
	const failures = [];

	if (!resultsFile || !existsSync(resultsFile) || lstatSync(resultsFile).isSymbolicLink()) {
		const fallbackMsg = `Vitest shard ${idx}/${total} exited before producing JSON results (${resultsFile || "unset"}); inspect terminal log above.`;
		const markdown = `### Web Coverage Shard ${idx}/${total} Failure Summary (attempt ${attempt})\n\n- **Status:** Failed before JSON report generation\n- **Detail:** ${fallbackMsg}\n`;
		const annotations = [`::error title=${escapeGhaProperty(title)}::${escapeGhaData(fallbackMsg)}`];
		if (summaryPath) {
			mkdirSync(path.dirname(summaryPath), { recursive: true });
			appendFileSync(summaryPath, `${markdown}\n`, "utf8");
		}
		return { failures, markdown, annotations };
	}

	let doc;
	try {
		doc = JSON.parse(readFileSync(resultsFile, "utf8"));
	} catch (err) {
		const parseMsg = `Malformed Vitest JSON results (${resultsFile}): ${err.message}`;
		const markdown = `### Web Coverage Shard ${idx}/${total} Failure Summary (attempt ${attempt})\n\n- **Status:** ${parseMsg}\n`;
		const annotations = [`::error title=${escapeGhaProperty(title)}::${escapeGhaData(parseMsg)}`];
		if (summaryPath) {
			mkdirSync(path.dirname(summaryPath), { recursive: true });
			appendFileSync(summaryPath, `${markdown}\n`, "utf8");
		}
		return { failures, markdown, annotations };
	}

	for (const suite of Array.isArray(doc?.testResults) ? doc.testResults : []) {
		const relFile = normalizeRepoPath(suite?.name, repoRoot);
		const assertions = Array.isArray(suite?.assertionResults) ? suite.assertionResults : [];
		const failedAssertions = assertions.filter((a) => a && a.status === "failed");
		for (const a of failedAssertions) {
			const testName =
				(typeof a.fullName === "string" && a.fullName.trim()) ||
				[...(Array.isArray(a.ancestorTitles) ? a.ancestorTitles : []), a.title].filter(Boolean).join(" > ") ||
				"(unnamed test)";
			const rawMsg = Array.isArray(a.failureMessages) ? a.failureMessages.join("\n") : String(a.failureMessages ?? "");
			const line = inferFailureLine(a, stripVTControlCharacters(rawMsg), relFile);
			failures.push({
				file: relFile,
				line,
				testName,
				message: compactAssertionMessage(rawMsg),
			});
		}
		if (suite?.status === "failed" && failedAssertions.length === 0) {
			const rawSuiteMsg = String(suite?.message ?? "Suite failed during import or setup.");
			const line = inferFailureLine(null, stripVTControlCharacters(rawSuiteMsg), relFile);
			failures.push({
				file: relFile,
				line,
				testName: "(suite setup / collection)",
				message: compactAssertionMessage(rawSuiteMsg),
			});
		}
	}

	const uniqueWebFiles = [...new Set(failures.map((f) => f.file.replace(/^apps\/web\//, "")))];
	const reproCmd =
		uniqueWebFiles.length > 0
			? `pnpm --dir apps/web exec vitest run ${uniqueWebFiles.slice(0, 6).join(" ")}`
			: `pnpm --dir apps/web run test:coverage:shard --shard=${idx}/${total}`;

	const mdLines = [
		`### Web Coverage Shard ${idx}/${total} Failure Summary (attempt ${attempt})`,
		"",
		`- **Failed test cases:** ${failures.length}`,
		`- **Local repro:** \`${reproCmd}\``,
		"",
	];
	const annotations = [];
	for (const item of failures.slice(0, 20)) {
		const loc = item.line ? `${item.file}:${item.line}` : item.file;
		mdLines.push(`- **\`${loc}\`** — ${item.testName}`);
		mdLines.push("  ```text");
		for (const ln of item.message.split("\n")) {
			mdLines.push(`  ${ln}`);
		}
		mdLines.push("  ```");
		const props = [`file=${escapeGhaProperty(item.file)}`];
		if (item.line) props.push(`line=${item.line}`);
		props.push(`title=${escapeGhaProperty(title)}`);
		const oneLineMsg = truncateCodepoints(`${item.testName} — ${item.message.replace(/\s+/g, " ")}`, 360);
		annotations.push(`::error ${props.join(",")}::${escapeGhaData(oneLineMsg)}`);
	}
	if (failures.length === 0) {
		const msg = `Vitest shard ${idx}/${total} exited non-zero without failed test entries in ${resultsFile}; inspect terminal output.`;
		mdLines.push(`- ${msg}`);
		annotations.push(`::error title=${escapeGhaProperty(title)}::${escapeGhaData(msg)}`);
	}
	const markdown = `${mdLines.join("\n")}\n`;
	if (summaryPath) {
		mkdirSync(path.dirname(summaryPath), { recursive: true });
		appendFileSync(summaryPath, `${markdown}\n`, "utf8");
	}
	return { failures, markdown, annotations };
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
		if (mode === "summarize-failures") {
			const res = summarizeShardFailures({
				resultsFile: flags["results-file"],
				index: flags.index,
				count: flags.count,
				runAttempt: flags["run-attempt"] ?? process.env.GITHUB_RUN_ATTEMPT ?? "1",
				summaryPath: flags["summary-path"] ?? process.env.GITHUB_STEP_SUMMARY ?? "",
				repoRoot: flags["repo-root"] ?? path.resolve(defaultWebRoot, "../.."),
			});
			for (const line of res.annotations) {
				process.stdout.write(`${line}\n`);
			}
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
		throw new Error(
			`unknown mode '${mode ?? ""}' (expected record | verify-shards | summarize-failures | verify-coverage)`,
		);
	} catch (err) {
		process.stderr.write(`verify-web-shards failed: ${err.message}\n`);
		process.exit(1);
	}
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	runCli();
}
