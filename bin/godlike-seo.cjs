#!/usr/bin/env node
"use strict";
const { spawnSync } = require("node:child_process");
const { join } = require("node:path");

const candidates = process.env.GODLIKE_PYTHON
  ? [[process.env.GODLIKE_PYTHON]]
  : process.platform === "win32" ? [["python"], ["py", "-3"]] : [["python3"], ["python"]];
for (const [python, ...prefix] of candidates) {
  const result = spawnSync(python, [...prefix, "-E", "-X", "utf8",
    join(__dirname, "launch.py"), ...process.argv.slice(2)], { stdio: "inherit", shell: false });
  if (!result.error) process.exit(result.status ?? 1);
}
console.error("Python 3.9+ is required. Set GODLIKE_PYTHON to your Python executable.");
process.exit(1);
