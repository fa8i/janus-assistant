#!/usr/bin/env node
"use strict";
// Janus npm launcher.
//
// Janus is a Python application. This thin Node shim makes `npm install -g`
// work: on first run it provisions an isolated Python virtualenv, installs the
// bundled Python package into it, and then delegates to the real `janus` CLI.
// Subsequent runs exec the installed CLI directly. The shim never relies on a
// `janus` on PATH (it execs an absolute venv path), so it cannot recurse.

const { spawnSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

const HOME = os.homedir();
const DATA_HOME = process.env.XDG_DATA_HOME || path.join(HOME, ".local", "share");
const APP_DIR = path.join(DATA_HOME, "janus", "app");
const VENV = path.join(APP_DIR, "venv");
const VENV_BIN = path.join(VENV, "bin"); // POSIX (Linux/macOS)
const JANUS_BIN = path.join(VENV_BIN, "janus");
const VENV_PY = path.join(VENV_BIN, "python");
const PKG_ROOT = path.join(__dirname, ".."); // repo root, holds pyproject.toml

function run(cmd, args) {
  return spawnSync(cmd, args, { stdio: "inherit" });
}

function findPython() {
  for (const candidate of ["python3", "python"]) {
    const probe = spawnSync(candidate, [
      "-c",
      "import sys; sys.exit(0 if sys.version_info[:2] >= (3, 12) else 1)",
    ]);
    if (probe.status === 0) return candidate;
  }
  return null;
}

function bootstrap() {
  const py = findPython();
  if (!py) {
    console.error("Janus needs Python 3.12+ available as python3. Install it and retry.");
    process.exit(1);
  }
  console.error("Janus: first run — provisioning an isolated Python environment (one time)...");
  if (run(py, ["-m", "venv", VENV]).status !== 0) {
    console.error("Janus: could not create the virtualenv.");
    process.exit(1);
  }
  run(VENV_PY, ["-m", "pip", "install", "-q", "--upgrade", "pip"]);
  const install = run(VENV_PY, ["-m", "pip", "install", "-q", `${PKG_ROOT}[telegram]`]);
  if (install.status !== 0) {
    console.error("Janus: Python package installation failed.");
    process.exit(install.status || 1);
  }
}

if (process.platform === "win32") {
  console.error("Janus targets Linux/macOS. Windows is not supported by this launcher.");
  process.exit(1);
}

if (!fs.existsSync(JANUS_BIN)) {
  bootstrap();
}

const result = spawnSync(JANUS_BIN, process.argv.slice(2), { stdio: "inherit" });
process.exit(result.status === null ? 1 : result.status);
