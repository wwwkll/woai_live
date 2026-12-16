import test from './drama_harness_inbox.mjs';
import assert from 'node:assert/strict';
import {createHash, randomUUID} from 'node:crypto';
import {readFile, readdir, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {LosslessJsonError, apply, claimTaskSettings, documentResult, losslessJsonValue, pluginBuild,
  pluginLoadedAt, taskMessage, version} from '../scripts/drama-pipeline-harness.mjs';

const parent = {id: 'main-chat'};
const spool = fileURLToPath(new URL('../temp/', import.meta.url));
const sequence = ['script', 'director', 'world', 'storyboard', 'image_plan', 'image_prepare', 'image',
                  'image_review', 'keyframe_confirm', 'video_prompt'];
const scope = {project_id: 'project', episode_id: 'episode'};
const adopted = {document_id: 'storyboard-rev1', revision: 1};
const imageReviewRun = `drama-pipeline-${'1'.repeat(32)}`;

test('an early closing brace can be repaired if the two objects have disjoint fields', () => {
  assert.deepEqual(documentResult('{"edits":{"S07接续":"保持镜头"}},"resolutions":{}}'),
    {edits: {S07接续: '保持镜头'}, resolutions: {}});
  assert.throws(() => documentResult('{"edits":{}},"edits":{"S01":"不覆盖"}}'), SyntaxError);
});

test('V5 director dispatch uses the configured instructions and independent document contract', () => {
  const task = {task_id: 'p1', phase: 'ideas', artistic_flow: true, delivery: 'document',
    instruction: '先交独立规划 JSON', outputs: ['初版艺术创作规划']};
  const modern = taskMessage('run', 'chat', task);
  assert.match(modern, /先交独立规划 JSON/);
  assert.doesNotMatch(modern, /发展版独立创意库|以 outputs 中的名称为 JSON 对象的键/);
  const legacy = taskMessage('run', 'chat', {...task, artistic_flow: false});
  assert.match(legacy, /发展版独立创意库/);
});

test('grouped review asks for per-clause verdicts covering the dispatched clause numbers', () => {
  const task = {task_id: 'r1', phase: 'production_review', production_stage: 'storyboard', name: '分镜审核',
    outputs: ['clause', 'verdict', 'reason', 'issues', 'clauses'], delivery: 'tool',
    clause: {number: 'B', numbers: ['3.1', '3.2'], body: '全局说明与 B 段正文'}};
  const message = taskMessage('run', 'chat', task);
  assert.match(message, /按 clauses 逐条给结论/);
  assert.match(message, /3\.1、3\.2/);
  assert.match(message, /没有具体条款时填组号 "B"/);
  const single = taskMessage('run', 'chat', {...task, clause: {number: '2.1'}});
  assert.doesNotMatch(single, /按 clauses 逐条给结论/);
});

test('the start tool accepts this run writing and review granularity', () => {
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const properties = tools.get('woai_run_director_workflow').parameters.properties;
  assert.equal(properties.write_granularity.enum.join(','), 'per_scene,whole_episode');
  assert.equal(properties.review_granularity.enum.join(','), 'per_segment,full');
});

test('插件构建标识按加载文件计算并随工具结果返回，加载时间不随调用变化', async () => {
  const source = await readFile(new URL('../scripts/drama-pipeline-harness.mjs', import.meta.url));
  const expected = createHash('sha256').update(source).digest('hex').slice(0, 12);
  assert.equal(pluginBuild, expected, '构建标识必须等于当前插件文件内容哈希前 12 位');
  assert.match(pluginBuild, /^[0-9a-f]{12}$/);
  const loadedAt = pluginLoadedAt;
  assert.ok(Number.isFinite(Date.parse(loadedAt)), '加载时间必须是可解析的时间戳');
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const workflow = tools.get('woai_get_drama_workflow');
  assert.match(workflow.description, /plugin_build/);
  assert.match(workflow.description, /plugin_loaded_at/);
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/query')) {
      const input = JSON.parse(options.body ?? '{}');
      calls.push(input);
      assert.equal(input.action, 'get_workflow');
      return Response.json({ok: true, data: {schema_version: 1, version: '2026.12', phases: []}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const execution = {agent: parent, signal: AbortSignal.timeout(3000)};
    const first = await workflow.execute({}, execution);
    assert.equal(first.plugin_build, pluginBuild);
    assert.equal(first.plugin_version, version);
    assert.equal(first.plugin_loaded_at, loadedAt);
    assert.equal(first.schema_version, 1);
    assert.equal(first.version, '2026.12', '平台工作流自身版本字段保持原样');
    await new Promise(resolve => setTimeout(resolve, 20));
    const second = await workflow.execute({}, execution);
    assert.equal(second.plugin_loaded_at, loadedAt, '同一加载实例的加载时间应固定，不能每次调用重新取');
    assert.equal(second.plugin_build, pluginBuild);
    assert.equal(calls.length, 2);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('无损 JSON：可选缺失字段省略，非有限数字、稀疏数组、循环与特殊对象按字段路径报错且不泄露正文', () => {
  assert.deepEqual(losslessJsonValue({keep: '正文', optional: undefined, fn: () => 1,
    symbol: Symbol('s'), nested: {ok: true, drop: undefined}}),
  {keep: '正文', nested: {ok: true}});
  assert.deepEqual(losslessJsonValue({when: new Date('2026-12-15T00:00:00.000Z'), negativeZero: -0}),
    {when: '2026-12-15T00:00:00.000Z', negativeZero: 0});

  assert.throws(() => losslessJsonValue({runs: [{score: Infinity}]}), error => {
    assert.ok(error instanceof LosslessJsonError);
    assert.equal(error.path, '$.runs[0].score');
    assert.match(error.message, /不是有限数字/);
    return true;
  });
  assert.throws(() => losslessJsonValue({items: [1, , 3]}), error => {
    assert.equal(error.path, '$.items[1]');
    assert.match(error.message, /稀疏数组的空位/);
    return true;
  });
  assert.throws(() => losslessJsonValue([undefined]), error => {
    assert.equal(error.path, '$[0]');
    assert.match(error.message, /不可无损表示/);
    return true;
  });
  const cyclic = {name: 'loop'};
  cyclic.self = cyclic;
  assert.throws(() => losslessJsonValue(cyclic), error => {
    assert.equal(error.path, '$.self');
    assert.match(error.message, /循环引用/);
    return true;
  });
  assert.throws(() => losslessJsonValue({count: 10n}), error => {
    assert.equal(error.path, '$.count');
    assert.match(error.message, /大整数/);
    return true;
  });
  assert.throws(() => losslessJsonValue({when: new Map([['k', 'v']])}), error => {
    assert.equal(error.path, '$.when');
    assert.match(error.message, /特殊原型的对象（Map）/);
    assert.ok(!error.message.includes('v'), '报错不得带出对象内容');
    return true;
  });
  assert.throws(() => losslessJsonValue({version: undefined}), error => {
    assert.equal(error.path, '$.version');
    assert.match(error.message, /必需的版本\/身份字段/);
    return true;
  });
  assert.throws(() => losslessJsonValue({token: 'SECRET-TOKEN', score: NaN}), error => {
    assert.equal(error.path, '$.score');
    assert.ok(!error.message.includes('SECRET-TOKEN'), '报错只给字段路径与原因，不带同对象其他正文或凭证');
    return true;
  });
});

test('无损 JSON 包装：工具结果含不可表示字段时返回带路径的可读错误，不把整份意见吞成空结果', async () => {
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path === '/api/drama-mcp/repair-opinions/query') {
      return {ok: true, status: 200, json: async () => ({ok: true, data: {
        items: [{opinion_id: 'OP-000001', content: 'SECRET-COMMENT', score: NaN}],
        count: 1, total: 1, limit: 100, offset: 0}}), headers: new Headers()};
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tool = tools.get('woai_query_repair_opinions');
    const result = await tool.execute({project_id: 'project'},
      {agent: parent, signal: AbortSignal.timeout(3000)});
    assert.equal(result.isError, true);
    assert.equal(result.error.code, 'TOOL_RESULT_UNREPRESENTABLE');
    assert.equal(result.error.path, '$.items[0].score');
    assert.match(result.error.message, /不是有限数字/);
    assert.ok(!JSON.stringify(result).includes('SECRET-COMMENT'), '错误结果不得携带原正文');
    assert.equal(result.items, undefined, '不得把含坏字段的结果当成功返回');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('分镜台意见只读入口：按范围与筛选查询，返回原文、版本、状态、分页和空结果说明', async () => {
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const workflow = tools.get('woai_query_repair_opinions');
  assert.ok(workflow, '插件应注册只读意见查询工具');
  assert.match(workflow.description, /只读/);
  assert.match(workflow.description, /repair_opinions/);
  const originalFetch = globalThis.fetch;
  const queries = [];
  let responseData = {
    items: [{opinion_id: 'OP-000001', opinion_code: 'OP-000001', target_type: 'shot',
      target: {segment_id: 'seg-1', shot: 'S01', frame: 2}, content: '镜头 2 的光线不对，请重拍',
      status: 'open', status_label: '待处理', source: 'storyboard_console',
      versions: {submitted: {version: 1, at: '2026-12-15T01:00:00+08:00'},
        current: {version: 1, at: '2026-12-15T01:00:00+08:00'}},
      handled_by: {agent: 'reviewer-1', display_name: '审核员'}}],
    count: 1, total: 1, limit: 50, offset: 10, has_more: false,
    project_id: 'project', episode_id: 'episode', scope: {project_id: 'project', episode_id: 'episode'},
    status_options: ['待处理', '待返修', '已处理'], target_types: ['shot', 'plan', 'request', 'keyframe', 'reference'],
    author_context: {agent: 'author-1'},
  };
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    assert.equal(path, '/api/drama-mcp/repair-opinions/query');
    queries.push(JSON.parse(options.body));
    return Response.json({ok: true, data: responseData});
  };
  try {
    const execution = {agent: parent, signal: AbortSignal.timeout(3000)};
    const result = await workflow.execute({project_id: 'project', episode_id: 'episode',
      opinion_code: 'OP-000001', status: ['open', 'rework'], target_type: 'shot',
      image_no: '2', shot: 'S01', frame: '3', limit: 50, offset: 10}, execution);
    assert.deepEqual(queries[0], {project_id: 'project', episode_id: 'episode',
      opinion_code: 'OP-000001', image_no: '2', shot: 'S01', status: ['open', 'rework'],
      target_type: 'shot', frame: 3, limit: 50, offset: 10});
    assert.deepEqual(result.items, responseData.items, '意见原文、版本、状态与位置应原样保留');
    assert.equal(result.count, 1);
    assert.equal(result.total, 1);
    assert.equal(result.has_more, false);
    assert.deepEqual(result.status_options, responseData.status_options);
    assert.deepEqual(result.target_types, responseData.target_types);
    assert.deepEqual(result.author_context, {agent: 'author-1'});
    assert.equal(result.read_entry, '分镜台提交的意见（返修意见）');
    assert.equal(result.empty_result, undefined);
    assert.equal(result.plugin_build, pluginBuild);
    assert.equal(result.plugin_version, version);
    assert.equal(result.plugin_loaded_at, pluginLoadedAt);

    responseData = {items: [], count: 0, total: 0, limit: 100, offset: 0, has_more: false,
      project_id: 'project', episode_id: 'episode', scope: {project_id: 'project', episode_id: 'episode'}};
    const empty = await workflow.execute({episode_id: 'episode'}, execution);
    assert.equal(empty.items.length, 0);
    assert.equal(empty.empty_result, true);
    assert.match(empty.empty_reason, /未命中/);
    assert.match(empty.empty_reason, /未命中不等于没有提交成功/);
    assert.match(empty.next_action, /未命中/);
    assert.match(empty.next_action, /权限不足或查询失败也不会返回空列表/);
    assert.deepEqual(queries[1], {episode_id: 'episode', limit: 100, offset: 0});
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('分镜台意见入口：无范围、非法分页直接拒查；权限不足与服务失败分别报错，不返回空列表', async () => {
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const workflow = tools.get('woai_query_repair_opinions');
  const originalFetch = globalThis.fetch;
  let fetchCalls = 0;
  let mode = 'forbidden';
  globalThis.fetch = async (url) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    fetchCalls += 1;
    if (mode === 'forbidden') {
      return Response.json({ok: false, error: {code: 'FORBIDDEN', message: '当前账号无权限读取该项目意见'}});
    }
    return new Response('backend down', {status: 503});
  };
  try {
    const execution = {agent: parent, signal: AbortSignal.timeout(3000)};
    await assert.rejects(workflow.execute({shot: 'S01', segment_id: 'seg-1'}, execution),
      /至少提供项目编号|project_id/);
    await assert.rejects(workflow.execute({project_id: 'project', frame: 'x'}, execution),
      /frame 须为整数/);
    await assert.rejects(workflow.execute({project_id: 'project', frame: 0}, execution),
      /frame 须为整数/);
    await assert.rejects(workflow.execute({project_id: 'project', limit: 501}, execution),
      /limit 须为整数/);
    assert.equal(fetchCalls, 0, '参数不合法时不得向平台发起查询');

    await assert.rejects(workflow.execute({project_id: 'project'}, execution), error => {
      assert.equal(error.code, 'FORBIDDEN');
      assert.match(error.message, /无权限读取分镜台意见/);
      assert.match(error.message, /不能据此判断没有意见/);
      return true;
    });
    mode = 'down';
    await assert.rejects(workflow.execute({project_id: 'project'}, execution), error => {
      assert.match(error.message, /读取分镜台意见失败/);
      assert.match(error.message, /不代表没有意见/);
      assert.match(error.message, /权限不足与查询失败分别处理/);
      return true;
    });
    assert.equal(fetchCalls, 2);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

function released(stage, adoptedDocument, documents, runId = `run-${stage}`) {
  return {...scope, stage, adopted: adoptedDocument, documents, run_id: runId, status: 'released'};
}

test('continuous Harness production waits for the selected keyframe and resumes the same scope', async () => {
  const tools = new Map();
  const requests = [];
  const native = {rootOf: agent => agent};
  apply({get: name => (name === 'subagents' ? native : undefined), on() {},
         tools: {register: tool => tools.set(tool.name, tool)}});
  const run = tools.get('woai_run_director_workflow');
  const originalFetch = globalThis.fetch;
  let confirmed = false;
  const review = released('image_review', adopted, {keyframes: [{segment_id: 'seg-1', status: 'pending'}], waiting: []},
                          imageReviewRun);
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = JSON.parse(options.body);
    if (path.endsWith('/query')) return Response.json({ok: true, data: {chain: sequence}});
    assert.equal(input.conversation, parent.id);
    if (path.endsWith('/resume')) return Response.json({ok: true, data: review});
    const stage = input.stage ?? 'world';
    requests.push({stage, input});
    const data = {
      world: released('world', {document_id: 'director'}, {world: {id: 'world-rev1'}}),
      storyboard: released('storyboard', {document_id: 'director'}, {storyboard: {id: adopted.document_id}}),
      image_plan: released('image_plan', adopted, {image_plan: {id: 'plan-rev1'}}),
      image_prepare: released('image_prepare', adopted, {image_requests: ['first-image']}),
      image: {stage: 'image', status: 'ready'},
      image_review: review,
      video_prompt: confirmed ? released('video_prompt', adopted, {video_prompt: {id: 'final-prompt'}}) :
        {status: 'waiting', missing: ['关键帧尚未确认']},
    }[stage];
    return Response.json({ok: true, data});
  };
  try {
    const execution = {agent: parent, rootCallId: 'run-all', signal: AbortSignal.timeout(5000)};
    const waiting = await run.execute({...scope, director_document_id: 'director', segment_id: 'seg-1', through: true}, execution);
    assert.equal(waiting.status, 'waiting');
    assert.deepEqual(requests.map(item => item.stage),
      ['world', 'storyboard', 'image_plan', 'image_prepare', 'image', 'image_review', 'video_prompt']);
    assert.equal(requests[3].input.image_plan_document_id, 'plan-rev1');
    assert.equal(requests[3].input.segment_id, 'seg-1');
    assert.equal(requests[5].input.image_preparation_run_id, 'run-image_prepare');
    assert.equal(requests[6].input.storyboard_document_id, adopted.document_id);
    assert.equal(requests[6].input.segment_id, 'seg-1');
    confirmed = true;
    const final = await run.execute({run_id: imageReviewRun, through: true}, execution);
    assert.equal(final.status, 'released');
    assert.equal(final.steps.at(-1).documents.video_prompt.id, 'final-prompt');
    assert.equal(requests.at(-1).input.request_id, requests.at(-2).input.request_id);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('partial generation reviews ready frames and resumes unfinished shots without revisiting completed work', async () => {
  const tools = new Map();
  const native = {rootOf: agent => agent};
  apply({get: name => name === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const run = tools.get('woai_run_director_workflow');
  const initialPrep = `drama-pipeline-${'2'.repeat(32)}`;
  const continuedPrep = `drama-pipeline-${'3'.repeat(32)}`;
  const continuedReview = `drama-pipeline-${'4'.repeat(32)}`;
  const first = released('image_review', adopted, {keyframes: [{id: 'frame-1', segment_id: 'seg-1'}], waiting: []}, imageReviewRun);
  const second = released('image_review', adopted, {keyframes: [{id: 'frame-2', segment_id: 'seg-2'}], waiting: []}, continuedReview);
  const missing = ['S02：缺参考图'];
  const calls = [];
  let supplied = false;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = JSON.parse(options.body);
    let data;
    if (path.endsWith('/query')) {
      data = {chain: sequence};
    } else if (path.endsWith(`/director-run/${initialPrep}/resume`)) {
      data = released('image_prepare', adopted, {image_requests: supplied ? ['A', 'B'] : ['A']},
        supplied ? continuedPrep : initialPrep);
    } else if (path.endsWith('/director-image-jobs')) {
      calls.push(['image', input.image_preparation_run_id]);
      data = supplied ? {status: 'ready'} : {status: 'waiting', reviewable: ['A'], missing};
    } else if (input.stage === 'image_review') {
      calls.push(['review', input.image_preparation_run_id]);
      data = supplied ? {...second, review_runs: [second, first]} : first;
    } else if (input.stage === 'video_prompt') {
      calls.push(['video', input.segment_id, input.request_id]);
      data = released('video_prompt', adopted, {video_prompt: {id: `prompt-${input.segment_id}`}});
    } else {
      throw new Error(`Unexpected request ${path}`);
    }
    return Response.json({ok: true, data});
  };
  try {
    const execution = {agent: parent, rootCallId: 'partial-frames', signal: AbortSignal.timeout(5000)};
    const waiting = await run.execute({run_id: initialPrep, through: true}, execution);
    assert.equal(waiting.status, 'waiting');
    assert.equal(waiting.run_id, initialPrep);
    assert.deepEqual(waiting.missing, missing);
    assert.equal(waiting.review.run_id, imageReviewRun);
    assert.deepEqual(calls, [['image', initialPrep], ['review', initialPrep],
      ['video', 'seg-1', `${imageReviewRun}:video:seg-1`]]);
    supplied = true;
    const complete = await run.execute({run_id: waiting.run_id, through: true}, execution);
    assert.equal(complete.status, 'released');
    assert.deepEqual(calls.slice(3), [['image', continuedPrep], ['review', continuedPrep],
      ['video', 'seg-2', `${continuedReview}:video:seg-2`], ['video', 'seg-1', `${imageReviewRun}:video:seg-1`]]);
    assert.deepEqual(complete.steps[2].documents.keyframes.map(frame => frame.id), ['frame-2', 'frame-1']);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('overlapping reviews both connect so queued work cannot block the review holding its slot', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const native = {rootOf: agent => agent};
  const runs = [`drama-pipeline-${'6'.repeat(32)}`, `drama-pipeline-${'7'.repeat(32)}`];
  const connections = new Map();
  apply({get: service => service === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: {review_runs: runs.map(run_id => ({
      ...scope, stage: 'image_review', status: 'running', run_id}))}});
    const id = path.split('/').at(-1);
    assert.ok(runs.includes(id));
    return new Promise((resolve, reject) => {
      options.signal.addEventListener('abort', () => reject(options.signal.reason), {once: true});
      connections.set(id, resolve);
      if (connections.size === 2) {
        for (const [runId, accept] of connections) {
          const result = released('image_review', adopted, {keyframes: [], waiting: []}, runId);
          accept(new Response(`data: ${JSON.stringify(result)}\n\n`, {headers: {'content-type': 'text/event-stream'}}));
        }
      }
    });
  };
  try {
    const result = await tools.get('woai_run_director_workflow').execute({...scope, stage: 'image_review'},
      {agent: parent, rootCallId: 'overlap', signal: AbortSignal.timeout(2000)});
    // Transport handshakes race. The workflow must preserve the requested order in the result.
    assert.deepEqual(new Set(connections.keys()), new Set(runs));
    assert.deepEqual(result.review_runs.map(review => review.run_id), runs);
    assert.ok(result.review_runs.every(run => run.status === 'released'));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('approved preparation saves the script and instructions before any image submission', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const id = `drama-pipeline-${randomUUID().replaceAll('-', '')}`;
  const script = 'param([switch]$Submit)\n';
  const instructions = '查看需求清单，等待提交。\n';
  const files = [new URL(`../temp/生图批次-${id}.ps1`, import.meta.url),
    new URL(`../temp/生图批次-${id}-说明.md`, import.meta.url)];
  const calls = [];
  const native = {rootOf: agent => agent};
  apply({get: service => service === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url) => {
    const path = new URL(url).pathname;
    calls.push(path);
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    assert.ok(path.endsWith('/director-run/start'));
    return Response.json({ok: true, data: released('image_prepare', adopted,
      {batch_delivery: {script, instructions}}, id)});
  };
  try {
    const result = await tools.get('woai_run_director_workflow').execute({...scope, stage: 'image_prepare'},
      {agent: parent, rootCallId: 'files', signal: AbortSignal.timeout(2000)});
    assert.deepEqual(await Promise.all(files.map(file => readFile(file, 'utf8'))), [script, instructions]);
    assert.ok(result.documents.batch_delivery.files.script.endsWith(`${id}.ps1`));
    assert.deepEqual(calls, ['/api/bootstrap', '/api/drama-mcp/director-run/start']);
  } finally {
    globalThis.fetch = originalFetch;
    await Promise.all(files.map(file => unlink(file).catch(error => { if (error.code !== 'ENOENT') throw error; })));
  }
});

test('the assigned child can read an adopted image and take a local white-model screenshot', async () => {
  const tools = new Map();
  const listeners = new Map();
  let limited = 0, released = 0;
  const child = {id: 'review-child', ctx: {tools: {restrict: ({allow}) => {
    assert.deepEqual(allow, ['woai_read_drama_material', 'woai_submit_director_task']);
    limited++;
    return () => { released++; };
  }}}};
  const runId = `drama-pipeline-${'a'.repeat(32)}`;
  const taskId = 'b'.repeat(32);
  const signal = AbortSignal.timeout(5000);
  const pending = {...scope, run_id: runId, status: 'running', stage: 'image_prepare', receipts: [],
                   active: [{task_id: taskId, agent: child.id}]};
  const originalFetch = globalThis.fetch;
  const image = {type: 'image', name: 'capture', mediaType: 'image/png', data: 'sample'};
  let statusStream;
  function finish(status) {
    statusStream.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({...pending, status})}\n\n`));
    statusStream.close();
  }
  const native = {
    rootOf: () => parent, listDescendants: async () => [],
    async startActivation({childId, prompt}) {
      assert.equal(childId, child.id);
      assert.match(prompt[0].text, /woai_read_drama_material/);
      listeners.get('agent/created')({agent: child});
      const tool = tools.get('woai_read_drama_material');
      await assert.rejects(tool.execute({material_id: 'asset:capture'}, {agent: parent, signal}), /子 Agent/);
      const proof = await tool.execute({material_id: 'asset:capture'}, {agent: child, signal});
      assert.deepEqual(tool.output.render({}, proof)[1], {...image, admitted: true});
      const model = await tool.execute({material_id: 'model:base', camera: {position: [5, 3, 5], target: [0, 0, 0]}},
                                       {agent: child, signal});
      assert.ok(model.media[0].data.startsWith('iVBORw0KGgo'));
      assert.equal(model.media[0].admitted, true);
      assert.equal(limited, 1);
      assert.equal(released, 0, '在任务仍运行时不得提前解除作者限制');
      finish('released');
      return {result: new Promise(() => {})};
    },
  };
  const services = {subagents: native, attachments: {admitPromptContent: async parts =>
    parts.map(part => ({...part, admitted: true}))}};
  apply({get: key => services[key], on: (name, listener) => listeners.set(name, listener),
         tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/start')) return Response.json({ok: true, data: pending});
    if (path.endsWith(`/director-events/${runId}`)) return new Response(new ReadableStream({start(controller) {
      statusStream = controller;
      controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(pending)}\n\n`));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {
      task_id: taskId, agent: child.id, project: scope, phase: 'production_evidence_review', delivery: 'tool',
      name: '白模与摆位审核', outputs: ['clause', 'verdict'], clause: {number: '1.3'}, materials: [{id: 'asset:capture'}],
    }});
    if (path.endsWith('/material')) {
      const input = JSON.parse(options.body);
      assert.equal(input.task_id, taskId);
      assert.equal(input.conversation, parent.id);
      assert.equal(input.agent, child.id);
      if (input.view_model) return Response.json({ok: true, data: {name: '主白模', version: '1', model_chain: [
        {objects: [{id: 'b', name: '台阶', shape: 'box', position: [0, 0, 0], size: [2, 1, 2]}]},
      ]}});
      return Response.json({ok: true, data: {name: '截图', media: [image]}});
    }
    if (path.endsWith('/fail')) {
      finish('paused');
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const run = tools.get('woai_run_director_workflow');
    const result = await run.execute({...scope, stage: 'image_prepare'}, {agent: parent, rootCallId: 'white-audit', signal});
    assert.equal(result.status, 'released');
    assert.equal(released, 1, '任务结束后必须释放交稿工具限制');
    await assert.rejects(tools.get('woai_read_drama_material').execute({material_id: 'asset:capture'},
                         {agent: child, signal}), /子 Agent/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});


test('serial plan follows each scheduled child once and collects later releases', async () => {
  const tools = new Map();
  apply({get: name => name === 'subagents' ? {rootOf: agent => agent} : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const original = globalThis.fetch, seen = [];
  const child = n => ({kind:'script',run_id:'drama-pipeline-'+String(n).repeat(32),episode_no:n});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token:'offline'});
    const args=JSON.parse(options.body);
    assert.equal(args.conversation, parent.id);
    if (path.endsWith('/write')) return Response.json({ok:true,data:{serial:{status:'active'},
      started:[child(2)],pending:[child(2)]}});
    if (path.endsWith('/snapshot')) return Response.json({ok:true,data:{run_id:path.split('/').at(-2),status:'running'}});
    // 旧服务端没有监督登记入口：本用例只核对原有事件流与派工顺序。
    if (path.endsWith('/watch')) return Response.json({ok:false,error:{code:'UNSUPPORTED',message:'watch not enabled'}},{status:404});
    const id=path.split('/').at(-1);
    seen.push(id);
    const last=id===child(3).run_id;
    const data={run_id:id,status:'released',stage:'script',serial:{status:last?'done':'active'},started:last?[]:[child(3)]};
    return new Response('data: '+JSON.stringify(data)+'\n\n',{headers:{'content-type':'text/event-stream'}});
  };
  try {
    const result=await tools.get('woai_run_director_workflow').execute({...scope,action:'set_serial_plan',
      script_target:3,downstream_target:0},{agent:parent,signal:AbortSignal.timeout(2000)});
    assert.deepEqual(seen,[child(2).run_id,child(3).run_id]);
    assert.equal(result.continued[0].continued[0].serial.status,'done');
  } finally {globalThis.fetch=original;}
});

test('knowledge reads and writes stay with the selected project and the main conversation', async () => {
  const tools = new Map(), calls = [];
  const originalFetch = globalThis.fetch;
  // 宿主最深层级为 1：第 0 层主对话可开工，第 1 层子 Agent 不能再派工。
  const native = {rootOf: agent => agent.id === 'child' ? {id: 'outside'} : parent,
    resolveMaxDepth: () => 1};
  apply({get: service => service === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token:'test'});
    calls.push([path, JSON.parse(options.body)]);
    return Response.json({ok:true, data:{id:'R'}});
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const call = (knowledge, agent=parent) => tool.execute({action:'knowledge',project_id:'P',knowledge},
      {agent,signal:AbortSignal.timeout(2000)});
    await call({action:'search',keyword:'人物'});
    await call({action:'kb_publish_state',resource_id:'R',episode_id:'E2',values:{outfit:'白色'}});
    await call({action:'search',keyword:'人物'},{id:'kid'});
    await assert.rejects(call({action:'read',project_id:'elsewhere'}), /请选择项目/);
    await assert.rejects(call({action:'directory'},
      {id:'child', session:{header:{delegationDepth:1}}, options:{}}), /最深层级/);
    await assert.rejects(call({action:'create_document'}), /知识中心查询/);
    assert.deepEqual(calls, [
      ['/api/drama-mcp/query',{resource:'kb',project_id:'P',action:'search',keyword:'人物'}],
      ['/api/drama-mcp/write',{action:'kb_publish_state',project_id:'P',conversation:parent.id,
        resource_id:'R',episode_id:'E2',values:{outfit:'白色'}}],
      ['/api/drama-mcp/query',{resource:'kb',project_id:'P',action:'search',keyword:'人物'}],
    ]);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('each dispatched child is named and described so it can be found in the conversation', async () => {
  const tools = new Map(), listeners = new Map();
  const runId = `drama-pipeline-${'c'.repeat(32)}`;
  const taskId = 'd'.repeat(32);
  const childId = 'script-child';
  const signal = AbortSignal.timeout(5000);
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
                   active: [{task_id: taskId, agent: childId}]};
  const originalFetch = globalThis.fetch;
  let statusStream;
  let seen;
  const end = status => {
    statusStream.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({...pending, status})}\n\n`));
    statusStream.close();
  };
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [],
    resolveMaxDepth: () => 2,
    async startActivation(spec) {
      seen = spec;
      end('paused');
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : undefined,
         on: (name, listener) => listeners.set(name, listener),
         tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/start')) return Response.json({ok: true, data: pending});
    if (path.endsWith(`/director-events/${runId}`)) return new Response(new ReadableStream({start(controller) {
      statusStream = controller;
      controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(pending)}\n\n`));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {
      task_id: taskId, agent: childId, project: scope, phase: 'production', production_stage: 'script',
      delivery: 'document', name: '写剧本', scope: {start: 30, end: 53}, outputs: ['script'],
    }});
    if (path.endsWith('/fail')) {
      end('paused');
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const result = await tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'}, {agent: parent, rootCallId: 'named-child', signal});
    assert.equal(result.status, 'paused');
    assert.equal(seen.parent, parent, 'child is created under the launching conversation');
    assert.equal(seen.label, '写剧本 30-53');
    assert.match(seen.name, /^script-30-[a-f0-9]{4}$/);
    assert.equal(seen.name, `script-30-${taskId.slice(-4)}`);
    assert.equal(seen.maxDepth, 2, 'child creation carries the host delegation limit');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

/** 最小后台任务服务：记录 run 返回的钩子与输出，测试可等待完成。 */
function fakeJobs() {
  const jobs = new Map();
  return {
    start(spec) {
      const id = `drama-pipeline-${String(jobs.size + 1).padStart(8, '0')}`;
      const chunks = [];
      const hooks = spec.run({id, append: text => chunks.push(text), updateProgress() {}});
      jobs.set(id, {spec, hooks, chunks, settled: false});
      void hooks.done.then(outcome => {
        jobs.get(id).settled = true;
        jobs.get(id).outcome = outcome;
      }).catch(() => {});
      return id;
    },
    get(id) { return jobs.get(id); },
  };
}

const encoder = new TextEncoder();
const event = data => encoder.encode(`data: ${JSON.stringify(data)}\n\n`);

test('a dispatch returns as soon as the platform accepts it and finishes in a background job', async () => {
  const tools = new Map();
  const jobs = fakeJobs();
  const runId = `drama-pipeline-${'e'.repeat(32)}`;
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  let stream;
  const originalFetch = globalThis.fetch;
  apply({get: name => name === 'subagents' ? {rootOf: agent => agent} : name === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const accepted = await tool.execute({...scope, script_document_id: 'doc-1', revision: 1},
      {agent: parent, rootCallId: 'background-start', signal: AbortSignal.timeout(5000)});
    assert.equal(accepted.accepted, true);
    assert.ok(accepted.job_id);
    assert.equal(accepted.status, 'running');
    assert.match(accepted.text, /后台继续收稿/);
    const job = jobs.get(accepted.job_id);
    assert.equal(job.spec.owner, parent.id, '后台作业由树根会话托管：负责人释放不会结束它，树根释放才结束');
    assert.match(job.spec.label, /^短剧工作流 /);
    assert.equal(accepted.supervisor_job_owner, parent.id);
    assert.equal(accepted.supervisor_job_id, accepted.job_id);
    assert.equal(accepted.supervisor_state, 'pending', '首帧到达前只登记待确认，不得先报监督已建立');
    assert.equal(job.settled, false, 'tool returned before the background work settled');
    for (let index = 0; index < 50 && !stream; index += 1) await new Promise(resolve => setTimeout(resolve, 5));
    assert.ok(stream, 'background supervision subscribes to the run');
    stream.enqueue(event({...pending, status: 'paused', pause: {kind: 'child_ended'}, error: '待补交'}));
    stream.close();
    const outcome = await job.hooks.done;
    assert.equal(outcome.status, 'completed');
    assert.match(outcome.detail, /paused/);
    assert.equal(JSON.parse(outcome.result).status, 'paused');
    assert.ok(job.chunks.length >= 2);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('supervisor loses its stream and escalates the fault without marking the run complete', async () => {
  const tools = new Map(), jobs = fakeJobs(), reports = [], messages = [];
  const owner = {id: 'upstream-stream-test'}, driver = {id: 'driver-stream-test'};
  const agents = new Map([[owner.id, owner], [driver.id, driver]]);
  const runId = 'drama-pipeline-' + 'b4'.repeat(16);
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  const originalFetch = globalThis.fetch;
  const subs = {rootOf: () => owner,
    async sendMessage(sender, recipient, parts) {
      if (sender === owner && recipient === driver.id) throw new Error('driver mailbox unreachable');
      messages.push({sender: sender.id, recipient, text: parts[0]?.text});
    }};
  apply({get: name => ({subagents: subs, agents, jobs})[name],
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      controller.enqueue(event(pending));
      controller.close();
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/watch')) {
      reports.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {status: 'running', watch: {active: true, supervisor_generation: 1}}});
    }
    throw new Error('Unexpected endpoint ' + path);
  };
  try {
    const accepted = await tools.get('woai_run_director_workflow').execute(
      {...scope, script_document_id: 'doc-1', revision: 1},
      {agent: driver, rootCallId: 'background-stream-test', signal: AbortSignal.timeout(5000)});
    assert.ok(accepted.job_id);
    await jobs.get(accepted.job_id).hooks.done;
    for (let i = 0; i < 30 && !messages.length; i += 1) await new Promise(resolve => setTimeout(resolve, 10));
    const exit = reports.find(item => item.state === 'exited');
    assert.equal(exit?.exit_reason, 'dispatch_failed');
    assert.ok(messages.some(item => item.sender === driver.id && item.recipient === owner.id
      && /监督意外中断/.test(item.text)));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('repeating the same dispatch continues the accepted run only once', async () => {
  const tools = new Map();
  const jobs = fakeJobs();
  const runId = `drama-pipeline-${'f'.repeat(32)}`;
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  let stream;
  const originalFetch = globalThis.fetch;
  apply({get: name => name === 'subagents' ? {rootOf: agent => agent} : name === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  let closed = false;
  const streams = [];
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start') || path.endsWith(`/director-run/${runId}/resume`)) {
      return Response.json({ok: true, data: pending});
    }
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      streams.push(controller);
      controller.enqueue(event(pending));
      if (closed) {
        controller.enqueue(event({...pending, status: 'paused'}));
        controller.close();
      }
    }}), {headers: {'content-type': 'text/event-stream'}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const args = {...scope, script_document_id: 'doc-1', revision: 1};
    const execution = {agent: parent, rootCallId: 'duplicate-dispatch', signal: AbortSignal.timeout(5000)};
    const first = await tool.execute(args, execution);
    const second = await tool.execute({run_id: runId}, {...execution, rootCallId: 'duplicate-resume'});
    assert.equal(first.job_id, second.job_id);
    assert.equal(second.deduplicated, true);
    closed = true;
    for (const controller of streams) controller.enqueue(event({...pending, status: 'paused'}));
    for (const controller of streams) controller.close();
    const outcome = await jobs.get(first.job_id).hooks.done;
    assert.equal(outcome.status, 'completed');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('only concurrent-safe workflow actions are declared parallel', () => {
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const tool = tools.get('woai_run_director_workflow');
  assert.equal(tool.isConcurrencySafe({...scope, script_document_id: 'doc'}), true);
  assert.equal(tool.isConcurrencySafe({run_id: 'r', through: true}), true);
  assert.equal(tool.isConcurrencySafe({action: 'overview', project_id: 'p'}), true);
  assert.equal(tool.isConcurrencySafe({action: 'preview', project_id: 'p'}), true);
  assert.equal(tool.isConcurrencySafe({action: 'knowledge', project_id: 'p',
    knowledge: {action: 'search'}}), true);
  assert.equal(tool.isConcurrencySafe({action: 'knowledge', project_id: 'p',
    knowledge: {action: 'kb_publish_state'}}), false);
  assert.equal(tool.isConcurrencySafe({action: 'abandon_run', project_id: 'p'}), false);
  assert.equal(tool.isConcurrencySafe({action: 'rerun_stage', project_id: 'p'}), false);
  assert.equal(tool.isConcurrencySafe({action: 'set_serial_plan', project_id: 'p'}), false);
  assert.equal(tool.isConcurrencySafe({...scope, stage: 'image', image_preparation_run_id: 'r'}), false);
});

for (const [reason, kind, id] of [
  [{kind: 'aborted', by: 'user'}, 'user_stop', '1'],
  [{kind: 'aborted'}, 'host_cancel', 'b'],
]) test('interrupted child reports ' + kind + ' according to the actual stop source', async () => {
  const tools = new Map(), listeners = new Map(), sent = [];
  const runId = `drama-pipeline-${id.repeat(32)}`;
  const taskId = '2'.repeat(32);
  const originalFetch = globalThis.fetch;
  const childId = 'script-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
                   active: [{task_id: taskId, agent: childId}]};
  let stream, failPayload, ended = false;
  const end = status => {
    if (ended) return;
    ended = true;
    stream.enqueue(event({...pending, status}));
    stream.close();
  };
  const native = {
    rootOf: () => parent, listDescendants: async () => [],
    sendMessage: async (_parent, _agent, parts) => { sent.push(parts); },
    async startActivation() { return {result: new Promise(() => {})}; },
  };
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/start')) return Response.json({ok: true, data: pending});
    if (path.endsWith(`/director-events/${runId}`)) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pending, receipts: []}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {
      task_id: taskId, agent: childId, project: scope, phase: 'production', production_stage: 'script',
      delivery: 'tool', name: '写剧本', outputs: ['script'],
    }});
    if (path.endsWith('/fail')) {
      failPayload = JSON.parse(options.body);
      end(kind === 'user_stop' ? 'paused' : 'cancelled');
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'}, {agent: parent, rootCallId: 'interrupt-child', signal: AbortSignal.timeout(5000)});
    await new Promise(resolve => setTimeout(resolve, 20));
    const emit = data => listeners.get('session/event')({id: childId}, data);
    emit({type: 'turn/start', data: {}});
    emit({type: 'user/message', data: {content: [{type: 'text', text: `"task_id":"${taskId}"`}]}});
    emit({type: 'turn/end', data: {reason}});
    const result = await running;
    assert.ok(result);
    assert.equal(failPayload.reason_kind, kind);
    assert.match(failPayload.failure_report_id, /^[0-9a-f]{64}$/);
    assert.match(failPayload.error, /继续/);
    if (kind === 'user_stop') assert.equal(sent.length, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('a child that ends without a receipt is asked to submit once and then kept as pending', async () => {
  const tools = new Map(), listeners = new Map(), sent = [];
  const runId = `drama-pipeline-${'3'.repeat(32)}`;
  const taskId = '4'.repeat(32);
  const originalFetch = globalThis.fetch;
  const childId = 'review-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'image_review', receipts: [],
                   active: [{task_id: taskId, agent: childId}]};
  let stream, failPayload, ended = false;
  const end = status => {
    if (ended) return;
    ended = true;
    stream.enqueue(event({...pending, status}));
    stream.close();
  };
  const native = {
    rootOf: () => parent, listDescendants: async () => [],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); },
    async startActivation() { return {result: new Promise(() => {})}; },
  };
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/start')) return Response.json({ok: true, data: pending});
    if (path.endsWith(`/director-events/${runId}`)) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pending, receipts: []}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {
      task_id: taskId, agent: childId, project: scope, phase: 'production_review', production_stage: 'image_review',
      delivery: 'tool', name: '分镜审核', outputs: ['verdict'], clause: {number: 'B'},
    }});
    if (path.endsWith('/fail')) {
      failPayload = JSON.parse(options.body);
      end('paused');
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'image_review'}, {agent: parent, rootCallId: 'missed-receipt', signal: AbortSignal.timeout(5000)});
    await new Promise(resolve => setTimeout(resolve, 20));
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const complete = () => {
      emit({type: 'turn/start', data: {}});
      emit({type: 'user/message', data: {content: [{type: 'text', text: `"task_id":"${taskId}"`}]}});
      emit({type: 'assistant/message', data: {message: {content: [{type: 'text', text: '审核结论'}]}}});
      emit({type: 'turn/end', data: {reason: {kind: 'completed'}}});
    };
    complete();
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(sent.length, 1, 'the same author is asked to submit the missing receipt');
    assert.match(sent[0][0].text, /补交/);
    complete();
    const result = await running;
    assert.equal(result.status, 'paused');
    assert.equal(failPayload.reason_kind, 'child_ended');
    assert.match(failPayload.error, /尚无回执|没有有效回执/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

/** 短轮询等待异步监督推进，避免真实长等待。 */
async function waitFor(predicate, message, timeout = 3000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail(message);
}

/** 读取本次运行写在收件日志里的条目；按轮次短码过滤，避免受其它用例历史日志干扰。 */
async function receiptLogEntries(runCode) {
  const text = await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => '');
  return text.split('\n').filter(Boolean).map(line => {
    try { return JSON.parse(line); } catch { return null; }
  }).filter(entry => entry && entry.run === runCode);
}

/** 等待异步落盘的收件日志出现指定结论。 */
async function waitForReceiptLog(runCode, predicate, message, timeout = 3000) {
  const deadline = Date.now() + timeout;
  let entries = [];
  while (Date.now() < deadline) {
    entries = await receiptLogEntries(runCode);
    if (entries.some(predicate)) return entries;
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.fail(message);
}

/** 每次执行使用独立轮次和任务短码，避免历史日志、旧收件状态影响本次计数断言。 */
function outputLimitIdentity() {
  const run = randomUUID().replaceAll('-', '');
  const task = randomUUID().replaceAll('-', '');
  return {runId: `drama-pipeline-${run}`, runCode: run.slice(0, 6).toUpperCase(),
    taskId: task, taskCode: task.slice(0, 6).toUpperCase()};
}

/** 输出上限收件的公共测试环境：真实插件执行、模拟平台与宿主事件。 */
function outputLimitHarness({label, runId, runCode, taskCode, taskId, childId = 'output-limit-child',
  taskSettings, dispatchSettings, registryPresent = false, sendError = null}) {
  const tools = new Map(), listeners = new Map(), sent = [], activations = [], submits = [];
  const receipts = [], fails = [];
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const originalFetch = globalThis.fetch;
  let stream, ended = false, online = true, sendAttempts = 0;
  const end = status => {
    if (ended) return;
    ended = true;
    if (!stream) return;
    stream.enqueue(event({...pending, status}));
    stream.close();
  };
  const registry = registryPresent ? {get: id => online && id === parent.id ? parent : null} : undefined;
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async sendMessage(_parent, _agent, parts) {
      sendAttempts += 1;
      if (sendError) throw sendError;
      sent.push(parts);
    },
    async startActivation(spec) { activations.push(spec); return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : key === 'agents' ? registry : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {
      task_id: taskId, agent: childId, run_code: runCode, task_code: taskCode, project: scope,
      ...(taskSettings ? {task_settings: taskSettings} : {}),
      ...(dispatchSettings ? {dispatch_settings: dispatchSettings} : {}),
      phase: 'production', production_stage: 'script', delivery: 'tool', name: '写剧本', outputs: ['script'],
    }});
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pending, receipts}});
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body));
      end('paused');
      return Response.json({ok: true, data: {}});
    }
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) {
      submits.push(JSON.parse(options.body));
      const receipt = {task_id: taskId, receipt_id: 'output-limit-receipt-1', phase: 'production'};
      receipts.push(receipt);
      return Response.json({ok: true, data: receipt});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  const emit = data => listeners.get('session/event')({id: childId}, data);
  return {
    tools, listeners, sent, activations, submits, receipts, fails, pending, childId, runId, runCode, taskCode, taskId,
    start: () => tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: label, signal: AbortSignal.timeout(5000)}),
    beginTurn: text => {
      emit({type: 'turn/start', data: {}});
      emit({type: 'user/message', data: {content: [{type: 'text', text}]}});
    },
    endTurn: (kind, text = '先分析一下') => {
      emit({type: 'assistant/message', data: {message: {content: [{type: 'text', text}]}}});
      emit({type: 'turn/end', data: {reason: {kind}}});
    },
    close: () => end('paused'),
    setOnline: value => { online = value; },
    get sendAttempts() { return sendAttempts; },
    restore: () => {
      // 用例中途断言失败时也要像正常收尾一样发暂停快照再关流：只关流并恢复真实请求，
      // 后台监督会把断流当成可重连中断，带着真实 fetch 继续跑，进程因此挂起。
      try { end('paused'); } catch { /* 流已关闭 */ }
      globalThis.fetch = originalFetch;
    },
  };
}

test('作者达到单回合输出上限时自动续写，续写后交回正文并取得回执', async () => {
  const {runId, runCode, taskCode, taskId} = outputLimitIdentity();
  const env = outputLimitHarness({label: 'output-limit-continue', runId, runCode, taskCode, taskId,
    taskSettings: {provided: true, provider: 'deepseek', model: 'thinking-x',
      reasoning_state: 'auto'},
    dispatchSettings: {requested: {provider: 'deepseek', model: 'thinking-x', reasoning_state: 'auto'},
      effective: {provider: 'deepseek', model: 'thinking-x', reasoning_state: 'auto', verified: 'verified'},
      authorization_source: null, scope: 'run', dispatched_at: 1797310000, verification: 'verified'}});
  try {
    const running = env.start();
    await waitFor(() => env.activations.length === 1, '输出上限用例没有创建作者会话');
    // 初次创建作者时同样走 startActivation：自动强度按自动交给宿主，不伪造成某个等级；
    // 任务说明同时如实写明“思考强度 自动”。
    assert.equal(env.activations[0].childId, env.childId);
    assert.equal(env.activations[0].agentOptions.provider, 'deepseek');
    assert.equal(env.activations[0].agentOptions.model, 'thinking-x');
    assert.equal(env.activations[0].agentOptions.reasoningEffort, undefined,
      '自动强度不强行写成 high；子会话继承由宿主按父会话解析');
    assert.match(env.activations[0].prompt[0].text, /思考强度 自动/);
    assert.match(env.activations[0].prompt[0].text,
      /派工记录：发起 .*服务商 deepseek.*模型 thinking-x.*思考强度 自动/);
    assert.match(env.activations[0].prompt[0].text,
      /实际 .*服务商 deepseek.*模型 thinking-x.*思考强度 自动/);
    assert.doesNotMatch(env.activations[0].prompt[0].text, /\[object Object\]/,
      '派工记录应显示实际设置，不能是占位对象文本');
    env.beginTurn(`"task_id":"${env.taskId}"`);
    env.endTurn('max-tokens', '这一回合只写了分析');
    await waitFor(() => env.sent.length === 1, '作者达到输出上限后没有自动续写');
    const continuation = env.sent[0][0].text;
    assert.match(continuation, new RegExp(`任务编号:${env.taskId}`), '续写消息必须带原任务编号');
    assert.match(continuation, /本回合直接完成并交回完整正文/);
    assert.match(continuation, /直接输出最终完整正文/);
    assert.match(continuation, /不重复已读资料、不在正文前展开长分析/);
    assert.match(continuation, /不能完成则说明已完成范围与剩余部分/);
    assert.match(continuation, /woai_submit_director_task/);
    env.beginTurn(continuation);
    const receipt = await env.tools.get('woai_submit_director_task')
      .execute({result: {script: '完整正文'}}, {agent: {id: env.childId}, signal: AbortSignal.timeout(2000)});
    assert.equal(receipt.receipt_id, 'output-limit-receipt-1');
    env.endTurn('completed', '已交稿');
    // 续写后的正常完成回合按已有回执收尾；成功结论在收到回执时已记录，不再要求输出上限检测日志。
    await waitForReceiptLog(env.runCode, entry => entry.step === 'existing_receipt',
      '续写后正常完成没有核对到已有回执');
    env.close();
    const result = await running;
    assert.equal(result.status, 'paused');
    assert.equal(env.fails.length, 0, '自动续写后成功收稿不应判失败');
    assert.equal(env.submits.length, 1, '正文只提交一次');
    assert.equal(env.receipts.length, 1, '回执只有一份');
    const entries = await receiptLogEntries(env.runCode);
    const outputEntries = entries.filter(entry => entry.operation === 'output_limit');
    for (const entry of outputEntries) {
      assert.equal(entry.counts_as_delivery, false, '输出上限日志不计作交付');
      for (const key of ['body', 'content', 'raw', 'text', 'payload', 'message']) {
        assert.equal(Object.hasOwn(entry, key), false, `输出上限日志不得包含正文（${key}）`);
      }
    }
    const continueEntry = outputEntries.find(entry => entry.step === 'output_limit_continue');
    assert.equal(continueEntry.continuation_count, 1);
    assert.equal(continueEntry.send_result, 'sent');
    const successEntry = outputEntries.find(entry => entry.step === 'output_limit_success');
    assert.equal(successEntry.continuation_count, 1);
    assert.equal(successEntry.result, 'received');
    assert.equal(successEntry.reason_code, 'OUTPUT_LIMIT_RECOVERED');
  } finally {
    env.restore();
  }
});

test('作者连续达到输出上限时自动续写两次后按输出上限失败，不记成用户叫停', async () => {
  const {runId, runCode, taskCode, taskId} = outputLimitIdentity();
  const env = outputLimitHarness({label: 'output-limit-exhausted', runId, runCode, taskCode, taskId});
  try {
    const running = env.start();
    await waitFor(() => env.activations.length === 1, '输出上限用例没有创建作者会话');
    env.beginTurn(`"task_id":"${env.taskId}"`);
    env.endTurn('max-tokens');
    await waitFor(() => env.sent.length === 1, '第一次输出上限后没有自动续写');
    env.beginTurn(env.sent[0][0].text);
    env.endTurn('max-tokens');
    await waitFor(() => env.sent.length === 2, '第二次输出上限后没有继续自动续写');
    env.beginTurn(env.sent[1][0].text);
    env.endTurn('max-tokens');
    const result = await running;
    assert.equal(result.status, 'paused');
    assert.equal(env.sent.length, 2, '同一任务同一派工代次最多自动续写两次');
    assert.equal(env.fails.length, 1);
    const failure = env.fails[0];
    assert.equal(failure.reason_kind, 'output_limit', '用尽后按输出上限失败，不记成用户叫停');
    assert.notEqual(failure.reason_kind, 'user_stop');
    assert.notEqual(failure.reason_kind, 'host_cancel');
    assert.match(failure.error, /已自动续写 2 次/);
    assert.match(failure.error, /非用户叫停/);
    assert.match(failure.error, /失败步骤/);
    assert.match(failure.error, /待补交范围/);
    assert.match(failure.error, /恢复入口/);
    await waitForReceiptLog(env.runCode, entry => entry.step === 'output_limit_exhausted',
      '续写用尽没有记录失败结论');
    const entries = await receiptLogEntries(env.runCode);
    const outputEntries = entries.filter(entry => entry.operation === 'output_limit');
    assert.equal(outputEntries.filter(entry => entry.step === 'output_limit_detected').length, 3);
    assert.equal(outputEntries.filter(entry => entry.step === 'output_limit_continue').length, 2);
    assert.equal(outputEntries.filter(entry => entry.step === 'output_limit_exhausted').length, 1);
    assert.equal(outputEntries.some(entry => entry.step === 'output_limit_success'), false);
    assert.ok(outputEntries.every(entry => entry.counts_as_delivery === false));
    assert.equal(env.submits.length, 0);
  } finally {
    env.restore();
  }
});

test('平台已有正式回执后作者才达到输出上限，只确认回执，不续写也不重复收稿', async () => {
  const {runId, runCode, taskCode, taskId} = outputLimitIdentity();
  const env = outputLimitHarness({label: 'output-limit-existing-receipt', runId, runCode, taskCode, taskId});
  try {
    const running = env.start();
    await waitFor(() => env.activations.length === 1, '输出上限用例没有创建作者会话');
    const receipt = await env.tools.get('woai_submit_director_task')
      .execute({result: {script: '完整正文'}}, {agent: {id: env.childId}, signal: AbortSignal.timeout(2000)});
    assert.equal(receipt.receipt_id, 'output-limit-receipt-1');
    assert.equal(env.submits.length, 1);
    env.beginTurn(`"task_id":"${env.taskId}"`);
    env.endTurn('max-tokens', '提交后继续分析');
    await waitForReceiptLog(env.runCode,
      entry => entry.step === 'output_limit_detected' && entry.reason_code === 'OUTPUT_LIMIT_RECEIPT_EXISTS',
      '已有回执时达到输出上限没有登记回执确认');
    env.close();
    await running;
    assert.equal(env.sent.length, 0, '已有回执不应再自动续写');
    assert.equal(env.submits.length, 1, '不得重复提交正文');
    assert.equal(env.receipts.length, 1, '不得产生第二份回执');
    assert.equal(env.fails.length, 0, '已有回执不应判失败');
    const entries = (await receiptLogEntries(env.runCode)).filter(entry => entry.operation === 'output_limit');
    assert.equal(entries.some(entry => entry.step === 'output_limit_continue'), false);
    const successEntry = entries.find(entry => entry.step === 'output_limit_success');
    assert.equal(successEntry.continuation_count, 0);
    assert.equal(successEntry.result, 'received');
    assert.equal(successEntry.counts_as_delivery, false);
  } finally {
    env.restore();
  }
});

test('负责人与树根都不在线时，作者达到输出上限按输出上限失败而不是假成功', async () => {
  const {runId, runCode, taskCode, taskId} = outputLimitIdentity();
  const env = outputLimitHarness({label: 'output-limit-offline', runId, runCode, taskCode, taskId,
    registryPresent: true});
  try {
    const running = env.start();
    await waitFor(() => env.activations.length === 1, '输出上限用例没有创建作者会话');
    env.setOnline(false);
    env.beginTurn(`"task_id":"${env.taskId}"`);
    env.endTurn('max-tokens');
    const result = await running;
    assert.equal(result.status, 'paused');
    assert.equal(env.sent.length, 0);
    assert.equal(env.fails.length, 1);
    assert.equal(env.fails[0].reason_kind, 'output_limit');
    assert.match(env.fails[0].error, /负责人与树根均不在线/);
    assert.match(env.fails[0].error, /非用户叫停/);
    assert.match(env.fails[0].error, /恢复入口/);
    await waitForReceiptLog(env.runCode, entry => entry.step === 'output_limit_send',
      '无人可续写时没有登记发送结论');
    const sendEntry = (await receiptLogEntries(env.runCode))
      .find(entry => entry.step === 'output_limit_send' && entry.operation === 'output_limit');
    assert.equal(sendEntry.send_result, 'no_sender');
    assert.equal(sendEntry.reason_code, 'OUTPUT_LIMIT_NO_SENDER');
    assert.equal(sendEntry.counts_as_delivery, false);
  } finally {
    env.restore();
  }
});

test('自动续写发送失败时按输出上限失败收口，保留原因且不假称已续写', async () => {
  const {runId, runCode, taskCode, taskId} = outputLimitIdentity();
  const env = outputLimitHarness({label: 'output-limit-send-failure', runId, runCode, taskCode, taskId,
    sendError: new Error('续写消息被宿主拒绝')});
  try {
    const running = env.start();
    await waitFor(() => env.activations.length === 1, '输出上限用例没有创建作者会话');
    env.beginTurn(`"task_id":"${env.taskId}"`);
    env.endTurn('max-tokens');
    const result = await running;
    assert.equal(result.status, 'paused');
    assert.equal(env.sendAttempts, 1, '应尝试发送一次续写消息');
    assert.equal(env.fails.length, 1);
    assert.equal(env.fails[0].reason_kind, 'output_limit');
    assert.match(env.fails[0].error, /自动续写发送失败/);
    assert.match(env.fails[0].error, /非用户叫停/);
    assert.match(env.fails[0].error, /续写消息被宿主拒绝/);
    assert.match(env.fails[0].error, /待补交范围/);
    await waitForReceiptLog(env.runCode, entry => entry.step === 'output_limit_send',
      '续写发送失败没有登记发送结论');
    const entries = (await receiptLogEntries(env.runCode)).filter(entry => entry.operation === 'output_limit');
    const sendEntry = entries.find(entry => entry.step === 'output_limit_send');
    assert.equal(sendEntry.send_result, 'failed');
    assert.equal(sendEntry.reason_code, 'OUTPUT_LIMIT_SEND_FAILED');
    assert.equal(entries.some(entry => entry.step === 'output_limit_continue'), false,
      '发送失败不得记成已续写');
    assert.ok(entries.every(entry => entry.counts_as_delivery === false));
  } finally {
    env.restore();
  }
});

test('派工前核对当前对话实际加载的插件版本与后端兼容范围', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const requests = [];
  apply({get: name => name === 'subagents' ? {rootOf: agent => agent} : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') {
      return Response.json({token: 'test', plugin_compat: {
        min_plugin_version: '1.6.3', max_plugin_version: '1.6.9',
        max_is_inclusive: true, compatible_major: 1}});
    }
    requests.push(path);
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    await assert.rejects(
      tools.get('woai_run_director_workflow').execute({...scope, script_document_id: 'doc', revision: 1},
        {agent: parent, rootCallId: 'version-check', signal: AbortSignal.timeout(2000)}),
      error => new RegExp(`当前对话实际加载的短剧插件版本为 ${version.replaceAll('.', '\\.')}`).test(error.message)
        && /1\.6\.3 至 1\.6\.9/.test(error.message) && /重新加载插件/.test(error.message)
        && /新开对话/.test(error.message) && /最深层级/.test(error.message),
      '插件版本超出兼容范围时应说明需重载插件、重启宿主或新开对话，并保留层级限制口径');
    assert.deepEqual(requests, [], '版本不兼容时不能继续调用平台接口派工');
    // 主版本不一致同样不兼容（兼容范围的 compatible_major 是字符串）。
    globalThis.fetch = async url => {
      const path = new URL(url).pathname;
      if (path === '/api/bootstrap') {
        return Response.json({token: 'test', plugin_compat: {
          min_plugin_version: '1.0.0', max_plugin_version: '1.99.99',
          max_is_inclusive: true, compatible_major: '2'}});
      }
      requests.push(path);
      throw new Error(`Unexpected endpoint ${path}`);
    };
    await assert.rejects(
      tools.get('woai_get_drama_workflow').execute({},
        {agent: parent, rootCallId: 'version-major', signal: AbortSignal.timeout(2000)}),
      error => /主版本 2/.test(error.message) && /重新加载插件/.test(error.message));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('兼容范围内的插件正常受理，并在受理结果显示实际加载版本', async () => {
  const tools = new Map();
  const jobs = fakeJobs();
  const runId = `drama-pipeline-${'0'.repeat(32)}`;
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  let stream;
  const originalFetch = globalThis.fetch;
  apply({get: name => name === 'subagents' ? {rootOf: agent => agent} : name === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') {
      return Response.json({token: 'test', build_version: '0.5', workflow_version: '1.6.2',
        plugin_compat: {min_plugin_version: '1.0.0', max_plugin_version: '1.99.99',
          max_is_inclusive: true, compatible_major: '1', rule: '插件主版本须为 1'}});
    }
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const accepted = await tools.get('woai_run_director_workflow')
      .execute({...scope, script_document_id: 'doc-1', revision: 1},
        {agent: parent, rootCallId: 'compatible-plugin', signal: AbortSignal.timeout(5000)});
    assert.equal(accepted.accepted, true);
    assert.equal(accepted.plugin_version, version, '受理结果应显示当前对话实际加载的插件版本');
    await waitFor(() => stream, '后台监督没有订阅轮次事件');
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    const outcome = await jobs.get(accepted.job_id).hooks.done;
    assert.equal(outcome.status, 'completed');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('放行任务附可直接填写的交稿示例：终稿与逐处修订二选一，空对象与空数组区分', () => {
  const task = {task_id: 'release-task', phase: 'release', delivery: 'tool',
    issues: [{id: '3.1'}, {id: '4.2'}]};
  const message = taskMessage(`drama-pipeline-${'7'.repeat(32)}`, parent.id, task);
  assert.match(message, /完整终稿/);
  assert.match(message, /逐处修订/);
  assert.match(message, /design 与 changes 只能选一项/);
  assert.match(message, /"self_checked": true/);
  assert.match(message, /"resolutions": \{"3\.1"/, '有问题时示例要预列实际编号');
  assert.match(message, /"4\.2"/);
  assert.match(message, /没有问题才用空对象/);
  const quiet = taskMessage('run', parent.id, {...task, issues: []});
  assert.match(quiet, /"resolutions": \{\}/, '没有问题时示例用空对象，不用空数组');
  assert.doesNotMatch(quiet, /"resolutions": \[\]/);
  assert.match(quiet, /不要写成空数组/);
  const production = taskMessage('run', parent.id,
    {task_id: 'p-task', phase: 'production_release', production_stage: 'script', delivery: 'tool'});
  assert.match(production, /无修改：\{"self_checked": true/);
  assert.match(production, /逐处修改/);
  assert.match(production, /全文替换/);
});

test('只检查始终检查本次正文：旧回执不能代替检查，并提示仍需返回完整正文', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'b'.repeat(32)}`;
  const taskId = 'c'.repeat(32);
  const childId = 'document-check-child';
  const snapshot = [{no: 1, duration: 4}];
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const checks = [];
  let stream;
  let claimed = 0;
  const originalFetch = globalThis.fetch;
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      claimed += 1;
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'production', production_stage: 'script', delivery: 'document', name: '写剧本',
        outputs: ['script'], segment_snapshot: snapshot}});
    }
    if (path.endsWith('/check')) {
      const body = JSON.parse(options.body);
      checks.push(body);
      if (Array.isArray(body.result?.resolutions)) {
        return Response.json({ok: false, error: {code: 'INVALID_ARGUMENT', message: '交稿格式不正确',
          field: 'resolutions', reason: '没有问题应写空对象', received: [], expected: {},
          example: '"resolutions":{}'}});
      }
      // 平台按旧回执回复：插件不能把 received 当成“本次检查通过”。
      return Response.json({ok: true, data: {valid: true, received: true,
        receipt: {task_id: taskId, receipt_id: 'old-receipt'}}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'check-old-receipt', signal: AbortSignal.timeout(5000)});
    await waitFor(() => claimed === 1, '检查任务没有派给子会话');
    const submit = tools.get('woai_submit_director_task');
    const child = {id: childId};
    const checked = await submit.execute({result: {script: '正文'}, check_only: true},
      {agent: child, signal: AbortSignal.timeout(2000)});
    assert.equal(checked.check_passed, false, '已收稿的旧回执不能当作本次检查通过');
    assert.equal(checked.already_received, true);
    assert.match(checked.status_text, /旧回执|已收稿/);
    assert.match(checked.note, /完整.*正文/, '文档类任务只检查时仍需返回完整正文');
    await assert.rejects(
      submit.execute({result: {resolutions: []}, check_only: true},
        {agent: child, signal: AbortSignal.timeout(2000)}),
      error => /字段路径：resolutions/.test(error.message)
        && /收到的内容或类型：数组/.test(error.message) && /预期结构：\{\}/.test(error.message)
        && /局部正确示例/.test(error.message),
      '格式退回要给出字段路径、收到类型、预期结构和局部正确示例');
    assert.equal(checks.length, 2, '第二次检查必须真的检查新正文，不能凭旧回执短路');
    assert.deepEqual(checks[1].result, {resolutions: []});
    assert.equal(checks[0].agent, childId);
    assert.equal(checks[0].conversation, childId, '用宿主可信的当前会话身份提交，不填根会话');
    assert.deepEqual(checks[0].segment_snapshot, snapshot, '只检查也应带上本任务的分镜段落清单快照');
    if (stream) {
      stream.enqueue(event({...pending, status: 'paused'}));
      stream.close();
    }
    await running;
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('正式交稿先自动检查再写入，并区分检查通过、已收稿和放行', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'8'.repeat(32)}`;
  const taskId = '9'.repeat(32);
  const childId = 'formal-submit-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const calls = [];
  let stream;
  let claimed = 0;
  const originalFetch = globalThis.fetch;
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      claimed += 1;
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'production', production_stage: 'script', delivery: 'tool', name: '写剧本', outputs: ['script']}});
    }
    // 旧服务端没有监督登记入口：本用例只核对交稿前的检查与写入顺序。
    if (path.endsWith('/watch')) return Response.json({ok: false, error: {code: 'UNSUPPORTED', message: 'watch not enabled'}}, {status: 404});
    calls.push([path.split('/').at(-1), JSON.parse(options.body)]);
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) {
      return Response.json({ok: true, data: {task_id: taskId, receipt_id: 'r-1', phase: 'production'}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'formal-check', signal: AbortSignal.timeout(5000)});
    await waitFor(() => claimed === 1, '正式交稿任务没有派给子会话');
    const receipt = await tools.get('woai_submit_director_task')
      .execute({result: {script: '正文'}}, {agent: {id: childId}, signal: AbortSignal.timeout(2000)});
    assert.deepEqual(calls.map(item => item[0]), ['check', 'submit'], '正式写入前必须先自动检查本次正文');
    assert.deepEqual(calls[0][1].result, {script: '正文'});
    assert.equal(receipt.receipt_id, 'r-1');
    assert.match(receipt.status_text, /已收稿/, '收稿后应明确说明已取得回执而不是只写检查通过');
    if (stream) {
      stream.enqueue(event({...pending, status: 'paused'}));
      stream.close();
    }
    await running;
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('作者会话无法恢复时最多自动重建一次，跨重连保留结果并登记失败步骤与待补交范围', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'d'.repeat(32)}`;
  const taskId = 'e'.repeat(32);
  const childId = 'lost-author-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const activations = [];
  const fails = [];
  let events = 0;
  let current;
  const originalFetch = globalThis.fetch;
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation(spec) { activations.push(spec); return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const openEvents = () => new Response(new ReadableStream({start(controller) {
    current = controller;
    controller.enqueue(event(pending));
  }}), {headers: {'content-type': 'text/event-stream'}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start') || path.endsWith(`/director-run/${runId}/resume`)) {
      return Response.json({ok: true, data: pending});
    }
    if (path.includes('/director-events/')) {
      events += 1;
      // 第一次订阅给出执行中状态；本次断线重连的请求全部失败；再次续跑时重新订阅。
      if (events >= 2 && events <= 4) throw new Error('网络中断');
      return openEvents();
    }
    if (path.endsWith('/claim')) {
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'release', delivery: 'tool', name: '推进剧本', outputs: ['script']}});
    }
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const first = tool.execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'rebuild-limit-1', signal: AbortSignal.timeout(5000)});
    await waitFor(() => activations.length === 1, '原作者会话不可用时没有按原责任人重建');
    assert.equal(activations[0].childId, childId, '重建会话沿用平台登记的原责任人编号');
    assert.equal(activations[0].replaces, childId, '重建要登记与原会话的替代关系');
    current.close();
    const disconnected = await first;
    assert.equal(disconnected.status, 'disconnected');
    assert.match(disconnected.failed_step, /订阅|收稿/);
    // 跨重连后再次续跑同一轮次：仍要派工，但不能自动重建第二次。
    const second = tool.execute({run_id: runId},
      {agent: parent, rootCallId: 'rebuild-limit-2', signal: AbortSignal.timeout(5000)});
    await waitFor(() => fails.length === 1, '再次无法投递时没有登记失败原因');
    assert.equal(activations.length, 1, '同一任务跨重连只允许自动重建一次');
    assert.equal(fails[0].reason_kind, 'disconnect');
    assert.match(fails[0].error, /已自动重建过一次/);
    assert.match(fails[0].error, /失败步骤/);
    assert.match(fails[0].error, /待补交范围/);
    assert.match(fails[0].error, /原始错误/);
    current.enqueue(event({...pending, status: 'paused'}));
    current.close();
    const result = await second;
    assert.equal(result.status, 'paused');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('六位编号可在派工与交稿入口直接引用任务和交接', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const resumed = [];
  apply({get: key => key === 'subagents' ? {rootOf: agent => agent} : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/resume')) {
      resumed.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {run_id: 'K7M4Q9', code: 'K7M4Q9', status: 'released',
        stage: 'script', project_id: scope.project_id, episode_id: scope.episode_id}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const result = await tools.get('woai_run_director_workflow').execute({run_id: 'K7M4Q9'},
      {agent: parent, rootCallId: 'six-digit', signal: AbortSignal.timeout(2000)});
    assert.equal(result.code, 'K7M4Q9', '六位轮次编号可直接用于续跑并原样交给平台');
    assert.equal(resumed[0].dispatcher, parent.id, '续跑应带上平台可选的当前调度者身份');
    const message = taskMessage('K7M4Q9', parent.id,
      {task_id: 'A2B3C4', task_code: 'B3C4D5', handoff_code: 'C4D5E6', phase: 'production',
        production_stage: 'script', delivery: 'tool', outputs: ['script']}, {runCode: 'K7M4Q9'});
    assert.match(message, /"run_code":"K7M4Q9"/);
    assert.match(message, /"task_code":"B3C4D5"/);
    assert.match(message, /"handoff_code":"C4D5E6"/);
    assert.match(message, /六位编号可直接用于两个入口/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('接管、独立审核交接、旧回执纠正与缺料等待按平台契约透传 dispatcher 和新字段', async () => {
  const tools = new Map();
  const originalFetch = globalThis.fetch;
  const calls = [];
  const native = {rootOf: () => parent, resolveMaxDepth: () => 2};
  const agents = new Map(['session-b', 'reviewer-1'].map(id => [id, {id, status: 'idle'}]));
  apply({get: key => ({subagents: native, agents})[key], on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = options.body ? JSON.parse(options.body) : {};
    calls.push([path, body]);
    if (path.endsWith('/query')) return Response.json({ok: true, data: []});
    if (path.endsWith('/takeover')) return Response.json({ok: true, data: {run_id: 'K7M4Q9',
      dispatcher: 'session-a', takeovers: 1, reused: false, status: 'running',
      dispatch_owner: 'session-a'}});
    if (path.endsWith('/transfer')) return Response.json({ok: true, data: {status: 'waiting',
      missing: ['缺少原作者关联'], missing_kinds: ['author_link'],
      continue: {action: 'resume', run_id: 'K7M4Q9', note: '请原负责人继续'}}});
    if (path.endsWith('/correct')) return Response.json({ok: true, data: {correction: {id: 'fix-1',
      detected_kinds: ['placeholder'], detected_mismatch: true}, downstream_recheck: ['分镜']}});
    if (path.endsWith('/need_material')) return Response.json({ok: true, data: {status: 'running'}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const run = args => tool.execute(args,
      {agent: parent, rootCallId: 'platform-contract', signal: AbortSignal.timeout(2000)});
    await run({action: 'overview', project_id: scope.project_id});
    const takeover = await run({action: 'takeover', run_id: 'K7M4Q9', dispatcher: 'session-b'});
    assert.equal(takeover.dispatch_owner, 'session-a', '接管结果原样展示当前调度者');
    const transfer = await run({action: 'transfer', run_id: 'K7M4Q9', dispatcher: 'reviewer-1',
      author_session_id: 'child-1', expected_revision: 3});
    assert.deepEqual(transfer.missing, ['缺少原作者关联']);
    assert.deepEqual(transfer.continue, {action: 'resume', run_id: 'K7M4Q9',
      note: '请原负责人继续'}, '交接缺依据时把 waiting 与继续入口原样展示');
    const correct = await run({action: 'correct', run_id: 'K7M4Q9', task_id: 'A2B3C4',
      invalid_kind: 'placeholder', invalid_scope: {clauses: ['3.1']}, reason: '占位回执',
      expected_receipt_id: 'r1'});
    assert.equal(correct.correction.id, 'fix-1');
    assert.deepEqual(correct.correction.detected_kinds, ['placeholder']);
    assert.match(correct.note, /人工复核/, '人工声明与平台识别不一致时要提示复核');
    const need = await run({action: 'need_material', run_id: 'K7M4Q9', task_id: 'A2B3C4',
      missing: ['导演分析稿'], clauses: ['B']});
    assert.equal(need.status, 'running');
    const byPath = Object.fromEntries(calls.map(([path, body]) => [path.split('/').at(-1), body]));
    assert.equal(byPath.takeover.dispatcher, 'session-b', '接管要带新的调度者身份');
    assert.equal(byPath.takeover.requested_by, parent.id);
    assert.equal(byPath.takeover.delegate_capable, true);
    assert.deepEqual(byPath.takeover.target_resolution, {
      agent_id: 'session-b', delegate_capable: true, verified: true, source: 'host_agent_registry'});
    assert.equal(byPath.transfer.dispatcher, 'reviewer-1', '独立审核交接要带接手人身份');
    assert.equal(byPath.transfer.requested_by, parent.id);
    assert.equal(byPath.transfer.author_session_id, 'child-1');
    assert.equal(byPath.transfer.expected_revision, 3);
    assert.equal(byPath.correct.invalid_kind, 'placeholder');
    assert.deepEqual(byPath.correct.invalid_scope, {clauses: ['3.1']});
    assert.equal(byPath.correct.expected_receipt_id, 'r1');
    assert.deepEqual(byPath.need_material.missing, ['导演分析稿']);
    assert.deepEqual(byPath.need_material.clauses, ['B']);
    const query = calls.find(([path]) => path.endsWith('/query'));
    assert.equal(query[1].dispatcher, parent.id, '运行一览也要带宿主实际调度者');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('交稿工具透传纠正编号，缺料退回显示等补料而不算交稿失败', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'e'.repeat(32)}`;
  const taskId = 'f'.repeat(32);
  const childId = 'correction-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const checks = [];
  let stream;
  let claimed = 0;
  const originalFetch = globalThis.fetch;
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      claimed += 1;
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'production_review', production_stage: 'storyboard', delivery: 'tool',
        name: '分镜审核', outputs: ['verdict'], correction_id: 'fix-9'}});
    }
    if (path.endsWith('/check')) {
      checks.push(JSON.parse(options.body));
      return Response.json({ok: false, error: {code: 'INVALID_ARGUMENT', message: '缺少必要资料',
        waiting_material: ['导演分析稿 B 组'], missing_kinds: ['material']}});
    }
    if (path.endsWith('/submit')) throw new Error('缺料退回不应继续正式提交');
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'storyboard'},
      {agent: parent, rootCallId: 'correction-waiting', signal: AbortSignal.timeout(5000)});
    await waitFor(() => claimed === 1, '纠正补交任务没有派给子会话');
    const result = await tools.get('woai_submit_director_task').execute({result: {verdict: 'pass'}},
      {agent: {id: childId}, signal: AbortSignal.timeout(2000)});
    assert.equal(result.valid, false);
    assert.deepEqual(result.waiting_material, ['导演分析稿 B 组']);
    assert.match(result.status_text, /等补料/);
    assert.match(result.status_text, /不算交稿失败/);
    assert.equal(checks[0].correction_id, 'fix-9', '纠正后的补交要带纠正编号');
    if (stream) {
      stream.enqueue(event({...pending, status: 'paused'}));
      stream.close();
    }
    await running;
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('插件重启后没有绑定：先按作者身份和任务短码恢复派工，再用恢复出的调度会话交稿', async () => {
  const tools = new Map();
  const posts = [];
  const driver = 'restored-driver-session';
  const author = 'restored-author-child';
  const runCode = 'K7M4Q9';
  const taskCode = 'A2B3C4';
  const fullRunId = `drama-pipeline-${'a'.repeat(32)}`;
  const originalFetch = globalThis.fetch;
  const native = {rootOf: () => parent, resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body);
    posts.push([path.split('/').at(-1), body]);
    if (path.endsWith('/recover')) {
      assert.equal(new URL(url).pathname.includes(`/${taskCode}/recover`), true, '只给任务短码也要能定位所属轮次');
      assert.equal(body.conversation, author, '恢复请求用宿主可信的当前会话身份，不用根会话');
      assert.equal(body.agent, author);
      assert.equal(body.dispatcher, undefined, '未知绑定时不带 dispatcher');
      return Response.json({ok: true, data: recoveryView({runId: fullRunId,
        runCode, taskId: 'c'.repeat(32), taskCode, author, conversation: driver})});
    }
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/submit')) return Response.json({ok: true, data: {receipt_id: 'r1',
      status: 'received'}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    assert.match(result.status_text, /已收稿/);
    assert.deepEqual(posts.map(([name]) => name), ['recover', 'stage', 'check', 'submit'],
      '无绑定时先恢复定位轮次与交付方式，再按当前会话身份登记暂存、检查并正式写入');
    const check = posts.find(([name]) => name === 'check');
    assert.equal(check[1].conversation, author, '交稿用实际提交人自己的会话身份，不填根会话或旧对话号');
    assert.notEqual(check[1].conversation, parent.id, '根会话不再作为默认归属');
    assert.notEqual(check[1].conversation, driver, '恢复出的调度会话只用于成果展示与绑定，不冒充提交身份');
    assert.equal(check[1].task_id, 'c'.repeat(32), '任务短码补齐为平台内部任务编号');
    assert.equal(check[1].agent, author, '实际提交人身份随请求传给平台');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(fullRunId);
  }
});

test('分镜整篇交稿随交段落清单快照，冲突时提示当前修订、段数和首处差异', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'f'.repeat(32)}`;
  const taskId = 'a'.repeat(32);
  const childId = 'storyboard-child';
  const snapshot = [{no: 1, duration: 4}];
  const pending = {...scope, run_id: runId, status: 'running', stage: 'storyboard', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const uploads = [];
  const failures = [];
  let stream;
  const originalFetch = globalThis.fetch;
  const candidate = JSON.stringify({首部: {}, 场: []});
  const live = {id: childId, status: 'idle', ctx: {tools: {restrict() { return () => {}; }}}};
  const session = {events: [
    {type: 'turn/start', data: {}},
    {type: 'user/message', data: {content: [{type: 'text', text: `"task_id":"${taskId}"`}]}},
    {type: 'assistant/message', data: {message: {content: [{type: 'text', text: candidate}]}}},
    {type: 'turn/end', data: {reason: {kind: 'completed'}}},
  ], [Symbol.dispose]() {}};
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    sendMessage: async () => { throw new Error('已有会话时不应重新发送'); },
    async startActivation() { throw new Error('已有会话时不应重建'); }};
  apply({get: key => key === 'subagents' ? native : key === 'agents' ? new Map([[childId, live]])
    : key === 'sessionQuery' ? {observeSession: async () => session} : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {task_id: taskId, agent: childId,
      project: scope, phase: 'production_revision', production_stage: 'storyboard', delivery: 'document',
      name: '分镜修订', outputs: ['storyboard'], storyboard_segments: snapshot}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true,
      data: {...pending, receipts: []}});
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) {
      uploads.push(JSON.parse(options.body));
      return Response.json({ok: false, error: {code: 'STORYBOARD_SYNC_CONFLICT',
        message: '分镜稿与结构化分镜段不一致，请先核对段号、顺序和时长',
        current_revision: 12, original_segment_count: 0, current_segment_count: 10,
        first_mismatch: {kind: 'length', index: 0, position: 1, segment_no: 2,
          expected: null, actual: {no: 2, duration: 4}, expected_count: 0, actual_count: 10},
        full_list: {tool: 'query_drama', action: 'detail', resource: 'segment'}}});
    }
    if (path.endsWith('/fail')) {
      failures.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'storyboard'},
      {agent: parent, rootCallId: 'storyboard-snapshot', signal: AbortSignal.timeout(5000)});
    await waitFor(() => failures.length === 1, '分镜段落清单冲突没有登记到平台');
    assert.deepEqual(uploads[0].storyboard_segments, snapshot, '整篇交稿要带本次领取的段落清单快照');
    assert.equal(failures[0].reason_kind, 'rejected');
    assert.match(failures[0].error, /当前修订：12/);
    assert.match(failures[0].error, /原段数：0/);
    assert.match(failures[0].error, /当前段数：10/);
    assert.match(failures[0].error, /首处差异：第 1 段起段数不同/);
    if (stream) {
      stream.enqueue(event({...pending, status: 'paused'}));
      stream.close();
    }
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    // 明确拒绝的失败记录按轮次留在 temp/，同固定编号的用例重跑前必须清掉，避免上次的拒稿命中本次新稿。
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 执行设置、授权、模型清单与收件去重

/** 主 Agent 当前选定的模型与宿主模型注册表；两个服务商下有一个同名模型。 */
function modelHost() {
  const calls = {catalog: 0};
  const llm = {
    listProviders: () => [{id: 'deepseek', name: 'DeepSeek'}, {id: 'other', name: '其他服务商'}],
    listModels: async provider => {
      calls.catalog += 1;
      if (provider === 'deepseek') {
        return [{id: 'deepseek-chat', name: 'DeepSeek Chat'},
          {id: 'thinking-x', name: '思考模型'}];
      }
      return [{id: 'same-name', name: '同名模型'}];
    },
    resolveModelInfo: async (provider, model) => {
      if (provider === 'other') throw new Error('该服务商能力接口当前不可用');
      if (model === 'thinking-x') {
        return {reasoning: {efforts: [{id: 'low', name: '低'}, {id: 'high', name: '高'}],
          defaultEffort: 'low'}};
      }
      return {};
    },
  };
  return {llm, calls};
}

/** 带当前模型选择的宿主 Agent；测试不使用真实宿主服务。 */
function modelAgent(options = {provider: 'deepseek', model: 'thinking-x', reasoningEffort: 'high'}) {
  return {id: 'main-chat', options};
}

/** 宽兼容范围的启动引导：这些用例只核对执行设置，不改变版本口径。 */
function bootstrap(extra = {}) {
  return Response.json({token: 'test', build_version: '0.5', workflow_version: '1.6.2',
    plugin_compat: {min_plugin_version: '1.0.0', max_plugin_version: '1.99.99',
      max_is_inclusive: true, compatible_major: '1'}, ...extra});
}

test('开工与续跑把主 Agent 选定的服务商、模型、思考强度和宿主模型清单交给平台', async () => {
  const tools = new Map();
  const requests = [];
  const {llm} = modelHost();
  const agent = modelAgent();
  const native = {rootOf: () => agent, resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? native : key === 'llm' ? llm : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    requests.push([path.split('/').pop(), JSON.parse(options.body)]);
    if (path.endsWith('/director-run/start') || path.endsWith('/resume')) {
      return Response.json({ok: true, data: {...scope, run_id: `drama-pipeline-${'3'.repeat(32)}`,
        status: 'paused', stage: 'script', receipts: [], active: []}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const result = await tool.execute({...scope, script_document_id: 'doc-1', revision: 1},
      {agent, rootCallId: 'settings-start', signal: AbortSignal.timeout(3000)});
    const start = requests.find(([name]) => name === 'start')[1];
    assert.deepEqual(start.task_settings, {
      provided: true, provider: 'deepseek', model: 'thinking-x', model_key: 'deepseek/thinking-x',
      reasoning_effort: 'high', reasoning_state: 'level', source: 'user',
      initiator: 'main-chat'}, '发起时保存主 Agent 选定的执行设置，阶段配置不能覆盖');
    const thinking = start.available_models.find(item => item.model === 'thinking-x');
    assert.equal(thinking.provider, 'deepseek');
    assert.deepEqual(thinking.levels, ['low', 'high'], '模型清单带上宿主返回的思考等级');
    assert.equal(thinking.supports_auto, true);
    assert.equal(thinking.supports_off, false);
    assert.equal(thinking.capabilities_known, true);
    const sameName = start.available_models.find(item => item.model === 'same-name');
    assert.equal(sameName.provider, 'other', '同名模型按服务商区分');
    assert.equal(sameName.capabilities_known, false, '能力接口不可用时不猜思考等级');
    assert.match(result.task_settings_text, /服务商 deepseek/);
    assert.match(result.task_settings_text, /模型 thinking-x/);
    assert.match(result.task_settings_text, /等级 high/);
    assert.equal(result.task_settings.task_settings?.provider ?? result.task_settings.provider,
      'deepseek', '受理结果显示发起设置');

    const resumed = await tool.execute({run_id: 'K7M4Q9'},
      {agent, rootCallId: 'settings-resume', signal: AbortSignal.timeout(3000)});
    const resume = requests.find(([name]) => name === 'resume')[1];
    for (const key of ['provided', 'provider', 'model', 'model_key', 'reasoning_effort',
      'reasoning_state', 'source', 'initiator']) {
      assert.equal(resume.task_settings[key], start.task_settings[key],
        `续作沿用发起设置（${key}），不重新猜模型`);
    }
    assert.ok(resume.available_models.length >= 2, '续跑同样刷新并提交宿主模型清单');
    assert.equal(resumed.status, 'paused');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('子会话发起任务时沿用树根会话当前设置，不把子会话自己的思考强度当成任务设置', async () => {
  const tools = new Map();
  const requests = [];
  const {llm} = modelHost();
  const root = {id: 'root-session', options: {provider: 'deepseek', model: 'thinking-x',
    reasoningEffort: 'off'}, model: {current: () => ({provider: 'deepseek', model: 'thinking-x'})}};
  const leader = {id: 'episode-leader', options: {provider: 'deepseek', model: 'thinking-x',
    reasoningEffort: 'high'}, model: {current: () => ({provider: 'deepseek', model: 'thinking-x',
    reasoningEffort: 'high'})}};
  const native = {rootOf: () => root, resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? native : key === 'llm' ? llm : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    requests.push([path.split('/').pop(), JSON.parse(options.body)]);
    if (path.endsWith('/director-run/start')) {
      return Response.json({ok: true, data: {...scope, run_id: `drama-pipeline-${'3'.repeat(32)}`,
        status: 'paused', stage: 'script', receipts: [], active: []}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    await tool.execute({...scope, script_document_id: 'doc-1', revision: 1},
      {agent: leader, rootCallId: 'root-settings-start', signal: AbortSignal.timeout(3000)});
    const start = requests.find(([name]) => name === 'start')[1];
    assert.equal(start.task_settings.provider, 'deepseek');
    assert.equal(start.task_settings.model, 'thinking-x');
    assert.equal(start.task_settings.reasoning_state, 'auto',
      '树根当前未显式指定强度，任务包按自动上报，不继承分集负责人的 high');
    assert.equal(start.task_settings.reasoning_effort, 'auto');
    assert.equal(start.task_settings.initiator, 'root-session',
      '发起人使用树根会话编号，说明任务由主对话设置发起');
    const thinking = start.available_models.find(item => item.model === 'thinking-x');
    assert.deepEqual(thinking.levels, ['low', 'high'],
      '模型清单也按树根当前模型读取，不取子会话的高思考选择');
    assert.equal(start.available_models.some(item => item.model === 'same-name'), true);

    await tool.execute({...scope, script_document_id: 'doc-1', revision: 1,
      model_provider: 'deepseek', model_name: 'deepseek-chat', reasoning_effort: 'low',
      model_scope: 'run', reason: '用户明确选择低思考模型'},
    {agent: leader, rootCallId: 'root-settings-authorization', signal: AbortSignal.timeout(3000)});
    const authorized = requests.filter(([name]) => name === 'start').at(-1)[1];
    assert.equal(authorized.task_settings.reasoning_state, 'auto', '任务设置仍是树根当前选择');
    assert.deepEqual(authorized.task_settings_authorization.target,
      {provider: 'deepseek', model: 'deepseek-chat', reasoning_effort: 'low'},
      '用户明确授权仍按原规则单独提交并覆盖');
    assert.equal(authorized.task_settings_authorization.scope, 'run');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('用户没有同时给出模型、等级和范围时不切换，只说明还缺哪一项', async () => {
  const tools = new Map();
  const requests = [];
  const {llm} = modelHost();
  const agent = modelAgent();
  const native = {rootOf: () => agent, resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? native : key === 'llm' ? llm : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    requests.push([path.split('/').pop(), JSON.parse(options.body)]);
    return Response.json({ok: true, data: {...scope, status: 'paused', receipts: [], active: []}});
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    // Agent 自己给了一个服务商不算用户授权：缺模型、等级和范围时拒绝，且不调用平台。
    await assert.rejects(
      tool.execute({...scope, script_document_id: 'doc-1', revision: 1, model_provider: 'other'},
        {agent, rootCallId: 'settings-partial', signal: AbortSignal.timeout(3000)}),
      error => /模型（model_name）/.test(error.message) && /思考强度（reasoning_effort）/.test(error.message)
        && /生效范围（model_scope）/.test(error.message) && /不能代替用户授权/.test(error.message));
    assert.deepEqual(requests, [], '缺授权目标时不能先调用平台开工');

    const result = await tool.execute({...scope, script_document_id: 'doc-1', revision: 1,
      model_provider: 'other', model_name: 'same-name', reasoning_effort: 'off',
      model_scope: 'run', reason: '用户选择改用备用服务商'},
    {agent, rootCallId: 'settings-full', signal: AbortSignal.timeout(3000)});
    const start = requests.find(([name]) => name === 'start')[1];
    const authorization = start.task_settings_authorization;
    assert.deepEqual(authorization.target,
      {provider: 'other', model: 'same-name', reasoning_effort: 'off'});
    assert.equal(authorization.scope, 'run');
    assert.equal(authorization.source, 'user');
    assert.equal(authorization.on_expiry, 'restore');
    assert.ok(Number.isInteger(authorization.authorized_at), '授权时间按平台口径用整数秒');
    assert.ok(authorization.authorized_at <= Math.floor(Date.now() / 1000));
    assert.equal(start.task_settings.reasoning_state, 'level', '切换目标与当前设置分开发送');
    assert.ok(result.task_settings_authorization, '受理结果展示授权来源与范围');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('平台在派工前判定目标模型不可用时原样展示阻塞项，保留轮次且不重试派工', async () => {
  const tools = new Map();
  const {llm} = modelHost();
  const agent = modelAgent();
  const paths = [];
  apply({get: key => key === 'subagents' ? {rootOf: () => agent, resolveMaxDepth: () => 2}
    : key === 'llm' ? llm : undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    paths.push(path);
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/director-run/start')) {
      return Response.json({ok: true, data: {...scope, status: 'blocked', blocked: [
        '目标模型 thinking-x 当前不可用，派工前已阻止；请让用户重新选择可用模型']}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const result = await tools.get('woai_run_director_workflow')
      .execute({...scope, script_document_id: 'doc-1', revision: 1},
        {agent, rootCallId: 'settings-blocked', signal: AbortSignal.timeout(3000)});
    assert.equal(result.status, 'blocked');
    assert.equal(result.status_label, '派工前核对未通过');
    assert.match(result.status_text, /执行设置核对未通过/);
    assert.match(result.status_text, /不会重试派工/);
    assert.match(result.status_text, /其他服务商或默认模型/);
    assert.deepEqual(result.blocked, ['目标模型 thinking-x 当前不可用，派工前已阻止；请让用户重新选择可用模型']);
    assert.ok(!paths.some(path => path.includes('director-events')), '阻塞时不得继续订阅事件或派工');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('恢复老轮次没有执行设置时先阻止派工，请用户明确指定而不是按阶段配置猜', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'4'.repeat(32)}`;
  const taskId = 'f'.repeat(32);
  const agent = {id: 'main-chat', options: {}};
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: 'legacy-child'}]};
  let stream;
  const fails = [];
  const activations = [];
  const native = {rootOf: () => agent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { activations.push('created'); return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      return Response.json({ok: true, data: {task_id: taskId, agent: 'legacy-child', project: scope,
        phase: 'production', production_stage: 'script', delivery: 'document', name: '写剧本',
        outputs: ['script'], task_settings: {provided: false, provider: null, model: null,
          reasoning_state: 'not_provided', source: 'unknown'}}});
    }
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'},
        {agent, rootCallId: 'legacy-settings', signal: AbortSignal.timeout(5000)});
    await waitFor(() => fails.length === 1, '缺执行设置时没有阻止派工');
    assert.match(fails[0].error, /没有返回本任务可用的发起执行设置/);
    assert.match(fails[0].error, /请让用户明确指定服务商、模型、思考强度和生效范围/);
    assert.match(fails[0].error, /不重试派工/);
    assert.deepEqual(activations, [], '缺执行设置时不得创建子会话按默认模型执行');
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    const result = await running;
    assert.equal(result.status, 'paused');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('重建子会话沿用平台领取包的实际设置与关闭思考，不退回旧字段', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'5'.repeat(32)}`;
  const taskId = 'e'.repeat(32);
  const childId = 'settings-child';
  const agent = {id: 'main-chat', options: {}};
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  let stream;
  const rebuilt = [];
  const fails = [];
  const native = {
    rootOf: () => agent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation(spec) {
      rebuilt.push(spec);
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'production', production_stage: 'script', delivery: 'document', name: '写剧本',
        outputs: ['script'], model: 'old-model', reasoning_effort: 'low', max_output_tokens: 4096,
        task_settings: {provided: true, provider: 'deepseek', model: 'thinking-x',
          reasoning_effort: 'off', reasoning_state: 'off', source: 'user'},
        settings_verification: {verified: 'unverified', note: '未提供当前模型清单，实际设置无法核实'}}});
    }
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'},
        {agent, rootCallId: 'settings-rebuild', signal: AbortSignal.timeout(5000)});
    await waitFor(() => rebuilt.length === 1, '没有按原责任人重建会话');
    assert.equal(rebuilt[0].childId, childId);
    assert.deepEqual(rebuilt[0].agentOptions,
      {provider: 'deepseek', model: 'thinking-x', reasoningEffort: 'off', maxTokens: 4096},
      '重建沿用领取包实际设置，关闭思考原样传递，不静默改用默认等级');
    assert.equal(fails.length, 0);
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('放行问题填写表按短序号生成交稿示例，零问题时用空对象', () => {
  const task = {task_id: 'release-short', phase: 'release', delivery: 'tool',
    issue_table: [
      {number: 1, clause: '3.1', location: '第 4 段', evidence: '落点偏后', change: '移到第 3 段'},
      {number: 2, clause: '4.2', location: '第 7 段', evidence: '衔接缺失', change: '补一句衔接'},
    ]};
  const message = taskMessage(`drama-pipeline-${'6'.repeat(32)}`, parent.id, task);
  assert.match(message, /"resolutions": \{"1":"已按第 1 项处理并核对前后衔接","2":"已按第 2 项处理并核对前后衔接"\}/,
    '有问题时按短序号 1..n 预列示例');
  assert.match(message, /短序号 1、2/);
  assert.match(message, /平台会映射到本轮完整问题编号/);
  assert.match(message, /本轮问题填写表：第 1 项（条款 3\.1，位置 第 4 段）/);
  assert.match(message, /第 2 项（条款 4\.2/);
  const quiet = taskMessage('run', parent.id,
    {task_id: 'release-quiet', phase: 'release', delivery: 'tool', issue_table: [], resolutions_sample: {}});
  assert.match(quiet, /"resolutions": \{\}/, '零问题给空对象');
  assert.doesNotMatch(quiet, /"resolutions": \[\]/);
});

test('自检说明校验退回逐项说明缺失、多填、重复、错轮和本轮应有序号', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'7'.repeat(32)}`;
  const taskId = 'd'.repeat(32);
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? {rootOf: () => parent} : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: recoveryView({runId, runCode: 'K7M4Q9', taskId,
        taskCode: 'A2B3C4', author: 'child', conversation: 'driver-chat'})});
    }
    if (path.endsWith('/check')) {
      return Response.json({ok: false, error: {code: 'INVALID_ARGUMENT', message: '自检说明不正确',
        field: 'resolutions', reason: '按本轮短序号逐项填写', missing: [2], extra: ['9'],
        duplicate: [1], wrong_round: ['5'], required_numbers: [1, 2],
        resolutions_sample: {1: '已修正镜头落点', 2: '已补衔接'}}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    await assert.rejects(
      tools.get('woai_submit_director_task').execute({run_id: runId, task_id: taskId,
        result: {resolutions: {1: 'x'}}, check_only: true},
      {agent: {id: 'child'}, signal: AbortSignal.timeout(3000)}),
      error => /缺失第 2 项/.test(error.message) && /多填了不属于本轮的字段 9/.test(error.message)
        && /重复填写第 1 项/.test(error.message) && /第 5 项不属于本轮审核问题/.test(error.message)
        && /本轮应逐项填写的短序号：1、2/.test(error.message)
        && /本次可直接照填的自检说明/.test(error.message));
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('同一内容重复交稿返回原回执，不同正文要求显式纠正且不覆盖', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'8'.repeat(32)}`;
  const taskId = 'b'.repeat(32);
  const child = {id: 'dedupe-child'};
  const submits = [];
  let current = '同一份正文';
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? {rootOf: () => parent} : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: recoveryView({runId, runCode: 'K7M4Q9', taskId,
        taskCode: 'A2B3C4', author: child.id, conversation: 'dedupe-driver'})});
    }
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) {
      const body = JSON.parse(options.body);
      submits.push(body);
      if (body.result.content === '另一份正文') {
        return Response.json({ok: false, error: {code: 'ALREADY_RECEIVED',
          message: '该任务已有不同交稿，将保留原回执', receipt: {receipt_id: 'R-ORIGINAL'}}});
      }
      return Response.json({ok: true, data: {receipt_id: 'R-ORIGINAL', task_id: taskId}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  const submit = (content) => tools.get('woai_submit_director_task').execute(
    {run_id: runId, task_id: taskId, result: {content}},
    {agent: child, signal: AbortSignal.timeout(3000)});
  try {
    const first = await submit(current);
    assert.equal(first.receipt_id, 'R-ORIGINAL');
    const again = await submit(current);
    assert.equal(again.receipt_id, 'R-ORIGINAL', '同一内容返回原回执，不重复收稿');
    assert.equal(submits.length, 2);
    // 平台对相同内容直接返回原回执，不会进入冲突分支；不同正文才要求显式纠正。
    current = '另一份正文';
    await assert.rejects(submit('另一份正文'),
      error => /已有不同正文的正式回执/.test(error.message) && /旧回执纠正/.test(error.message)
        && /不会自动覆盖/.test(error.message) && /R-ORIGINAL/.test(error.message));
    const pending = (await readdir(spool)).filter(name => name.startsWith(runId)
      && name.includes('-receipt-') && name.includes(taskId));
    assert.ok(pending.some(name => name.endsWith('.conflict')),
      '不同正文保留为冲突待核对文件，不反复重投');
    assert.ok(!pending.some(name => name.endsWith('.json') && !name.includes('.conflict')),
      '冲突后不留下会被自动重投的待交稿');
  } finally {
    globalThis.fetch = originalFetch;
    for (const name of await readdir(spool)) {
      if (name.startsWith(runId)) await unlink(join(spool, name)).catch(() => {});
    }
  }
});

test('自动收件先持久保存最终回答：解析失败也保留正文并标出环节，恢复时无需唤醒作者重写', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'9'.repeat(32)}`;
  const taskId = 'a'.repeat(32);
  const rawCandidate = '{"script": "完整正文"}';
  const rawFile = join(spool, `${runId}-receipt-${taskId}-raw-${'0'.repeat(64)}.json`);
  const brokenFile = join(spool, `${runId}-receipt-${taskId}-raw-${'1'.repeat(64)}.json`);
  const originalFetch = globalThis.fetch;
  // 恢复时先用已持久保存的正文重试解析、预检并提交，不需要作者重新交稿。
  await writeFile(rawFile, JSON.stringify({kind: 'raw-delivery', candidate: rawCandidate,
    conversation: parent.id, task_id: taskId, agent: 'raw-child'}), 'utf8');
  await writeFile(brokenFile, JSON.stringify({kind: 'raw-delivery', candidate: '{"script": "完整正文"',
    conversation: parent.id, task_id: taskId, agent: 'raw-child'}), 'utf8');
  const checks = [];
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  apply({get: key => key === 'subagents' ? {rootOf: () => parent} : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/resume')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      controller.enqueue(event(pending));
      // 恢复补交完成后结束本轮事件，避免用例等待真实事件。
      setTimeout(() => {
        try {
          controller.enqueue(event({...pending, status: 'paused'}));
          controller.close();
        } catch {
          // 事件流已被宿主取消时直接结束。
        }
      }, 100);
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/check')) {
      checks.push(JSON.parse(options.body));
      return Response.json({ok: false, error: {code: 'INVALID_ARGUMENT', message: '正文不是完整 JSON',
        field: 'result'}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({run_id: runId}, {agent: parent, rootCallId: 'raw-replay', signal: AbortSignal.timeout(5000)});
    await waitFor(() => checks.length >= 1, '恢复时没有用暂存正文补交');
    assert.equal(checks[0].task_id, taskId);
    assert.match(checks[0].agent, /raw-child/);
    await running;
    const files = (await readdir(spool)).filter(name => name.startsWith(`${runId}-receipt-`));
    assert.ok(files.some(name => name.endsWith('.rejected')), '被明确退回的正文保留为退回记录');
    assert.ok(files.some(name => name.endsWith('.parse-failed')), '解析失败单独标出环节，原文保留');
    assert.ok(!files.some(name => name.endsWith('.json') && !name.includes('.rejected')
      && !name.includes('.parse-failed')), '不再保留会被反复重投的暂存正文');
  } finally {
    globalThis.fetch = originalFetch;
    for (const name of await readdir(spool)) {
      if (name.startsWith(runId)) await unlink(join(spool, name)).catch(() => {});
    }
  }
});

test('主动查询模型清单按服务商区分同名模型并注明能力未知，查询不发推理请求', async () => {
  const tools = new Map();
  const {llm, calls} = modelHost();
  const agent = modelAgent();
  let fetched = 0;
  apply({get: key => key === 'llm' ? llm : key === 'subagents' ? {rootOf: () => agent} : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    fetched += 1;
    return bootstrap();
  };
  try {
    const result = await tools.get('woai_list_drama_models').execute({},
      {agent, signal: AbortSignal.timeout(3000)});
    assert.equal(fetched, 0, '模型清单只读宿主注册表，不访问平台也不发起推理请求');
    assert.equal(calls.catalog >= 1, true);
    const deepseek = result.models.filter(item => item.provider === 'deepseek');
    const other = result.models.filter(item => item.provider === 'other');
    assert.equal(deepseek.length, 2);
    const thinking = deepseek.find(item => item.model === 'thinking-x');
    assert.deepEqual(thinking.levels, ['low', 'high']);
    assert.equal(thinking.supports_auto, true);
    assert.equal(thinking.supports_off, false);
    assert.equal(thinking.current, true, '当前选择要有标记');
    assert.equal(deepseek.find(item => item.model === 'deepseek-chat').capabilities_known, false);
    assert.equal(other[0].model, 'same-name');
    assert.equal(other[0].provider, 'other', '同名模型按服务商区分');
    assert.match(other[0].availability_basis, /无法返回该模型能力/);
    assert.equal(result.current.provider, 'deepseek');
    assert.equal(result.current.reasoning_label, '等级 high');
    assert.match(result.query_scope, /没有向模型发起推理请求/);
    assert.match(result.note, /能力未知|不猜等级/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('只检查不占回执：短编号直接引用任务，检查通过也不写正式交稿', async () => {
  const tools = new Map();
  const runId = 'K7M4Q9';
  const taskId = 'AB23CD';
  const checks = [];
  let submits = 0;
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? {rootOf: () => parent} : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: recoveryView({runId, runCode: runId, taskId,
        taskCode: taskId, author: 'check-child', conversation: 'check-driver'})});
    }
    if (path.endsWith('/check')) {
      checks.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {valid: true}});
    }
    if (path.endsWith('/submit')) {
      submits += 1;
      return Response.json({ok: true, data: {receipt_id: 'R-CHECK'}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const checked = await tools.get('woai_submit_director_task').execute(
      {run_id: runId, task_id: taskId, result: {script: '正文'}, check_only: true},
      {agent: {id: 'check-child'}, signal: AbortSignal.timeout(3000)});
    assert.equal(checked.check_passed, true);
    assert.equal(checked.check_only, true);
    assert.match(checked.status_text, /尚未保存正式交付|检查通过/);
    assert.equal(submits, 0, '只检查不得正式提交或占用回执');
    assert.equal(checks.length, 1);
    assert.equal(checks[0].task_id, taskId, '六位任务编号可直接引用');
    assert.equal(checks[0].conversation, 'check-child', '只检查也用实际提交人身份，不填根会话');
    assert.deepEqual(checks[0].result, {script: '正文'});
    const files = (await readdir(spool)).filter(name => name.startsWith(runId) && name.includes('-receipt-'));
    assert.deepEqual(files, [], '只检查不写本地待交稿');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('执行前重新核对：领取包实际生效设置与用户授权目标不一致时阻止派工', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'c'.repeat(32)}`;
  const taskId = 'ac'.repeat(16);
  const agent = {id: 'main-chat', options: {}};
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: 'mismatch-child'}]};
  let stream;
  const fails = [];
  const activations = [];
  const native = {rootOf: () => agent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { activations.push('created'); return {result: new Promise(() => {})}; }};
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      return Response.json({ok: true, data: {task_id: taskId, agent: 'mismatch-child', project: scope,
        phase: 'production', production_stage: 'script', delivery: 'document', name: '写剧本',
        outputs: ['script'],
        task_settings_effective: {provided: true, provider: 'deepseek', model: 'thinking-x',
          reasoning_state: 'level', reasoning_effort: 'high', basis: 'authorization'},
        task_settings_authorization: {target: {provider: 'deepseek', model: 'other-model',
          reasoning_effort: 'high'}, scope: 'run', source: 'user',
          authorized_at: Math.floor(Date.now() / 1000), on_expiry: 'restore'}}});
    }
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'},
        {agent, rootCallId: 'settings-mismatch', signal: AbortSignal.timeout(5000)});
    await waitFor(() => fails.length === 1, '实际设置与授权目标不一致时没有阻止派工');
    assert.match(fails[0].error, /用户授权的目标组合与实际生效设置不一致/);
    assert.match(fails[0].error, /模型：other-model ≠ thinking-x/);
    assert.deepEqual(activations, []);
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('领取包只给出阶段配置建议时如实展示但不当作发起设置派工', () => {
  const suggested = claimTaskSettings({
    task_id: 'stage-child',
    task_settings: {provided: false, provider: null, model: null, reasoning_state: 'not_provided'},
    task_settings_effective: {provided: false, provider: null, model: 'stage-model',
      reasoning_state: 'auto', basis: 'stage_config'},
  });
  assert.equal(suggested.settings, null, '阶段配置建议不是可用的发起执行设置');
  assert.equal(suggested.dispatch, null, '没有可用设置时不生成派工记录');
  assert.match(suggested.blocked.join('；'), /阶段配置建议的模型（stage-model）/);
  assert.match(suggested.blocked.join('；'), /只能作为建议，不能代替用户选择/);
  const legacy = claimTaskSettings({task_id: 'legacy-child', model: 'old-model',
    reasoning_effort: 'low'});
  assert.equal(legacy.settings.model, 'old-model', '旧领取包字段在缺少新字段时仍按原有口径沿用');
  assert.equal(legacy.settings.reasoning_state, 'level');
  assert.equal(legacy.blocked.length, 0);
});

// ---------------------------------------------------------------- 派工绑定、身份、暂存隔离与精确报错

const shortAlphabet = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
function newShortCode() {
  let code = '';
  for (let index = 0; index < 6; index += 1) {
    code += shortAlphabet[Math.floor(Math.random() * shortAlphabet.length)];
  }
  return code;
}
const newRunId = () => `drama-pipeline-${randomUUID().replace(/-/g, '')}`;
const newTaskId = () => randomUUID().replace(/-/g, '');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function bindingFixture({runId, taskId, taskCode, author, conversation = parent.id,
  revision = 1, deliveryMode = 'tool', claimed = true, generation = 0}) {
  return {run_id: runId, task_id: taskId, ...(taskCode ? {task_short_id: taskCode} : {}),
    conversation, author, dispatcher: conversation, takeover_generation: generation,
    claimed, delivery_mode: deliveryMode, input_revision: revision,
    established_at: new Date().toISOString()};
}

function bindingPath(binding) {
  return join(spool, `${binding.run_id}-派工绑定-${binding.task_id}.json`);
}

/** 平台恢复入口的最小响应：派工绑定带调度会话、作者、任务短码、领取、改派代次与交付方式。 */
function recoveryView({runId, runCode, taskId, taskCode, author, conversation, deliveryMode = 'tool',
  writerGeneration = 0, takeoverGeneration = 0, inputRevision, phase, claimed = true,
  status = '可继续', extra = {}}) {
  const binding = {conversation, run_id: runId, ...(runCode ? {run_code: runCode} : {}),
    task_id: taskId, ...(taskCode ? {task_code: taskCode} : {}), author, dispatcher: conversation,
    takeover_generation: takeoverGeneration, claimed, delivery_mode: deliveryMode,
    ...(writerGeneration ? {writer_generation: writerGeneration} : {}),
    ...(inputRevision !== undefined ? {input_revision: inputRevision} : {})};
  return {status, recovered: true, run_id: runId, ...(runCode ? {run_code: runCode} : {}),
    author, conversation, claimed, delivery_mode: deliveryMode,
    takeover_generation: takeoverGeneration,
    task: {task_id: taskId, ...(taskCode ? {task_code: taskCode} : {}), author, claimed,
      delivery_mode: deliveryMode, ...(phase ? {phase} : {})},
    dispatch_binding: binding, ...extra};
}

async function writeBinding(binding) {
  await writeFile(bindingPath(binding), JSON.stringify(binding), 'utf8');
}

async function fileExists(path) {
  try {
    await readFile(path);
    return true;
  } catch {
    return false;
  }
}

async function waitUntil(action, message, timeout = 3000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await action()) return;
    await sleep(5);
  }
  assert.fail(message);
}

async function cleanupRunFiles(...runIds) {
  for (const name of await readdir(spool)) {
    if (runIds.some(runId => name.startsWith(runId))) await unlink(join(spool, name)).catch(() => {});
  }
}

function freshApply(tools, {jobs, native} = {}) {
  apply({get: key => key === 'subagents' ? native : key === 'jobs' ? jobs : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
}

test('派工绑定按任务持久化：插件重启后按任务短码自动补齐内部编号，并按实际提交人身份交稿', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const childId = 'bound-author-child';
  const tools = new Map();
  const jobs = fakeJobs();
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { return {result: new Promise(() => {})}; }};
  const originalFetch = globalThis.fetch;
  let stream;
  let streamed = false;
  freshApply(tools, {jobs, native});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      streamed = true;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {task_id: taskId, task_code: taskCode,
      agent: childId, project: scope, phase: 'production', production_stage: 'script', delivery: 'tool',
      name: '写剧本', outputs: ['script'], dispatch_binding: {conversation: parent.id, run_id: runId,
        run_code: 'K7M4Q9', task_id: taskId, task_code: taskCode, author: childId, dispatcher: parent.id,
        takeover_generation: 0, claimed: true, delivery_mode: 'tool'}}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'binding-persist', signal: AbortSignal.timeout(10000)});
    await waitUntil(() => streamed, '后台监督没有订阅本轮事件');
    const binding = bindingFixture({runId, taskId, taskCode, author: childId});
    await waitUntil(() => fileExists(bindingPath(binding)), '领取包里的派工绑定没有持久化到任务对应文件');
    const stored = JSON.parse(await readFile(bindingPath(binding), 'utf8'));
    assert.equal(stored.author, childId, '派工绑定必须保存原作者会话');
    assert.equal(stored.conversation, parent.id, '派工绑定必须保存调度会话（司机/根会话）');
    assert.equal(stored.task_short_id, taskCode, '派工绑定必须保存任务短码');
    assert.equal(stored.claimed, true, '派工绑定必须保存领取状态');
    assert.equal(stored.takeover_generation, 0, '派工绑定必须保存接管代次');
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    await running;

    // 新实例模拟插件重启：内存绑定丢失，只保留磁盘绑定与任务短码。
    const tools2 = new Map();
    const calls = [];
    freshApply(tools2, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    globalThis.fetch = async (url, options = {}) => {
      const path = new URL(url).pathname;
      if (path === '/api/bootstrap') return Response.json({token: 'test'});
      calls.push([path.split('/').at(-1), JSON.parse(options.body ?? '{}')]);
      if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
      if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
      if (path.endsWith('/submit')) return Response.json({ok: true, data: {receipt_id: 'R-RESTORED', task_id: taskId}});
      throw new Error(`Unexpected endpoint ${path}`);
    };
    const result = await tools2.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: childId}, signal: AbortSignal.timeout(3000)});
    assert.match(result.status_text, /已收稿/, '恢复绑定后作者按短码交稿应正式收稿');
    assert.deepEqual(calls.map(([name]) => name), ['stage', 'check', 'submit'], '恢复绑定后先登记暂存、再检查并正式提交，不额外猜测');
    assert.equal(calls[0][1].task_id, taskId, '任务短码自动补齐为平台内部任务编号');
    assert.equal(calls[0][1].conversation, childId, '交稿用实际提交人自己的会话身份，不填根会话或旧对话号');
    assert.equal(calls[0][1].agent, childId);
    await waitUntil(async () => !(await fileExists(bindingPath(binding))), '任务收稿后派工绑定没有清理');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('交稿权限由平台判定：司机可直接交出作者写好的稿件，无关会话被拒并给出授权接手指引', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'real-author-child';
  const driver = 'driver-main-chat';
  const unrelated = 'unrelated-child';
  const binding = bindingFixture({runId, taskId, taskCode, author});
  await writeBinding(binding);
  const requests = [];
  const originalFetch = globalThis.fetch;
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/recover')) {
      return ok(recoveryView({runId, runCode: 'K7M4Q9', taskId, taskCode, author, conversation: driver}));
    }
    const body = JSON.parse(options.body ?? '{}');
    if (path.endsWith('/director-recovery-events')) {
      return new Response('not supported', {status: 404});
    }
    requests.push([path.split('/').at(-1), body]);
    if (path.endsWith('/stage')) return ok({staged: true, retryable: true});
    if (path.endsWith('/check')) return ok({valid: true});
    if (path.endsWith('/submit')) {
      if (body.agent === unrelated) {
        return Response.json({ok: false, error: {code: 'AUTHOR_MISMATCH',
          message: '该会话不在本轮授权范围'}});
      }
      return ok({receipt_id: 'R-DRIVER', task_id: taskId, submitted_by: body.agent});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submit = agentId => tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: agentId}, signal: AbortSignal.timeout(2000)});
    // 司机拿到作者写好的稿件直接代交：不要求先改派，插件不因不是原作者拦截。
    const result = await submit(driver);
    assert.match(result.status_text, /已收稿/, '司机代交应正常取得回执');
    assert.equal(result.receipt_id, 'R-DRIVER');
    assert.deepEqual(requests.map(([name]) => name).filter(name => name !== 'director-recovery-events'),
      ['stage', 'check', 'submit'],
      '司机代交按正常交稿链路登记暂存、预检并提交（独立恢复通知通道不作为稿件请求）');
    assert.equal(requests[0][1].agent, driver, '实际提交人身份随请求传给平台');
    assert.equal(requests[0][1].conversation, driver, '不填根会话或旧对话号');
    assert.equal(requests[0][1].dispatch_binding?.author, author, '已知绑定供平台核对改派代次与领取记录');
    // 无关会话由平台判定拒绝：插件原样展示原因，并给出可执行下一步，不泄露作者会话。
    await assert.rejects(submit(unrelated), error => /AUTHOR_MISMATCH/.test(error.message)
      && /授权范围/.test(error.message) && /主 Agent|调度者|接管|改派/.test(error.message)
      && !error.message.includes(author), '无关会话被拒要说明授权范围和接手办法');
    assert.ok(requests.some(([name, body]) => name === 'submit' && body.agent === unrelated),
      '权限由平台判定，插件不预先拦截');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('同一作者多项任务省略编号时列出可交任务短码，给出唯一短码时自动关联', async () => {
  const runId = newRunId();
  const firstId = newTaskId();
  const secondId = newTaskId();
  const firstCode = newShortCode();
  const secondCode = newShortCode();
  const author = 'multi-task-author';
  await writeBinding(bindingFixture({runId, taskId: firstId, taskCode: firstCode, author}));
  await writeBinding(bindingFixture({runId, taskId: secondId, taskCode: secondCode, author}));
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push([path.split('/').at(-1), JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) return Response.json({ok: true, data: {receipt_id: 'R-MULTI', task_id: firstId}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submit = (args, agentId = author) => tools.get('woai_submit_director_task').execute(
      {...args, result: {verdict: 'pass'}}, {agent: {id: agentId}, signal: AbortSignal.timeout(3000)});
    await assert.rejects(submit({}), error => /TASK_NOT_IN_RUN/.test(error.message)
      && error.message.includes(firstCode) && error.message.includes(secondCode)
      && /没有猜测任务|不要改交/.test(error.message), '多项匹配时列出该作者有权查看的任务短码');
    assert.deepEqual(calls, [], '多项匹配时不得先提交任何一项');
    const result = await submit({task_id: firstCode});
    assert.match(result.status_text, /已收稿/);
    assert.equal(calls[0][1].task_id, firstId, '唯一短码自动补齐为内部任务编号');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

async function writeSpoolRecord(runId, taskId, {meta = {}, submission = {}, digest = newTaskId()}) {
  const record = {kind: 'submission',
    meta: {run_id: runId, task_id: taskId, digest, created_at: new Date().toISOString(), ...meta},
    submission};
  const file = join(spool, `${runId}-receipt-${taskId}-${digest}.json`);
  await writeFile(file, JSON.stringify(record), 'utf8');
  return file;
}

test('暂存稿按身份、输入修订与失败原因隔离留痕；只有身份版本正确的可重试稿自动重传', async () => {
  const runId = newRunId();
  const retryTask = newTaskId();
  const badAuthorTask = newTaskId();
  const staleTask = newTaskId();
  const nonRetryableTask = newTaskId();
  const retryCode = newShortCode();
  const author = 'spool-author-child';
  const binding = bindingFixture({runId, taskId: retryTask, taskCode: retryCode, author, revision: 2});
  await writeBinding(binding);
  await writeBinding(bindingFixture({runId, taskId: staleTask, author, revision: 2}));
  await writeBinding(bindingFixture({runId, taskId: badAuthorTask, author, revision: 2}));
  await writeBinding(bindingFixture({runId, taskId: nonRetryableTask, author, revision: 2}));
  const retryHasher = newTaskId();
  const base = {agent: author, conversation: parent.id};
  const retryFile = await writeSpoolRecord(runId, retryTask, {digest: retryHasher,
    submission: {...base, task_id: retryTask, result: {verdict: 'retry'}},
    meta: {author, conversation: parent.id, task_id: retryTask, delivery_mode: 'tool', input_revision: 2,
      failure: {reason_code: 'NETWORK', retryable: true}}});
  const badAuthorFile = await writeSpoolRecord(runId, badAuthorTask, {submission: {...base,
    task_id: badAuthorTask, result: {verdict: 'intruder'}},
  meta: {author: 'intruder-child', conversation: parent.id, task_id: badAuthorTask, delivery_mode: 'tool',
    input_revision: 2}});
  const staleFile = await writeSpoolRecord(runId, staleTask, {submission: {...base,
    task_id: staleTask, result: {verdict: 'stale'}},
  meta: {author, conversation: parent.id, task_id: staleTask, delivery_mode: 'tool', input_revision: 1}});
  const nonRetryableFile = await writeSpoolRecord(runId, nonRetryableTask, {submission: {...base,
    task_id: nonRetryableTask, result: {verdict: 'old'}},
  meta: {author, conversation: parent.id, task_id: nonRetryableTask, delivery_mode: 'tool', input_revision: 2,
    failure: {reason_code: 'NOT_RETRYABLE', retryable: false, reason: '旧稿已被新稿取代'}}});
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  const submits = [];
  const checks = [];
  let stream;
  let streamed = false;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith(`/director-run/${runId}/resume`)) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      streamed = true;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {receipts: []}});
    if (path.endsWith('/check')) {
      checks.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {valid: true}});
    }
    if (path.endsWith('/submit')) {
      submits.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {receipt_id: 'R-SPOOL', task_id: retryTask}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const running = tools.get('woai_run_director_workflow').execute({run_id: runId},
      {agent: parent, rootCallId: 'spool-replay', signal: AbortSignal.timeout(10000)});
    await waitUntil(() => streamed, '恢复轮次后没有订阅事件');
    await waitUntil(() => submits.length >= 1, '可重试的暂存稿没有自动重传');
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    const result = await running;
    assert.equal(submits[0].task_id, retryTask, '只重传身份与版本都正确的任务');
    assert.equal(checks[0].task_id, retryTask);
    assert.equal(await fileExists(retryFile), false, '重传成功后清理该暂存稿');
    assert.ok(!submits.some(item => [badAuthorTask, staleTask, nonRetryableTask].includes(item.task_id)),
      '身份不符、输入已变或不可重试的稿子不得自动重传');
    for (const [file, code] of [[badAuthorFile, 'AUTHOR_MISMATCH'], [staleFile, 'INPUT_REVISION_CHANGED'],
      [nonRetryableFile, 'NOT_RETRYABLE']]) {
      const isolated = `${file}.isolated`;
      assert.ok(await fileExists(isolated), `应隔离留痕：${file}`);
      const stored = JSON.parse(await readFile(isolated, 'utf8'));
      assert.equal(stored.isolated.reason_code, code, '隔离原因要写回暂存文件，不需要现场手删');
      assert.ok(stored.isolated.reason, '隔离必须说明原因');
    }
    assert.ok(Array.isArray(result.delivery_notices) && result.delivery_notices.length >= 3,
      '隔离与多候选结果要回传给操作者');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('只预检明确显示未收稿且不写正式交付；正式收稿区分沿用回执、需作者确认和已隔离', async () => {
  const runId = newRunId();
  const author = 'receipt-author-child';
  const originalFetch = globalThis.fetch;
  const calls = [];
  let submitResponse = null;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push([path.split('/').at(-1), JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) return Response.json({ok: true, data: submitResponse});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const taskCode = newShortCode();
    const taskId = newTaskId();
    await writeBinding(bindingFixture({runId, taskId, taskCode, author}));
    const submit = args => tools.get('woai_submit_director_task').execute(
      {...args, result: {verdict: 'pass'}}, {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    const checked = await submit({task_id: taskCode, check_only: true});
    assert.match(checked.status_text, /仅预检，未收稿/, '只检查必须明确显示未收稿');
    assert.ok(!calls.some(([name]) => name === 'submit'), '只预检不能写正式交付');
    assert.ok(await fileExists(bindingPath(bindingFixture({runId, taskId, taskCode, author}))),
      '只预检不结束任务，派工绑定保留');

    submitResponse = {receipt_id: 'R-REUSED', task_id: taskId, reused: true};
    const reused = await submit({task_id: taskCode});
    assert.match(reused.status_text, /已收稿/);
    assert.match(reused.status_text, /沿用原回执|未重复写入/);
    assert.equal(reused.reused, true);

    const confirmTask = newTaskId();
    const confirmCode = newShortCode();
    await writeBinding(bindingFixture({runId, taskId: confirmTask, taskCode: confirmCode, author}));
    submitResponse = {task_id: confirmTask, needs_author_confirmation: true, receipt_id: null};
    const confirming = await submit({task_id: confirmCode});
    assert.equal(confirming.needs_author_confirmation, true);
    assert.match(confirming.status_text, /尚未正式收稿|明确确认/, '需作者确认时必须明确尚未正式收稿');

    const isolatedTask = newTaskId();
    const isolatedCode = newShortCode();
    await writeBinding(bindingFixture({runId, taskId: isolatedTask, taskCode: isolatedCode, author}));
    submitResponse = {task_id: isolatedTask, isolated: {reason_code: 'WORLD_VERSION_CHANGED',
      reason: '档案版本已变化', retryable: false}};
    const isolated = await submit({task_id: isolatedCode});
    assert.equal(isolated.isolated.reason_code, 'WORLD_VERSION_CHANGED');
    assert.match(isolated.status_text, /已隔离，未收稿/);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('平台错误码分别给出下一步：轮次、任务、调度、作者、领取、档案快照、档案版本与旧字段残留', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'error-author-child';
  await writeBinding(bindingFixture({runId, taskId, taskCode, author}));
  const originalFetch = globalThis.fetch;
  let currentError = null;
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/check')) return Response.json({ok: false, error: currentError});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  const cases = [
    ['RUN_NOT_FOUND', /核对.*短码|授权范围/],
    ['SCOPE_MISMATCH', /不是更换审核员/, {details: {reason_code: 'REVIEW_AUTHOR_CONFLICT'}}],
    ['CONFLICT', /停止更改本批编号/, {details: {reason_code: 'RECEIVED_STORYBOARD_CONFLICT'}}],
    ['SCOPE_MISMATCH', /只由本任务的独立审核员/, {reason_code: 'REVIEWER_REQUIRED'}],
    ['SCOPE_MISMATCH', /平台下一步：按原轮次恢复不代审/, {
      details: {reason_code: 'REVIEWER_REQUIRED', next_action: '按原轮次恢复不代审'}}],
    ['TASK_NOT_IN_RUN', /任务不属于该轮次|重新核对/, {candidates: ['A2B3C4']}],
    ['DISPATCH_SESSION_MISMATCH', /提交会话|接管/],
    ['AUTHOR_MISMATCH', /授权范围|主 Agent|独立审核员/],
    ['NOT_CLAIMED', /尚未领取|恢复.*领取/],
    ['WORLD_SNAPSHOT_MISSING', /缺少开工档案快照|刷新资产资料/],
    ['WORLD_SNAPSHOT_INVALID', /类型或条目不可用|逐项确认沿用/],
    ['WORLD_VERSION_CHANGED', /档案版本已变化|重新预检/],
    ['WORLD_LEGACY_FIELD_RESIDUE', /旧字段残留|移除旧/],
    ['INVALID_CODE', /编号无效|混用/],
    ['AUTHORIZATION_EXPIRED', /授权已失效|恢复派工/],
  ];
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    for (const [code, advice, extra = {}] of cases) {
      currentError = {code, message: `平台拒绝：${code}`, ...extra};
      await assert.rejects(tools.get('woai_submit_director_task').execute(
        {task_id: taskCode, result: {verdict: 'pass'}, check_only: true},
        {agent: {id: author}, signal: AbortSignal.timeout(2000)}),
      error => error.message.includes(code) && advice.test(error.message),
      `错误码 ${code} 应给出对应下一步`);
    }
    currentError = {code: 'TASK_NOT_IN_RUN', message: '任务不属于该轮', candidates: ['A2B3C4']};
    await assert.rejects(tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)}),
    error => /可核对的任务短码：A2B3C4/.test(error.message), '多项匹配要列出可核对的任务短码');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('无内存与本地绑定时不先用根会话试探：先向恢复接口取回派工绑定再补交', async () => {
  const runId = newShortCode();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'recovered-author-child';
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const name = path.split('/').at(-1);
    calls.push([name, JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: recoveryView({runId, runCode: runId, taskId, taskCode,
        author, conversation: 'recovered-driver', writerGeneration: 2, inputRevision: 3})});
    }
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
    if (path.endsWith('/submit')) {
      return Response.json({ok: true, data: {receipt_id: 'R-RECOVERED', task_id: taskId}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {run_id: runId, task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    assert.equal(result.receipt_id, 'R-RECOVERED', '无隔离历史且复用暂存时，仍须取得正式回执');
    assert.match(result.status_text, /已收稿/);
    assert.deepEqual(calls.map(([name]) => name), ['recover', 'stage', 'check', 'submit'],
      '无绑定时先恢复定位轮次与交付方式，再按原任务登记暂存、预检并提交，不用根会话先试探');
    const submitted = calls.at(-1)[1];
    assert.equal(submitted.conversation, author, '提交用实际提交人自己的会话身份');
    assert.equal(submitted.agent, author);
    assert.equal(calls[0][1].conversation, author, '恢复请求用当前会话身份，不用根会话');
    assert.equal(calls[1][1].dispatch_binding.writer_generation, 2, '恢复出的改派代次随暂存与提交带回');
    assert.equal(calls[1][1].dispatch_binding.input_revision, 3, '恢复出的输入修订随绑定带回');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('只恢复当前节点、放行即停：登记恢复即停且不连带启动后续工序', async () => {
  const runId = newRunId();
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push([path.split('/').at(-1), JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/resume')) {
      return Response.json({ok: true, data: {...scope, run_id: runId, status: 'released', stage: 'world',
        receipts: []}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const view = await tools.get('woai_run_director_workflow').execute(
      {run_id: runId, recover_only: true},
      {agent: parent, rootCallId: 'recover-only', signal: AbortSignal.timeout(3000)});
    assert.equal(view.status, 'released', '只恢复当前节点，放行后即返回');
    const resume = calls.find(([name]) => name === 'resume');
    assert.equal(resume[1].recover_only, true, '恢复即停要登记到平台');
    assert.equal(resume[1].stop_after_release, true, '放行即停要登记到平台');
    assert.ok(!calls.some(([name]) => name === 'start' || name === 'check' || name === 'submit'),
      '不连带启动分镜等后续工序，也不重复提交已完成任务');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('平台暂存登记判定已收稿时沿用回执，不再预检和上传', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'stage-received-author';
  const binding = {...bindingFixture({runId, taskId, taskCode, author}), source: 'platform'};
  await writeBinding(binding);
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {received: true, reused: true,
      receipt: {receipt_id: 'R-STAGED', task_id: taskId, prechecked: true}}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    assert.deepEqual(calls, ['stage'], '暂存登记判定已收稿后不再预检、不再上传');
    assert.match(result.status_text, /已收稿/);
    assert.equal(result.reused, true);
    await waitUntil(async () => !(await fileExists(bindingPath(binding))), '任务已有回执后清理派工绑定');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('暂存登记判定隔离或需作者确认时如实返回，不写入也不自动选稿', async () => {
  const runId = newRunId();
  const author = 'stage-conflict-author';
  const originalFetch = globalThis.fetch;
  const calls = [];
  let stageData = null;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/stage')) return Response.json({ok: true, data: stageData});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const firstTask = newTaskId();
    const firstCode = newShortCode();
    await writeBinding({...bindingFixture({runId, taskId: firstTask, taskCode: firstCode, author}),
      source: 'platform'});
    stageData = {staged: true, isolated: {reason_code: 'WORLD_ASSET_CONFLICT',
      reason: '同名档案冲突', retryable: false}};
    const isolated = await tools.get('woai_submit_director_task').execute(
      {task_id: firstCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    assert.equal(isolated.isolated.reason_code, 'WORLD_ASSET_CONFLICT');
    assert.match(isolated.status_text, /已隔离，未收稿/);

    const secondTask = newTaskId();
    const secondCode = newShortCode();
    await writeBinding({...bindingFixture({runId, taskId: secondTask, taskCode: secondCode, author}),
      source: 'platform'});
    stageData = {staged: true, needs_author_confirmation: true, candidates: ['AB23CD', 'CD34EF']};
    const confirming = await tools.get('woai_submit_director_task').execute(
      {task_id: secondCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    assert.equal(confirming.needs_author_confirmation, true);
    assert.match(confirming.status_text, /尚未正式收稿/);
    assert.deepEqual(confirming.candidates, ['AB23CD', 'CD34EF']);
    assert.deepEqual(calls, ['stage', 'stage'], '两种情况都停在暂存登记，不进入预检和正式写入');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('预检令牌和平台派工绑定随正式提交带回，平台据此在事务内重查版本', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'precheck-token-author';
  const binding = {...bindingFixture({runId, taskId, taskCode, author, revision: 2}),
    source: 'platform', writer_generation: 2};
  await writeBinding(binding);
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const name = path.split('/').at(-1);
    calls.push([name, JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) return Response.json({ok: true, data: {precheck: true, received: false,
      precheck_token: 'TOKEN-1', dispatch_binding: {...binding, delivery_mode: 'tool'},
      world_check: {valid: true, diff: [], actions: []}}});
    if (path.endsWith('/submit')) return Response.json({ok: true, data: {receipt_id: 'R-TOKEN',
      task_id: taskId, prechecked: true, dispatch_binding: binding}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    assert.deepEqual(calls.map(([name]) => name), ['stage', 'check', 'submit']);
    assert.deepEqual(calls.map(([, body]) => body.dispatch_binding?.writer_generation), [2, 2, 2],
      '改派后暂存、预检和正式提交必须携带同一份领取记录');
    assert.equal(calls[2][1].precheck_token, 'TOKEN-1', '正式提交带回预检令牌');
    assert.equal(calls[2][1].dispatch_binding.task_id, taskId, '正式提交带回平台派工绑定');
    assert.equal(result.prechecked, true);
    assert.equal(result.receipt_id, 'R-TOKEN');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('恢复接口按可继续、身份错误、档案冲突、已收稿和需确认分别处理', async () => {
  const author = 'recover-status-author';
  const runCode = newShortCode();
  const originalFetch = globalThis.fetch;
  let recoverData = null;
  let submits = 0;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/check')) {
      return Response.json({ok: false, error: {code: 'RUN_NOT_FOUND', message: '轮次未找到'}});
    }
    if (path.endsWith('/recover')) return Response.json({ok: true, data: recoverData});
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/submit')) { submits += 1; return Response.json({ok: true, data: {receipt_id: 'R-X'}}); }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submit = () => tools.get('woai_submit_director_task').execute(
      {run_id: runCode, task_id: newShortCode(), result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});

    recoverData = {status: '身份错误', next_action: '请唤醒原作者补交，不能由司机或其他会话代交'};
    await assert.rejects(submit(), error => /AUTHOR_MISMATCH/.test(error.message)
      && /唤醒原作者/.test(error.message), '身份错误给出原作者补交的下一步');
    assert.equal(submits, 0);

    recoverData = {status: '档案冲突', next_action: '先处理同名档案冲突，再重新预检'};
    await assert.rejects(submit(), error => /WORLD_ASSET_CONFLICT/.test(error.message)
      && /同名档案冲突/.test(error.message));

    recoverData = {status: '已收稿', isolated: [{reason: '历史稿件已过期'}], receipt: {receipt_id: 'R-OLD', task_id: 'old'}};
    const received = await submit();
    assert.match(received.status_text, /已收稿/);
    assert.equal(received.receipt_id, 'R-OLD');
    assert.equal(submits, 0, '平台已有回执时不再重复写入');

    recoverData = {status: '可继续', isolated: {reason: '本次稿件版本不符'}};
    const refused = await submit();
    assert.match(refused.status_text, /已隔离，未收稿.*本次稿件版本不符/);
    assert.equal(submits, 0);

    recoverData = {status: '可继续', isolated: [], needs_author_confirmation: true,
      candidates: ['AB23CD', 'CD34EF'], task: {task_id: newTaskId()}};
    const confirming = await submit();
    assert.equal(confirming.needs_author_confirmation, true);
    assert.match(confirming.status_text, /尚未正式收稿/);
    assert.equal(submits, 0);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('轮次视图带派工绑定时后台收件补回绑定，重启后作者仍可按任务短码交稿', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const childId = 'view-binding-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: [],
    dispatch_bindings: [{run_id: runId, run_code: 'K7M4Q9', task_id: taskId, task_code: taskCode,
      conversation: parent.id, author: childId, dispatcher: parent.id, takeover_generation: 0,
      claimed: true, delivery_mode: 'tool', input_revision: 1}]};
  const originalFetch = globalThis.fetch;
  let stream;
  let streamed = false;
  const tools = new Map();
  freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith(`/director-run/${runId}/resume`)) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      streamed = true;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow').execute({run_id: runId},
      {agent: parent, rootCallId: 'view-binding', signal: AbortSignal.timeout(10000)});
    await waitUntil(() => streamed, '恢复轮次后没有订阅事件');
    const binding = bindingFixture({runId, taskId, taskCode, author: childId});
    await waitUntil(() => fileExists(bindingPath(binding)), '轮次视图里的派工绑定没有补回本地');
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    await running;

    const calls = [];
    const tools2 = new Map();
    freshApply(tools2, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    globalThis.fetch = async (url, options = {}) => {
      const path = new URL(url).pathname;
      if (path === '/api/bootstrap') return Response.json({token: 'test'});
      calls.push([path.split('/').at(-1), JSON.parse(options.body ?? '{}')]);
      if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true}});
      if (path.endsWith('/submit')) return Response.json({ok: true, data: {receipt_id: 'R-VIEW'}});
      if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
      throw new Error(`Unexpected endpoint ${path}`);
    };
    const result = await tools2.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: childId}, signal: AbortSignal.timeout(3000)});
    assert.match(result.status_text, /已收稿/);
    assert.equal(calls.find(([name]) => name === 'check')[1].task_id, taskId);
    assert.equal(calls.find(([name]) => name === 'check')[1].conversation, childId,
      '交稿用实际提交人自己的会话身份，不用根会话');
    assert.equal(calls.find(([name]) => name === 'check')[1].agent, childId);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 交稿权限变更（B）与隔离/授权提示（A/B）

test('主 Agent 或司机拿到作者写好的稿件可直接按任务短码交稿，不要求先改派', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'author-child';
  const driver = 'driver-main-chat';
  const originalFetch = globalThis.fetch;
  const calls = [];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const name = path.split('/').at(-1);
    calls.push([name, JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/recover')) {
      return ok(recoveryView({runId, runCode: 'K7M4Q9', taskId, taskCode, author, conversation: driver,
        writerGeneration: 1}));
    }
    if (path.endsWith('/stage')) return ok({staged: true, retryable: true});
    if (path.endsWith('/check')) return ok({valid: true});
    if (path.endsWith('/submit')) {
      const body = JSON.parse(options.body ?? '{}');
      return ok({receipt_id: 'R-DRIVER', task_id: taskId, submitted_by: body.agent});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: driver}, signal: AbortSignal.timeout(2000)});
    assert.match(result.status_text, /已收稿/, '司机代交应直接取得回执，不要求先改派');
    assert.equal(result.receipt_id, 'R-DRIVER');
    assert.deepEqual(calls.map(([name]) => name), ['recover', 'stage', 'check', 'submit'],
      '只给任务短码也能交稿：先恢复定位轮次，再走正常交稿链路');
    assert.ok(!calls.some(([name]) => name === 'claim'), '不要求先改派/重新领取');
    for (const [name, body] of calls) {
      assert.equal(body.conversation, driver, `${name} 用实际提交人自己的会话身份`);
      assert.notEqual(body.conversation, parent.id, '不填根会话或旧对话号');
    }
    const staged = calls.find(([name]) => name === 'stage')[1];
    assert.equal(staged.agent, driver, '实际提交人身份传给平台');
    assert.equal(staged.dispatch_binding.writer_generation, 1, '改派/接手代次随暂存带回平台核对');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('恢复出文稿交付方式后按聊天收取：工具只预检，明确仅预检未收稿，不正式提交', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'world-author-child';
  const originalFetch = globalThis.fetch;
  const calls = [];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push([path.split('/').at(-1), JSON.parse(options.body ?? '{}')]);
    if (path.endsWith('/recover')) {
      return ok(recoveryView({runId, runCode: 'K7M4Q9', taskId, taskCode, author,
        conversation: 'world-driver', deliveryMode: 'document', phase: 'world_release'}));
    }
    if (path.endsWith('/check')) {
      return ok({valid: true, precheck: true, note: '仅预检，未收稿：世界放行资料按正式发布同一校验器核对'});
    }
    if (path.endsWith('/stage') || path.endsWith('/submit')) {
      throw new Error(`文稿交付不应走正式写入 ${path}`);
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {records: {assets: []}}},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    assert.equal(result.delivery_mode, 'document', '按恢复出的交付方式判定文稿收取');
    assert.match(result.status_text, /仅预检，未收稿/);
    assert.match(result.note, /完整.*正文/, '文稿交付提醒仍需返回完整正文由插件收取');
    assert.deepEqual(calls.map(([name]) => name), ['recover', 'check'], '工具只预检，不登记暂存也不正式提交');
    assert.equal(calls[1][1].agent, author);
    assert.equal(calls[1][1].conversation, author);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('平台隔离结果原样展示原因码、原因和下一步；空结果明确写未给出原因待排查', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'isolation-author';
  await writeBinding(bindingFixture({runId, taskId, taskCode, author}));
  const originalFetch = globalThis.fetch;
  let stageResponse = null;
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test', delivery_stage: true});
    if (path.endsWith('/stage')) return ok(stageResponse);
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submit = () => tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    stageResponse = {received: false, staged: false, isolated: {}, retryable: false, auto_retry_allowed: false};
    const empty = await submit();
    assert.match(empty.status_text, /已隔离，未收稿/);
    assert.match(empty.isolated.reason, /未给出原因|留痕待排查/, '空结果不能留下空原因');
    assert.match(empty.status_text, /未给出原因|留痕待排查/);
    stageResponse = {staged: true, isolated: {reason_code: 'WORLD_VERSION_CHANGED',
      reason: '档案版本已变化', next_action: '刷新档案后重新预检'}};
    const named = await submit();
    assert.equal(named.isolated.reason_code, 'WORLD_VERSION_CHANGED', '原因码原样展示');
    assert.equal(named.isolated.reason, '档案版本已变化');
    assert.equal(named.isolated.next_action, '刷新档案后重新预检', '下一步原样展示');
    assert.match(named.status_text, /WORLD_VERSION_CHANGED/);
    assert.match(named.status_text, /刷新档案后重新预检/);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('归属被拒按授权范围提示，不显示成轮次不存在；老司机会话不可用时给接管/改派入口', async () => {
  const runId = newRunId();
  const taskCode = newShortCode();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/recover')) {
      return Response.json({ok: false, error: {code: 'RUN_NOT_FOUND',
        message: '轮次不存在或不属于当前 Harness 对话'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await assert.rejects(tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: 'outsider-child'}, signal: AbortSignal.timeout(2000)}),
    error => /授权范围/.test(error.message)
      && /不是轮次不存在/.test(error.message)
      && /原作者/.test(error.message) && /主 Agent/.test(error.message)
      && /独立审核员/.test(error.message)
      && /takeover|reassign/.test(error.message),
    '平台按可见性拒绝时说明授权范围与可执行接手入口');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('独立审核员交创作稿由平台拒绝，插件展示原因和可执行下一步', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'review-author';
  await writeBinding(bindingFixture({runId, taskId, taskCode, author}));
  const originalFetch = globalThis.fetch;
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/stage')) return ok({staged: true, retryable: true});
    if (path.endsWith('/check')) return ok({valid: true});
    if (path.endsWith('/submit')) {
      return Response.json({ok: false, error: {code: 'SCOPE_MISMATCH',
        message: '本轮独立审核员不能提交创作或返修稿'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await assert.rejects(tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}},
      {agent: {id: 'review-child'}, signal: AbortSignal.timeout(2000)}),
    error => /SCOPE_MISMATCH/.test(error.message)
      && /独立审核员/.test(error.message)
      && /主 Agent|调度者|授权/.test(error.message),
    '独立审核员交创作稿应显示平台原因和可执行下一步');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});


test('模型填写的旧对话号不参与归属：插件只用当前会话身份和任务短码恢复提交', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'current-author-child';
  const oldConversation = 'session-old-dispatch-07f692b4';
  const originalFetch = globalThis.fetch;
  const calls = [];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const name = path.split('/').at(-1);
    const body = JSON.parse(options.body ?? '{}');
    calls.push([name, body]);
    if (path.endsWith('/recover')) {
      assert.equal(body.conversation, author, '恢复请求用当前会话身份，不用模型填的旧对话号');
      assert.equal(body.agent, author);
      return ok(recoveryView({runId, runCode: 'K7M4Q9', taskId, taskCode, author,
        conversation: oldConversation}));
    }
    if (path.endsWith('/stage')) return ok({staged: true, retryable: true});
    if (path.endsWith('/check')) return ok({valid: true});
    if (path.endsWith('/submit')) return ok({receipt_id: 'R-OLD-IGNORED', task_id: taskId});
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, conversation: oldConversation, result: {verdict: 'pass'}},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    assert.equal(result.receipt_id, 'R-OLD-IGNORED');
    for (const [name, body] of calls) {
      assert.notEqual(body.conversation, oldConversation, `${name} 不使用模型填写的旧对话号`);
      assert.notEqual(body.conversation, parent.id, `${name} 不使用根会话`);
    }
    assert.equal(calls.find(([name]) => name === 'submit')[1].agent, author);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});


test('世界放行确认沿用：确认动作先写回，再按同一校验器预检，并回显确认与剩余差异', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'world-confirm-child';
  await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'document'}));
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = JSON.parse(options.body ?? '{}');
    calls.push([path.split('/').at(-1), input]);
    if (path.endsWith('/world_confirm')) {
      assert.equal(input.conversation, author, '确认沿用用当前会话身份，不需要模型补对话号');
      assert.equal(input.task_id, taskId);
      assert.equal(input.agent, author);
      assert.deepEqual(input.adoptions, [{profile_id: 'p1', adopted_version: 2}]);
      assert.equal(input.preview_version, 'pv-1');
      assert.equal(input.reason, '同名同实体，按当前档案沿用');
      return Response.json({ok: true, data: {confirmed: true, valid: true,
        state: 'world_reuse_confirmed', state_label: '沿用已确认', confirmation_id: 'c-1',
        adoptions: input.adoptions, preview_version: 'pv-2', already_confirmed: false,
        blockers: [], next_action: '确认已记录；正式提交时平台按同一校验器复核'}});
    }
    if (path.endsWith('/check')) {
      assert.equal(input.adoptions, undefined, '确认项只走确认动作，不混进检查正文');
      return Response.json({ok: true, data: {valid: true, received: false,
        precheck_token: 'pv-2', preview_version: 'pv-2', state: 'prechecked'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {资产记录: {}, 本集变化与待确认项: {}}, check_only: true,
       adoptions: [{profile_id: 'p1', adopted_version: 2}], preview_version: 'pv-1',
       reason: '同名同实体，按当前档案沿用'},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    assert.deepEqual(calls.map(([name]) => name), ['world_confirm', 'check'],
      '先确认沿用，再走同一校验器预检');
    assert.equal(result.confirmed, true);
    assert.match(result.status_text, /档案沿用已确认/);
    assert.match(result.status_text, /仅预检，未收稿/);
    assert.equal(result.check_passed, true);
    assert.equal(result.preview_version, 'pv-2');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('世界放行确认退回：预览后版本已变时回显新差异和新令牌，不继续检查也不抛原始错误', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'world-stale-child';
  await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'document'}));
  const originalFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/world_confirm')) {
      return Response.json({ok: false, error: {
        code: 'WORLD_VERSION_CHANGED', reason_code: 'WORLD_VERSION_CHANGED',
        message: '预览后档案版本或采用稿已变化，请按新的候选、版本与依据重新确认',
        preview_version: 'pv-2',
        blockers: [{location: '资产[0] 夕阳山', field: 'profile_id',
          reason: '开工后档案版本已变化，需确认是否采用当前档案',
          allowed_actions: ['REUSE_CURRENT', 'REFRESH_SNAPSHOT', 'REOPEN_WITH_NEW_VERSION'],
          candidates: [{profile_id: 'p1', name: '夕阳山', current_version: 3}]}],
        next_action: '按新的候选与预览令牌重新确认，不需要重新开工'}});
    }
    throw new Error(`确认退回后不应再请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {资产记录: {}, 本集变化与待确认项: {}}, check_only: true,
       adoptions: [{profile_id: 'p1', adopted_version: 2}], preview_version: 'pv-1'},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    assert.deepEqual(calls, ['world_confirm'], '确认退回后不再按旧令牌继续检查');
    assert.equal(result.confirmed, false);
    assert.equal(result.code, 'WORLD_VERSION_CHANGED');
    assert.equal(result.preview_version, 'pv-2');
    assert.match(result.status_text, /档案沿用未确认/);
    assert.match(result.status_text, /资产\[0\] 夕阳山/);
    assert.match(result.status_text, /当前版本 3/);
    assert.match(result.status_text, /重新确认|重新开工/);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

test('世界放行预检未通过时逐项列出候选、当前版本、原因与允许操作，并带出预览令牌', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'world-precheck-child';
  await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'document'}));
  const blocker = {location: '资产[0] 夕阳山', field: 'name',
    reason: '项目已有同名档案，确认后按档案编号采用',
    allowed_actions: ['REUSE_CURRENT', 'REFRESH_SNAPSHOT'],
    candidates: [{profile_id: 'p1', name: '夕阳山', current_version: 2}]};
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async url => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/check')) {
      return Response.json({ok: true, data: {valid: false, received: false,
        state: 'world_conflict', preview_version: 'pv-9',
        blockers: [blocker], reuse_preview: {preview_version: 'pv-9', blockers: [blocker]},
        next_action: '按预览逐项确认沿用后再交稿'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {资产记录: {}, 本集变化与待确认项: {}}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(2000)});
    assert.equal(result.valid, false);
    assert.equal(result.preview_version, 'pv-9');
    assert.match(result.status_text, /还有 1 项档案差异未确认/);
    assert.match(result.status_text, /资产\[0\] 夕阳山/);
    assert.match(result.status_text, /夕阳山（当前版本 2）/);
    assert.match(result.status_text, /REUSE_CURRENT/);
    assert.match(result.status_text, /adoptions|preview_version/);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRunFiles(runId);
  }
});

// ---------------------------------------------------------------- 收件状态：接收者核实、正式补交与同稿去重

function receiptStatePath(runId, taskId) {
  return join(spool, `${runId}-收件状态-${taskId}.json`);
}

async function readReceiptState(runId, taskId) {
  await waitUntil(async () => fileExists(receiptStatePath(runId, taskId)), '收件状态没有落盘');
  return JSON.parse(await readFile(receiptStatePath(runId, taskId), 'utf8'));
}

/** 收件状态是异步落盘的：等目标状态出现再核对，避免刚提交就读到上一状态。 */
async function waitReceiptState(runId, taskId, expected) {
  const deadline = Date.now() + 4000;
  let last = null;
  while (Date.now() < deadline) {
    last = await readReceiptState(runId, taskId).catch(() => null);
    if (last?.state === expected) return last;
    await sleep(20);
  }
  throw new Error(`收件状态没有到 ${expected}，当前：${JSON.stringify(last)}`);
}

const receiptBootstrap = () => Response.json({token: 'test', delivery_stage: true, delivery_recovery: true,
  features: ['delivery_stage'], workflow_version: '1.6.2',
  plugin_compat: {min_plugin_version: '1.0.0', max_plugin_version: '1.99.99',
    max_is_inclusive: true, compatible_major: '1'}});

test('只有预检、没有活跃接收者：明确未收稿并给正式补交入口，不提示交回聊天', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'receipt-precheck-child';
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/recover')) {
      return Response.json({ok: true, data: recoveryView({runId, runCode: 'P2C3D4', taskId, taskCode,
        author, conversation: 'receipt-driver', deliveryMode: 'document', phase: 'world_release'})});
    }
    if (path.endsWith('/check')) return Response.json({ok: true, data: {valid: true, precheck: true}});
    throw new Error(`文稿只预检时不应走正式写入：${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const result = await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {资产记录: {}, 本集变化与待确认项: {}}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(3000)});
    assert.deepEqual(calls, ['recover', 'check'], '只有预检，不登记暂存也不正式提交');
    assert.equal(result.delivery_mode, 'document');
    assert.equal(result.receiver_active, false, '没有活跃接收者不能声称正在收件');
    assert.match(result.status_text, /仅预检，未收稿/);
    assert.match(result.status_text, /没有确认到本任务的活跃接收者/);
    assert.match(result.note, /未收稿/);
    assert.match(result.note, /没有确认到本任务的活跃接收者/);
    assert.match(result.note, /formal_submit=true/, '没有接收者时给可直接执行的正式补交入口');
    assert.doesNotMatch(result.note, /请把完整结构化正文作为最终回答交回聊天/,
      '没有确认接收者时不能再提示聊天交付');
    assert.doesNotMatch(result.note, /正在收件/);
    assert.equal(result.receipt_state, 'binding_only', '只恢复绑定不是收件');
    assert.match(result.next_action, /formal_submit=true/);
    const state = await waitReceiptState(runId, taskId, 'binding_only');
    assert.equal(state.state, 'binding_only');
    assert.ok(state.reason_code, '没有接收者也要记录可定位的原因码');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('有活跃接收者的文稿回合被正常收取；同稿只收一次，不同稿保留原回执并要求选择', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const childId = 'receipt-document-child';
  const content = JSON.stringify({剧本内容: '第一场 夜 外 山道', 分场: [{场次: 1, 内容: '雨中山道'}]});
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const calls = [];
  const platformReceipts = [];
  let stream;
  let capturedDigest = null;
  let submitted = 0;
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}],
    tasks: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}]};
  const native = {rootOf: () => parent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const requestBody = JSON.parse(options.body ?? '{}');
    calls.push([path.split('/').at(-1), requestBody]);
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {task_id: taskId, task_code: taskCode,
      agent: childId, project: scope, phase: 'production', production_stage: 'script', delivery: 'document',
      name: '写剧本', outputs: ['script'], dispatch_binding: {conversation: parent.id, run_id: runId,
        run_code: 'R2C3D4', task_id: taskId, task_code: taskCode, author: childId, dispatcher: parent.id,
        takeover_generation: 0, claimed: true, delivery_mode: 'document'}}});
    if (path.endsWith('/snapshot')) {
      return Response.json({ok: true, data: {...pending, receipts: platformReceipts}});
    }
    if (path.endsWith('/stage')) {
      if (requestBody.digest) capturedDigest = requestBody.digest;
      return Response.json({ok: true, data: {staged: true, retryable: true}});
    }
    if (path.endsWith('/check')) {
      return Response.json({ok: true, data: {precheck: true, received: false, precheck_token: 'TOKEN-RECEIPT'}});
    }
    if (path.endsWith('/submit')) {
      submitted += 1;
      platformReceipts.push({task_id: taskId, receipt_id: `R-RECEIPT-${submitted}`,
        content_digest: requestBody.digest ?? capturedDigest});
      return Response.json({ok: true, data: {receipt_id: `R-RECEIPT-${submitted}`, task_id: taskId,
        content_digest: capturedDigest}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'receipt-auto', signal: AbortSignal.timeout(10000)});
    await waitUntil(() => sent.length === 1, '文稿任务没有派发到作者会话');
    assert.match(sent[0][0].text, /作为最终回答|完整合法的 JSON/, '文稿派工消息要求把完整正文作为最终回答');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    emit({type: 'turn/start', data: {}});
    emit({type: 'user/message', data: {content: [{type: 'text', text: `{"task_id":"${taskId}"}`}]}});
    emit({type: 'assistant/message', data: {message: {content: [{type: 'text', text: content}]}}});
    emit({type: 'turn/end', data: {reason: {kind: 'completed'}}});
    await waitUntil(() => submitted === 1, '活跃接收者存在时没有自动收取聊天里的完整正文');
    const state = await waitReceiptState(runId, taskId, 'received');
    assert.equal(state.state, 'received', '平台正式收稿后才记已收稿');
    assert.ok(state.digest, '收件状态保存规范化内容摘要');
    assert.equal(state.digest_length, content.length);
    assert.ok(state.receipt_id);
    assert.equal(state.host_turn?.index, 1, '收件状态记录对应本次宿主回合');

    const submitTool = () => tools.get('woai_submit_director_task');
    const beforeSame = calls.length;
    const reused = await submitTool().execute({task_id: taskCode, result: content, formal_submit: true},
      {agent: {id: childId}, signal: AbortSignal.timeout(3000)});
    assert.equal(reused.reused, true, '同一份稿只收一次，直接沿用原回执');
    assert.equal(reused.receipt_state, 'received');
    assert.match(reused.status_text, /已收稿/);
    assert.equal(submitted, 1, '同稿正式补交不再重复提交');
    assert.ok(calls.slice(beforeSame).every(([name]) => !['stage', 'check', 'submit'].includes(name)),
      '同稿沿用原回执不再向平台写稿或提交');

    const repeated = [];
    for (let index = 0; index < 3; index += 1) {
      repeated.push(await submitTool().execute({task_id: taskCode, result: content, formal_submit: true},
        {agent: {id: childId}, signal: AbortSignal.timeout(3000)}));
    }
    assert.ok(repeated.every(view => view.reused === true));
    assert.equal(submitted, 1, '三次重复同稿仍然只收一次');

    const changed = JSON.stringify({剧本内容: '第二版重写', 分场: [{场次: 1, 内容: '换景'}]});
    const conflict = await submitTool().execute({task_id: taskCode, result: changed, formal_submit: true},
      {agent: {id: childId}, signal: AbortSignal.timeout(3000)});
    assert.equal(conflict.needs_author_confirmation, true, '不同稿不能自动覆盖');
    assert.match(conflict.status_text, /尚未正式收稿/);
    assert.match(conflict.status_text, /保留原回执|不会自动覆盖/);
    assert.equal(conflict.receipt_state, 'awaiting_confirmation');
    assert.equal(submitted, 1, '不同稿保留原回执，不写入也不重复提交');
    const conflictState = await waitReceiptState(runId, taskId, 'awaiting_confirmation');
    assert.equal(conflictState.state, 'awaiting_confirmation');
    assert.ok(conflictState.reason_code);

    const log = await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => '');
    const mine = log.split('\n').filter(line => line && (line.includes(runId) || line.includes('R2C3D4')
      || line.includes(taskCode)));
    assert.ok(mine.length, '收件链路要留下可定位的短日志');
    assert.ok(mine.every(line => !line.includes('雨中山道')), '日志不记录正文');
    assert.ok(mine.some(line => line.includes('"step":"received"')), '日志记录收稿步骤');
    assert.ok(mine.every(line => line.includes('reason_code')), '日志行都带原因码');

    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    try { stream.enqueue(event({...pending, status: 'paused'})); stream.close(); } catch { /* 已关闭 */ }
    await running?.catch?.(() => {});
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('完成回调先后颠倒：先到的空回调不销毁随后带回的正文字，只收一次', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const childId = 'receipt-order-child';
  const content = JSON.stringify({剧本内容: '回调颠倒样本'});
  const tools = new Map();
  const listeners = new Map();
  const calls = [];
  let stream;
  let failCalls = 0;
  let submitted = 0;
  let resolveActivation;
  const activation = new Promise(resolve => { resolveActivation = resolve; });
  let activationStarted = false;
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}],
    tasks: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}]};
  const native = {rootOf: () => parent, listDescendants: async () => [], resolveMaxDepth: () => 2,
    async startActivation() { activationStarted = true; return {result: activation}; }};
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const requestBody = JSON.parse(options.body ?? '{}');
    calls.push([path.split('/').at(-1), requestBody]);
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pending));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {task_id: taskId, task_code: taskCode,
      agent: childId, project: scope, phase: 'production', production_stage: 'script', delivery: 'document',
      name: '写剧本', outputs: ['script'], dispatch_binding: {conversation: parent.id, run_id: runId,
        run_code: 'L8M9N2', task_id: taskId, task_code: taskCode, author: childId, dispatcher: parent.id,
        takeover_generation: 0, claimed: true, delivery_mode: 'document'}}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pending, receipts: []}});
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) {
      return Response.json({ok: true, data: {precheck: true, received: false, precheck_token: 'TOKEN-ORDER'}});
    }
    if (path.endsWith('/submit')) {
      submitted += 1;
      return Response.json({ok: true, data: {receipt_id: 'R-ORDER', task_id: taskId}});
    }
    if (path.endsWith('/fail')) { failCalls += 1; return Response.json({ok: true, data: {}}); }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'receipt-order', signal: AbortSignal.timeout(10000)});
    await waitUntil(() => activationStarted, '文稿任务没有派发到作者会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    // 空回调先到：回合正常结束，但这条完成通知没有带正文。
    emit({type: 'turn/start', data: {}});
    emit({type: 'user/message', data: {content: [{type: 'text', text: `task_id: ${taskCode}`}]}});
    emit({type: 'turn/end', data: {reason: {kind: 'completed'}}});
    await waitUntil(() => failCalls === 1, '空完成回调没有按无回执登记，等待下一步');
    // 另一条完成回调随后带回有效正文：不能因为空回调先到就丢掉正文。
    resolveActivation({stopReason: 'completed', output: [{type: 'text', text: content}]});
    await waitUntil(() => submitted === 1, '空回调先到后，随后带回的正文没有被收取');
    const state = await waitReceiptState(runId, taskId, 'received');
    assert.equal(state.state, 'received');
    assert.ok(state.receipt_id);
    assert.ok(state.digest);
    assert.ok(calls.some(([name, body]) => name === 'stage' && body.digest),
      '正文先留存并生成摘要后才走网络收件');
    stream.enqueue(event({...pending, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    try { stream.enqueue(event({...pending, status: 'paused'})); stream.close(); } catch { /* 已关闭 */ }
    await running?.catch?.(() => {});
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('提交响应丢失先回读：查到回执才显示已收稿，查不到明确未收稿并保留正文', async () => {
  const runId = newRunId();
  const author = 'receipt-loss-author';
  const platformReceipts = [];
  let capturedDigest = null;
  let submits = 0;
  let mode = 'lost-with-receipt';
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const body = JSON.parse(options.body ?? '{}');
    if (path.endsWith('/stage')) {
      capturedDigest = body.digest;
      return Response.json({ok: true, data: {staged: true, retryable: true}});
    }
    if (path.endsWith('/check')) {
      return Response.json({ok: true, data: {precheck: true, received: false, precheck_token: 'TOKEN-LOSS'}});
    }
    if (path.endsWith('/submit')) {
      submits += 1;
      if (mode === 'lost-with-receipt') {
        platformReceipts.push({task_id: body.task_id, receipt_id: 'R-LOST', content_digest: capturedDigest});
      }
      throw new TypeError('fetch failed');
    }
    if (path.endsWith('/snapshot')) {
      return Response.json({ok: true, data: {...scope, run_id: runId, receipts: platformReceipts}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submitTool = tools.get('woai_submit_director_task');
    const firstTask = newTaskId();
    const firstCode = newShortCode();
    await writeBinding(bindingFixture({runId, taskId: firstTask, taskCode: firstCode, author,
      deliveryMode: 'document'}));
    const recovered = await submitTool.execute(
      {task_id: firstCode, result: JSON.stringify({剧本内容: '响应丢失但有回执'}), formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(submits, 1);
    assert.equal(recovered.readback, true, '只有回读到正式回执才确认已收稿');
    assert.equal(recovered.receipt_state, 'received');
    assert.equal(recovered.receipt_id, 'R-LOST');
    assert.match(recovered.status_text, /已收稿/);
    assert.doesNotMatch(recovered.status_text, /尚未正式收稿/);

    mode = 'lost-no-receipt';
    const secondTask = newTaskId();
    const secondCode = newShortCode();
    await writeBinding(bindingFixture({runId, taskId: secondTask, taskCode: secondCode, author,
      deliveryMode: 'document'}));
    const lost = await submitTool.execute(
      {task_id: secondCode, result: JSON.stringify({剧本内容: '响应丢失且没有回执'}), formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(lost.receipt_state, 'saved', '结果未知时只能是已保存未提交');
    assert.match(lost.status_text, /未显示已收稿/);
    assert.match(lost.status_text, /已回读平台，未发现本任务正式回执/);
    assert.equal(lost.receipt_reason_code, 'NETWORK');
    assert.equal(lost.valid, false);
    assert.equal(submits, 2);
    const raw = await readdir(spool);
    assert.ok(raw.some(name => name.startsWith(`${runId}-receipt-${secondTask}-raw-`)),
      '结果未知时原样正文必须保留');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('显式阶段原样透传：预览和正式开工发送同一个阶段字段，旧客户端只传导演稿仍兼容', async () => {
  const tools = new Map();
  const starts = [];
  const agent = modelAgent();
  const {llm} = modelHost();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    const body = JSON.parse(options.body ?? '{}');
    if (path.endsWith('/director-run/start')) {
      starts.push(body);
      // 旧客户端只传导演稿的第一次预览：平台按放行状态给出实际阶段并要求补阶段后正式开工。
      if (body.preview_only && !body.stage) {
        return Response.json({ok: true, data: {status: 'waiting', requested_stage: null,
          stage: '转分镜', stage_id: 'storyboard', intent: 'continue', needs_stage: true,
          adopted: {document_id: 'director-1', revision: 1},
          blockers: [], missing: [], next_action: '本集物理世界整理已放行，下一步为转分镜；正式开工请指定阶段'}});
      }
      return Response.json({ok: true, data: {...scope, run_id: `drama-pipeline-${'5'.repeat(32)}`,
        status: 'paused', stage: body.stage, receipts: [], active: []}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    apply({get: key => key === 'subagents' ? {rootOf: () => agent, resolveMaxDepth: () => 2}
      : key === 'llm' ? llm : undefined, on() {},
      tools: {register: tool => tools.set(tool.name, tool)}});
    const run = tools.get('woai_run_director_workflow');
    await run.execute({...scope, action: 'preview', stage: 'director', script_document_id: 'doc-1',
      revision: 1}, {agent, rootCallId: 'stage-preview', signal: AbortSignal.timeout(5000)});
    await run.execute({...scope, stage: 'director', script_document_id: 'doc-1', revision: 1},
      {agent, rootCallId: 'stage-start', signal: AbortSignal.timeout(5000)});
    await run.execute({...scope, stage: 'world', director_document_id: 'director-1', revision: 1},
      {agent, rootCallId: 'stage-world', signal: AbortSignal.timeout(5000)});
    await run.execute({...scope, director_document_id: 'director-1', revision: 1},
      {agent, rootCallId: 'stage-legacy', signal: AbortSignal.timeout(5000)});
    assert.equal(starts.length, 6, '旧客户端先预览取阶段、补阶段再预览、最后只正式开工一次');
    assert.equal(starts[0].stage, 'director', '预览原样透传显式阶段');
    assert.equal(starts[0].preview_only, true);
    assert.equal(starts[1].stage, 'director', '正式开工透传同一个阶段字段');
    assert.equal(starts[2].stage, 'world', '世界阶段同样原样透传，不由插件清空');
    assert.equal('stage' in starts[3], false, '旧客户端第一次预览不补造阶段，由平台给出实际阶段');
    assert.equal(starts[3].preview_only, true);
    assert.equal(starts[4].stage, 'storyboard', '按平台返回的实际阶段补全后再预览一次');
    assert.equal(starts[4].preview_only, true);
    assert.equal(starts[5].stage, 'storyboard', '正式开工使用补全后的阶段，只开工一次');
    assert.equal('preview_only' in starts[5], false);
    assert.equal(starts[5].director_document_id, 'director-1', '导演稿编号照旧带上，只用于核对采用版本');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('等待结果可读：其他会话在途不显示对方轮次编号，同对话沿用标出 reused，预览字段原样带回', async () => {
  const tools = new Map();
  const agent = modelAgent();
  const {llm} = modelHost();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return bootstrap();
    const body = JSON.parse(options.body ?? '{}');
    if (path.endsWith('/director-run/start')) {
      if (body.preview_only && body.director_document_id === 'dup-1') {
        return Response.json({ok: true, data: {status: 'waiting', duplicate: true,
          stage: '转分镜', stage_id: 'storyboard', run_id: 'other-session-run', code: 'OTHER123',
          missing: ['本集该阶段已有其他会话的轮次，当前会话无权查看其内容；请等待该轮次完成或回到原会话继续'],
          next_action: '回到原会话继续该轮次'}});
      }
      if (body.preview_only && body.director_document_id === 'item-1') {
        return Response.json({ok: true, data: {status: 'waiting',
          requested_stage: '转分镜', stage: '转分镜', stage_id: 'storyboard', stage_source: 'requested',
          intent: 'explicit', needs_stage: false,
          adopted: {document_id: 'director-1', revision: 1},
          existing_release: {document_id: 'director-1', revision: 1},
          existing_round: {run_id: 'own-run', run_code: 'OWN123', status: 'paused', in_progress: false},
          blockers: [{reason_code: 'revision_changed', message: '导演稿修订已变化', stage: 'storyboard'}],
          missing: ['导演稿修订已变化'], next_action: '核对采用版本后重新预览'}});
      }
      return Response.json({ok: true, data: {...scope, run_id: `drama-pipeline-${'6'.repeat(32)}`,
        status: 'paused', stage: body.stage, reused: true, receipts: [], active: []}});
    }
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    apply({get: key => key === 'subagents' ? {rootOf: () => agent, resolveMaxDepth: () => 2}
      : key === 'llm' ? llm : undefined, on() {},
      tools: {register: tool => tools.set(tool.name, tool)}});
    const run = tools.get('woai_run_director_workflow');
    const others = await run.execute({...scope, action: 'preview', stage: 'storyboard',
      director_document_id: 'dup-1'}, {agent, rootCallId: 'wait-others', signal: AbortSignal.timeout(5000)});
    assert.equal(others.duplicate, true);
    assert.ok(!JSON.stringify(others).includes('other-session-run'), '不显示其他会话的轮次编号');
    assert.ok(!JSON.stringify(others).includes('OTHER123'), '不显示其他会话的轮次短码');
    assert.match(others.note, /其他会话/);
    assert.match(others.note, /没有新建轮次/);
    const itemized = await run.execute({...scope, action: 'preview', stage: 'storyboard',
      director_document_id: 'item-1'}, {agent, rootCallId: 'wait-itemized', signal: AbortSignal.timeout(5000)});
    assert.equal(itemized.requested_stage, '转分镜');
    assert.equal(itemized.stage_id, 'storyboard');
    assert.equal(itemized.stage_source, 'requested');
    assert.equal(itemized.intent, 'explicit');
    assert.equal(itemized.needs_stage, false);
    assert.equal(itemized.adopted.document_id, 'director-1');
    assert.equal(itemized.existing_release.revision, 1);
    assert.equal(itemized.existing_round.run_code, 'OWN123');
    assert.equal(itemized.blockers[0].reason_code, 'revision_changed');
    assert.match(itemized.next_action, /重新预览/);
    const reused = await run.execute({...scope, stage: 'storyboard', director_document_id: 'reuse-1'},
      {agent, rootCallId: 'wait-reused', signal: AbortSignal.timeout(5000)});
    assert.equal(reused.reused, true);
    assert.match(reused.note, /沿用|reused/);
    assert.match(reused.note, /没有新建开工/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

// ---------------------------------------------------------------- 跨入口契约：暂存判定、同稿核对、编号与持久化顺序

// 与平台 digest 同口径的原始内容指纹：键排序、无空格、非 ASCII 原样，用于核对回读到的回执是否本次这份稿。
function rawFingerprint(value) {
  const canonical = input => {
    if (input === null || input === undefined) return 'null';
    if (typeof input === 'number') return Number.isFinite(input) ? JSON.stringify(input) : 'null';
    if (typeof input === 'boolean' || typeof input === 'string') return JSON.stringify(input);
    if (Array.isArray(input)) return `[${input.map(item => canonical(item)).join(',')}]`;
    if (typeof input === 'object') {
      return `{${Object.keys(input).sort()
        .map(key => `${JSON.stringify(key)}:${canonical(input[key])}`).join(',')}}`;
    }
    return 'null';
  };
  return createHash('sha256').update(canonical(value)).digest('hex');
}

test('平台首次暂存只是登记：继续预检和正式提交并取得回执，不显示已隔离；连续更新落盘为最终状态', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'stage-first-author';
  const calls = [];
  const received = [];
  let stages = 0;
  let submits = 0;
  let content = JSON.stringify({剧本内容: '首次暂存稿', 分场: [{场次: 1, 内容: '开场'}]});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const body = JSON.parse(options.body ?? '{}');
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...scope, run_id: runId, receipts: received}});
    if (path.endsWith('/stage')) {
      stages += 1;
      // 平台首次登记暂存的真实结构：已登记、未收稿、不可自动重试，但没有隔离记录。
      return Response.json({ok: true, data: {run_id: runId, task_id: taskId, received: false, reused: false,
        retryable: false, auto_retry_allowed: false, isolated: null,
        staged: {task_id: taskId, digest: body.digest}, needs_author_confirmation: false,
        note: '暂存已登记，等待正式提交'}});
    }
    if (path.endsWith('/check')) {
      return Response.json({ok: true, data: {valid: true, precheck: true, received: false,
        precheck_token: 'TOKEN-FIRST'}});
    }
    if (path.endsWith('/submit')) {
      submits += 1;
      const receipt = {receipt_id: 'R-FIRST', task_id: taskId, run_id: runId,
        agent: author, phase: 'script', fingerprint: rawFingerprint(body.result)};
      received.push(receipt);
      return Response.json({ok: true, data: receipt});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'document'}));
    const submitTool = tools.get('woai_submit_director_task');
    const result = await submitTool.execute({task_id: taskCode, result: content, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(stages, 1, '首次暂存只登记一次');
    assert.equal(submits, 1, '暂存成功后必须继续正式提交，不能停在暂存');
    assert.ok(calls.includes('stage') && calls.includes('check') && calls.includes('submit'));
    assert.equal(result.receipt_id, 'R-FIRST');
    assert.equal(result.receipt_state, 'received');
    assert.match(result.status_text, /已收稿/);
    assert.doesNotMatch(result.status_text, /隔离/, '正常暂存不是隔离');
    const first = await waitReceiptState(runId, taskId, 'received');
    assert.equal(first.state, 'received');

    // 紧接一次不同正文：不能沿用旧回执，也不能被更早的低阶段写入把最终状态改回去。
    await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'document'}));
    content = JSON.stringify({剧本内容: '第二版', 分场: [{场次: 1, 内容: '换景'}]});
    const conflict = await submitTool.execute({task_id: taskCode, result: content, formal_submit: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(conflict.needs_author_confirmation, true);
    const final = await waitReceiptState(runId, taskId, 'awaiting_confirmation');
    assert.equal(final.state, 'awaiting_confirmation');
    assert.equal(final.reason_code, 'DIFFERENT_CONTENT');
    assert.equal(submits, 1, '不同稿不再正式提交，原回执保留');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('平台暂存判定同稿沿用或多候选待确认时：沿用可继续提交，多候选停在等待确认', async () => {
  const runId = newRunId();
  const duplicateTask = newTaskId();
  const duplicateCode = newShortCode();
  const candidateTask = newTaskId();
  const candidateCode = newShortCode();
  const author = 'stage-reuse-author';
  const calls = [];
  let submits = 0;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const body = JSON.parse(options.body ?? '{}');
    calls.push([path.split('/').at(-1), body.task_id]);
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...scope, run_id: runId, receipts: []}});
    if (path.endsWith('/stage')) {
      if (body.task_id === candidateTask) {
        return Response.json({ok: true, data: {received: false, reused: false, retryable: false,
          auto_retry_allowed: false, isolated: null, staged: null, needs_author_confirmation: true,
          candidates: ['AB23CD', 'CD34EF'], note: '同一任务存在多份不同候选，需要原作者确认'}});
      }
      // 平台判定“同稿已在暂存区”：只是暂存复用，不是正式收稿。
      return Response.json({ok: true, data: {received: false, reused: true, retryable: false,
        auto_retry_allowed: false, isolated: null, staged: {task_id: duplicateTask, digest: body.digest},
        note: '同稿已暂存，复用暂存记录'}});
    }
    if (path.endsWith('/check')) {
      return Response.json({ok: true, data: {valid: true, precheck: true, received: false,
        precheck_token: 'TOKEN-REUSE'}});
    }
    if (path.endsWith('/submit')) {
      submits += 1;
      return Response.json({ok: true, data: {receipt_id: `R-REUSE-${submits}`, task_id: body.task_id,
        fingerprint: rawFingerprint(body.result)}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submitTool = tools.get('woai_submit_director_task');
    await writeBinding(bindingFixture({runId, taskId: duplicateTask, taskCode: duplicateCode, author,
      deliveryMode: 'document'}));
    const reused = await submitTool.execute({task_id: duplicateCode, result: JSON.stringify({剧本内容: '已暂存同稿'}),
      formal_submit: true}, {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(submits, 1, '暂存复用不等于已收稿，必须继续正式提交');
    assert.equal(reused.receipt_state, 'received');
    assert.equal(reused.receipt_id, 'R-REUSE-1');

    await writeBinding(bindingFixture({runId, taskId: candidateTask, taskCode: candidateCode, author,
      deliveryMode: 'document'}));
    const before = submits;
    const waiting = await submitTool.execute({task_id: candidateCode, result: JSON.stringify({剧本内容: '多候选稿'}),
      formal_submit: true}, {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(waiting.needs_author_confirmation, true, '多候选必须交给原作者确认');
    assert.equal(submits, before, '多候选不自动提交');
    const state = await waitReceiptState(runId, candidateTask, 'awaiting_confirmation');
    assert.equal(state.state, 'awaiting_confirmation');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('预检核对已收稿：同一份稿才沿用原回执，另一份稿明确未收稿且旧回执只作参考', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'check-verdict-author';
  const calls = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const body = JSON.parse(options.body ?? '{}');
    calls.push(path.split('/').at(-1));
    if (path.endsWith('/check')) {
      if (body.result?.marker === 'different') {
        // 平台判定本次正文与已收稿不同：只作差异参考，不能凭旧回执通过。
        return Response.json({ok: true, data: {valid: false, precheck: true, received: false,
          already_received: true, stale_receipt: true, checked: true, code: 'CONTENT_MISMATCH',
          reason_code: 'CONTENT_MISMATCH', reason: '本次正文与已收内容不同',
          received_receipt: {receipt_id: 'R-OLD', task_id: taskId},
          content_verdict: {same_content: false, content_match: 'different', matched_by: 'normalized',
            submitted_fingerprint: 'submitted-fp', received_fingerprint: 'received-fp'}}});
      }
      return Response.json({ok: true, data: {valid: true, precheck: true, received: true,
        same_content: true, content_match: 'same', matched_by: 'normalized',
        receipt: {receipt_id: 'R-OLD', task_id: taskId},
        content_verdict: {same_content: true, content_match: 'same', matched_by: 'normalized',
          submitted_fingerprint: 'same-fp', received_fingerprint: 'same-fp'}}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    await writeBinding(bindingFixture({runId, taskId, taskCode, author, deliveryMode: 'tool'}));
    const submitTool = tools.get('woai_submit_director_task');
    const same = await submitTool.execute({task_id: taskCode, result: {marker: 'same'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(same.check_passed, false, '已收稿的同一份稿不能再算新通过');
    assert.equal(same.same_content, true);
    assert.equal(same.receipt_id, 'R-OLD', '同稿可以找回原回执');
    assert.equal(same.receipt?.receipt_id, 'R-OLD');
    assert.match(same.status_text, /同一份稿/);
    assert.match(same.status_text, /未新增收稿/);
    assert.doesNotMatch(same.status_text, /本次通过/);

    const different = await submitTool.execute({task_id: taskCode, result: {marker: 'different'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(different.check_passed, false, '不同内容不能按已收稿通过');
    assert.equal(different.same_content, false);
    assert.equal(different.receipt, null, '不同稿不能把旧回执当作本次回执');
    assert.equal(different.existing_receipt?.receipt_id, 'R-OLD', '旧回执只作差异参考');
    assert.equal(different.submitted_fingerprint, 'submitted-fp');
    assert.equal(different.received_fingerprint, 'received-fp');
    assert.match(different.status_text, /另一份稿/);
    assert.match(different.status_text, /未收稿/);
    assert.match(different.status_text, /旧回执/);
    assert.ok(calls.every(name => !['stage', 'submit'].includes(name)), '预检不写入也不提交');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('提交响应丢失回读：回执内容指纹不同不认本次成功；一致才按回读确认', async () => {
  const runId = newRunId();
  const author = 'readback-fingerprint-author';
  const receipts = [];
  let mode = 'different';
  let submits = 0;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const body = JSON.parse(options.body ?? '{}');
    if (path.endsWith('/stage')) {
      return Response.json({ok: true, data: {received: false, reused: false, retryable: false,
        auto_retry_allowed: false, isolated: null, staged: {task_id: body.task_id}}});
    }
    if (path.endsWith('/check')) {
      if (receipts.length) {
        return Response.json({ok: true, data: {valid: false, precheck: true, received: false,
          already_received: true, stale_receipt: true, code: 'CONTENT_MISMATCH',
          content_verdict: {same_content: false, content_match: 'different', matched_by: 'normalized'}}});
      }
      return Response.json({ok: true, data: {valid: true, precheck: true, received: false,
        precheck_token: 'TOKEN-READBACK'}});
    }
    if (path.endsWith('/submit')) {
      submits += 1;
      receipts.push({task_id: body.task_id, receipt_id: `R-READBACK-${submits}`,
        fingerprint: mode === 'different' ? rawFingerprint({另一份: '已收稿'}) : rawFingerprint(body.result)});
      throw new TypeError('fetch failed');
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {receipts}});
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const submitTool = tools.get('woai_submit_director_task');
    const lostTask = newTaskId();
    const lostCode = newShortCode();
    await writeBinding(bindingFixture({runId, taskId: lostTask, taskCode: lostCode, author}));
    await assert.rejects(submitTool.execute({task_id: lostCode, result: {剧本内容: '另一份稿'}},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)}),
      error => /已有正式回执/.test(error.message) && /不同/.test(error.message),
      '回执内容不同不能报本次成功');
    const waiting = await waitReceiptState(runId, lostTask, 'awaiting_confirmation');
    assert.equal(waiting.state, 'awaiting_confirmation');
    assert.equal(waiting.reason_code, 'DIFFERENT_CONTENT');

    mode = 'same';
    const sameTask = newTaskId();
    const sameCode = newShortCode();
    await writeBinding(bindingFixture({runId, taskId: sameTask, taskCode: sameCode, author}));
    const confirmed = await submitTool.execute({task_id: sameCode, result: {剧本内容: '同一份稿'}},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(confirmed.readback, true, '指纹一致才按回读确认已收稿');
    assert.equal(confirmed.receipt_state, 'received');
    const same = await waitReceiptState(runId, sameTask, 'received');
    assert.equal(same.state, 'received');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(runId);
  }
});

test('恢复范围按平台内部编号登记：短编号继续长轮次，恢复请求统一带 only_current，后续交稿仍带放行即停', async () => {
  const longRunId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'identity-author';
  const shortCode = newShortCode();
  const resumes = [];
  const checks = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    const body = JSON.parse(options.body ?? '{}');
    if (path.endsWith('/resume')) {
      resumes.push(body);
      // 用户给短编号，平台解析后返回内部长编号。
      return Response.json({ok: true, data: {...scope, run_id: longRunId, code: shortCode,
        status: 'paused', stage: 'script', receipts: [], active: []}});
    }
    if (path.endsWith('/check')) {
      checks.push(body);
      return Response.json({ok: true, data: {valid: true, precheck: true, received: false}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  try {
    const tools = new Map();
    freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
    const run = tools.get('woai_run_director_workflow');
    const resumed = await run.execute({...scope, run_id: shortCode, recover_only: true},
      {agent: parent, rootCallId: 'recover-scope', signal: AbortSignal.timeout(5000)});
    assert.equal(resumes.length, 1);
    assert.equal(resumes[0].only_current, true, '恢复范围统一用平台认可的 only_current 表达');
    assert.equal(resumes[0].recover_only, true, '保留旧拼写兼容旧服务端');
    assert.equal(resumes[0].stop_after_release, true);
    assert.equal(resumed.run_id, longRunId);
    assert.equal(resumed.status, 'paused');

    await writeBinding(bindingFixture({runId: longRunId, taskId, taskCode, author, deliveryMode: 'tool'}));
    await tools.get('woai_submit_director_task').execute(
      {task_id: taskCode, result: {verdict: 'pass'}, check_only: true},
      {agent: {id: author}, signal: AbortSignal.timeout(5000)});
    assert.equal(checks.length, 1);
    assert.equal(checks[0].stop_after_release, true,
      '按平台内部编号登记的恢复范围要作用到后续交稿');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(20);
    await cleanupRunFiles(longRunId);
  }
});

// ---------------------------------------------------------------- P0 跨稿隔离：同会话多任务按回合归属

test('同一作者连续五场共用会话：第二场错收回执原文不登记正文，五场按本回合派工消息分别收稿', async () => {
  const runId = newRunId();
  const childId = 'shared-session-author';
  const scenes = [1, 2, 3, 4, 5].map(no => ({no, taskId: newTaskId(), taskCode: newShortCode()}));
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const submissions = [];
  const receipts = new Map();
  let stream;
  const tasksPayload = scenes.map(scene => ({task_id: scene.taskId, agent: childId,
    delivery: 'document', name: `写第${scene.no}场`}));
  const pendingState = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: tasksPayload, tasks: tasksPayload};
  const native = {rootOf: () => parent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  const receiptOf = scene => ({receipt_id: `R-SCENE-${scene.no}`, task_id: scene.taskId,
    status: 'received', raw_fingerprint: 'd'.repeat(64)});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pendingState});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pendingState));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) {
      const scene = scenes.find(item => item.taskId === body.task_id) ?? scenes[0];
      return Response.json({ok: true, data: {task_id: scene.taskId, task_code: scene.taskCode,
        agent: childId, project: scope, phase: 'production', production_stage: 'script',
        delivery: 'document', name: `写第${scene.no}场`, outputs: ['script'],
        dispatch_binding: {conversation: parent.id, run_id: runId, run_code: 'R5C6D7',
          task_id: scene.taskId, task_code: scene.taskCode, author: childId, dispatcher: parent.id,
          takeover_generation: 0, claimed: true, delivery_mode: 'document'}}});
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true,
      data: {...pendingState, receipts: [...receipts.values()]}});
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) return Response.json({ok: true,
      data: {precheck: true, received: false, precheck_token: 'TOKEN-SCENES'}});
    if (path.endsWith('/submit')) {
      submissions.push(body);
      const scene = scenes.find(item => item.taskId === body.task_id);
      receipts.set(body.task_id, {task_id: body.task_id, receipt_id: `R-SCENE-${scene?.no}`,
        content_digest: body.digest});
      return Response.json({ok: true, data: receipts.get(body.task_id)});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'shared-session', signal: AbortSignal.timeout(20000)});
    // 同一作者串行派工：第一场领到后，后续场次等前一场取得回执再派。
    await waitUntil(() => sent.length === 1, '第一场没有派发到作者会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const announce = () => stream.enqueue(event({...pendingState, receipts: [...receipts.values()]}));
    const bodyOf = scene => JSON.stringify({剧本内容: `第${scene.no}场完整正文`,
      分场: [{场次: scene.no, 内容: `第${scene.no}场内容`}]});
    const playTurn = (index, scene, answer, kind = 'completed') => {
      const turnId = `turn-${index}`;
      emit({type: 'turn/start', data: {turn_id: turnId}});
      emit({type: 'user/message', data: {turn_id: turnId,
        content: [{type: 'text', text: `{"task_id":"${scene.taskId}"}`}]}});
      if (answer) {
        emit({type: 'assistant/message', data: {turn_id: turnId,
          message: {content: [{type: 'text', text: answer}]}}});
      }
      emit({type: 'turn/end', data: {turn_id: turnId, reason: {kind}}});
    };
    // 第一场作者用交稿工具正式补交并取得回执；平台回执回到轮次后第二场继续派工。
    const first = await tools.get('woai_submit_director_task').execute({run_id: runId,
      task_id: scenes[0].taskId, result: {剧本内容: '第1场完整正文', 分场: [{场次: 1}]},
      formal_submit: true}, {agent: {id: childId}, signal: AbortSignal.timeout(5000)});
    assert.equal(first.receipt_id, 'R-SCENE-1');
    announce();
    await waitUntil(() => sent.length === 2, '第一场取得回执后第二场没有继续派工');
    // 第一场作者把刚拿到的回执原文当作本轮最终回答交回：只核对归属，不登记成正文。
    playTurn(0, scenes[0], JSON.stringify(receiptOf(scenes[0])));
    await sleep(60);
    assert.equal((await readReceiptState(runId, scenes[0].taskId)).state, 'received',
      '已取得的正式回执不被一条回执原文降级');
    assert.equal(submissions.length, 1, '本任务回执原文没有产生新的正文提交');
    // 第二场与第一场共用同一作者会话：把第一场回执原文当成最终回答，不得登记成第二场正文。
    playTurn(1, scenes[1], JSON.stringify(receiptOf(scenes[0])));
    const cross = await waitReceiptState(runId, scenes[1].taskId, 'isolated');
    assert.equal(cross.reason_code, 'CROSS_TASK_RECEIPT');
    assert.equal(submissions.length, 1, '跨任务回执没有登记成当前任务正文，也没有向平台提交');
    // 第二场补交正确正文后收稿；后续场次按回执继续派工并各自按回合归属收稿。
    playTurn(2, scenes[1], bodyOf(scenes[1]));
    await waitUntil(() => submissions.length === 2, '第二场正确正文没有收稿');
    for (const scene of scenes.slice(2)) {
      announce();
      await waitUntil(() => sent.length === scene.no, `第${scene.no}场没有收到派工`);
      playTurn(10 + scene.no, scene, bodyOf(scene));
      await waitUntil(() => submissions.length === scene.no, `第${scene.no}场没有收稿`);
    }
    for (const scene of scenes) {
      const state = await waitReceiptState(runId, scene.taskId, 'received');
      assert.ok(state.receipt_id, `第${scene.no}场应有正式回执`);
    }
    assert.equal(submissions.length, 5, '五场各收一次，错回执没有产生正文提交');
    assert.ok(submissions.every(body => !JSON.stringify(body).includes('R-SCENE-1')),
      '回执原文没有被任何一场登记成正文');
    const isolatedFiles = (await readdir(spool)).filter(name => name.startsWith(runId)
      && name.includes('-receipt-') && name.includes(scenes[1].taskId) && name.endsWith('.isolated'));
    assert.ok(isolatedFiles.length, '跨任务回执的原文留存为隔离件');
    const log = await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => '');
    const mine = log.split('\n').filter(line => line.includes(runId) || line.includes('R5C6D7'));
    assert.ok(mine.some(line => line.includes('candidate_type":"receipt"')), '日志记录候选类型是回执');
    assert.ok(mine.some(line => line.includes('RECEIPT_AS_BODY')), '本任务回执被识别为回执而非正文');
    assert.ok(mine.some(line => line.includes('CROSS_TASK_RECEIPT')), '跨任务回执留下原因码');
    assert.ok(mine.some(line => line.includes('resend_reason')), '日志保留重送原因字段');
    assert.ok(mine.every(line => !line.includes('第1场完整正文')), '日志不记录正文');
    stream.enqueue(event({...pendingState, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    try {
      stream?.enqueue(event({...pendingState, status: 'paused'}));
      stream?.close();
    } catch {
      // 事件流已结束。
    }
    await running?.catch(() => {});
    await sleep(30);
    await cleanupRunFiles(runId);
  }
});

test('迟到片段与旧回合回答不进入本回合正文：只收本回合最后一条完整回答', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const childId = 'late-fragment-child';
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const submissions = [];
  let stream;
  const pendingState = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}],
    tasks: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}]};
  const native = {rootOf: () => parent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pendingState});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pendingState));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {task_id: taskId,
      task_code: taskCode, agent: childId, project: scope, phase: 'production',
      production_stage: 'script', delivery: 'document', name: '写剧本', outputs: ['script'],
      dispatch_binding: {conversation: parent.id, run_id: runId, run_code: 'L8M9N0',
        task_id: taskId, task_code: taskCode, author: childId, dispatcher: parent.id,
        takeover_generation: 0, claimed: true, delivery_mode: 'document'}}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true,
      data: {...pendingState, receipts: []}});
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/check')) return Response.json({ok: true,
      data: {precheck: true, received: false, precheck_token: 'TOKEN-LATE'}});
    if (path.endsWith('/submit')) {
      submissions.push(JSON.parse(options.body));
      return Response.json({ok: true, data: {receipt_id: 'R-LATE-1', task_id: taskId}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'late-fragment', signal: AbortSignal.timeout(15000)});
    await waitUntil(() => sent.length === 1, '文稿任务没有派发到作者会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const content = value => JSON.stringify({剧本内容: value, 分场: [{场次: 1, 内容: value}]});
    // 回合开始前到达的回答不属于本回合。
    emit({type: 'assistant/message', data: {turn_id: 'turn-old',
      message: {content: [{type: 'text', text: content('回合开始前的旧正文')}]}}});
    emit({type: 'turn/start', data: {turn_id: 'turn-A'}});
    emit({type: 'user/message', data: {turn_id: 'turn-A',
      content: [{type: 'text', text: `{"task_id":"${taskId}"}`}]}});
    // 本回合中间片段、以及另一旧回合的完整回答都不算本次正文。
    emit({type: 'assistant/message', data: {turn_id: 'turn-A',
      message: {content: [{type: 'text', text: content('本回合中间片段')}]}}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-old',
      message: {content: [{type: 'text', text: content('另一旧回合的完整正文')}]}}});
    emit({type: 'assistant/message', data: {turn_id: 'turn-A',
      message: {content: [{type: 'text', text: content('本回合最终正文')}]}}});
    emit({type: 'turn/end', data: {turn_id: 'turn-A', reason: {kind: 'completed'}}});
    await waitUntil(() => submissions.length === 1, '本回合的最终正文没有被收稿');
    const submitted = JSON.stringify(submissions[0]);
    assert.match(submitted, /本回合最终正文/);
    assert.doesNotMatch(submitted, /中间片段|旧回合|回合开始前/);
    const state = await waitReceiptState(runId, taskId, 'received');
    assert.equal(state.receipt_id, 'R-LATE-1');
    // 收稿后晚到的片段不能覆盖已收稿件，也不能触发再次提交。
    emit({type: 'assistant/message', data: {turn_id: 'turn-A',
      message: {content: [{type: 'text', text: content('收稿后迟到的片段')}]}}});
    await sleep(50);
    assert.equal(submissions.length, 1, '晚到片段没有覆盖已收稿，也没有再次提交');
    stream.enqueue(event({...pendingState, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(30);
    await cleanupRunFiles(runId);
  }
});

test('同版本同内容被明确拒绝后不再重复校验：改稿可立即重交并收稿，日志区分来源与重送原因', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const author = 'rejected-draft-child';
  const tools = new Map();
  const checks = [];
  const submissions = [];
  let submitTool;
  const originalFetch = globalThis.fetch;
  freshApply(tools, {native: {rootOf: () => parent, resolveMaxDepth: () => 2}});
  submitTool = tools.get('woai_submit_director_task');
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/recover')) return Response.json({ok: true, data: recoveryView({runId,
      runCode: 'C7D8E9', taskId, taskCode, author, conversation: 'reject-driver',
      deliveryMode: 'document', phase: 'production'})});
    if (path.endsWith('/check')) {
      checks.push(body);
      if (checks.length === 1) {
        return Response.json({ok: false, error: {code: 'INVALID_ARGUMENT',
          message: '第2场缺少组与镜：分镜正文的每一场都要有组和镜',
          field: '场[1].组', errors: [{field: '场[1].组', reason: '不能为空'}]}});
      }
      return Response.json({ok: true, data: {valid: true, precheck: true, precheck_token: 'TOKEN-FIX'}});
    }
    if (path.endsWith('/stage')) return Response.json({ok: true, data: {staged: true, retryable: true}});
    if (path.endsWith('/submit')) {
      submissions.push(body);
      return Response.json({ok: true, data: {receipt_id: 'R-FIXED-1', task_id: taskId}});
    }
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  const submit = content => submitTool.execute({run_id: runId, task_id: taskId, result: content,
    formal_submit: true}, {agent: {id: author}, signal: AbortSignal.timeout(5000)});
  try {
    const first = {内容: '第一版坏稿'};
    await assert.rejects(submit(first), error => /第2场缺少组与镜/.test(error.message)
      && /INVALID_ARGUMENT/.test(error.message));
    assert.equal(checks.length, 1);
    await waitUntil(async () => ['rejected', 'failed'].includes(
      (await readReceiptState(runId, taskId).catch(() => null))?.state), '明确拒绝没有登记到收件状态');
    const failedState = await readReceiptState(runId, taskId);
    assert.ok(['rejected', 'failed'].includes(failedState.state));
    assert.ok(failedState.reason_code);
    const rejectionFile = join(spool, `${runId}-收件失败-${taskId}.json`);
    await waitUntil(async () => fileExists(rejectionFile), '明确拒绝没有留下失败记录');
    const rejected = JSON.parse(await readFile(rejectionFile, 'utf8'));
    assert.equal(rejected.rejections.length, 1);
    assert.ok(rejected.rejections[0].normalized_fingerprint ?? rejected.rejections[0].digest);
    assert.ok(!JSON.stringify(rejected).includes('第一版坏稿'), '失败记录不保存正文');
    // 同一份内容、同一输入修订再次提交：登记正文前就返回原字段错误，不重复预检。
    await assert.rejects(submit(first), error => /第2场缺少组与镜/.test(error.message)
      && /输入修订|校验规则版本/.test(error.message) && /改稿后可以立即重交/.test(error.message));
    assert.equal(checks.length, 1, '同版本同内容不再重复校验');
    // 改稿后立即重交可以正常收稿。
    const fixed = {内容: '第二版修好', 场: [{场号: '场02', 组: [{镜: [{序号: 1}]}], 二_制作交接: []}]};
    const received = await submit(fixed);
    assert.equal(received.receipt_id, 'R-FIXED-1');
    assert.equal(checks.length, 2, '改稿后重新预检一次');
    assert.equal(submissions.length, 1);
    const state = await waitReceiptState(runId, taskId, 'received');
    assert.equal(state.receipt_id, 'R-FIXED-1');
    // 同一份已收正文再次通知：第二次入口判定为重复通知，不再提交。
    const again = await submit(fixed);
    assert.equal(again.reused, true, '同一份正文重复通知沿用原回执');
    assert.equal(submissions.length, 1, '重复通知不再提交');
    const log = await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => '');
    const mine = log.split('\n').filter(line => line.includes(runId) || line.includes('C7D8E9'));
    assert.ok(mine.some(line => line.includes('prior_rejection_hit')), '日志记录命中此前失败记录');
    assert.ok(mine.some(line => line.includes('duplicate_delivery')
      && line.includes('resend_reason')), '日志区分重复通知的来源与重送原因');
    assert.ok(mine.every(line => !line.includes('第一版坏稿') && !line.includes('第二版修好')),
      '日志不记录正文');
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(30);
    await cleanupRunFiles(runId);
  }
});

test('领取包的唯一交稿动作与回合编号写进派工和绑定；上报带渠道、版本与重复通知来源', async () => {
  const runId = newRunId();
  const taskId = newTaskId();
  const taskCode = newShortCode();
  const childId = 'contract-fields-child';
  const tools = new Map();
  const listeners = new Map();
  const sent = [];
  const stages = [];
  const checks = [];
  const submissions = [];
  let stream;
  const submitAction = {action: 'chat_final_reply', mode: 'document', label: '把完整正文交回聊天',
    requires_full_text: true, accepts_chat_final_reply: true, tool_entry_available: false};
  const pendingState = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}],
    tasks: [{task_id: taskId, agent: childId, delivery: 'document', name: '写剧本'}]};
  const native = {rootOf: () => parent, listDescendants: async () => [{id: childId}],
    async sendMessage(_parent, _agent, parts) { sent.push(parts); }};
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    const body = JSON.parse(options.body ?? '{}');
    if (path === '/api/bootstrap') return receiptBootstrap();
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pendingState});
    if (path.includes('/director-events/')) return new Response(new ReadableStream({start(controller) {
      stream = controller;
      controller.enqueue(event(pendingState));
    }}), {headers: {'content-type': 'text/event-stream'}});
    if (path.endsWith('/claim')) return Response.json({ok: true, data: {task_id: taskId,
      task_code: taskCode, agent: childId, project: scope, phase: 'production',
      production_stage: 'script', delivery: 'document', name: '写剧本', outputs: ['script'],
      dispatch_binding: {conversation: parent.id, run_id: runId, run_code: 'M1N2P3',
        task_id: taskId, task_code: taskCode, author: childId, dispatcher: parent.id,
        takeover_generation: 3, dispatch_generation: 3, claimed: true, delivery_mode: 'document',
        turn_id: 'host-turn-9', episode_id: 'ep1', scope: {units: ['场01']},
        required_delivery: 'document', submit_action: submitAction}}});
    if (path.endsWith('/snapshot')) return Response.json({ok: true,
      data: {...pendingState, receipts: []}});
    if (path.endsWith('/stage')) {
      stages.push(body);
      return Response.json({ok: true, data: {staged: true, retryable: true}});
    }
    if (path.endsWith('/check')) {
      checks.push(body);
      return Response.json({ok: true, data: {precheck: true, received: false,
        precheck_token: 'TOKEN-CHANNEL'}});
    }
    if (path.endsWith('/submit')) {
      submissions.push(body);
      return Response.json({ok: true, data: {receipt_id: 'R-CHANNEL-1', task_id: taskId}});
    }
    if (path.endsWith('/recover')) return Response.json({ok: true, data: recoveryView({runId,
      runCode: 'M1N2P3', taskId, taskCode, author: childId, conversation: parent.id,
      deliveryMode: 'document', phase: 'production', takeoverGeneration: 3})});
    if (path.endsWith('/fail')) return Response.json({ok: true, data: {}});
    throw new Error(`Unexpected endpoint ${path}`);
  };
  let running;
  try {
    running = tools.get('woai_run_director_workflow').execute({...scope, stage: 'script'},
      {agent: parent, rootCallId: 'contract-fields', signal: AbortSignal.timeout(15000)});
    await waitUntil(() => sent.length === 1, '任务没有派发到作者会话');
    const text = sent[0][0].text;
    assert.match(text, /本次唯一交稿动作/);
    assert.match(text, /把完整正文交回聊天/);
    assert.match(text, /必须交完整正文/);
    const bindingPath = join(spool, `${runId}-派工绑定-${taskId}.json`);
    await waitUntil(async () => fileExists(bindingPath), '派工绑定没有落盘');
    const binding = JSON.parse(await readFile(bindingPath, 'utf8'));
    assert.equal(binding.turn_id, 'host-turn-9');
    assert.equal(binding.episode_id, 'ep1');
    assert.deepEqual(binding.scope, {units: ['场01']});
    assert.equal(binding.dispatch_generation, 3);
    assert.equal(binding.required_delivery, 'document');
    assert.equal(binding.submit_action.action, 'chat_final_reply');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const content = value => JSON.stringify({剧本内容: value, 分场: [{场次: 1, 内容: value}]});
    // 不是领取包指定回合的回答：保留候选待核对来源，不登记成本任务正文。
    emit({type: 'turn/start', data: {turn_id: 'other-turn'}});
    emit({type: 'user/message', data: {turn_id: 'other-turn',
      content: [{type: 'text', text: `{"task_id":"${taskId}"}`}]}});
    emit({type: 'assistant/message', data: {turn_id: 'other-turn',
      message: {content: [{type: 'text', text: content('别的回合正文')}]}}});
    emit({type: 'turn/end', data: {turn_id: 'other-turn', reason: {kind: 'completed'}}});
    const unattributed = await waitReceiptState(runId, taskId, 'awaiting_confirmation');
    assert.equal(unattributed.reason_code, 'UNATTRIBUTED_TURN');
    assert.equal(submissions.length, 0, '非本轮回答没有登记成正文，也没有提交');
    // 领取包指定回合的最终正文正常收稿；预检、暂存和提交都带渠道与版本。
    emit({type: 'turn/start', data: {turn_id: 'host-turn-9'}});
    emit({type: 'user/message', data: {turn_id: 'host-turn-9',
      content: [{type: 'text', text: `{"task_id":"${taskId}"}`}]}});
    emit({type: 'assistant/message', data: {turn_id: 'host-turn-9',
      message: {content: [{type: 'text', text: content('本回合最终正文')}]}}});
    emit({type: 'turn/end', data: {turn_id: 'host-turn-9', reason: {kind: 'completed'}}});
    await waitUntil(() => submissions.length === 1, '本回合正文没有收稿');
    for (const payload of [...stages, ...checks, ...submissions]) {
      assert.equal(payload.delivery_channel, 'chat_final_reply');
      assert.equal(payload.plugin_version, version);
      assert.ok(payload.check_version, '上报带检查规则版本');
    }
    assert.equal(submissions[0].required_delivery, 'document');
    assert.equal((await waitReceiptState(runId, taskId, 'received')).receipt_id, 'R-CHANNEL-1');
    // 两入口重复通知：同一份正文再由交稿工具到达，只沿用原回执，不再提交。
    const again = await tools.get('woai_submit_director_task').execute({run_id: runId,
      task_id: taskId, result: {剧本内容: '本回合最终正文', 分场: [{场次: 1, 内容: '本回合最终正文'}]},
      formal_submit: true}, {agent: {id: childId}, signal: AbortSignal.timeout(5000)});
    assert.equal(again.reused, true);
    assert.equal(submissions.length, 1, '两入口重复通知不再提交');
    const logPath = join(spool, 'drama-pipeline-收件日志.jsonl');
    await waitUntil(async () => {
      const text = await readFile(logPath, 'utf8').catch(() => '');
      return text.split('\n').some(line => line.includes(runId) && line.includes('duplicate_delivery'));
    }, '重复通知没有写进日志');
    const log = await readFile(logPath, 'utf8').catch(() => '');
    const mine = log.split('\n').filter(line => line.includes(runId) || line.includes('M1N2P3'));
    assert.ok(mine.some(line => line.includes('duplicate_delivery')
      && line.includes('two_entry_notification')), '重复通知标明两入口来源');
    assert.ok(mine.some(line => line.includes('UNATTRIBUTED_TURN')), '无法归属的回答留下原因码');
    stream.enqueue(event({...pendingState, status: 'paused'}));
    stream.close();
    await running;
  } finally {
    globalThis.fetch = originalFetch;
    try {
      stream?.enqueue(event({...pendingState, status: 'paused'}));
      stream?.close();
    } catch {
      // 事件流已结束。
    }
    await running?.catch(() => {});
    await sleep(30);
    await cleanupRunFiles(runId);
  }
});
