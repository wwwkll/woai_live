/**
 * 插件并行派工与续作验收场景测试。
 *
 * 覆盖《插件并行派工与续作需求》修订 2 第 1.3、2、5 节和《插件并行派工与续作技术方向》
 * 修订 2 第 1.2、2、5 节的验收口径：同一条消息并发发起多项独立工作、同一作者串行、
 * 宿主最深层级为 2 再调为 1、相同轮次重复发起只接续一次、人工打断与子会话结束的区分、
 * Harness 重启后旧子会话上下文已结束时的原责任人重建，
 * 以及只读查询可并行而改计划/废弃/重跑必须串行的并发声明分类。
 *
 * 全部用例只 mock 平台接口、宿主 subagents 与后台 jobs 服务，不访问真实后端、不等待真实模型。
 */
import test from './drama_harness_inbox.mjs';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {apply} from '../scripts/drama-pipeline-harness.mjs';

const parent = {id: 'main-chat'};
const scope = {project_id: 'project', episode_id: 'episode'};
const encoder = new TextEncoder();
const frame = data => encoder.encode(`data: ${JSON.stringify(data)}\n\n`);

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

/** 短轮询到条件成立；总时长受参数限制，避免真实长等待。 */
async function until(predicate, message, timeout = 3000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await sleep(5);
  }
  assert.fail(message);
}

/** 最小后台任务服务：start 记录 spec 并调用 spec.run(handle)，返回句柄与完成结果。 */
function fakeJobs() {
  const jobs = new Map();
  let starts = 0;
  return {
    start(spec) {
      starts += 1;
      const id = `drama-pipeline-${String(starts).padStart(8, '0')}`;
      const chunks = [];
      const hooks = spec.run({id, append: text => chunks.push(text), updateProgress() {}});
      const entry = {spec, hooks, chunks, settled: false};
      jobs.set(id, entry);
      void hooks.done.then(outcome => {
        entry.settled = true;
        entry.outcome = outcome;
      }, () => {
        entry.settled = true;
      });
      return id;
    },
    get(id) {
      return jobs.get(id);
    },
    get size() {
      return jobs.size;
    },
    get starts() {
      return starts;
    },
  };
}

/** 以 text/event-stream 返回一个由测试持有的控制器，便于在用例中主动结束任务。 */
function streamResponse(open) {
  return new Response(new ReadableStream({start: open}), {headers: {'content-type': 'text/event-stream'}});
}

