"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");

const CACHE_ENV_KEYS = [
  "ACTIONS_CACHE_URL",
  "ACTIONS_RESULTS_URL",
  "ACTIONS_CACHE_SERVICE_V2",
  "ACTIONS_RUNTIME_TOKEN",
];

const envFile = process.env.GITHUB_ENV;
if (!envFile) {
  throw new Error("GITHUB_ENV is required to expose GHA cache runtime variables");
}

for (const key of CACHE_ENV_KEYS) {
  const value = process.env[key];
  if (!value) {
    continue;
  }
  if (key === "ACTIONS_RUNTIME_TOKEN") {
    process.stdout.write(`::add-mask::${value}\n`);
  }
  const delimiter = `ghadelimiter_${crypto.randomBytes(16).toString("hex")}`;
  fs.appendFileSync(envFile, `${key}<<${delimiter}\n${value}\n${delimiter}\n`, "utf8");
}
