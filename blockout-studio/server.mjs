// HTTP 服务：静态页面 + 场景/摆位读写 + 无头出图。
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  ensureDirs, readDoc, writeDoc, listDocs, applyOps, mergeSceneLayout, shotsDir, assertId,
  undoDoc, listHistory,
} from './lib/store.mjs';
import { listModels, loadModel } from './lib/models.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.join(__dirname, 'public');
const SHARED_DIR = path.join(__dirname, 'shared');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
};

async function readBody(req, limit = 8 * 1024 * 1024) {
  const chunks = [];
  let size = 0;
  for await (const c of req) {
    size += c.length;
    if (size > limit) throw new Error('请求体过大');
    chunks.push(c);
  }
  if (!chunks.length) return {};
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function json(res, code, data) {
  const body = JSON.stringify(data);
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'content-length': Buffer.byteLength(body) });
  res.end(body);
}

async function serveStatic(res, baseDir, relPath) {
  const full = path.join(baseDir, relPath);
  if (!full.startsWith(baseDir)) { res.writeHead(403).end('forbidden'); return; }
  try {
    const data = await fs.readFile(full);
    res.writeHead(200, { 'content-type': MIME[path.extname(full)] || 'application/octet-stream' });
    res.end(data);
  } catch {
    res.writeHead(404).end('not found');
  }
}

export async function createApp() {
  await ensureDirs();
  const { seedIfEmpty } = await import('./lib/seed.mjs');
  await seedIfEmpty();

  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    const p = url.pathname;

    try {
      if (p === '/' || p === '/index.html') return await serveStatic(res, PUBLIC_DIR, 'index.html');
      if (p === '/app.js' || p === '/style.css') return await serveStatic(res, PUBLIC_DIR, p.slice(1));
      if (p.startsWith('/vendor/')) return await serveStatic(res, PUBLIC_DIR, p.slice(1));
      if (p.startsWith('/shared/')) return await serveStatic(res, SHARED_DIR, p.slice('/shared/'.length));

      if (p === '/api/health') return json(res, 200, { ok: true });

      if (p === '/favicon.ico') {
        res.writeHead(204).end();
        return;
      }

      if (p === '/api/scenes' && req.method === 'GET') return json(res, 200, await listDocs('scene'));
      if (p === '/api/layouts' && req.method === 'GET') return json(res, 200, await listDocs('layout'));

      const mScene = p.match(/^\/api\/scenes\/([^/]+)$/);
      if (mScene) {
        const id = assertId(decodeURIComponent(mScene[1]));
        if (req.method === 'GET') {
          const doc = await readDoc('scene', id);
          if (!doc) return json(res, 404, { error: `找不到场景 ${id}` });
          return json(res, 200, doc);
        }
        if (req.method === 'PUT') {
          const body = await readBody(req);
          body.id = id;
          await writeDoc('scene', id, body);
          return json(res, 200, { ok: true, id });
        }
      }

      const mLayout = p.match(/^\/api\/layouts\/([^/]+)$/);
      if (mLayout) {
        const id = assertId(decodeURIComponent(mLayout[1]));
        if (req.method === 'GET') {
          const doc = await readDoc('layout', id);
          if (!doc) return json(res, 404, { error: `找不到摆位 ${id}` });
          return json(res, 200, doc);
        }
        if (req.method === 'PUT') {
          const body = await readBody(req);
          body.id = id;
          await writeDoc('layout', id, body);
          return json(res, 200, { ok: true, id });
        }
      }

      if (p === '/api/merged' && req.method === 'GET') {
        const sceneId = url.searchParams.get('scene');
        const layoutId = url.searchParams.get('layout');
        const scene = sceneId ? await readDoc('scene', assertId(sceneId)) : null;
        const layout = layoutId ? await readDoc('layout', assertId(layoutId)) : null;
        if (!scene) return json(res, 404, { error: `找不到场景 ${sceneId}` });
        return json(res, 200, mergeSceneLayout(scene, layout));
      }

      if (p === '/api/ops' && req.method === 'POST') {
        const body = await readBody(req);
        const { doc, results } = await applyOps(body.target || 'layout', assertId(body.id), body.ops || [], {
          createIfMissing: Boolean(body.createIfMissing),
        });
        return json(res, 200, { ok: true, results, doc });
      }

      if (p === '/api/models' && req.method === 'GET') {
        return json(res, 200, { models: listModels() });
      }

      if (p.startsWith('/api/models/') && req.method === 'GET') {
        const id = assertId(p.slice('/api/models/'.length));
        const doc = loadModel(id);
        if (!doc) return json(res, 404, { error: `没有模型 ${id}` });
        if (url.searchParams.get('geometry') === '1') return json(res, 200, doc);
        const { positions, ...meta } = doc;
        return json(res, 200, { ...meta, hasGeometry: true });
      }

      if (p === '/api/history' && req.method === 'GET') {
        const target = url.searchParams.get('target') || 'layout';
        const id = assertId(url.searchParams.get('id'));
        return json(res, 200, { items: await listHistory(target, id) });
      }

      if (p === '/api/undo' && req.method === 'POST') {
        const body = await readBody(req);
        const res2 = await undoDoc(body.target || 'layout', assertId(body.id));
        if (!res2.ok) return json(res, 409, { error: res2.reason });
        return json(res, 200, res2);
      }

      if (p === '/api/render' && req.method === 'POST') {
        const body = await readBody(req);
        const { renderCameras } = await import('./lib/renderer.mjs');
        let merged;
        if (body.merged) {
          merged = body.merged;
        } else {
          const scene = await readDoc('scene', assertId(body.sceneId));
          const layout = body.layoutId ? await readDoc('layout', assertId(body.layoutId)) : null;
          if (!scene) return json(res, 404, { error: `找不到场景 ${body.sceneId}` });
          merged = mergeSceneLayout(scene, layout);
        }
        const r = await renderCameras({
          merged,
          cameras: body.cameras?.length ? body.cameras : merged.cameras,
          width: body.width || 1280,
          height: body.height || 720,
          outDir: body.inline ? null : shotsDir(),
        });
        const shots = r.shots.map((s) => (body.inline ? { ...s, dataUrl: `data:image/png;base64,${Buffer.from(s.png).toString('base64')}`, png: undefined } : s));
        // 彩色标注图：按分类或按元素上色，颜色取场景 palette
        if (body.labelColors === 'category' || body.labelColors === 'object') {
          const { renderLabelColors } = await import('./lib/renderer.mjs');
          for (const shot of shots) {
            const cam = shot.camera;
            const lm = await renderLabelColors({
              merged,
              camera: cam,
              width: shot.camera.width,
              height: shot.camera.height,
              outDir: body.inline ? null : shotsDir(),
              mode: body.labelColors,
              palette: merged.palette || null,
            });
            shot.labelColors = {
              legend: lm.legend,
              ...(body.inline
                ? { dataUrl: `data:image/png;base64,${Buffer.from(lm.png).toString('base64')}` }
                : { path: lm.path }),
            };
          }
        }
        return json(res, 200, { ok: true, shots });
      }

      res.writeHead(404).end('not found');
    } catch (err) {
      json(res, 500, { error: String(err.message || err) });
    }
  });

  return server;
}

export async function startServer(port = Number(process.env.PORT || 4310), host = '127.0.0.1') {
  const server = await createApp();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, host, resolve);
  });
  const actual = server.address().port;
  return { server, port: actual, url: `http://${host}:${actual}` };
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  const { url } = await startServer();
  console.log(`白模工作台已启动：${url}`);
}
