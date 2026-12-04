/* 让 node 能加载 web/static/js 下的浏览器模块。
 *
 * Node 按最近的 package.json 决定 .js 是 ESM 还是 CJS，而前端目录里没有那个
 * 文件——也不该有，它是给浏览器用的。所以这里把模块复制到临时目录、补一个
 * package.json，再从那里 import。测试因此不依赖 Node 版本的语法自动探测。
 *
 * 复制一次、所有测试共用（stage() 带缓存）。
 */

import { mkdtemp, mkdir, readdir, rm, writeFile, copyFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { tmpdir } from "node:os";

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, "..", "..", "web", "static", "js");

let staged = null;

export async function stage() {
  if (staged) return staged;
  const root = await mkdtemp(join(tmpdir(), "spider-js-test-"));
  const dir = join(root, "js");
  await mkdir(dir);
  await writeFile(join(root, "package.json"), '{"type":"module"}', "utf8");
  for (const name of await readdir(SRC)) {
    if (/\.(js|json)$/.test(name)) await copyFile(join(SRC, name), join(dir, name));
  }

  const cache = new Map();
  staged = {
    root,
    /** 加载一个模块，同一个文件只加载一次。 */
    async load(name) {
      if (!cache.has(name)) cache.set(name, await import(pathToFileURL(join(dir, name)).href));
      return cache.get(name);
    },
  };
  return staged;
}

process.on("exit", () => {
  // 退出时同步清理；异步清理在 exit 上不做。
  if (staged) rm(staged.root, { recursive: true, force: true }).catch(() => {});
});
