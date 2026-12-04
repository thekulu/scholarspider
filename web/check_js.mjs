/* 前端模块图检查。
 *
 * 浏览器不会告诉你「你 import 了一个不存在的名字」——它只会在跑到那一行时报
 * 错，或者更糟：在你根本没测到的那条分支上报错。同理，一个循环导入会让某个
 * 模块的绑定在初始化时是 undefined，而报错位置和真正的原因隔着好几层。
 *
 * 所以这个脚本把 web/static/js 当作一个真正的模块图来加载：
 *
 *   1. 每个模块都真的 import 一次（不是读文本猜——是让 node 去加载）
 *   2. 每个相对说明符都指向一个存在的文件
 *   3. 每个具名 import 都真的在那个模块的导出里
 *   4. 没有循环依赖
 *
 * main.js 是入口：它在顶层调用 boot()，需要 document。所以只做解析与图检查，
 * 不 import（这一点在下面显式写着，而不是被静默跳过）。
 *
 * 用法：node web/check_js.mjs
 */

import { mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { tmpdir } from "node:os";
import { copyFile, mkdir } from "node:fs/promises";

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, "static", "js");
/** 入口在顶层调用 boot() 并碰 document，所以它只参与解析与图检查。 */
const ENTRY = "main.js";

const problems = [];

/* ── 读取源码 ───────────────────────────────────────────────────────── */

async function sourceFiles() {
  const names = (await readdir(SRC)).filter((name) => name.endsWith(".js"));
  const map = new Map();
  for (const name of names.sort()) map.set(name, await readFile(join(SRC, name), "utf8"));
  return map;
}

/* import 语句可能跨行，所以用 [\s\S]。 */
const IMPORT_RE = /import\s+(?:([\s\S]*?)\s+from\s+)?["']([^"']+)["']/g;

function parseImports(source) {
  const found = [];
  for (const match of source.matchAll(IMPORT_RE)) {
    const [, clause = "", specifier] = match;
    const names = [];
    if (clause.includes("{")) {
      const braces = clause.slice(clause.indexOf("{") + 1, clause.lastIndexOf("}"));
      for (const piece of braces.split(",")) {
        const name = piece.trim().split(/\s+as\s+/)[0].trim();
        if (name) names.push(name);
      }
    }
    found.push({ specifier, names, namespace: /\*\s+as\s+/.test(clause) });
  }
  return found;
}

/* ── 1/2/3：让 node 真的加载每个模块 ────────────────────────────────── */

/**
 * Node 按最近的 package.json 决定 .js 是 ESM 还是 CJS。源码目录里没有那个文件，
 * 所以复制到临时目录并补一个——这样交付的目录里不会多出一个只服务于检查的文件。
 */
async function stagingCopy() {
  const root = await mkdtemp(join(tmpdir(), "spider-js-"));
  const dir = join(root, "js");
  await mkdir(dir);
  await writeFile(join(root, "package.json"), '{"type":"module"}', "utf8");
  for (const name of await readdir(SRC)) {
    if (/\.(js|json)$/.test(name)) await copyFile(join(SRC, name), join(dir, name));
  }
  return { root, dir };
}

async function checkModules(namespaces) {
  const staging = await stagingCopy();
  try {
    for (const name of namespaces.keys()) {
      if (name === ENTRY) continue;
      const url = pathToFileURL(join(staging.dir, name)).href;
      try {
        namespaces.set(name, await import(url));
      } catch (error) {
        problems.push(`加载失败 ${name}：${error.message}`);
      }
    }
  } finally {
    await rm(staging.root, { recursive: true, force: true });
  }
}

/* ── 4：循环依赖 ────────────────────────────────────────────────────── */

function findCycle(graph) {
  const WHITE = 0;
  const GREY = 1;
  const BLACK = 2;
  const colour = new Map([...graph.keys()].map((key) => [key, WHITE]));
  const stack = [];

  const walk = (node) => {
    colour.set(node, GREY);
    stack.push(node);
    for (const next of graph.get(node) ?? []) {
      if (!graph.has(next)) continue;
      if (colour.get(next) === GREY) {
        return [...stack.slice(stack.indexOf(next)), next];
      }
      if (colour.get(next) === WHITE) {
        const found = walk(next);
        if (found) return found;
      }
    }
    stack.pop();
    colour.set(node, BLACK);
    return null;
  };

  for (const node of graph.keys()) {
    if (colour.get(node) !== WHITE) continue;
    const found = walk(node);
    if (found) return found;
  }
  return null;
}

/* ── 主流程 ─────────────────────────────────────────────────────────── */

async function main() {
  if (!existsSync(SRC)) {
    console.error(`找不到前端目录：${SRC}`);
    return 2;
  }

  const sources = await sourceFiles();
  if (!sources.size) {
    console.error("前端目录里没有 .js 文件");
    return 2;
  }

  // 解析 + 解析说明符
  const graph = new Map();
  for (const [name, source] of sources) {
    const edges = [];
    for (const { specifier, names, namespace } of parseImports(source)) {
      if (!specifier.startsWith(".")) {
        problems.push(`${name} 导入了 ${specifier}：前端只用相对路径，没有打包器`);
        continue;
      }
      const target = resolve(dirname(join(SRC, name)), specifier);
      const inside = target.startsWith(resolve(SRC) + sep);
      if (!inside) {
        problems.push(`${name} 的 ${specifier} 指到了 static/js 之外`);
        continue;
      }
      if (!existsSync(target)) {
        problems.push(`${name} 导入了不存在的文件：${specifier}`);
        continue;
      }
      edges.push(relative(SRC, target).split(sep).join("/"));
      if (namespace || names.length) graph.set(name, [...(graph.get(name) ?? []), ...edges.slice(-1)]);
      else graph.set(name, [...(graph.get(name) ?? []), ...edges.slice(-1)]);
    }
    if (!graph.has(name)) graph.set(name, []);
  }

  // 真的加载
  const namespaces = new Map([...sources.keys()].map((name) => [name, null]));
  await checkModules(namespaces);

  // 具名 import 是否存在
  for (const [name, source] of sources) {
    for (const { specifier, names } of parseImports(source)) {
      if (!specifier.startsWith(".") || !names.length) continue;
      const targetName = relative(SRC, resolve(dirname(join(SRC, name)), specifier))
        .split(sep).join("/");
      const namespace = namespaces.get(targetName);
      if (!namespace) continue;   // 加载失败已经报过了
      for (const imported of names) {
        if (!Object.hasOwn(namespace, imported)) {
          problems.push(`${name} 从 ${specifier} 导入了 ${imported}，但它没有导出这个名字`);
        }
      }
    }
  }

  const cycle = findCycle(graph);
  if (cycle) problems.push(`存在循环依赖：${cycle.join(" → ")}`);

  const unreachable = [...sources.keys()].filter((name) => {
    if (name === ENTRY) return false;
    return ![...graph.values()].some((edges) => edges.includes(name));
  });
  if (unreachable.length) problems.push(`没有被任何模块引用：${unreachable.join("、")}`);

  const edges = [...graph.values()].reduce((sum, list) => sum + list.length, 0);
  console.log(`检查了 ${sources.size} 个模块、${edges} 条 import 边；入口 ${ENTRY}`);
  if (problems.length) {
    for (const problem of problems) console.error(`  ✗ ${problem}`);
    return 1;
  }
  console.log("  模块图 OK：说明符都解析得到、具名导入都存在、没有循环依赖");
  return 0;
}

process.exitCode = await main();
