/** 测试专用：插件启动会扫描整个暂存区；不能让测试读、清理或唤醒现场轮次。
 * 每个 node 测试进程单独拥有内存收件箱；只有明确的三份只读契约来自磁盘。 */
import fs from 'node:fs';
import {AsyncLocalStorage} from 'node:async_hooks';
import test from 'node:test';
import fsp from 'node:fs/promises';
import {syncBuiltinESMExports} from 'node:module';
import {basename, dirname, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';

const spool = resolve(fileURLToPath(new URL('../temp/', import.meta.url)));
const context = new AsyncLocalStorage();
const fallback = {files: new Map()};
const inbox = () => (context.getStore() ?? fallback).files;
// 上一个用例的重连计时器也必须留在原用例，不能往下一个用例的收件箱写入。
export default function isolatedTest(...args) {
  const body = args.pop();
  return test(...args, (...params) => context.run({files: new Map()}, () => body(...params)));
}
// 还原桩后仍有后台计时器时禁止向真实服务发请求。
const offline = async () => { throw new Error('测试未提供请求桩，不连接现场服务'); };
Object.defineProperty(globalThis, 'fetch', {
  configurable: true,
  get: () => (context.getStore() ?? fallback).fetch ?? offline,
  set: mock => { (context.getStore() ?? fallback).fetch = mock; }
});
const contracts = new Set(['drama-supervision-contract.json', 'drama-cross-entry-contract.json',
  'drama-continuous-entry-contract.json']);
const original = {readFile: fsp.readFile, readdir: fsp.readdir, readdirSync: fs.readdirSync};
const asPath = path => resolve(path instanceof URL ? fileURLToPath(path) : path);
const isFile = path => dirname(asPath(path)) === spool;
const filename = path => {
  if (!isFile(path)) throw new Error('测试拒绝在暂存区之外写入');
  return basename(asPath(path));
};
const missing = code => Object.assign(new Error(code), {code});
const get = name => {
  if (!inbox().has(name)) throw missing('ENOENT');
  return inbox().get(name);
};
fs.readdirSync = (path, ...args) => asPath(path) === spool
  ? [...inbox().keys()] : original.readdirSync(path, ...args);
fsp.readdir = async (path, ...args) => asPath(path) === spool
  ? [...inbox().keys()] : original.readdir(path, ...args);
fsp.readFile = async (path, options) => {
  if (!isFile(path) || contracts.has(filename(path))) return original.readFile(path, options);
  const result = get(filename(path));
  const encoding = typeof options === 'string' ? options : options?.encoding;
  return encoding ? result.toString(encoding) : Buffer.from(result);
};
fsp.writeFile = async (path, value, options) => {
  const name = filename(path);
  if (options?.flag === 'wx' && inbox().has(name)) throw missing('EEXIST');
  inbox().set(name, Buffer.from(value));
};
fsp.appendFile = async (path, value) => {
  const name = filename(path);
  inbox().set(name, Buffer.concat([inbox().get(name) ?? Buffer.alloc(0), Buffer.from(value)]));
};
fsp.open = async (path, flags) => {
  if (flags !== 'wx') throw new Error('不支持的测试打开方式：' + flags);
  await fsp.writeFile(path, '', {flag: flags});
  return {writeFile: value => fsp.writeFile(path, value), async sync() {}, async close() {}};
};
fsp.rename = async (from, to) => {
  const key = filename(from);
  inbox().set(filename(to), get(key));
  if (key !== filename(to)) inbox().delete(key);
};
fsp.unlink = async path => {
  if (!inbox().delete(filename(path))) throw missing('ENOENT');
};
syncBuiltinESMExports();
