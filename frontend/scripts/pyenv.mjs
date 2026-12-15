// 构建脚本用的 Python：FJ_PY > 项目 .venv > python3
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
export const root = fileURLToPath(new URL("../../", import.meta.url));
export function python() {
  if (process.env.FJ_PY) return process.env.FJ_PY;
  for (const p of [".venv/bin/python", ".venv/Scripts/python.exe"]) if (existsSync(root + p)) return root + p;
  return process.platform === "win32" ? "python" : "python3";
}