test('同一条消息并发发起三项独立工作：三项都先受理，三个后台任务同时运行，结束后各有结果', async () => {
  const tools = new Map();
  const jobs = fakeJobs();
  const digits = ['1', '2', '3'];
  const items = digits.map((digit, index) => ({
    runId: `drama-pipeline-${digit.repeat(32)}`,
    taskId: digit.repeat(32),
    childId: `script-child-${index + 1}`,
    episodeId: `episode-${index + 1}`,
    documentId: `script-document-${index + 1}`,
    executionId: `parallel-call-${index + 1}`,
    started: false,
  }));
  const byRequest = new Map(items.map(item => [item.executionId, item]));
  const byTask = new Map(items.map(item => [item.taskId, item]));
  const byChild = new Map(items.map(item => [item.childId, item]));
  const streams = new Map();
  const view = item => ({...scope, episode_id: item.episodeId, run_id: item.runId, status: 'running',
    stage: 'script', receipts: [], active: [{task_id: item.taskId, agent: item.childId}]});
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [],
    resolveMaxDepth: () => 2,
    async startActivation(spec) {
      const item = byChild.get(spec.childId);
      assert.ok(item, `派工创建了未预期的子会话 ${spec.childId}`);
      assert.equal(spec.parent.id, parent.id, '子会话应创建在发起派工的主对话下');
      item.started = true;
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : key === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = options.body ? JSON.parse(options.body) : {};
    if (path.endsWith('/director-run/start')) {
      const item = byRequest.get(input.request_id);
      assert.ok(item, `开工请求缺少可识别的调用编号 ${input.request_id}`);
      return Response.json({ok: true, data: view(item)});
    }
    if (path.includes('/director-events/')) {
      const runId = path.split('/').at(-1);
      const item = items.find(entry => entry.runId === runId);
      assert.ok(item, `订阅了未预期的轮次 ${runId}`);
      return streamResponse(controller => {
        streams.set(runId, controller);
        controller.enqueue(frame(view(item)));
      });
    }
    if (path.endsWith('/claim')) {
      const item = byTask.get(input.task_id);
      assert.ok(item, `领取了未预期的任务 ${input.task_id}`);
      return Response.json({ok: true, data: {task_id: item.taskId, agent: item.childId,
        project: scope, phase: 'release', delivery: 'tool', name: '推进剧本', outputs: ['script']}});
    }

    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const calls = items.map(item => tool.execute(
      {...scope, episode_id: item.episodeId, script_document_id: item.documentId, revision: 1},
      {agent: parent, rootCallId: item.executionId, signal: AbortSignal.timeout(10000)}));
    const accepted = await Promise.all(calls);
    accepted.forEach((result, index) => {
      assert.equal(result.accepted, true, `第 ${index + 1} 项独立工作应立即受理返回`);
      assert.ok(result.job_id, `第 ${index + 1} 项独立工作应由后台任务继续收稿`);
      assert.equal(result.deduplicated, false, `第 ${index + 1} 项独立工作不应被当作重复派工`);
      assert.equal(result.run_id, items[index].runId, '受理结果应保留本次轮次编号');
    });
    assert.equal(new Set(accepted.map(result => result.job_id)).size, 3,
      '三项独立工作应各自有一个后台任务，不能共用同一个任务');
    const entries = accepted.map(result => jobs.get(result.job_id));
    assert.ok(entries.every(entry => entry && !entry.settled),
      '工具返回受理时，三项后台任务都应还在运行而不是已经结束');

    await until(() => streams.size === 3 && items.every(item => item.started),
      '三项独立工作没有同时进入实际执行（缺少事件订阅或子会话）');
    assert.ok(entries.every(entry => !entry.settled),
      '三个后台任务应同时处于运行状态：一项长时间执行不能阻塞另外两项开工');
    for (const item of items) {
      streams.get(item.runId).enqueue(frame({...view(item), status: 'released',
        receipts: [{task_id: item.taskId}], active: []}));
      streams.get(item.runId).close();
    }
    const outcomes = await Promise.all(entries.map(entry => entry.hooks.done));
    outcomes.forEach((outcome, index) => {
      assert.equal(outcome.status, 'completed', `第 ${index + 1} 项工作结束后应有完成结果`);
      const result = JSON.parse(outcome.result);
      assert.equal(result.status, 'released', `第 ${index + 1} 项工作应回到放行结果`);
      assert.equal(result.run_id, items[index].runId,
        '各后台任务只能结算自己的轮次，不能串到同一条消息发起的其他工作');
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('两个轮次派给同一作者：前一项拿到交稿回执并释放前，不会发出第二项任务说明', async () => {
  const tools = new Map();
  const jobs = fakeJobs();
  const childId = 'shared-script-child';
  const items = ['a', 'b'].map((letter, index) => ({
    runId: `drama-pipeline-${letter.repeat(32)}`,
    taskId: letter.repeat(32),
    episodeId: `shared-episode-${index + 1}`,
    documentId: `shared-document-${index + 1}`,
    executionId: `shared-author-call-${index + 1}`,
  }));
  const streams = new Map();
  const claims = [];
  const sent = [];
  const byRequest = new Map(items.map(item => [item.executionId, item]));
  const view = item => ({...scope, episode_id: item.episodeId, run_id: item.runId, status: 'running',
    stage: 'script', receipts: [], active: [{task_id: item.taskId, agent: childId}]});
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [{id: childId}],
    resolveMaxDepth: () => 2,
    async startActivation() {
      assert.fail('同一作者已经存在时，不应再创建新的子会话');
    },
    async sendMessage(_parent, agent, parts) {
      sent.push({agent, text: parts[0]?.text ?? ''});
    },
  };
  apply({get: key => key === 'subagents' ? native : key === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = options.body ? JSON.parse(options.body) : {};
    if (path.endsWith('/director-run/start')) {
      const item = byRequest.get(input.request_id);
      assert.ok(item, `开工请求缺少可识别的调用编号 ${input.request_id}`);
      return Response.json({ok: true, data: view(item)});
    }
    if (path.includes('/director-events/')) {
      const runId = path.split('/').at(-1);
      const item = items.find(entry => entry.runId === runId);
      assert.ok(item, `订阅了未预期的轮次 ${runId}`);
      return streamResponse(controller => {
        streams.set(runId, controller);
        controller.enqueue(frame(view(item)));
      });
    }
    if (path.endsWith('/claim')) {
      claims.push(input.task_id);
      assert.equal(input.conversation, parent.id, '领取任务应绑定发起轮次的主对话');
      const item = items.find(entry => entry.taskId === input.task_id);
      assert.ok(item, `领取了未预期的任务 ${input.task_id}`);
      return Response.json({ok: true, data: {task_id: item.taskId, agent: childId,
        project: scope, phase: 'release', delivery: 'tool', name: '写剧本', outputs: ['script']}});
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const accepted = [await tool.execute(
      {...scope, episode_id: items[0].episodeId, script_document_id: items[0].documentId, revision: 1},
      {agent: parent, rootCallId: items[0].executionId, signal: AbortSignal.timeout(10000)})];
    assert.equal(accepted[0].accepted, true, '第一个轮次应受理并转入后台');
    await until(() => claims.length === 1 && sent.length === 1, '第一个轮次没有把任务派给作者');
    assert.equal(claims[0], items[0].taskId, '第一个轮次应先领取自己的任务');
    assert.match(sent[0].text, new RegExp(items[0].runId), '第一项任务说明应属于第一个轮次');
    assert.equal(sent[0].agent, childId, '第一项任务应发给同一作者');
    // 第一项仍在执行时，第二个轮次把任务派给同一作者，验证排队而不是抢跑。
    accepted.push(await tool.execute(
      {...scope, episode_id: items[1].episodeId, script_document_id: items[1].documentId, revision: 1},
      {agent: parent, rootCallId: items[1].executionId, signal: AbortSignal.timeout(10000)}));
    assert.equal(accepted[1].accepted, true, '第二个轮次受理后应排队等待同一作者');
    await until(() => streams.has(items[1].runId), '第二个轮次的后台监督没有订阅轮次事件');
    await sleep(40);
    assert.equal(sent.length, 1,
      '前一项还没有交稿回执、尚未释放作者时，不能给同一作者发出第二项任务说明');
    assert.equal(claims.length, 1,
      '前一项还没有交稿回执、尚未释放作者时，不能替同一作者领取第二项任务');
    // 第一个轮次收到交稿回执：作者释放，排队中的第二项任务才允许发出。
    streams.get(items[0].runId).enqueue(frame({...view(items[0]),
      receipts: [{task_id: items[0].taskId}]}));
    await until(() => claims.length === 2 && sent.length === 2,
      '前一项交稿后仍没有把排队中的第二项任务派给同一作者');
    assert.deepEqual(claims, [items[0].taskId, items[1].taskId],
      '同一作者的任务必须按前一任务释放后再领取的顺序执行');
    assert.match(sent[1].text, new RegExp(items[1].runId), '第二项任务说明应属于第二个轮次');
    for (const item of items) {
      streams.get(item.runId).enqueue(frame({...view(item), status: 'released',
        receipts: [{task_id: item.taskId}], active: []}));
      streams.get(item.runId).close();
    }
    const outcomes = await Promise.all(accepted.map(result => jobs.get(result.job_id).hooks.done));
    assert.ok(outcomes.every(outcome => outcome.status === 'completed'),
      '两个轮次在作者释放后都应正常结束');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('宿主最深层级为 2 时第 1 层可派给第 2 层；改为 1 后只有第 0 层能派工，越级被拒绝', async () => {
  const tools = new Map();
  const state = {limit: 2, streams: new Map(), activations: [], pending: new Map(), tasks: new Map(),
    childRun: new Map(), starts: []};
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [],
    resolveMaxDepth: () => state.limit,
    async startActivation(spec) {
      state.activations.push({maxDepth: spec.maxDepth, childId: spec.childId,
        runId: state.childRun.get(spec.childId), parentId: spec.parent?.id, name: spec.name});
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : undefined, on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  const view = entry => ({...scope, run_id: entry.runId, status: 'running', stage: 'script',
    receipts: [], active: [{task_id: entry.taskId, agent: entry.childId}]});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = options.body ? JSON.parse(options.body) : {};
    if (path.endsWith('/director-run/start')) {
      state.starts.push(input);
      const entry = state.pending.get(input.request_id);
      assert.ok(entry, `开工请求缺少可识别的调用编号 ${input.request_id}`);
      return Response.json({ok: true, data: view(entry)});
    }
    if (path.includes('/director-events/')) {
      const runId = path.split('/').at(-1);
      const entry = [...state.pending.values()].find(item => item.runId === runId);
      assert.ok(entry, `订阅了未预期的轮次 ${runId}`);
      return streamResponse(controller => {
        state.streams.set(runId, controller);
        controller.enqueue(frame(view(entry)));
      });
    }
    if (path.endsWith('/claim')) {
      const entry = state.tasks.get(input.task_id);
      assert.ok(entry, `领取了未预期的任务 ${input.task_id}`);
      return Response.json({ok: true, data: {task_id: entry.taskId, agent: entry.childId,
        project: scope, phase: 'release', delivery: 'tool', name: '推进剧本', outputs: ['script']}});
    }
    if (path.endsWith('/fail')) {
      // 正常路径不会走到这里；若走到说明派工链路出错，立即结束事件流避免用例挂起。
      const runId = path.split('/').at(-2);
      state.streams.get(runId)?.close();
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  const tool = tools.get('woai_run_director_workflow');
  const zero = {id: 'main-chat'};
  const one = {id: 'layer-one', session: {header: {delegationDepth: 1}}, options: {}};
  const two = {id: 'layer-two', session: {header: {delegationDepth: 2}}, options: {}};
  let counter = 0;
  async function dispatch(agent) {
    counter += 1;
    const entry = {runId: `drama-pipeline-${randomUUID().replaceAll('-', '')}`,
      taskId: randomUUID().replaceAll('-', ''), childId: `depth-child-${counter}`};
    const requestId = `depth-call-${counter}`;
    state.pending.set(requestId, entry);
    state.tasks.set(entry.taskId, entry);
    state.childRun.set(entry.childId, entry.runId);
    const running = tool.execute({...scope, script_document_id: 'doc-1', revision: 1},
      {agent, rootCallId: requestId, signal: AbortSignal.timeout(10000)});
    await until(() => state.streams.has(entry.runId) &&
      state.activations.some(item => item.runId === entry.runId), '派工没有创建子会话');
    const activation = state.activations.find(item => item.runId === entry.runId);
    state.streams.get(entry.runId).enqueue(frame({...view(entry), status: 'paused'}));
    state.streams.get(entry.runId).close();
    const result = await running;
    return {activation, result};
  }
  try {
    const fromRoot = await dispatch(zero);
    assert.equal(fromRoot.activation.maxDepth, 2,
      '第 0 层开工应把宿主当前最深层级 2 传给自己创建的子会话');
    assert.equal(fromRoot.activation.parentId, zero.id, '第 0 层创建的子会话应挂在主对话下');

    const fromLayerOne = await dispatch(one);
    assert.equal(fromLayerOne.activation.maxDepth, 2,
      '最深层级为 2 时，第 1 层仍应能开工并创建第 2 层子会话');
    assert.equal(fromLayerOne.activation.parentId, one.id, '第 1 层创建的子会话应挂在第 1 层会话下');

    const startsBefore = state.starts.length;
    await assert.rejects(
      () => tool.execute({...scope, script_document_id: 'doc-1', revision: 1},
        {agent: two, rootCallId: 'layer-two-rejected', signal: AbortSignal.timeout(10000)}),
      error => /第 2 层/.test(error.message) && /最深层级为 2/.test(error.message) &&
        /仍能派工的上级/.test(error.message),
      '第 2 层已到上限，越级派工应被拒绝并说明可读原因');
    assert.equal(state.starts.length, startsBefore, '被拒绝的越级请求不能到达平台开工');

    state.limit = 1;
    const limitedRoot = await dispatch(zero);
    assert.equal(limitedRoot.activation.maxDepth, 1,
      '最深层级改为 1 后，第 0 层开工应传递新上限');
    await assert.rejects(
      () => tool.execute({...scope, script_document_id: 'doc-1', revision: 1},
        {agent: one, rootCallId: 'layer-one-rejected', signal: AbortSignal.timeout(10000)}),
      error => /第 1 层/.test(error.message) && /最深层级为 1/.test(error.message),
      '最深层级改为 1 后，第 1 层应立即被拒绝而不是继续派工');
    assert.equal(state.activations.length, 3, '被拒绝的派工不能创建新的子会话');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('相同轮次重复发起只接续一次：返回同一后台任务且只启动一次', async () => {
  const tools = new Map();
  const jobs = fakeJobs();
  const runId = `drama-pipeline-${'9'.repeat(32)}`;
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [], active: []};
  const streams = [];
  const originalFetch = globalThis.fetch;
  apply({get: key => key === 'subagents' ? {rootOf: () => parent} : key === 'jobs' ? jobs : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = options.body ? JSON.parse(options.body) : {};
    if (path.endsWith('/director-run/start') || path.endsWith(`/director-run/${runId}/resume`)) {
      assert.equal(input.conversation, parent.id, '重复发起应归属同一主对话');
      return Response.json({ok: true, data: pending});
    }
    if (path.includes('/director-events/')) {
      assert.equal(path.split('/').at(-1), runId, '只应订阅被接续的那一个轮次');
      return streamResponse(controller => {
        streams.push(controller);
        controller.enqueue(frame(pending));
      });
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const tool = tools.get('woai_run_director_workflow');
    const args = {...scope, script_document_id: 'doc-1', revision: 1};
    const first = await tool.execute(args,
      {agent: parent, rootCallId: 'duplicate-first', signal: AbortSignal.timeout(10000)});
    assert.equal(first.deduplicated, false, '第一次发起应新建后台任务');
    const second = await tool.execute({run_id: runId},
      {agent: parent, rootCallId: 'duplicate-second', signal: AbortSignal.timeout(10000)});
    assert.equal(second.accepted, true, '重复发起仍应返回已受理的接续结果');
    assert.equal(second.job_id, first.job_id, '同一轮次重复发起必须返回同一个后台任务编号');
    assert.equal(second.deduplicated, true, '同一轮次重复发起必须标注为重复接续');
    assert.equal(jobs.starts, 1, '同一轮次只允许启动一个后台任务');
    assert.equal(jobs.size, 1, '同一轮次只允许保留一个后台任务');
    await until(() => streams.length === 1, '后台任务没有订阅轮次事件');
    await sleep(20);
    assert.equal(streams.length, 1, '重复发起不能重复订阅同一轮次的事件流');
    streams[0].enqueue(frame({...pending, status: 'paused'}));
    streams[0].close();
    const outcome = await jobs.get(first.job_id).hooks.done;
    assert.equal(outcome.status, 'completed', '接续任务应能正常结束');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

for (const userStop of [true, false]) test(userStop
  ? '人工打断登记为用户停止而不再判交稿失败'
  : '宿主取消未提供用户停止证据时不登记为人工打断', async () => {
  const tools = new Map();
  const listeners = new Map();
  const runId = `drama-pipeline-${'5'.repeat(32)}`;
  const taskId = '6'.repeat(32);
  const childId = 'interrupted-script-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const claims = [];
  const fails = [];
  const sent = [];
  let stream;
  let activated = false;
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [],
    async sendMessage(_parent, _agent, parts) {
      sent.push(parts);
    },
    async startActivation() {
      activated = true;
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = options.body ? JSON.parse(options.body) : {};
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) {
      return streamResponse(controller => {
        stream = controller;
        controller.enqueue(frame(pending));
      });
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pending, receipts: []}});
    if (path.endsWith('/claim')) {
      claims.push(input.task_id);
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'release', delivery: 'tool', name: '写剧本', production_stage: 'script', outputs: ['script']}});
    }
    if (path.endsWith('/fail')) {
      fails.push(input);
      stream.enqueue(frame({...pending, status: 'paused'}));
      stream.close();
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'},
        {agent: parent, rootCallId: 'user-stop', signal: AbortSignal.timeout(10000)});
    await until(() => stream && claims.length === 1 && activated, '任务没有派给子会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    emit({type: 'turn/start', data: {}});
    emit({type: 'user/message', data: {content: [{type: 'text', text: `"task_id":"${taskId}"`}]}});
    emit({type: 'turn/end', data: {reason: {kind: 'aborted', ...(userStop ? {by: 'user'} : {})}}});
    const result = await running;
    assert.equal(result.status, 'paused', '人工打断后轮次应停为等待继续，而不是结束或失败');
    assert.equal(fails.length, 1, '人工打断只登记一次中断结果');
    if (!userStop) {
      assert.equal(fails[0].reason_kind, 'host_cancel');
      assert.doesNotMatch(fails[0].error, /人工打断/);
      return;
    }
    assert.equal(fails[0].reason_kind, 'user_stop',
      '人工打断的原因类型必须是用户停止，不能混成交稿失败或未知原因');
    assert.match(fails[0].error, /人工打断/, '中断原因应让用户看到是人工打断');
    assert.match(fails[0].error, /任务保留/, '人工打断应保留平台任务，等用户明确继续');
    assert.equal(sent.length, 0, '人工打断不是缺回执，不应触发补交提醒');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('子会话正常结束但没有回执：先提醒补交一次，再次结束才保留为待处理', async () => {
  const tools = new Map();
  const listeners = new Map();
  const runId = `drama-pipeline-${'7'.repeat(32)}`;
  const taskId = '8'.repeat(32);
  const childId = 'review-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'image_review', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const claims = [];
  const fails = [];
  const sent = [];
  let stream;
  let activated = false;
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [],
    async sendMessage(_parent, agent, parts) {
      sent.push({agent, parts});
    },
    async startActivation() {
      activated = true;
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : undefined,
    on: (name, listener) => listeners.set(name, listener),
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const input = options.body ? JSON.parse(options.body) : {};
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) {
      return streamResponse(controller => {
        stream = controller;
        controller.enqueue(frame(pending));
      });
    }
    if (path.endsWith('/snapshot')) return Response.json({ok: true, data: {...pending, receipts: []}});
    if (path.endsWith('/claim')) {
      claims.push(input.task_id);
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'release', delivery: 'tool', name: '分镜审核', production_stage: 'image_review',
        outputs: ['verdict'], clause: {number: 'B'}}});
    }
    if (path.endsWith('/fail')) {
      fails.push(input);
      stream.enqueue(frame({...pending, status: 'paused'}));
      stream.close();
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'image_review'},
        {agent: parent, rootCallId: 'missing-receipt', signal: AbortSignal.timeout(10000)});
    await until(() => stream && claims.length === 1 && activated, '审核任务没有派给子会话');
    const emit = data => listeners.get('session/event')({id: childId}, data);
    const complete = () => {
      emit({type: 'turn/start', data: {}});
      emit({type: 'user/message', data: {content: [{type: 'text', text: `"task_id":"${taskId}"`}]}});
      emit({type: 'assistant/message', data: {message: {content: [{type: 'text', text: '审核结论'}]}}});
      emit({type: 'turn/end', data: {reason: {kind: 'completed'}}});
    };
    complete();
    await until(() => sent.length === 1, '子会话结束但没有回执时，应先提醒原作者补交一次');
    assert.equal(sent[0].agent, childId, '补交提醒应发回原责任子会话');
    assert.match(sent[0].parts[0].text, /补交/, '提醒内容应说明需要补交回执');
    assert.equal(fails.length, 0, '第一次结束应先提醒补交，不能直接把任务判为待处理或失败');
    complete();
    const result = await running;
    assert.equal(result.status, 'paused', '补交提醒后仍无回执时，轮次应保留待处理并停下');
    assert.equal(sent.length, 1, '补交提醒只发一次，不能因反复结束而循环派工');
    assert.equal(fails.length, 1, '再次结束才登记一次待处理结果');
    assert.equal(fails[0].reason_kind, 'child_ended',
      '子会话正常结束但没有回执应标记为子会话结束，而不是人工打断');
    assert.match(fails[0].error, /回执/, '待处理原因应说明缺少有效回执');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('并发声明分类：只读查询可并行，改计划/废弃/重跑与图片等待必须串行', () => {
  const tools = new Map();
  apply({get: () => undefined, on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const run = tools.get('woai_run_director_workflow');
  const safe = args => run.isConcurrencySafe(args);

  assert.equal(safe(null), false, '缺少参数时不能声明可并行执行');
  assert.equal(safe(undefined), false, '缺少参数时不能声明可并行执行');
  assert.equal(safe({...scope, script_document_id: 'doc-1', revision: 1}), true,
    '相互独立的开工可以并行发起');
  assert.equal(safe({run_id: 'r', through: true}), true, '续跑已有轮次可以并行发起');
  assert.equal(safe({action: 'overview', project_id: 'p'}), true,
    '运行一览是只读查询，可以和其他工作并行');
  assert.equal(safe({action: 'preview', project_id: 'p'}), true,
    '开工预览是只读查询，可以和其他工作并行');
  assert.equal(safe({action: 'knowledge', project_id: 'p', knowledge: {action: 'search'}}), true,
    '知识中心查询是只读查询，可以和其他工作并行');
  for (const action of ['abandon_run', 'rerun_stage', 'set_serial_plan', 'reassign']) {
    assert.equal(safe({action, project_id: 'p'}), false,
      `${action} 会改变计划和其他工作的前提，必须按顺序执行，不能声明并行`);
  }
  assert.equal(safe({...scope, stage: 'image'}), false, '等待图片生成必须按顺序执行');
  assert.equal(safe({...scope, stage: 'image', image_preparation_run_id: 'r'}), false,
    '等待图片生成（无 run_id 的新图片队列）必须按顺序执行');
  assert.equal(safe({action: 'set_serial_plan', project_id: 'p', stop: true}), false,
    '连写叫停也会改变计划，必须按顺序执行');
});

test('调度会话失效与作者会话失效分开处理：调度会话结束时不重建作者', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'b'.repeat(32)}`;
  const taskId = 'c'.repeat(32);
  const childId = 'author-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const fails = [];
  const activations = [];
  let stream;
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [{id: childId}],
    async sendMessage() {
      throw new Error('cannot create effect on inactive context');
    },
    async startActivation(spec) {
      activations.push(spec);
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native
    : key === 'agents' ? new Map([[parent.id, {id: parent.id, status: 'ended'}]]) : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) {
      return streamResponse(controller => {
        stream = controller;
        controller.enqueue(frame(pending));
      });
    }
    if (path.endsWith('/claim')) {
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'release', delivery: 'tool', name: '推进剧本', outputs: ['script']}});
    }
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body || '{}'));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'},
        {agent: parent, rootCallId: 'scheduler-lost', signal: AbortSignal.timeout(10000)});
    await until(() => fails.length === 1, '调度会话失效后没有登记原因');
    assert.equal(activations.length, 0, '调度会话失效时不能反复重建作者会话');
    assert.equal(fails[0].reason_kind, 'disconnect');
    assert.match(fails[0].error, /调度会话已失效/, '应明确指出失效的是负责调度的会话');
    assert.match(fails[0].error, /原对话|新开对话/, '应给出回到原对话或新开对话继续的入口');
    assert.match(fails[0].error, /失败步骤/);
    assert.match(fails[0].error, /待补交范围/);
    stream.enqueue(frame({...pending, status: 'paused'}));
    stream.close();
    const result = await running;
    assert.equal(result.status, 'paused');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('Harness 重启后旧子会话上下文已结束：不判失败，按原责任人重建会话再派工', async () => {
  const tools = new Map();
  const runId = `drama-pipeline-${'3'.repeat(32)}`;
  const taskId = '4'.repeat(32);
  const childId = 'restored-child';
  const pending = {...scope, run_id: runId, status: 'running', stage: 'script', receipts: [],
    active: [{task_id: taskId, agent: childId}]};
  const rebuilt = [];
  const fails = [];
  const live = {
    id: childId,
    status: 'idle',
    ctx: {tools: {restrict() { throw new Error('cannot create effect on inactive context'); }}},
  };
  let stream;
  const native = {
    rootOf: () => parent,
    listDescendants: async () => [],
    async sendMessage() {
      throw new Error('cannot create effect on inactive context');
    },
    async startActivation(spec) {
      rebuilt.push(spec);
      return {result: new Promise(() => {})};
    },
  };
  apply({get: key => key === 'subagents' ? native : key === 'agents' ? new Map([[childId, live]]) : undefined,
    on() {},
    tools: {register: tool => tools.set(tool.name, tool)}});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    if (path.endsWith('/director-run/start')) return Response.json({ok: true, data: pending});
    if (path.includes('/director-events/')) {
      return streamResponse(controller => {
        stream = controller;
        controller.enqueue(frame(pending));
      });
    }
    if (path.endsWith('/claim')) {
      return Response.json({ok: true, data: {task_id: taskId, agent: childId, project: scope,
        phase: 'release', delivery: 'tool', name: '写剧本', production_stage: 'script', outputs: ['script']}});
    }
    if (path.endsWith('/fail')) {
      fails.push(JSON.parse(options.body || '{}'));
      return Response.json({ok: true, data: {}});
    }
    throw new Error(`未预期的请求 ${path}`);
  };
  try {
    const running = tools.get('woai_run_director_workflow')
      .execute({...scope, stage: 'script'},
        {agent: parent, rootCallId: 'restored-child', signal: AbortSignal.timeout(10000)});
    await until(() => rebuilt.length === 1, '旧子会话不可用时没有按原责任人重建会话');
    assert.equal(rebuilt[0].childId, childId, '重建会话必须沿用平台登记的原责任人编号');
    assert.equal(fails.length, 0, '重建派工不应把轮次判为交稿失败');
    stream.enqueue(frame({...pending, status: 'paused'}));
    stream.close();
    const result = await running;
    assert.equal(result.status, 'paused', '重建后的轮次应能正常收尾');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('只按提示传显示名和确认开关时，不能误派给司机或下发作者权限', async () => {
  const tools = new Map();
  const runtime = {rootOf: () => ({id: 'root'}), resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? runtime : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const oldFetch = globalThis.fetch;
  const agent = {id: randomUUID()};
  const execution = {agent, signal: AbortSignal.timeout(3000)};
  const task = 'QWERTY', run = 'ZXCVBN', label = 'driver/prepare-worker';
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const ok = data => Response.json({ok: true, data});
    if (path.endsWith('/snapshot')) return ok({sequence: 12, dispatch_bindings: [
      {task_id: task, author: 'prior', writer_generation: 3}]});
    if (path.endsWith('/claim')) {
      calls.push(JSON.parse(options.body));
      return ok({pending: true, reassign_pending: {pending_id: 'P-loop', target_label: label}});
    }
    throw new Error(path);
  };
  try {
    const workflow = tools.get('woai_run_director_workflow');
    const base = {action: 'reassign', run_id: run, task_id: task, reason: '原作者失联'};
    await assert.rejects(workflow.execute({...base, reassign_display_name: label}, execution), /TARGET_NOT_VERIFIED/);
    await assert.rejects(workflow.execute({...base, confirm_required: true}, execution), /TARGET_NOT_VERIFIED/);
    const result = await workflow.execute({...base, reassign_display_name: label, confirm_required: true}, execution);
    assert.equal(result.pending, true);
    assert.equal(calls.length, 1);
    const [body] = calls;
    assert.equal(body.reassign_display_name, label);
    assert.equal(body.reassign_to, null);
    assert.equal(body.confirm_required, true);
    assert.equal(body.target_resolution, undefined);
    assert.equal(body.expected_writer_generation, 3);
  } finally {
    globalThis.fetch = oldFetch;
  }
});

test('调度者接手原任务，按当前版本领取，用新身份预检', async () => {
  const tools = new Map();
  const listeners = new Map(), restrictions = [];
  const runtime = {rootOf: () => ({id: 'root'}), resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? runtime : undefined,
    on: (name, handler) => listeners.set(name, handler), tools: {register: tool => tools.set(tool.name, tool)}});
  const oldFetch = globalThis.fetch;
  const run = randomUUID().slice(0, 6).toUpperCase().replace(/[01]/g, 'K');
  const task = randomUUID().slice(0, 6).toUpperCase().replace(/[01]/g, 'K');
  const agent = {id: randomUUID(), ctx: {tools: {restrict: rule => { restrictions.push(rule); return () => {}; }}}};
  const execution = {agent, signal: AbortSignal.timeout(3000)};
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body);
    calls.push(path.split('/').pop());
    assert.equal(body.conversation, agent.id);
    const ok = data => Response.json({ok: true, data});
    if (path.endsWith('/snapshot')) return ok({sequence: 12});
    if (path.endsWith('/claim')) {
      assert.equal(body.expected_sequence, 12);
      assert.equal(body.reassign_to, agent.id);
      return ok({dispatch_binding: {author: agent.id, conversation: agent.id, run_id: run, task_id: task,
        task_code: task, run_code: run, writer_generation: 1, claimed: true, delivery_mode: 'tool'}});
    }
    assert.ok(path.endsWith('/check'), path);
    assert.equal(body.dispatch_binding.writer_generation, 1);
    assert.equal(body.agent, agent.id);
    return ok({valid: true});
  };
  try {
    await tools.get('woai_run_director_workflow').execute(
      {action: 'reassign', run_id: run, task_id: task, reason: '会话删除'}, execution);
    listeners.get('agent/created')({agent});
    assert.equal(restrictions.length, 0, '司机本人接手后重建会话，不得只留作者的两个工具');
    const submit = [...tools.values()].find(tool => tool.name.includes('submit'));
    await submit.execute({run_id: run, task_id: task, check_only: true, result: {body: '稿'}}, execution);
    // 后台恢复通道是独立的通知流（监督建立后可能并发打开/重连），不属于本次改派与预检的业务顺序；
    // 本断言只核对“快照 → 领取 → 预检”这条主链路，避免并发负载下把后台通道请求算进业务步骤。
    assert.deepEqual(calls.filter(name => name !== 'director-recovery-events'),
      ['snapshot', 'claim', 'check']);
    assert.equal(calls.some(name => !['snapshot', 'claim', 'check', 'director-recovery-events'].includes(name)),
      false, '不应出现主链路与后台恢复通道之外的请求');
  } finally {
    globalThis.fetch = oldFetch;
  }
});

test('调度者带原因接手后再代交：按最新改派代次登记暂存、预检并取得回执', async () => {
  const tools = new Map();
  const runtime = {rootOf: () => ({id: 'root'}), resolveMaxDepth: () => 2};
  apply({get: key => key === 'subagents' ? runtime : undefined,
    on() {}, tools: {register: tool => tools.set(tool.name, tool)}});
  const oldFetch = globalThis.fetch;
  const run = randomUUID().slice(0, 6).toUpperCase().replace(/[01]/g, 'K');
  const task = randomUUID().slice(0, 6).toUpperCase().replace(/[01]/g, 'K');
  const agent = {id: randomUUID()};
  const execution = {agent, signal: AbortSignal.timeout(3000)};
  const calls = [];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    calls.push([name, body]);
    if (name === 'snapshot') return ok({sequence: 12});
    if (name === 'claim') {
      assert.equal(body.reassign_to, agent.id, '显式登记接手人');
      assert.equal(body.reason, '原作者会话不可用', '改派必须带原因');
      return ok({task_id: task, task_code: task, run_code: run, run_id: run, agent: agent.id,
        phase: 'production', production_stage: 'script', delivery: 'tool', name: '写剧本',
        outputs: ['script'], dispatch_binding: {author: agent.id, conversation: agent.id, run_id: run,
          task_id: task, task_code: task, run_code: run, writer_generation: 1, claimed: true,
          takeover_generation: 1, delivery_mode: 'tool'}});
    }
    if (name === 'stage') {
      assert.equal(body.dispatch_binding.writer_generation, 1, '暂存带最新改派代次');
      assert.equal(body.agent, agent.id, '实际提交人是接手者');
      assert.equal(body.conversation, agent.id, '不填根会话');
      return ok({staged: true, retryable: true});
    }
    if (name === 'check') {
      assert.equal(body.dispatch_binding.writer_generation, 1, '预检带最新改派代次');
      return ok({valid: true});
    }
    if (name === 'submit') {
      assert.equal(body.dispatch_binding.writer_generation, 1, '正式提交带最新改派代次');
      return ok({receipt_id: 'R-TAKEOVER', task_id: task});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    await tools.get('woai_run_director_workflow').execute(
      {action: 'reassign', run_id: run, task_id: task, reason: '原作者会话不可用'}, execution);
    const submit = [...tools.values()].find(tool => tool.name.includes('submit'));
    const result = await submit.execute({task_id: task, result: {script: '正文'}}, execution);
    assert.equal(result.receipt_id, 'R-TAKEOVER', '接手者代交应正常取得回执');
    assert.match(result.status_text, /已收稿/);
    assert.ok(!calls.some(([name]) => name === 'recover'), '已有接手记录时按绑定直接交稿，不猜会话');
    assert.ok(calls.findIndex(([name]) => name === 'stage') < calls.findIndex(([name]) => name === 'check'));
    assert.ok(calls.findIndex(([name]) => name === 'check') < calls.findIndex(([name]) => name === 'submit'));
  } finally {
    globalThis.fetch = oldFetch;
  }
});
