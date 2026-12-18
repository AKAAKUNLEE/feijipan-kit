#!/usr/bin/env node
/**
 * feijipan-kit 的 npx 薄封装：本文件不含业务逻辑，只负责找到真正的实现。
 *
 * 查找顺序：
 *   1. 环境变量 FEIJIPAN_EXE 指向的可执行文件
 *   2. PATH 里的 feijipan（跳过 npm 自己生成的 shim，避免自我递归）
 *   3. python -m feijipan_kit（需要本机已 pip install feijipan-kit）
 *
 * 退出码原样透传，stdout/stderr 直接继承，所以管道、重定向、--json 都不受影响。
 */
"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const args = process.argv.slice(2);

function sameFile(a, b) {
  try {
    return fs.realpathSync(a).toLowerCase() === fs.realpathSync(b).toLowerCase();
  } catch {
    return false;
  }
}

function isExecutableFile(candidate) {
  try {
    return fs.statSync(candidate).isFile();
  } catch {
    return false;
  }
}

function findOnPath() {
  const dirs = (process.env.PATH || "").split(path.delimiter).filter(Boolean);
  const exts =
    process.platform === "win32"
      ? (process.env.PATHEXT || ".EXE;.CMD;.BAT").split(";").filter(Boolean)
      : [""];

  for (const dir of dirs) {
    // npm 生成的 shim 就在 node_modules/.bin 里，用它等于再跑一遍自己
    if (/node_modules[\\/]\.bin$/i.test(dir)) continue;
    for (const ext of exts) {
      const candidate = path.join(dir, `feijipan${ext}`);
      if (!isExecutableFile(candidate)) continue;
      if (sameFile(candidate, __filename)) continue;
      return candidate;
    }
  }
  return "";
}

function pythonCandidates() {
  const list = [];
  if (process.env.FEIJIPAN_PYTHON) list.push(process.env.FEIJIPAN_PYTHON);
  if (process.platform === "win32") {
    list.push("python", "py");
  } else {
    list.push("python3", "python");
  }
  return list;
}

function run(command, commandArgs) {
  return spawnSync(command, commandArgs, { stdio: "inherit", env: process.env });
}

function main() {
  const exe = (process.env.FEIJIPAN_EXE || "").trim();
  if (exe && isExecutableFile(exe)) {
    return run(exe, args);
  }

  const onPath = findOnPath();
  if (onPath) {
    return run(onPath, args);
  }

  let last = null;
  for (const python of pythonCandidates()) {
    const result = run(python, ["-m", "feijipan_kit", ...args]);
    if (result.error && result.error.code === "ENOENT") {
      last = result;
      continue;
    }
    return result;
  }

  process.stderr.write(
    "找不到 feijipan 实现：\n" +
      "  1) 设置 FEIJIPAN_EXE 指向单文件可执行版；或\n" +
      "  2) 把 feijipan 放进 PATH；或\n" +
      "  3) pip install feijipan-kit（需要本机 Python ≥ 3.10）。\n" +
      `详情：${last && last.error ? last.error.message : "无可用 Python"}\n`
  );
  return { status: 127 };
}

const result = main();
if (result.error && result.error.code !== "ENOENT") {
  process.stderr.write(`启动失败：${result.error.message}\n`);
  process.exit(1);
}
if (result.signal) {
  process.kill(process.pid, result.signal);
}
process.exit(typeof result.status === "number" ? result.status : 1);
