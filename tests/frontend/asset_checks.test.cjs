// 编译实际Vue组件并服务端渲染，验证成功、失败、等待和模拟跳过不会混淆。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const req = createRequire(path.resolve('frontend-admin/package.json'));
const compiler = req('@vue/compiler-sfc');
const ts = req('typescript');
const { createSSRApp } = req('vue');
const { renderToString } = req('@vue/server-renderer');
const file = path.resolve('frontend-admin/src/AssetChecks.vue');
const { descriptor } = compiler.parse(fs.readFileSync(file, 'utf8'));
const source = compiler.compileScript(descriptor, { id:'AssetChecks', inlineTemplate:true }).content;
const code = ts.transpileModule(source, { compilerOptions:{ module:ts.ModuleKind.CommonJS, target:ts.ScriptTarget.ES2022 } }).outputText;
const mod = { exports:{} };
vm.runInNewContext(code, { module:mod, exports:mod.exports, require:req });
const render = asset => renderToString(createSSRApp(mod.exports.default, { asset }));
const line = (html, label) => html.split('</li>').find(s => s.includes(`<strong>${label}</strong>`));
const ready = { object:{}, proxy:{}, duration:1, frame_count:25, fps:25, start:'A', end:'A', head:{}, tail:{},
  confirmed:true, status:'available', media_state:'ready', allow_speech:true, lip_cache_state:'ready',
  color_version:{}, color_analysis:{ state:'applied' } };

test('策划生成参考通过与人工确认明确区分', async () => {
  const html = await render({ ...ready, endpoint_source:'planning_generation' });
  assert.match(line(html, '首尾帧检查与确认'), /按生成参考通过（未做视觉检测）/);
  assert.doesNotMatch(line(html, '首尾帧检查与确认'), /已人工确认/);
});

test('八项状态常驻紧凑显示，首尾人工确认独立于可用状态', async () => {
  const html = await render(ready);
  assert.equal((html.match(/class="done"/g) || []).length, 8);
  assert.equal((html.match(/tabindex="0"/g)||[]).length,8);
  assert.match(html,/role="tooltip"/);
  const unconfirmed = await render({ ...ready, confirmed:false, endpoint_recognition:{} });
  assert.match(line(unconfirmed, '可用性检查'), /class="done"/);
  assert.match(line(unconfirmed, '首尾帧检查与确认'), /class="(?:pending|failed)".*待人工确认/);
});

test('等待和失败保持灰红色，错误原因与旧成功版本仍可见', async () => {
  const html = await render({ ...ready, media_state:'queued', lip_cache_state:'failed', lip_cache_error:'缓存服务失败',
    color_analysis:{ state:'failed' }, confirmed:false, status:'unavailable' });
  assert.match(line(html, '视频转码'), /class="(?:pending|failed)".*等待处理/);
  assert.match(line(html, '口型缓存'), /class="(?:pending|failed)".*失败.*缓存服务失败/);
  assert.match(line(html, '白平衡'), /class="(?:pending|failed)".*失败.*保留旧成功版本/);
});

test('模拟跳过和静音无需缓存不冒充真实缓存完成', async () => {
  const simulated = await render({ ...ready, simulation:true, lip_cache_state:'skipped' });
  assert.match(line(simulated, '口型缓存'), /class="(?:pending|failed)".*模拟模式已跳过/);
  const silent = await render({ ...ready, allow_speech:false, lip_cache_state:'skipped' });
  assert.match(line(silent, '口型缓存'), /class="(?:pending|failed)".*无需（仅静音）/);
});

test('缺少旧状态或新白平衡尚在构建时保持未完成', async () => {
  const missing = await render({});
  assert.equal((missing.match(/class="done"/g) || []).length, 0);
  const pending = await render({ ...ready, color_pending:true, color_analysis:{ state:'queued' } });
  assert.match(line(pending, '白平衡'), /class="(?:pending|failed)".*等待分析/);
});


test('口型失败不会把已完成的转码及白平衡分析标成失败', async () => {
  const html = await render({ ...ready, proxy:null, media_state:'failed', color_version:null,
    color_analysis:{state:'matched'}, lip_cache_state:'failed', media_failure_stage:'lip_cache',
    media_steps:{transcode:{state:'ready',published:false},white_balance:{state:'ready',verified:true},lip_cache:{state:'failed'}} });
  assert.match(line(html,'视频转码'),/class="done".*已完成，本次未发布/);
  assert.match(line(html,'白平衡'),/class="(?:pending|failed)".*分析\/复检已完成/);
  assert.match(line(html,'口型缓存'),/class="(?:pending|failed)".*失败/);
});

test('旧记录混入缓存错误时保留背景告警并说明转码结果未单列', async () => {
  const message = '[WinError 10061] 无法连接';
  const html = await render({ ...ready, proxy:null, media_state:'failed', color_version:null,
    lip_cache_state:'failed', lip_cache_error:message,
    color_analysis:{state:'failed', warnings:['背景持续漂移', message]} });
  assert.match(line(html,'视频转码'),/旧记录未单列转码结果/);
  assert.match(line(html,'白平衡'),/旧记录混入缓存错误/);
  assert.match(line(html,'白平衡'),/背景持续漂移/);
  assert.ok(!line(html,'白平衡').includes('WinError'));
});


test('人工接受明确保留诊断，原色尚未发布不能勾选', async () => {
  const asset = {...ready,color_version:null,color_analysis:{state:'review',warnings:['背景区域不一致']}};
  const accepted = await render({...asset,color_review:{mode:'current',applied:true}});
  assert.match(line(accepted,'白平衡'),/class="done".*已人工接受，保留当前画面/);
  assert.match(line(accepted,'白平衡'),/背景区域不一致/);
  assert.ok(!line(accepted,'白平衡').includes('校正已应用'));
  const pending = await render({...asset,color_review:{mode:'original',applied:false}});
  assert.match(line(pending,'白平衡'),/class="(?:pending|failed)".*等待处理完成/);
});


const colorStatusCode = ts.transpileModule(fs.readFileSync(path.resolve('frontend-admin/src/colorStatus.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
}).outputText;
const colorStatusModule = { exports: {} };
vm.runInNewContext(colorStatusCode, { module: colorStatusModule, exports: colorStatusModule.exports });
const { needsColorReview } = colorStatusModule.exports;

test('自动校正已通过时参考图提示不再要求人工处理，兼容旧接口', () => {
  for (const state of ['applied', 'unchanged']) {
    const asset = {color_analysis: {state, warnings: ['参考图“另一姿态”背景对应信息不足']}};
    assert.equal(needsColorReview(asset), false);
    assert.equal(needsColorReview({...asset, color_needs_review: false}), false);
  }
  assert.equal(needsColorReview({color_analysis:{state:'review',warnings:['无法可靠校正']}}),true);
  assert.equal(needsColorReview({color_analysis:{state:'failed'}}),true);
  assert.equal(needsColorReview({color_analysis:{state:'waiting_reference'}}),true);
  assert.equal(needsColorReview({color_analysis:{state:'applied'},media_steps:{white_balance:{state:'failed'}}}),true);
});

test('处理中的白平衡与已人工接受的结果不重复提示人工处理', () => {
  assert.equal(needsColorReview({color_analysis:{state:'review'},color_review:{applied:true}}),false);
  for (const field of ['color_pending','color_building','color_media_pending']) {
    assert.equal(needsColorReview({color_analysis:{state:'failed'},[field]:true,color_needs_review:true}),false);
  }
  for (const state of ['queued','analyzing','matched']) assert.equal(needsColorReview({color_analysis:{state}}),false);
});
