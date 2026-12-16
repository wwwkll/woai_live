/**
 * 插件异常恢复验收测试：恢复监督、改派身份、候选稿管理、收件诊断与工具拒稿后的状态说明。
 *
 * 全部用例只 mock 平台接口与宿主服务，不访问真实后端、不调用真实模型；临时文件写入 temp/ 并在结束时清理。
 */
import test from './drama_harness_inbox.mjs';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readdirSync} from 'node:fs';
import {readFile, readdir, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {apply} from '../scripts/drama-pipeline-harness.mjs';

const spool = fileURLToPath(new URL('../temp/', import.meta.url));
// 真实轮次的恢复记录与测试共用 temp/：测试只清理自己产生的记录，启动前已存在的真实记录不动。
const existingRecoveryFiles = new Set(readdirSync(spool)
  .filter(name => name.startsWith('drama-pipeline-recovery-') && name.endsWith('.json')));
const scope = {project_id: 'project', episode_id: 'episode'};
const encoder = new TextEncoder();
const frame = data => encoder.encode(`data: ${JSON.stringify(data)}\n\n`);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const sha = text => createHash('sha256').update(text).digest('hex');

async function until(predicate, message, timeout = 5000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await sleep(10);
  }
  assert.fail(message);
}

async function cleanupRun(runId, extra = []) {
  for (const name of await readdir(spool).catch(() => [])) {
    if (name.includes(runId) || extra.some(part => name.includes(part))) {
      await unlink(join(spool, name)).catch(() => {});
    }
  }
}

/**
 * 宿主 jobs 服务替身：作业归属真实生效、按调用者隔离查询，支持树根托管作业；
 * 用于验证“有后台作业服务时监督才可能建立”的真实路径（旧宿主无 jobs 服务的降级口径另行覆盖）。
 */
function hostJobs(options = {}) {
  let sequence = 0;
  let listener = null;
  const jobs = new Map();
  const hooks = new Map();
  const calls = {start: [], list: [], get: [], kill: []};
  const controllerAvailable = options.controllerAvailable ?? true;
  function visible(job, caller) {
    return job.owner == null || (caller != null && caller === job.owner);
  }
  const service = {
    start(spec) {
      calls.start.push({owner: spec.owner ?? null, label: spec.label});
      if (!spec.owner && !controllerAvailable) {
        throw Object.assign(new Error('unowned jobs unavailable: job controller unavailable'),
          {code: 'JOB_CONTROLLER_UNAVAILABLE'});
      }
      if (spec.owner && !options.isLive?.(spec.owner) && options.requireOwnerLive) {
        throw Object.assign(new Error('owner session is not live'), {code: 'JOB_OWNER_NOT_LIVE'});
      }
      const id = `job-host-${++sequence}`;
      const job = {id, kind: spec.kind, label: spec.label, owner: spec.owner ?? null,
        status: 'running', startedAt: Date.now(), detail: null};
      jobs.set(id, job);
      const handle = spec.run({id, append() {}, updateProgress() {}});
      hooks.set(id, handle);
      Promise.resolve(handle?.done).then(result => {
        if (job.status !== 'running') return;
        job.status = 'completed';
        job.detail = result?.detail ?? null;
        job.finishedAt = Date.now();
        listener?.({type: 'settled', job: {...job}, cause: 'producer'});
      }, cause => {
        if (job.status !== 'running') return;
        job.status = 'failed';
        job.detail = String(cause?.message ?? cause);
        job.finishedAt = Date.now();
        listener?.({type: 'settled', job: {...job}, cause: 'producer'});
      });
      return id;
    },
    list(caller) {
      calls.list.push(caller ?? null);
      return [...jobs.values()].filter(job => visible(job, caller)).map(job => ({...job}));
    },
    get(id, caller) {
      calls.get.push({id, caller: caller ?? null});
      const job = jobs.get(id);
      return job && visible(job, caller) ? {...job} : null;
    },
    kill(id, caller, reason) {
      calls.kill.push({id, caller: caller ?? null, reason});
      const job = jobs.get(id);
      if (!job || !visible(job, caller)) return false;
      job.status = 'settled';
      job.finishedAt = Date.now();
      hooks.get(id)?.cancel?.(reason);
      listener?.({type: 'settled', job: {...job}, cause: 'kill'});
      return true;
    },
    events: {subscribe(_options, fn) { listener = fn; return () => { listener = null; }; }},
  };
  return {service, jobs, calls, hooks, emit: event => listener?.(event)};
}

/** 按测试需要装配插件；返回工具表、事件监听表与等待守卫。 */
function setup(services, config) {
  const tools = new Map();
  const listeners = new Map();
  const guards = [];
  apply({get: key => services[key], on: (name, handler) => listeners.set(name, handler),
    tools: {register: tool => tools.set(tool.name, tool), guard: handler => guards.push(handler)}},
  config ?? {});
  return {tools, listeners, guards};
}

async function seedBinding(binding) {
  await writeFile(join(spool, `${binding.run_id}-派工绑定-${binding.task_id}.json`),
    JSON.stringify(binding), 'utf8');
}

async function seedRawCandidate(runId, taskId, code, body) {
  await writeFile(join(spool, `${runId}-receipt-${taskId}-raw-${code}.json`),
    JSON.stringify({kind: 'raw-delivery', run_id: runId, run_code: runId, task_id: taskId,
      candidate: body, raw_fingerprint: sha(body), normalized_fingerprint: sha(body),
      conversation: 'candidate-driver', agent: 'candidate-author'}));
}

async function seedRejections(runId, taskId, rejections) {
  await writeFile(join(spool, `${runId}-收件失败-${taskId}.json`),
    JSON.stringify({run_id: runId, task_id: taskId, rejections}), 'utf8');
}

/** 恢复监督会在启动时载入全部恢复记录；每个用例开始和结束都清掉，避免上一用例的轮次被本用例的假平台回包串写。 */
async function cleanupRecoveryFiles() {
  // 监督退出、通知通道关闭和收尾落盘可能先后完成；连续清理一段安静窗口，确保不留下可被下次启动恢复的旧记录。
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const names = await readdir(spool).catch(() => []);
    const files = names.filter(name => name.startsWith('drama-pipeline-recovery-')
      && name.endsWith('.json') && !existingRecoveryFiles.has(name));
    for (const name of files) await unlink(join(spool, name)).catch(() => {});
    await sleep(40);
  }
}

async function readRecoveryState(conversation) {
  // 恢复记录由多个异步收尾同时落盘；读到半写入文件时重试，避免把偶发解析失败当成状态不存在。
  for (let attempt = 0; attempt < 20; attempt += 1) {
    try {
      const record = JSON.parse(await readFile(join(spool, `drama-pipeline-recovery-${conversation}.json`), 'utf8'));
      return {...record, watcher: record.watchers?.[0] ?? null};
    } catch {
      await sleep(20);
    }
  }
  return null;
}

/** 可写入、可中止的 SSE 流：模拟平台事件流；收到 abort 时以错误结束读取，避免测试挂起。 */
function sseStream(options = {}) {
  let controllerRef;
  const response = new Response(new ReadableStream({
    start(controller) {
      controllerRef = controller;
      options.start?.(controller);
      const signal = options.signal;
      if (signal) {
        const abort = () => {
          try { controller.error(Object.assign(new Error('aborted'), {name: 'AbortError'})); } catch { /* 已关闭 */ }
        };
        if (signal.aborted) abort();
        else signal.addEventListener('abort', abort, {once: true});
      }
    },
  }), {headers: {'content-type': 'text/event-stream'}});
  return {response, send: data => controllerRef.enqueue(frame(data)),
    close: () => controllerRef.close(),
    fail: error => controllerRef.error(error)};
}

test('改派目标身份：重名与已结束目标不改旧绑定；待确认改派由目标真实会话确认后才生效', async () => {
  const root = {id: 'reassign-root'};
  const agents = new Map([[root.id, {id: root.id, name: '总控'}]]);
  const runtime = {rootOf: agent => agent, listDescendants: async () => [],
    resolveMaxDepth: () => 2};
  const {tools} = setup({subagents: runtime, agents});
  const run = '2AAAAA';
  const task = '3BBBBB';
  const agentA = {id: 'real-writer-a', name: '写手'};
  const agentB = {id: 'real-writer-b', name: '写手'};
  const ended = {id: 'ended-writer', name: '已结束写手', status: 'ended'};
  agents.set(agentA.id, agentA);
  agents.set(agentB.id, agentB);
  agents.set(ended.id, ended);
  const target = {id: 'pending-target-real', name: '新写手'};
  const originalFetch = globalThis.fetch;
  const calls = [];
  let pendingLead = null;
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    calls.push([name, body]);
    if (name === 'snapshot') {
      return ok({run_id: run, run_code: run, sequence: 12, status: 'running',
        dispatch_bindings: [{run_id: run, task_id: task, task_code: task, author: 'old-writer',
          writer_generation: 2, dispatch_generation: 3}],
        active: [{task_id: task, agent: 'old-writer'}]});
    }
    if (name === 'claim') {
      pendingLead = body;
      return ok({run_id: run, run_code: run, pending: true,
        reassign_pending: {pending_id: 'P-100', task_id: task, task_code: task,
          target_label: '新写手', status: 'pending_target_confirm', writer_generation: 2,
          dispatch_generation: 3, expires_at: '2026-12-16T00:00:00+08:00'},
        dispatch_binding: {run_id: run, task_id: task, task_code: task, author: 'old-writer',
          writer_generation: 2, claimed: true},
        writer_change: null,
        next_action: '请目标会话确认为本任务责任人后再交稿'});
    }
    if (name === 'confirm_reassign') {
      assert.equal(body.conversation, target.id, '确认接手必须由目标真实会话发起');
      assert.equal(body.pending_id, 'P-100');
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, agent: target.id,
        phase: 'production', production_stage: 'script', delivery: 'tool', name: '写剧本',
        outputs: ['script'],
        dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task,
          author: target.id, dispatcher: root.id, conversation: root.id, writer_generation: 3,
          dispatch_generation: 3, claimed: true, delivery_mode: 'tool', input_revision: 1},
        member_registration: {agent: target.id, display_name: '新写手', registered: true,
          added: true, role: 'writer', generation: 3},
        writer_change: {from: 'old-writer', to: target.id, to_display_name: '新写手',
          by: root.id, reason: '原作者会话不可用', generation: 3},
        target: {agent_id: target.id, display_name: '新写手', verified: true},
        reassign_confirmed: true,
        next_action: '已确认为本任务当前责任人'});
    }
    if (name === 'check') {
      assert.equal(body.conversation, target.id, '提交用目标真实会话身份，不改用旧调度会话');
      assert.equal(body.agent, target.id);
      assert.equal(body.dispatch_binding.author, target.id);
      assert.equal(body.dispatch_binding.conversation, root.id, '平台登记的轮次会话原样带回');
      return ok({valid: true});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const oldWriter = {id: 'old-writer', name: '原写手'};
  const submit = tools.get('woai_submit_director_task');
  const reassign = tools.get('woai_run_director_workflow');
  try {
    // 1) 重名：不猜、不改旧绑定、不向平台领取。
    await assert.rejects(reassign.execute({action: 'reassign', run_id: run, task_id: task,
      reassign_to: '写手', reason: '会话不可用'}, {agent: root, signal: AbortSignal.timeout(3000)}),
    error => {
      assert.equal(error.code, 'TARGET_NOT_VERIFIED');
      assert.equal(error.details.reason_code, 'TARGET_AMBIGUOUS');
      assert.deepEqual(error.details.candidates.map(item => item.agent_id).sort(),
        [agentA.id, agentB.id].sort());
      return true;
    });
    // 2) 已结束目标：同样不领取。
    await assert.rejects(reassign.execute({action: 'reassign', run_id: run, task_id: task,
      reassign_to: ended.id, reason: '会话不可用'}, {agent: root, signal: AbortSignal.timeout(3000)}),
    error => {
      assert.equal(error.details.reason_code, 'TARGET_SESSION_ENDED');
      return true;
    });
    assert.equal(calls.filter(([name]) => name === 'claim').length, 0, '解析失败时不得领取或改动旧绑定');

    // 3) 宿主不能解析显示名：只登记待目标确认，不按别名授权。
    const pending = await reassign.execute({action: 'reassign', run_id: run, task_id: task,
      reassign_to: '新写手', reassign_display_name: '新写手', confirm_required: true,
      reason: '原作者会话不可用'},
    {agent: root, signal: AbortSignal.timeout(3000)});
    assert.equal(pending.pending, true);
    assert.equal(pending.reassign_pending.pending_id, 'P-100');
    assert.equal(pendingLead.reassign_to, '新写手', '待确认请求只带显示名');
    assert.equal(pendingLead.confirm_required, true);
    assert.equal(pendingLead.reassign_to === target.id, false, '显示名不能被当成真实会话号');
    assert.equal(calls.filter(([name]) => name === 'snapshot').length, 1);
    assert.equal(calls.filter(([name]) => name === 'confirm_reassign').length, 0);

    // 4) 调度者不能替目标确认；旧绑定与待确认记录均不动。
    await assert.rejects(tools.get('woai_run_director_workflow').execute(
      {action: 'confirm_reassign', run_id: run, task_id: task, pending_id: 'P-100'},
      {agent: root, signal: AbortSignal.timeout(3000)}), error => error.code === 'SCOPE_MISMATCH');

    // 5) 目标真实会话确认后才切换；随后按目标身份预检，旧调度会话不被当成提交身份。
    const confirmed = await tools.get('woai_run_director_workflow').execute(
      {action: 'confirm_reassign', run_id: run, task_id: task, pending_id: 'P-100'},
      {agent: target, signal: AbortSignal.timeout(3000)});
    assert.equal(confirmed.reassign_confirmed, true);
    assert.equal(confirmed.reassign.to, target.id);
    assert.equal(confirmed.dispatch_binding.author, target.id);
    assert.equal(confirmed.member_registration.agent, target.id);
    const checked = await submit.execute({task_id: task, check_only: true, result: {script: '正文'}},
      {agent: target, signal: AbortSignal.timeout(3000)});
    assert.equal(checked.check_passed, true);
    const checkCall = calls.find(([name]) => name === 'check');
    assert.ok(checkCall, '确认接手后应能按新绑定提交');
    assert.equal(checkCall[1].dispatch_binding.author, target.id);
    assert.equal(checkCall[1].dispatch_binding.writer_generation, 3);
    assert.ok(!calls.some(([name, callBody]) => name === 'claim' && callBody.reassign_to === target.id),
      '目标确认路径不重新按别名领取');
    void oldWriter;
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run);
  }
});

test('候选稿管理：多候选必须明确选择，过期集合与内容不可用分别处理，同一选择幂等', async () => {
  const root = {id: 'candidate-driver', name: '总控'};
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2, listDescendants: async () => []};
  const {tools} = setup({subagents: runtime, agents: new Map([[root.id, root]])});
  const run = '4CCCCC';
  const task = '5DDDDD';
  const author = {id: 'candidate-author'};
  const bodyA = '第一场\n雪落在旧站台。';
  const bodyB = '第一场\n雪落在旧站台，灯还亮着。';
  await seedBinding({run_id: run, run_code: run, task_id: task, task_code: task, task_short_id: task,
    author: author.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
    dispatch_generation: 2, input_revision: 3, delivery_mode: 'tool', claimed: true});
  await seedRawCandidate(run, task, 'AAAAAA', bodyA);
  await seedRawCandidate(run, task, 'BBBBBB', bodyB);
  const originalFetch = globalThis.fetch;
  let setVersion = 8;
  let confirmCalls = 0;
  const ok = data => Response.json({ok: true, data});
  const candidateSet = () => [{candidate_code: 'AAAAAA', source: 'staged', fingerprint: sha(bodyA),
    normalized_fingerprint: sha(bodyA), submitted_at: '2026-12-14T21:00:00+08:00',
    submitted_by: author.id, author: author.id, input_revision: 3, check_version: 1,
    selectable: true, selected: false, status: 'valid'},
  {candidate_code: 'BBBBBB', source: 'staged', fingerprint: sha(bodyB),
    normalized_fingerprint: sha(bodyB), submitted_at: '2026-12-14T21:05:00+08:00',
    submitted_by: author.id, author: author.id, input_revision: 3, check_version: 1,
    selectable: true, selected: false, status: 'valid'}];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'candidates') {
      assert.equal(body.conversation, root.id);
      assert.equal(body.dispatcher, root.id);
      assert.equal(body.agent, author.id, '查询带实际作者身份，不把调度者当作者');
      assert.equal(body.dispatch_binding.writer_generation, 1);
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, phase: 'production',
        input_revision: 3, check_version: 1, dispatch_generation: 2, writer_generation: 1,
        candidate_set_version: setVersion, state: 'multiple', candidates: candidateSet(),
        selected: null, needs_author_confirmation: true,
        next_action: '必须由授权责任人明确选择候选短码'});
    }
    if (name === 'confirm_candidate') {
      confirmCalls += 1;
      assert.equal(body.candidate_set_version, setVersion, '只能按当前集合版本确认');
      const code = body.candidate_code;
      const reused = confirmCalls > 1;
      return ok({confirmed: true, reused, selected: {candidate_code: code}, candidate_set_version: setVersion,
        selection_generation: reused ? 1 : 2, candidates: candidateSet().map(item =>
          ({...item, selected: item.candidate_code === code})),
        set_changed: false,
        next_action: reused ? '沿用已选候选继续交稿' : '已记录选择，请按预检结果继续交稿'});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(3000)};
  try {
    // 查询：候选短码、来源、提交时间、版本、差异与可读位置齐全，本地指纹可自动生成差异。
    const list = await workflow.execute({action: 'candidates', run_id: run, task_id: task}, execution);
    assert.equal(list.state, 'multiple');
    assert.equal(list.candidate_set_version, 8);
    assert.equal(list.needs_author_confirmation, true);
    assert.equal(list.candidates.length, 2);
    const first = list.candidates.find(item => item.candidate_code === 'AAAAAA');
    assert.equal(first.source, 'staged');
    assert.equal(first.candidate_code, 'AAAAAA');
    assert.equal(first.version.input_revision, 3);
    assert.equal(first.version.candidate_set_version, 8);
    assert.equal(first.readable_location.source, 'staged');
    assert.equal(first.readable_location.task_code, task);
    assert.equal(first.submitted_at, '2026-12-14T21:00:00+08:00');
    assert.equal(first.content_available, true);
    assert.equal(first.diff.available, true);
    assert.equal(first.diff.first_difference_line, 2);

    // 并发新增候选导致集合版本变化：拒绝过期确认，不调用平台确认。
    const stale = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'AAAAAA', candidate_set_version: 7}, execution);
    assert.equal(stale.confirmed, false);
    assert.equal(stale.code, 'CANDIDATE_SET_CHANGED');
    assert.equal(stale.candidate_set_version, 8);
    assert.equal(confirmCalls, 0, '过期确认不得提交平台');

    // 明确选择：必须带候选短码与当前集合版本。
    const chosen = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'AAAAAA', candidate_set_version: 8}, execution);
    assert.equal(chosen.confirmed, true);
    assert.equal(chosen.reused, false);
    assert.equal(chosen.selected.candidate_code, 'AAAAAA');
    assert.equal(chosen.candidate_set_version, 8);

    // 同一选择重试幂等：平台返回 reused，插件如实展示，不新增选择。
    const again = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'AAAAAA', candidate_set_version: 8}, execution);
    assert.equal(again.confirmed, true);
    assert.equal(again.reused, true);
    assert.equal(confirmCalls, 2);

    // 候选短码不存在：明确返回未确认与当前候选，不猜测。
    const missing = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'ZZZZZZ', candidate_set_version: 8}, execution);
    assert.equal(missing.confirmed, false);
    assert.equal(missing.code, 'CANDIDATE_NOT_FOUND');
    assert.equal(missing.candidates.length, 2);
    assert.equal(confirmCalls, 2);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run);
  }
});

test('候选闭环：查询/确认/失败统一带校验版本，旧版本稿列待预检排除，失败保留最新集合与选择消费历史', async () => {
  const root = {id: 'candidate-loop-driver', name: '总控'};
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2, listDescendants: async () => []};
  const {tools} = setup({subagents: runtime, agents: new Map([[root.id, root]])});
  const run = '4CCCC2';
  const task = '5DDDD2';
  const author = {id: 'candidate-loop-author'};
  const checkVersion = '1.6.2-p0-1';
  const bodyA = '第一场\n雪落在旧站台。';
  const bodyB = '第一场\n雪落在旧站台，灯还亮着。';
  await seedBinding({run_id: run, run_code: run, task_id: task, task_code: task, task_short_id: task,
    author: author.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
    dispatch_generation: 2, input_revision: 3, delivery_mode: 'tool', claimed: true});
  await seedRawCandidate(run, task, 'AAAAAA', bodyA);
  await seedRawCandidate(run, task, 'BBBBBB', bodyB);
  const originalFetch = globalThis.fetch;
  let setVersion = 8;
  let confirmMode = 'success';
  const candidateCalls = [];
  const ok = data => Response.json({ok: true, data});
  const candidateSet = () => [{candidate_code: 'AAAAAA', source: 'staged', fingerprint: sha(bodyA),
    normalized_fingerprint: sha(bodyA), submitted_at: '2026-12-15T09:00:00+08:00',
    submitted_by: author.id, author: author.id, input_revision: 3, check_version: checkVersion,
    selectable: true, selected: false, status: 'valid'},
  {candidate_code: 'BBBBBB', source: 'staged', fingerprint: sha(bodyB),
    normalized_fingerprint: sha(bodyB), submitted_at: '2026-12-15T09:05:00+08:00',
    submitted_by: author.id, author: author.id, input_revision: 3, check_version: checkVersion,
    selectable: true, selected: false, status: 'valid'}];
  const oldVersionExcluded = () => [{candidate_code: 'CCCCCC', source: 'staged',
    fingerprint: 'c'.repeat(64), normalized_fingerprint: 'c'.repeat(64),
    submitted_at: '2026-12-14T20:00:00+08:00', submitted_by: author.id, author: author.id,
    input_revision: 3, check_version: '1.6.2', reason_code: 'check_version_changed',
    reason: '旧校验版本下的稿件，需按当前规则重新预检后使用', needs_precheck: true, selectable: false}];
  const selectionHistory = [{candidate_code: 'AAAAAA', selected_at: '2026-12-15T09:10:00+08:00',
    candidate_set_version: 9, consumed: true, receipt_id: 'R-OLD'}];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'candidates') {
      candidateCalls.push({kind: 'query', body});
      assert.equal(body.check_version, checkVersion, '候选查询必须显式携带当前交付校验版本');
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, phase: 'production',
        input_revision: 3, check_version: checkVersion, dispatch_generation: 2, writer_generation: 1,
        candidate_set_version: setVersion, state: 'multiple', candidates: candidateSet(),
        excluded: oldVersionExcluded(), selected: null, needs_author_confirmation: true,
        next_action: '必须由授权责任人明确选择候选短码'});
    }
    if (name === 'confirm_candidate') {
      candidateCalls.push({kind: 'confirm', body});
      assert.equal(body.check_version, checkVersion, '确认候选必须与查询使用同一校验版本');
      assert.equal(body.candidate_set_version, setVersion, '只能按当前集合版本确认');
      if (confirmMode === 'failure') {
        return Response.json({ok: false, error: {code: 'CANDIDATE_SET_CHANGED',
          message: '候选集合已变化：已有新稿或选择被消费',
          details: {candidate_set_version: 9, candidates: candidateSet(), excluded: oldVersionExcluded(),
            selection_consumed: true, selection_consumed_at: '2026-12-15T09:12:00+08:00',
            selection_history: selectionHistory, check_version: checkVersion,
            next_action: '按最新候选与版本重新选择'}}});
      }
      return ok({confirmed: true, reused: false, selected: {candidate_code: body.candidate_code},
        candidate_set_version: setVersion, selection_generation: 2, check_version: checkVersion,
        selection_consumed: false, selection_history: [], set_changed: false,
        candidates: candidateSet().map(item => ({...item, selected: item.candidate_code === body.candidate_code})),
        next_action: '已记录选择，请按预检结果继续交稿'});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(3000)};
  try {
    // 1) 查询：旧校验版本稿进入 excluded 且标“需重新预检”，不混入有效候选。
    const list = await workflow.execute({action: 'candidates', run_id: run, task_id: task}, execution);
    assert.equal(list.state, 'multiple');
    assert.equal(list.check_version, checkVersion);
    assert.equal(list.candidates.length, 2, '当前校验版本下的有效候选应保留');
    assert.equal(list.excluded.length, 1);
    const old = list.excluded[0];
    assert.equal(old.candidate_code, 'CCCCCC');
    assert.equal(old.exclusion_reason_code, 'check_version_changed');
    assert.equal(old.exclusion_label, '已排除：需重新预检');
    assert.equal(old.needs_precheck, true);
    assert.equal(old.selectable, false);
    assert.equal(old.version.check_version, '1.6.2');
    assert.match(list.next_action, /已排除 1 份不进入当前候选的稿件/);
    assert.match(list.next_action, /旧校验版本/);

    // 2) 明确选择：带候选短码与当前集合版本，确认回包含同一校验版本。
    const chosen = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'AAAAAA', candidate_set_version: 8}, execution);
    assert.equal(chosen.confirmed, true);
    assert.equal(chosen.selected.candidate_code, 'AAAAAA');
    assert.equal(chosen.check_version, checkVersion);
    assert.deepEqual(chosen.selection_history, []);

    // 3) 平台确认失败：回传最新集合版本、候选/排除项、选择已消费与消费历史，不丢字段。
    confirmMode = 'failure';
    const failed = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'AAAAAA', candidate_set_version: 8}, execution);
    assert.equal(failed.confirmed, false);
    assert.equal(failed.code, 'CANDIDATE_SET_CHANGED');
    assert.equal(failed.candidate_set_version, 9);
    assert.equal(failed.selection_consumed, true, '选择已随正式回执消费的事实必须保留');
    assert.deepEqual(failed.selection_history, selectionHistory, '选择消费历史必须保留');
    assert.equal(failed.candidates.length, 2);
    assert.equal(failed.excluded.length, 1);
    assert.equal(failed.check_version, checkVersion);
    assert.match(failed.next_action, /重新选择/);
    assert.equal(candidateCalls.filter(call => call.kind === 'query').length, 3,
      '候选列表查询与两次确认前核对都应带校验版本');
    assert.equal(candidateCalls.filter(call => call.kind === 'confirm').length, 2);
    assert.ok(candidateCalls.every(call => call.body.check_version === checkVersion),
      '候选查询与确认的所有请求都使用当前交付校验版本，不退回 1.6.2');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run);
  }
});

test('候选内容不可取回：不生成假差异，未明确确认前不提交，带确认后按编号记录', async () => {
  const root = {id: 'unavailable-driver', name: '总控'};
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2, listDescendants: async () => []};
  const {tools} = setup({subagents: runtime, agents: new Map([[root.id, root]])});
  const run = '6EEEEE';
  const task = '7FFFFF';
  await seedBinding({run_id: run, run_code: run, task_id: task, task_code: task, task_short_id: task,
    author: 'gone-author', dispatcher: root.id, conversation: root.id, writer_generation: 1,
    dispatch_generation: 1, input_revision: 1, delivery_mode: 'tool', claimed: true});
  const originalFetch = globalThis.fetch;
  let confirmCalls = 0;
  const ok = data => Response.json({ok: true, data});
  const candidates = [{candidate_code: 'CCCCCC', source: 'staged', fingerprint: 'f'.repeat(64),
    normalized_fingerprint: 'f'.repeat(64), submitted_at: '2026-12-14T20:00:00+08:00',
    submitted_by: 'gone-author', author: 'gone-author', input_revision: 1, check_version: 1,
    selectable: true, selected: false, status: 'valid'}];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'candidates') {
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, phase: 'production',
        input_revision: 1, check_version: 1, dispatch_generation: 1, writer_generation: 1,
        candidate_set_version: 4, state: 'single', candidates, selected: null,
        needs_author_confirmation: true});
    }
    if (name === 'confirm_candidate') {
      confirmCalls += 1;
      assert.equal(body.acknowledge_unavailable, true, '内容不可取回时必须带明确确认');
      return ok({confirmed: true, reused: false, selected: {candidate_code: 'CCCCCC'},
        candidate_set_version: 4, selection_generation: 1,
        next_action: '平台只记录按编号确认，交稿时按该候选短码处理'});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(3000)};
  try {
    const list = await workflow.execute({action: 'candidates', run_id: run, task_id: task}, execution);
    assert.equal(list.state, 'content_unavailable');
    assert.equal(list.reason_code, 'CANDIDATE_CONTENT_UNAVAILABLE');
    assert.equal(list.candidates[0].content_available, false);
    assert.equal(list.candidates[0].diff.available, false);
    assert.equal(list.candidates[0].diff.first_difference_line ?? null, null);
    const blocked = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'CCCCCC', candidate_set_version: 4}, execution);
    assert.equal(blocked.confirmed, false);
    assert.equal(blocked.code, 'CANDIDATE_CONTENT_UNAVAILABLE');
    assert.equal(confirmCalls, 0);
    const acknowledged = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'CCCCCC', candidate_set_version: 4, acknowledge_unavailable: true}, execution);
    assert.equal(acknowledged.confirmed, true);
    assert.equal(acknowledged.acknowledge_unavailable, true);
    assert.equal(confirmCalls, 1);
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run);
  }
});

test('工具交稿被拒 7 项后最终回答只是状态说明：保留可修原因，不把状态说明登记成候选', async () => {
  const run = '8GGGGG';
  const task = '9HHHHH';
  const root = {id: 'p1-root', name: '总控'};
  const child = {id: 'p1-author', name: '作者', whenIdle: async () => {}};
  const tools = new Map();
  const listeners = new Map();
  const agents = new Map([[root.id, root], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2, listDescendants: async () => [],
    sendMessage: async (sender, agent, parts) => { sends.push({sender: sender.id, agent, parts}); }};
  apply({get: key => key === 'subagents' ? runtime : key === 'agents' ? agents : undefined,
    on: (name, handler) => listeners.set(name, handler),
    tools: {register: tool => tools.set(tool.name, tool)}});
  await seedBinding({run_id: run, run_code: run, task_id: task, task_code: task, task_short_id: task,
    author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
    dispatch_generation: 1, input_revision: 1, delivery_mode: 'tool', claimed: true});
  const originalFetch = globalThis.fetch;
  const calls = [];
  const validations = [
    {field: 'segments[0].dialogue', reason: '缺少第 1 场台词', expected: '非空台词'},
    {field: 'segments[1].dialogue', reason: '缺少第 2 场台词', expected: '非空台词'},
    {field: 'segments[2].dialogue', reason: '缺少第 3 场台词', expected: '非空台词'},
    {field: 'segments[3].scene', reason: '第 4 场标题为空', expected: '场次标题'},
    {field: 'segments[4].action', reason: '第 5 场动作描述为空'},
    {field: 'segments[5].duration', reason: '第 6 场时长不是数字'},
    {field: 'segments[6].characters', reason: '第 7 场出场人物缺失' }];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    calls.push([name, body]);
    if (name === 'resume') return ok({project_id: scope.project_id, episode_id: scope.episode_id,
      run_id: run, run_code: run, status: 'running', stage: 'script', sequence: 3,
      receipts: [], active: [{task_id: task, task_code: task, agent: child.id}]});
    if (name === 'watch') return Response.json({ok: false, error: {code: 'NOT_SUPPORTED',
      message: '旧平台不支持监督登记', details: {reason_code: 'NOT_SUPPORTED'}}}, {status: 404});
    if (name === 'claim') return ok({run_id: run, run_code: run, task_id: task, task_code: task,
      agent: child.id, project: scope, phase: 'production', production_stage: 'script',
      delivery: 'tool', name: '写剧本', outputs: ['script'], sequence: 4,
      dispatch_binding: {conversation: root.id, run_id: run, run_code: run, task_id: task,
        task_code: task, author: child.id, dispatcher: root.id, writer_generation: 1,
        dispatch_generation: 1, input_revision: 1, claimed: true, delivery_mode: 'tool'}});
    if (path.includes('/director-events/')) {
      return new Response(new ReadableStream({start(controller) {
        controller.enqueue(frame({project_id: scope.project_id, episode_id: scope.episode_id,
          run_id: run, run_code: run, status: 'running', stage: 'script', sequence: 4,
          receipts: [], active: [{task_id: task, task_code: task, agent: child.id}]}));
        options.signal?.addEventListener('abort', () => {
          try { controller.error(Object.assign(new Error('请求已取消'), {name: 'AbortError'})); } catch {}
        }, {once: true});
      }}), {headers: {'content-type': 'text/event-stream'}});
    }
    if (name === 'stage') return ok({staged: true});
    if (name === 'check') return ok({valid: true});
    if (name === 'submit') {
      if (rejectSubmit) {
        return Response.json({ok: false, error: {code: 'INVALID_ARGUMENT',
          message: '交稿校验未通过（7 项可修问题）：segments[0].dialogue 缺少第 1 场台词',
          details: {reason_code: 'VALIDATION_FAILED', errors: validations,
            next_action: '按 7 项字段原因修改后再次调用交稿工具'}}});
      }
      return ok({receipt_id: 'R-P1-REVISED', task_id: task, task_code: task,
        task_name: '写第三场', content_digest: sha('修订后的正文')});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const submit = tools.get('woai_submit_director_task');
  let rejectSubmit = true;
  let following;
  try {
    following = workflow.execute({run_id: run, recover_only: true},
      {agent: root, signal: AbortSignal.timeout(3000)}).catch(() => null);
    await until(() => sends.length === 1, '监督未把任务派给作者会话');
    const receiptFile = join(spool, `${run}-收件状态-${task}.json`);
    await until(async () => {
      try { return JSON.parse(await readFile(receiptFile, 'utf8')).state === 'awaiting_body'; }
      catch { return false; }
    }, '未登记活跃接收者');
    // 先进入作者回合并核对派工消息，再调用交稿工具；这样工具退稿发生在收件回合之内。
    const emit = data => listeners.get('session/event')({id: child.id}, data);
    emit({type: 'turn/start', data: {turn_id: 'p1-turn'}});
    emit({type: 'user/message', data: {turn_id: 'p1-turn', content: [{type: 'text',
      text: `任务编号:${task}\n请写本场正文。`}]}});
    await sleep(30);
    const receiving = JSON.parse(await readFile(receiptFile, 'utf8'));
    assert.equal(receiving.state, 'awaiting_body');
    assert.equal(receiving.host_turn.session, child.id);
    await assert.rejects(submit.execute({task_id: task, result: {script: '待修正正文'}},
      {agent: child, signal: AbortSignal.timeout(3000)}), error => {
      assert.equal(error.code, 'INVALID_ARGUMENT');
      assert.equal(error.details.errors.length, 7, '7 个可修原因原样保留');
      assert.equal(error.details.errors[0].field, 'segments[0].dialogue');
      assert.equal(error.details.reason_code, 'VALIDATION_FAILED');
      assert.match(error.message, /segments\[0\]\.dialogue/);
      return true;
    });
    await until(async () => {
      try { return JSON.parse(await readFile(receiptFile, 'utf8')).state === 'rejected'; }
      catch { return false; }
    }, '退稿状态未落盘');
    const rejected = JSON.parse(await readFile(receiptFile, 'utf8'));
    assert.equal(rejected.state, 'rejected');
    assert.equal(rejected.issue_count, 7);
    assert.equal(rejected.first_error.field, 'segments[0].dialogue');
    assert.match(rejected.reason, /7 项可修问题|校验未通过/);
    assert.equal(rejected.candidate_type, undefined, '工具退稿不混入旧候选类型');
    const firstReason = rejected.reason;
    // 作者本回合最终回答只是交稿工具后的状态说明：不进入正文解析、不登记未归属候选、不覆盖退稿根因。
    emit({type: 'assistant/message', data: {turn_id: 'p1-turn', message: {id: 'p1-msg-2', content: [{type: 'text',
      text: '正式提交已按原样处理，平台指出 7 项可修问题；本轮没有新的正文，请按 7 项原因修改后重交。'}]}}});
    emit({type: 'turn/end', data: {turn_id: 'p1-turn', reason: {kind: 'completed'}}});
    await sleep(80);
    const after = JSON.parse(await readFile(receiptFile, 'utf8'));
    assert.equal(after.state, 'rejected', '状态说明不得把退稿改成其他状态');
    assert.equal(after.issue_count, 7);
    assert.equal(after.first_error.field, 'segments[0].dialogue');
    assert.equal(after.reason, firstReason, '退稿根因不被状态说明或无回执原因覆盖');
    const rawFiles = (await readdir(spool)).filter(name =>
      name.includes(run) && name.includes(task) && name.includes('-raw-'));
    assert.deepEqual(rawFiles, [], '状态说明不应保存为候选正文');
    const logText = await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => '');
    const logLines = logText.trim().split('\n').filter(Boolean).map(line => {
      try { return JSON.parse(line); } catch { return null; }
    }).filter(Boolean);
    const statusNoteLog = logLines.findLast(line => line.run === run && line.task === task
      && line.step === 'status_note_ignored');
    assert.ok(statusNoteLog, '状态说明应单独留痕为 not_body');
    assert.equal(statusNoteLog.counts_as_delivery, false);
    assert.equal(statusNoteLog.candidate_type, 'status_note');
    assert.ok(!logLines.some(line => line.run === run && line.task === task
      && ['parse_failed', 'raw_saved'].includes(line.step) && line.candidate_type === 'status_note'),
    '状态说明不得进入正文留存或解析失败记录');
    assert.ok(!logText.includes('待修正正文'), '日志不得记录正文');
    // 按 7 项原因修订后再交：收到正式回执后清空当前错误，旧错误留在历史里，方便核对“已收稿不再显示退稿”。
    rejectSubmit = false;
    await submit.execute({task_id: task, result: {script: '修订后的正文'}},
      {agent: child, signal: AbortSignal.timeout(3000)});
    await until(async () => {
      try { return JSON.parse(await readFile(receiptFile, 'utf8')).state === 'received'; }
      catch { return false; }
    }, '修订稿没有收稿');
    const received = JSON.parse(await readFile(receiptFile, 'utf8'));
    assert.equal(received.receipt_id, 'R-P1-REVISED');
    assert.equal(received.current_error, undefined, '正式收稿后当前错误应清空');
    assert.equal(received.first_error, undefined);
    assert.ok(Array.isArray(received.error_history) && received.error_history.some(item =>
      item.reason_code === 'VALIDATION_FAILED' || item.first_error?.field === 'segments[0].dialogue'),
    '旧退稿原因应留在历史里');
  } finally {
    globalThis.fetch = originalFetch;
    if (following) await following.catch(() => {});
    await cleanupRun(run);
  }
});

test('候选集合标出确定性退稿与重复同稿：有效稿只剩一份时不触发多选，确认已排除稿被明确拒绝', async () => {
  const root = {id: 'exclude-driver', name: '总控'};
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2, listDescendants: async () => []};
  const {tools} = setup({subagents: runtime, agents: new Map([[root.id, root]])});
  const run = '5DDDDD';
  const task = '6EEEEE';
  await seedBinding({run_id: run, run_code: run, task_id: task, task_code: task, task_short_id: task,
    author: 'candidate-author', dispatcher: root.id, conversation: root.id, writer_generation: 1,
    dispatch_generation: 1, input_revision: 1, delivery_mode: 'tool', claimed: true});
  const bodyRejectedOne = '旧稿一：第一场缺少台词';
  const bodyRejectedTwo = '旧稿二：第二场缺少动作';
  const bodyValid = '有效稿：第一场 夜 外 山道，雨声渐起。';
  for (const [code, body] of [['D3UC5S', bodyRejectedOne], ['K7M4Q9', bodyRejectedTwo],
    ['A2B3C4', bodyValid], ['D4E5F6', bodyValid]]) {
    await seedRawCandidate(run, task, code, body);
  }
  await seedRejections(run, task, [
    {digest: sha(bodyRejectedOne), input_revision: 1, length: bodyRejectedOne.length,
      validation_version: 1, reason_code: 'INVALID_ARGUMENT',
      message: '交稿校验未通过（1 项）：segments[0].dialogue 缺少台词',
      details: {errors: [{field: 'segments[0].dialogue', reason: '缺少台词'}],
        first_error: {field: 'segments[0].dialogue', reason: '缺少台词'}},
      at: '2026-12-14T23:15:24+08:00'},
    {digest: sha(bodyRejectedTwo), input_revision: 1, length: bodyRejectedTwo.length,
      validation_version: 1, reason_code: 'INVALID_ARGUMENT',
      message: '交稿校验未通过（1 项）：segments[1].action 缺少动作',
      details: {errors: [{field: 'segments[1].action', reason: '缺少动作'}]},
      at: '2026-12-14T23:21:33+08:00'},
  ]);
  const candidate = (code, body, at) => ({candidate_code: code, source: 'staged',
    fingerprint: sha(body), normalized_fingerprint: sha(body), content_fingerprint: sha(body),
    input_revision: 1, check_version: 1, submitted_at: at, submitted_by: 'candidate-author',
    author: 'candidate-author', delivery_mode: 'tool', delivery_channel: 'tool', selectable: true,
    selected: false, status: 'staged'});
  const candidates = [
    candidate('D3UC5S', bodyRejectedOne, '2026-12-14T23:15:24+08:00'),
    candidate('A2B3C4', bodyValid, '2026-12-14T23:25:08+08:00'),
    candidate('K7M4Q9', bodyRejectedTwo, '2026-12-14T23:21:33+08:00'),
    candidate('D4E5F6', bodyValid, '2026-12-14T23:26:10+08:00'),
  ];
  const originalFetch = globalThis.fetch;
  const confirmCalls = [];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'candidates') {
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, phase: 'production',
        input_revision: 1, check_version: 1, dispatch_generation: 1, writer_generation: 1,
        candidate_set_version: 'set-9', state: 'multiple', candidates, selected: null,
        needs_author_confirmation: true, excluded: []});
    }
    if (name === 'confirm_candidate') {
      confirmCalls.push(body);
      return ok({confirmed: true, reused: false, selected: {candidate_code: body.candidate_code},
        candidate_set_version: 'set-9', selection_generation: 1,
        next_action: '选择已记录；下一步按当前候选与版本做预检并交稿'});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(3000)};
  try {
    const list = await workflow.execute({action: 'candidates', run_id: run, task_id: task}, execution);
    assert.equal(list.candidate_count, 4, '查询结果保留原始登记数');
    assert.equal(list.effective_candidate_count, 1, '两份确定性退稿与一份重复同稿都不计入有效候选');
    assert.equal(list.excluded_count, 3);
    assert.deepEqual(list.candidates.map(item => item.candidate_code), ['A2B3C4']);
    assert.equal(list.state, 'single', '只剩一份有效稿时不进入多选状态');
    assert.equal(list.needs_author_confirmation, false, '一稿退回后再交修订稿不应再次要求确认');
    assert.match(list.next_action, /已排除 3 份.*确定性退稿 2 份/);
    const rejectedOne = list.excluded.find(item => item.candidate_code === 'D3UC5S');
    assert.ok(rejectedOne, '确定性退稿应出现在排除列表');
    assert.equal(rejectedOne.candidate_code, 'D3UC5S');
    assert.equal(rejectedOne.exclusion_label, '已排除：确定性退稿');
    assert.equal(rejectedOne.exclusion_reason_code, 'INVALID_ARGUMENT');
    assert.match(rejectedOne.exclusion_reason, /缺少台词/);
    assert.equal(rejectedOne.first_error.field, 'segments[0].dialogue');
    assert.equal(rejectedOne.readable_location.run_code, run);
    assert.equal(rejectedOne.readable_location.task_code, task);
    assert.equal(rejectedOne.readable_location.source, 'staged');
    assert.equal(rejectedOne.fingerprint_short, sha(bodyRejectedOne).slice(0, 8));
    assert.ok(rejectedOne.diff, '排除项也带内容差异与可读位置');
    const duplicate = list.excluded.find(item => item.exclusion_reason_code === 'DUPLICATE_CONTENT');
    assert.ok(duplicate, '同内容重复登记应标为重复稿，不重复计数');
    assert.equal(duplicate.exclusion_label, '已排除：重复登记同稿');
    assert.equal(duplicate.duplicate_of, 'A2B3C4');
    assert.equal(list.candidates[0].content_available, true);
    const blocked = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'D3UC5S', candidate_set_version: 'set-9'}, execution);
    assert.equal(blocked.confirmed, false);
    assert.equal(blocked.code, 'CANDIDATE_EXCLUDED');
    assert.equal(blocked.excluded_candidate.exclusion_label, '已排除：确定性退稿');
    assert.equal(confirmCalls.length, 0, '已排除的候选不得提交确认');
    const chosen = await workflow.execute({action: 'confirm_candidate', run_id: run, task_id: task,
      candidate_code: 'A2B3C4', candidate_set_version: 'set-9'}, execution);
    assert.equal(chosen.confirmed, true);
    assert.equal(confirmCalls.length, 1);
    assert.equal(confirmCalls[0].candidate_code, 'A2B3C4');
    assert.equal(confirmCalls[0].candidate_set_version, 'set-9');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run);
  }
});

test('错误分类与身份回读：成员未登记/无权限不误报任务不存在；显示名按成员表还原真实会话', async () => {
  const root = {id: 'identity-driver', name: '总控'};
  const author = {id: 'real-writer-id', name: '写手'};
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2, listDescendants: async () => []};
  const {tools} = setup({subagents: runtime, agents: new Map([[root.id, root], [author.id, author]])});
  const run = '7F7F7F';
  const task = '8A8A8A';
  const originalFetch = globalThis.fetch;
  const ok = data => Response.json({ok: true, data});
  const candidateCalls = [];
  let mode = 'scope';
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') {
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, status: 'running',
        author: 'ep3-driver/prepare-2nd', dispatcher: root.id, conversation: root.id,
        members: [{agent: author.id, display_name: 'ep3-driver/prepare-2nd', roles: ['writer']}],
        dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task,
          author: 'ep3-driver/prepare-2nd', dispatcher: root.id, conversation: root.id,
          writer_generation: 2, dispatch_generation: 3, input_revision: 1, claimed: true,
          delivery_mode: 'tool'},
        input_revision: 1, phase: 'production', delivery_mode: 'tool'});
    }
    if (name === 'candidates') {
      candidateCalls.push(body);
      return ok({run_id: run, run_code: run, task_id: task, task_code: task, input_revision: 1,
        check_version: 1, candidate_set_version: 'set-1', state: 'none', candidates: [],
        selected: null, excluded: [], needs_author_confirmation: false});
    }
    if (name === 'check') {
      if (mode === 'scope') {
        return Response.json({ok: false, error: {code: 'NOT_FOUND',
          message: '该轮次不由当前对话推进；当前会话不在本轮授权范围'}});
      }
      return Response.json({ok: false, error: {code: 'TASK_NOT_IN_RUN', message: '任务不属于该轮次'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  try {
    // 回读：平台字段只有显示名时，按成员表映射到真实会话后再查询，显示名不用于授权。
    const workflow = tools.get('woai_run_director_workflow');
    const listed = await workflow.execute({action: 'candidates', run_id: run, task_id: task},
      {agent: root, signal: AbortSignal.timeout(3000)});
    assert.equal(candidateCalls.length, 1);
    assert.equal(candidateCalls[0].agent, author.id, '查询候选应使用成员表里的真实会话');
    assert.equal(candidateCalls[0].conversation, root.id);
    assert.equal(listed.state, 'none');
    // 未登记/无权限：旧平台把它放在 NOT_FOUND 里，插件应归为权限而非“任务不存在”。
    await seedBinding({run_id: run, run_code: run, task_id: task, task_code: task, task_short_id: task,
      author: author.id, dispatcher: root.id, conversation: root.id, writer_generation: 2,
      dispatch_generation: 3, input_revision: 1, delivery_mode: 'tool', claimed: true});
    const submitTool = tools.get('woai_submit_director_task');
    await assert.rejects(submitTool.execute({task_id: task, check_only: true, result: {script: '正文'}},
      {agent: author, signal: AbortSignal.timeout(2000)}), error => {
      assert.equal(error.code, 'NOT_AUTHORIZED');
      assert.equal(error.platformCode, 'NOT_FOUND');
      assert.equal(error.failureKind, 'permission_denied');
      assert.match(error.message, /NOT_AUTHORIZED/);
      assert.match(error.message, /授权范围|成员|未登记/);
      assert.ok(!/任务不存在|轮次不存在/.test(error.message), '权限未登记不得误报成任务不存在');
      return true;
    });
    mode = 'missing';
    await assert.rejects(submitTool.execute({task_id: task, check_only: true, result: {script: '正文'}},
      {agent: author, signal: AbortSignal.timeout(2000)}), error => {
      assert.equal(error.code, 'TASK_NOT_IN_RUN');
      assert.equal(error.failureKind, 'not_found');
      assert.match(error.message, /任务不属于该轮次/);
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run);
  }
});

test('子调度者无本机记录：按本人权限查短码并沿用平台长编号，不冒用树根', async () => {
  const root = {id: 'lookup-root'}, driver = {id: 'lookup-driver'};
  const runtime = {rootOf: () => root, resolveMaxDepth: () => 2};
  const calls = [];
  globalThis.fetch = async (url, options) => {
    if (new URL(url).pathname === '/api/bootstrap') return Response.json({token: 'test'});
    const name = new URL(url).pathname.split('/').at(-1);
    const params = JSON.parse(options.body);
    calls.push({name, params});
    if (name === 'recover') return Response.json({ok: true, data: {run_id: 'canonical-run', run_code: '9AAAAA',
      dispatcher: driver.id, status: 'paused', blocked_by: ['USER_STOPPED'], auto_resume_allowed: false}});
    throw new Error('不该调用 ' + name);
  };
  const {tools} = setup({subagents: runtime, agents: new Map([[root.id, root], [driver.id, driver]])});
  const report = await tools.get('woai_run_director_workflow').execute({action: 'recovery', run_id: '9AAAAA'},
    {agent: driver, signal: AbortSignal.timeout(5000)});
  assert.equal(calls.length, 1);
  assert.equal(calls[0].params.dispatcher, driver.id);
  assert.equal(calls[0].params.conversation, driver.id);
  assert.equal(report.runs[0].run_id, 'canonical-run');
  assert.equal(report.runs[0].status, 'paused');
});

test('恢复首帧不越过待补通知；先写断点再确认；重复中断只上报一次，旧事件不解锁用户停止', async () => {
  const root = {id: 'alert-root'}, driver = {id: 'alert-driver'}, run = '9AAAAA';
  const agents = new Map([[root.id, root], [driver.id, driver]]);
  const alerts = [], acknowledgements = [], forbidden = [], subscriptions = [];
  const runtime = {rootOf: () => root, resolveMaxDepth: () => 2,
    async sendMessage(from, to, parts) { alerts.push({from: from.id, to, text: parts[0].text}); }};
  const watcher = {run_id: run, conversation: driver.id, dispatcher: driver.id, root_session: root.id,
    status: 'paused', active: true, blocked_by: ['USER_STOPPED'], auto_resume_allowed: false};
  const prior = '1797312000000|abc|0000', latest = '1797312000020|abc|0002';
  await writeFile(join(spool, 'drama-pipeline-recovery-' + driver.id + '.json'),
    JSON.stringify({conversation: driver.id, watchers: [watcher], cursor: prior}));
  globalThis.fetch = async (url, options) => {
    const name = new URL(url).pathname.split('/').at(-1);
    if (name === 'bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    if (name === 'recover') return Response.json({ok: true, data: watcher});
    if (name === 'director-recovery-events') {
      const source = sseStream({signal: options.signal});
      subscriptions.push({source, body});
      return source.response;
    }
    if (name === 'ack_notices') {
      const saved = await readRecoveryState(driver.id);
      acknowledgements.push({cursor: saved?.cursor, body});
      if (acknowledgements.length === 1) throw new TypeError('fetch failed');
      return Response.json({ok: true, data: {acked: 1}});
    }
    forbidden.push(name);
    throw new Error('不该调用 ' + name);
  };
  setup({subagents: runtime, agents});
  await until(() => subscriptions.length > 0, '没有建立恢复通道');
  const initial = subscriptions[0];
  const snapshot = {event: 'recovery_snapshot', cursor: latest, recipient: driver.id,
    replay_count: 2, runs: [watcher]};
  const alert = {event: 'task_interrupted', run_id: run, task_id: '3CCCCC',
    snapshot_replay: true, recipient: driver.id, interruption_current: true, notice_id: 'n1',
    cursor: '1797312000010|abc|0001', interruption: {kind: 'provider_error',
      report_id: 'incident', error: '接口故障', state: 'needs_attention', task_code: '3CCCCC'}};
  initial.source.send(snapshot);
  await sleep(25);
  assert.equal((await readRecoveryState(driver.id)).cursor, prior);
  initial.source.send(alert);
  initial.source.send({...alert, cursor: latest, notice_id: 'n2', event: 'run_resumed'});
  await until(() => acknowledgements.length === 2, '未逐条确认');
  assert.deepEqual(acknowledgements.map(item => item.cursor), [alert.cursor, latest]);
  initial.source.close();
  await until(() => subscriptions.length > 1, '断线后没有重新订阅');
  const second = subscriptions[1];
  assert.equal(second.body.since, latest);
  assert.equal(second.body.replay_unacked, true);
  second.source.send({...snapshot, replay_count: 1});
  second.source.send(alert);
  await until(() => acknowledgements.length === 3, '补送确认未重试');
  assert.equal(acknowledgements[2].cursor, latest);
  assert.deepEqual(acknowledgements[2].body.notice_ids, ['n1']);
  assert.equal(alerts.filter(item => item.to === driver.id && item.text.includes('接口故障')).length, 1);
  assert.equal((await readRecoveryState(driver.id)).watcher.status, 'paused');
  assert.deepEqual(forbidden, []);
});

test('暂停时监督退出但独立通道保留：收稿不当作完成，明确恢复后只由一个监督领取下一任务并可续接游标', async () => {
  const root = {id: 'recovery-root', name: '总控', status: 'idle'};
  const child = {id: 'recovery-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  await cleanupRecoveryFiles();
  const host = hostJobs();
  const {tools} = setup({subagents: runtime, agents, jobs: host.service});
  const run = '9AAAAA';
  const task = '2BBBBB';
  const nextTask = '3CCCCC';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const recoveryStreams = [];
  const recoveryRequests = [];
  const watchCalls = [];
  const claimCalls = [];
  let current = {status: 'running', sequence: 10, active: [], auto: true, advance: true,
    blocked: [], receipt: null, runResumed: false, nextTask: null,
    nextAction: '轮次运行中，等待当前任务交稿'};
  const recoveryBits = () => ({state: current.status === 'paused' ? 'paused' : 'ready',
    status: current.status, auto_resume_allowed: current.auto, auto_dispatch_allowed: true,
    blocked_by: current.blocked,
    eligibility: {advance: {allowed: current.advance}},
    ...(current.runResumed ? {run_resumed: true} : {}),
    last_receipt: current.receipt, next_task: current.nextTask,
    next_action: current.nextAction});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '写第三场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: current.status, sequence: current.sequence, active: current.active,
    receipts: current.receipt ? [current.receipt] : [], input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {...recoveryBits(), supervisor_established: true},
    recovery: {...recoveryBits(), supervisor_established: true,
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-14T22:40:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length,
          state: current.status === 'paused' ? 'paused' : 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') {
      recoveryRequests.push(body);
      const stream = sseStream({signal: options.signal});
      recoveryStreams.push(stream);
      stream.send({event: 'recovery_snapshot', cursor: 'c1', reset: false,
        runs: [{...view(), status: current.status, active: current.active}]});
      return stream.response;
    }
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: 11, run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
        agent: child.id, project: scope, phase: 'production', production_stage: 'script',
        delivery: 'tool', name: '写第四场',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 1, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: {receipt_id: 'R-NEXT', task_id: nextTask, content_digest: 'next-digest'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(8000)};
  const recoveryLog = () => readRecoveryState(root.id);
  const receipt = id => ({receipt_id: id, task_id: task, task_code: task, task_name: '写第三场',
    phase: 'production', agent: child.id});
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => recoveryStreams.length === 1 && directorStreams.length === 1,
      '监督和独立通道没有建立');
    // 监督建立必须同时具备宿主可追踪、平台确认当前代次与首帧快照；这里补发有效首帧。
    directorStreams[0].send({...view(), sequence: 10, active: []});
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'established',
      '首帧确认后监督没有建立');
    const started = await recoveryLog();
    assert.equal(started.watcher.active, true);
    assert.equal(started.watcher.status, 'running');
    assert.ok(started.notices.some(item => item.kind === 'supervisor_established'));
    assert.match(started.notices.find(item => item.kind === 'supervisor_established').text, /监督已建立/);
    assert.equal(claimCalls.length, 0);

    // 断开通知通道后应自动续接，并带上最近游标，而不是从头或靠轮询。
    recoveryStreams[0].close();
    await until(() => recoveryRequests.length >= 2, '通知通道断开后没有带游标续接');
    assert.equal(recoveryRequests[1].since, 'c1', '重连应带上一次游标');
    assert.equal(directorStreams.length, 1, '重连通知通道不应另起监督');
    // 等重连快照处理完再推进暂停，避免快照与暂停状态交叉写入造成假失败。
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.status === 'running' && state?.watcher?.active === true;
    }, '重连快照没有确认轮次仍在运行');
    await sleep(120);

    // 平台暂停：监督退出，但轮次仍待恢复，独立通道保持打开。
    current = {status: 'paused', sequence: 11, active: [{task_id: nextTask, task_code: nextTask,
      agent: child.id, name: '写第四场'}], auto: false, advance: false, blocked: ['RELEASE_STOP'],
      receipt: receipt('R-1'), runResumed: false, nextTask: null,
      nextAction: '轮次已暂停，等待用户明确继续'};
    directorStreams[0].send({...view(), status: 'paused', sequence: 11, active: current.active,
      receipts: [current.receipt]});
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.status === 'paused' && state?.watcher?.supervisor_state === 'exited';
    }, '暂停后监督没有退出');
    let paused = await recoveryLog();
    assert.equal(paused.watcher.active, true, '暂停不是结束，恢复目标仍有效');
    assert.equal(paused.watcher.last_exit, 'run_paused');
    assert.equal(paused.watcher.auto_resume_allowed, false);
    assert.deepEqual(paused.watcher.blocked_by, ['RELEASE_STOP']);
    assert.ok(paused.notices.some(item => item.kind === 'receipt_received'
      && item.receipt_id === 'R-1'), '暂停前回执仍应登记');
    assert.equal(claimCalls.length, 0, '暂停时不得自动领取下一任务');

    // 暂停后平台又确认一份正式回执：经独立通道到达，不覆盖暂停状态，也不触发完成或领取。
    current = {...current, status: 'paused', receipt: receipt('R-2'), runResumed: false,
      nextAction: '仍暂停：已收到第三场正式回执，等待用户放行后继续第四场'};
    recoveryStreams[1].send({event: 'run_paused', cursor: 'c2', run_id: run, run_code: run,
      status: 'paused', dispatch_generation: 1, source: 'receipt_blocked',
      task_id: task, task_code: task, task_name: '写第三场',
      recovery_state: {...recoveryBits(), supervisor_established: false},
      recovery: {...recoveryBits(), responsible: {dispatcher: root.id, author: child.id}}});
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.last_receipt?.receipt_id === 'R-2'
        && state.notices.some(item => item.kind === 'receipt_received' && item.receipt_id === 'R-2');
    }, '暂停期间的第二份回执没有被独立通道登记');
    paused = await recoveryLog();
    assert.equal(paused.watcher.status, 'paused', '新回执不得把暂停改成完成');
    assert.equal(paused.watcher.active, true);
    assert.equal(paused.watcher.supervisor_state, 'exited');
    assert.equal(claimCalls.length, 0, '暂停期间收到回执也不得自动领取下一任务');
    assert.ok(!paused.watcher.next_task_claimed);

    // 用户明确放行：事件携带运行态与可推进资格，才建立新监督并领取下一任务。
    current = {status: 'running', sequence: 11, active: [{task_id: nextTask, task_code: nextTask,
      agent: child.id, name: '写第四场'}], auto: false, advance: true, blocked: [],
      receipt: receipt('R-2'), runResumed: true, nextTask: {task_id: nextTask, task_code: nextTask,
        name: '写第四场'}, nextAction: '轮次已恢复，继续下一任务'};
    recoveryStreams[1].send({event: 'run_recovered', cursor: 'c3', run_id: run, run_code: run,
      status: 'running', sequence: 11, dispatch_generation: 2, source: 'user_resume',
      recovery_state: {...recoveryBits(), supervisor_established: false},
      recovery: {...recoveryBits(), responsible: {dispatcher: root.id, author: child.id}}});
    await until(() => watchCalls.length >= 2 && directorStreams.length >= 2,
    '明确恢复后没有重建监督');
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.run_resumed === true
        && (state.notices.some(item => item.kind === 'run_resumed'));
    }, '恢复事件没有登记“轮次已恢复”');
    const resumed = await recoveryLog();
    assert.ok(resumed.notices.some(item => item.kind === 'run_resumed'
      && /轮次已恢复/.test(item.text)));
    assert.equal(claimCalls.length, 0, '恢复事件本身不应在领取前算作已领取');
    directorStreams[1].send({...view(), status: 'running', sequence: 11, active: current.active,
      receipts: [current.receipt], recovery_state: {...recoveryBits(), supervisor_established: true},
      recovery: {...recoveryBits(), supervisor_established: true,
        responsible: {dispatcher: root.id, author: child.id}}});
    await until(() => claimCalls.length === 1, '恢复后没有领取下一任务');
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.next_task_claimed === true
        && state.notices.some(item => item.kind === 'next_task_claimed');
    }, '领取下一任务没有登记');
    assert.equal(claimCalls[0].expected_sequence, 11, '领取应基于暂停/恢复后的最新轮次版本');
    assert.equal(claimCalls[0].supervisor_generation, 2, '新监督按新的派工代次领取');
    const claimed = await recoveryLog();
    assert.equal(claimed.notices.filter(item => item.kind === 'supervisor_established').length, 2,
      '恢复后只应多建立一个监督，不出现重复监督');
    assert.ok(claimed.notices.some(item => item.kind === 'next_task_claimed'
      && /下一任务已领取/.test(item.text)));

    // 收尾：明确停止后监督退出、恢复目标关闭；整个过程中没有轮询接口调用。
    current = {status: 'stopped', sequence: 12, active: [], auto: false, advance: false,
      blocked: ['USER_STOPPED'], receipt: receipt('R-2'), runResumed: false, nextTask: null,
      nextAction: '已停止'};
    recoveryStreams[1].send({event: 'run_stopped', cursor: 'c4', run_id: run, run_code: run,
      status: 'stopped', dispatch_generation: 2, source: 'user_stop',
      recovery_state: {...recoveryBits(), supervisor_established: false},
      recovery: {...recoveryBits(), responsible: {dispatcher: root.id, author: child.id}}});
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.status === 'stopped' && state?.watcher?.active === false
        && state?.watcher?.supervisor_state === 'exited';
    }, '停止后监督或恢复目标没有关闭');
    assert.equal(claimCalls.length, 1, '停止后不应再领取任务');
    assert.ok(!recoveryRequests.some(item => /poll|status/i.test(item.action ?? '')),
      '恢复通道不通过轮询拉取状态');
  } finally {
    globalThis.fetch = originalFetch;
    try {
      current = {...current, status: 'stopped', auto: false, advance: false, blocked: ['USER_STOPPED']};
      recoveryStreams.at(-1)?.send({event: 'run_stopped', cursor: 'c-cleanup', run_id: run, run_code: run,
        status: 'stopped', dispatch_generation: 2, source: 'test_cleanup',
        recovery_state: {...recoveryBits(), supervisor_established: false},
        recovery: {...recoveryBits(), responsible: {dispatcher: root.id, author: child.id}}});
    } catch { /* 通道可能已关闭 */ }
    await sleep(150);
    for (const stream of [...directorStreams, ...recoveryStreams]) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await sleep(180);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['recovery-root']);
  }
});

test('运行中轮次 auto_resume_allowed=false 不是总闸：blocked_by 与推进资格分别阻止，放行后只领取一次', async () => {
  const root = {id: 'gate-root', name: '总控', status: 'idle'};
  const child = {id: 'gate-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  await cleanupRecoveryFiles();
  const {tools} = setup({subagents: runtime, agents});
  const run = '4DDDDD';
  const task = '5EEEEE';
  const nextTask = '6FFFFF';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  let current = {status: 'running', sequence: 10, auto: false, blocked: [], advance: true};
  const recoveryBits = () => ({state: 'ready', status: current.status,
    auto_resume_allowed: current.auto, auto_dispatch_allowed: true,
    blocked_by: current.blocked,
    eligibility: {advance: {allowed: current.advance}}});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '写第三场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence: current.sequence, active: [],
    receipts: [], input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {...recoveryBits(), supervisor_established: true},
    recovery: {...recoveryBits(), supervisor_established: true,
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-14T23:40:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length, state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '写第四场',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 1, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: {receipt_id: 'R-GATE', task_id: nextTask, content_digest: 'gate-digest'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(6000)};
  const recoveryLog = () => readRecoveryState(root.id);
  const active = [{task_id: nextTask, task_code: nextTask, agent: child.id, name: '写第四场'}];
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => directorStreams.length === 1 && watchCalls.length === 1, '监督没有建立');
    // 真实平台回包：运行中的轮次 auto_resume_allowed 恒为 false；限制看 blocked_by 与 eligibility.advance.allowed。
    const push = async (sequence, flags, label) => {
      current = {status: 'running', sequence, ...flags};
      directorStreams[0].send({...view(), status: 'running', sequence, active,
        eligibility: {advance: {allowed: current.advance}}, recovery_state: recoveryBits(),
        recovery: {...recoveryBits(), responsible: {dispatcher: root.id, author: child.id}}});
      await until(async () => {
        const state = await recoveryLog();
        if (label) return state?.watcher?.supervisor_blocked?.reason_code === label;
        return state?.watcher?.next_task_claimed === true;
      }, label ? `平台阻止原因 ${label} 没有登记` : '运行中无阻止且允许推进时没有领取');
      await sleep(120);
      if (label) assert.equal(claimCalls.length, 0, `${label} 未放行时不得领取下一任务`);
    };
    await push(11, {auto: false, blocked: ['PERMISSION_DENIED'], advance: true}, 'PERMISSION_DENIED');
    await push(12, {auto: false, blocked: [], advance: false}, 'ADVANCE_NOT_ALLOWED');
    assert.ok((await recoveryLog()).notices.some(item => item.kind === 'auto_resume_blocked'
      && item.reason_code === 'ADVANCE_NOT_ALLOWED'), '阻止自动推进应留痕');
    // 运行中 + auto_resume_allowed=false + blocked_by=[] + 允许推进：必须领取一次并清掉旧阻止记录。
    current = {status: 'running', sequence: 13, auto: false, blocked: [], advance: true};
    directorStreams[0].send({...view(), status: 'running', sequence: 13, active,
      eligibility: {advance: {allowed: true}}, recovery_state: recoveryBits(),
      recovery: {...recoveryBits(), responsible: {dispatcher: root.id, author: child.id}}});
    await until(() => claimCalls.length === 1, '运行中允许推进时没有领取下一任务');
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.supervisor_blocked == null;
    }, '放行后旧的阻止记录没有清除');
    assert.equal(claimCalls[0].expected_sequence, 13);
    assert.equal(claimCalls[0].supervisor_generation, 1);
    await sleep(150);
    assert.equal(claimCalls.length, 1, '同一任务不得重复领取');
    assert.ok((await recoveryLog()).notices.some(item => item.kind === 'next_task_claimed'));
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['gate-root']);
  }
});

test('暂停轮次按真实字段阻止：具体阻止原因优先于自动恢复关闭；recovery.state=ready 不得冒充运行中状态', async () => {
  const root = {id: 'pause-root', name: '总控', status: 'idle'};
  const child = {id: 'pause-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  await cleanupRecoveryFiles();
  const {tools} = setup({subagents: runtime, agents});
  const run = '3CCCCC';
  const task = '4DDDDD';
  const nextTask = '5EEEEE';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const active = [{task_id: nextTask, task_code: nextTask, agent: child.id, name: '写第三场'}];
  const nextTaskInfo = {task_id: nextTask, task_code: nextTask, name: '写第三场', agent: child.id,
    state: 'ready'};
  let current = {status: 'paused', sequence: 20, auto: false, blocked: ['RELEASE_STOP'],
    advance: true, active};
  const recoveryBits = () => ({state: 'ready', auto_resume_allowed: current.auto,
    auto_dispatch_allowed: true, blocked_by: current.blocked,
    eligibility: {advance: {allowed: current.advance}}, next_task: nextTaskInfo,
    next_task_claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '写第三场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: current.status, run_status: current.status,
    sequence: current.sequence, active: current.active, receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {...recoveryBits(), supervisor_established: false},
    recovery: {...recoveryBits(), supervisor_established: false,
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T00:30:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '写第三场',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 1, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: {receipt_id: 'R-PAUSE', task_id: nextTask, content_digest: 'pause-digest'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(6000)};
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    // 暂停 + 具体阻止原因：优先登记具体原因，不能笼统吞成 AUTO_RESUME_BLOCKED。
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(async () => (await recoveryLog())?.watcher?.supervisor_blocked?.reason_code === 'RELEASE_STOP',
      '暂停且带具体阻止原因时没有登记 RELEASE_STOP');
    await sleep(100);
    assert.equal(watchCalls.length, 0, '暂停时不得建立监督');
    assert.equal(claimCalls.length, 0, '暂停时不得领取');
    let state = await recoveryLog();
    assert.equal(state.watcher.status, 'paused', '暂停轮次的监督状态必须是 paused 而不是 ready');
    assert.equal(state.watcher.auto_resume_allowed, false);
    // 暂停 + 无具体阻止原因 + 自动恢复关闭：才归为 AUTO_RESUME_BLOCKED。
    current = {status: 'paused', sequence: 21, auto: false, blocked: [], advance: true, active};
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(async () => (await recoveryLog())?.watcher?.supervisor_blocked?.reason_code === 'AUTO_RESUME_BLOCKED',
      '暂停且自动恢复关闭时没有登记 AUTO_RESUME_BLOCKED');
    await sleep(100);
    assert.equal(watchCalls.length, 0, '暂停自动恢复关闭时不得建立监督');
    assert.equal(claimCalls.length, 0);
    // 真实运行态：running + auto_resume_allowed=false + blocked_by=[] + 允许推进 + recovery.state=ready：
    // 必须建立监督并领取，不能把 recovery.state=ready 当成运行状态而拒绝。
    current = {status: 'running', sequence: 22, auto: false, blocked: [], advance: true, active};
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1,
      '运行中允许推进时没有建立监督');
    directorStreams[0].send({...view(), status: 'running', run_status: 'running', sequence: 23,
      active, recovery_state: {...recoveryBits(), supervisor_established: true},
      recovery: {...recoveryBits(), supervisor_established: true,
        responsible: {dispatcher: root.id, author: child.id}}});
    await until(() => claimCalls.length === 1, '运行中允许推进时没有领取下一任务');
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.next_task_claimed === true
        && latest?.watcher?.supervisor_blocked == null && latest?.watcher?.status === 'running';
    }, '领取后监督状态或阻止记录不正确');
    state = await recoveryLog();
    assert.equal(state.watcher.status, 'running', '开始运行后监督状态应为 running，不能写成 ready');
    assert.equal(state.watcher.auto_resume_allowed, false);
    assert.equal(claimCalls[0].expected_sequence, 23);
    assert.equal(claimCalls[0].supervisor_generation, 1);
    await sleep(120);
    assert.equal(claimCalls.length, 1, '同一任务不得重复领取');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['pause-root']);
  }
});

test('负责人离线时树根先唤醒负责人并等待：不抢跑领取、不重复唤醒；负责人回来后的新事件继续领取', async () => {
  const root = {id: 'wait-root', name: '总控', status: 'idle'};
  const missing = {id: 'missing-driver', name: '调度会话', status: 'idle', whenIdle: async () => {}};
  const child = {id: 'wait-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const wakes = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, content) => {
      wakes.push({sender: sender?.id ?? null, target, content});
    }};
  await cleanupRecoveryFiles();
  const host = hostJobs();
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service});
  const run = '7ABABA';
  const task = '8CDCDC';
  const nextTask = '9EFEFE';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '写第二场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: missing.id,
    conversation: root.id, status: 'running', sequence: 10, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: missing.id, conversation: root.id, writer_generation: 1, dispatch_generation: 2,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: {task_id: nextTask, task_code: nextTask, name: '写第二场', agent: child.id,
        state: 'ready'}, next_task_claimed: false},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: {task_id: nextTask, task_code: nextTask, name: '写第二场', agent: child.id,
        state: 'ready'}, next_task_claimed: false,
      responsible: {dispatcher: missing.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T00:07:01+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length, state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: 11, run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
        agent: child.id, project: scope, phase: 'production', production_stage: 'script',
        delivery: 'tool', name: '写第二场',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: missing.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 2, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: {receipt_id: 'R-WAIT', task_id: nextTask, content_digest: 'wait-digest'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(6000)};
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    const first = await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1,
      '负责人离线但树根在线时应建立监督，由树根唤醒负责人');
    await sleep(100);
    assert.equal(claimCalls.length, 0, '负责人尚未回来时不得抢跑领取');
    assert.equal(wakes.length, 0, '还没有待领取任务时不发送唤醒消息');
    // 快照出现待领取任务：负责人离线、树根在线 → 树根先唤醒负责人，等待其回来，不由树根直接派工。
    const active = [{task_id: nextTask, task_code: nextTask, agent: child.id, name: '写第二场'}];
    directorStreams[0].send({...view(), status: 'running', sequence: 11, active,
      recovery_state: {...view().recovery_state, supervisor_established: true,
        next_task: {task_id: nextTask, task_code: nextTask, name: '写第二场', agent: child.id,
          state: 'ready'}},
      recovery: {...view().recovery, supervisor_established: true,
        next_task: {task_id: nextTask, task_code: nextTask, name: '写第二场', agent: child.id,
          state: 'ready'}}});
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.waiting_host?.reason_code === 'WAITING_DISPATCHER'
        && state?.watcher?.dispatcher_wake?.status === 'sent';
    }, '负责人离线时没有登记等待负责人并由树根唤醒');
    await until(() => wakes.length === 1, '没有发送树根唤醒负责人的消息');
    const waiting = await recoveryLog();
    assert.equal(waiting.watcher.supervisor_state, 'established', '监督已建立并负责等待唤醒，不是空转');
    assert.equal(wakes[0].sender, root.id, '唤醒消息由树根发出');
    assert.equal(wakes[0].target, missing.id, '唤醒目标是负责人真实会话');
    assert.match(String(wakes[0].content?.[0]?.text ?? ''), /后台监督仍在运行/, '唤醒消息说明后台监督仍在运行');
    assert.equal(claimCalls.length, 0, '负责人未回来前不得领取');
    // 唤醒等待期间的新快照/新事件：不得重复发送唤醒，也不得抢跑领取。
    directorStreams[0].send({...view(), status: 'running', sequence: 12, active,
      recovery_state: {...view().recovery_state, supervisor_established: true},
      recovery: {...view().recovery, supervisor_established: true}});
    await sleep(150);
    assert.equal(wakes.length, 1, '唤醒等待期间不得重复唤醒负责人');
    assert.equal(claimCalls.length, 0);
    // 负责人回来：宿主上线事件触发已有监督立即继续，领取下一任务并由负责人派工。
    agents.set(missing.id, missing);
    listeners.get('agent/created')?.({agent: missing});
    await until(() => claimCalls.length === 1, '负责人回来后没有继续领取下一任务');
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.waiting_host == null && state?.watcher?.next_task_claimed === true;
    }, '继续推进后等待记录没有清除');
    const resumed = await recoveryLog();
    assert.equal(resumed.watcher.supervisor_state, 'established');
    assert.equal(resumed.watcher.dispatcher_wake?.status, 'returned', '负责人回来后唤醒登记应转为已返回');
    assert.equal(resumed.watcher.dispatcher_wake?.fallback_at ?? null, null, '负责人已回来时不得走树根直派兜底');
    assert.ok(resumed.notices.some(item => item.kind === 'dispatcher_woken'));
    assert.ok(resumed.notices.some(item => item.kind === 'next_task_claimed'));
    assert.equal(wakes.length, 1, '负责人回来后不再重复唤醒');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['wait-root']);
  }
});

test('原派工主会话主动接回孤儿轮次：先只读核对，再检查三类宿主事实，不用交接授权号', async () => {
  const root = {id: 'orphan-tree-root', status: 'running'};
  const peer = {id: 'orphan-sibling', status: 'idle'};
  const old = 'ghost-or-recoverable';
  const agents = new Map([[root.id, root], [peer.id, peer]]);
  let tree = [], record = null, lookupError = null, oldBackend = false;
  const runtime = {rootOf: () => root, resolveMaxDepth: () => 2,
    listDescendants: async () => tree};
  const sessionQuery = {observeSession: async () => {
    if (lookupError) throw lookupError;
    return record;
  }};
  const {tools} = setup({subagents: runtime, agents, sessionQuery});
  const runId = '3QRSTV', projectId = 'test-project';
  const original = globalThis.fetch;
  const seen = [];
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    assert.ok(path.endsWith('/orphan_takeover'), '旧后端不可把主动接管预览当成普通接管执行');
    const body = JSON.parse(options.body);
    seen.push(body);
    if (oldBackend) return Response.json({ok: false, error: {
      code: 'INVALID_ARGUMENT', message: '未知的导演工作流动作'}});
    if (body.preview_only) return Response.json({ok: true, data: {
      run_id: runId, project_id: projectId, dispatcher: old, takeovers: 4, status: 'orphan_probe'}});
    assert.equal(body.conversation, root.id);
    assert.equal(body.project_id, projectId);
    assert.equal(body.expected_takeover_generation, 4);
    assert.deepEqual(body.owner_probe, {agent_id: old, state: 'not_found',
      live_registry: true, persistent_tree: true, session_query: true});
    return Response.json({ok: true, data: {run_id: runId, dispatcher: root.id,
      takeovers: 5, assigned: true, status: 'paused'}});
  };
  const flow = tools.get('woai_run_director_workflow');
  const dedicated = tools.get('woai_recover_orphaned_run');
  const args = {action: 'takeover', project_id: projectId, run_id: runId,
    reason: '原负责人编号在宿主不存在', recover_orphan: true, preview_only: false};
  const call = (agent = root, options = {}) => flow.execute({...args, ...options},
    {agent, signal: AbortSignal.timeout(4000)});
  try {
    await assert.rejects(call(peer), /原派工主会话本人/);
    await assert.rejects(call(root, {dispatcher: 'another-driver'}), /不能指定他人/);
    const runAsRoot = (tool, input) => tool.execute(input, {agent: root, signal: AbortSignal.timeout(4000)});
    await assert.rejects(runAsRoot(flow, {action: 'takeover', run_id: runId,
      preview_only: true, dispatcher: 'another-driver'}), /TAKEOVER_PREVIEW_WRONG_ACTION/);
    await assert.rejects(runAsRoot(flow, {action: 'takeover', run_id: runId,
      preview_only: true, handover_id: 'handover-fixture'}), /TAKEOVER_PREVIEW_WRONG_ACTION/);
    await assert.rejects(runAsRoot(dedicated, {run_id: runId, confirm: true}), /正式主动接管须填写/);
    assert.equal(seen.length, 0, '错用授权预览或确认漏字段不得发送任何平台请求');

    // 真实现场调用形状只带 action、run_id、preview_only，没有 project_id / recover_orphan。
    const originalThree = await runAsRoot(flow, {action: 'takeover', run_id: runId, preview_only: true});
    assert.equal(originalThree.status, 'orphan_ready');
    assert.equal(originalThree.preview, true);
    assert.equal(originalThree.assigned, false);
    assert.equal(seen[0].project_id, undefined, '短码可由只读入口在验权后解析所属项目');
    assert.equal(seen[0].preview_only, true);
    assert.deepEqual(originalThree.recovery_entry, {tool: 'woai_recover_orphaned_run', run_id: runId,
      project_id: projectId});

    const withoutFlag = await runAsRoot(flow, {action: 'takeover', run_id: runId});
    assert.equal(withoutFlag.status, 'orphan_ready');
    const ambiguousCommit = await runAsRoot(flow, {action: 'takeover', run_id: runId, preview_only: false});
    assert.equal(ambiguousCommit.status, 'orphan_ready', '未选主动接管或给交接参数时，旧动作不能碰运气写入');
    assert.ok(seen.every(item => item.preview_only));

    assert.deepEqual(dedicated.parameters.required, ['run_id']);
    assert.match(dedicated.description, /最外层原派工主会话.*不填 confirm.*只预览/);
    assert.match(flow.description, /错绑或失联.*woai_recover_orphaned_run/);
    assert.ok(flow.parameters.properties.action.enum.includes('recover_orphan'));
    const shortOnly = await runAsRoot(dedicated, {run_id: runId});
    assert.equal(shortOnly.status, 'orphan_ready');
    const explicitAction = await runAsRoot(flow, {action: 'recover_orphan', run_id: runId});
    assert.equal(explicitAction.status, 'orphan_ready');
    const ready = await call(root, {preview_only: true});
    assert.equal(ready.status, 'orphan_ready');
    assert.ok(seen.every(item => item.preview_only), '只读预览不发送接管确认');
    agents.set(old, {id: old, status: 'idle'});
    await assert.rejects(call(), /宿主会话仍存在/);
    agents.delete(old);
    tree = [{id: old, status: 'ended'}];
    await assert.rejects(call(), /派工树中仍有/);
    tree = [];
    let disposed = 0;
    record = {[Symbol.dispose]: () => { disposed += 1; }};
    await assert.rejects(call(), /可读的宿主会话档案/);
    assert.equal(disposed, 1);
    record = null;
    lookupError = new Error('host connection interrupted');
    await assert.rejects(call(), /无法核实/);
    lookupError = null;
    oldBackend = true;
    await assert.rejects(call(), /未知的导演工作流动作/);
    assert.ok(seen.every(item => item.preview_only));
    oldBackend = false;
    const final = await runAsRoot(dedicated, {run_id: runId, project_id: projectId, reason: args.reason, confirm: true});
    assert.equal(final.assigned, true);
    assert.equal(final.dispatcher, root.id);
    assert.equal(final.takeovers, 5);
    assert.equal(seen.filter(item => !item.preview_only).length, 1);
  } finally {
    globalThis.fetch = original;
  }
});

test('调度接管与作者改派分开：改派不得更换调度者，目标已是作者不重复改派，原调度会话失效时由接管恢复调度权', async () => {
  const root = {id: 'takeover-root', name: '原调度', status: 'ended'};
  const boss = {id: 'main-boss', name: '主 Agent', status: 'idle'};
  const authorA = {id: 'takeover-author-a', name: '写手甲', status: 'idle'};
  const authorB = {id: 'takeover-author-b', name: '写手乙', status: 'idle'};
  const replacement = {id: 'new-driver', name: '新负责人', status: 'idle'};
  const leaf = {id: 'no-more-levels', status: 'idle', session: {header: {delegationDepth: 2}}};
  const agents = new Map([root, boss, authorA, authorB, replacement, leaf].map(agent => [agent.id, agent]));
  const runtime = {rootOf: () => boss, resolveMaxDepth: () => 2,
    listDescendants: async () => [authorA, authorB]};
  const {tools} = setup({subagents: runtime, agents});
  const run = '2ABCDE';
  const task = '3BCDEF';
  const originalFetch = globalThis.fetch;
  const calls = [];
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    calls.push([name, body]);
    if (name === 'snapshot') {
      return ok({run_id: run, run_code: run, sequence: 12, status: 'running',
        dispatch_bindings: [{run_id: run, task_id: task, task_code: task, author: authorA.id,
          writer_generation: 2, dispatch_generation: 3}],
        active: [{task_id: task, task_code: task, agent: authorA.id}]});
    }
    if (name === 'takeover') {
      if (!body.handover_id) return ok({run_id: run, dispatcher: root.id, status: 'handover_pending',
        assigned: false, pending_handover: {handover_id: 'test-checked-driver', to: replacement.id}});
      return ok({run_id: run, run_code: run, dispatcher: 'new-driver', takeover_generation: 4,
        recovery: {state: 'running', dispatcher: 'new-driver', responsible: {dispatcher: 'new-driver'}},
        next_action: '已接管调度权；作者改派仍单独记录'});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = agent => ({agent, signal: AbortSignal.timeout(3000)});
  try {
    // 改派只换作者：带不同调度者直接拒绝，避免把改派当成接管。
    await assert.rejects(workflow.execute({action: 'reassign', run_id: run, task_id: task,
      reassign_to: authorB.id, dispatcher: 'new-driver', reason: '换人'}, execution(root)), error => {
      assert.match(error.message, /改派只更换任务作者，不更换调度者.*takeover/);
      return true;
    });
    assert.equal(calls.length, 0, '改派被拒前不应向平台领取或改调度');
    // 目标已是当前作者：不重复改派，也不向平台领取。
    const same = await workflow.execute({action: 'reassign', run_id: run, task_id: task,
      reassign_to: authorA.id, reason: '确认当前作者'}, execution(root));
    assert.equal(same.already_assigned, true);
    assert.equal(same.author, authorA.id);
    assert.match(same.next_action, /没有重复改派/);
    assert.equal(calls.filter(([name]) => name === 'claim').length, 0);
    assert.equal(calls.filter(([name]) => name === 'snapshot').length, 1);
    // 输错、已结束、层级不够均在宿主拦下，不把接手人自报的布尔值传给平台。
    for (const id of ['typo-driver', root.id, leaf.id]) {
      await assert.rejects(workflow.execute({action: 'takeover', run_id: run, dispatcher: id,
        delegate_capable: true}, execution(boss)), /找不到可接手|无法再向下派工/);
    }
    assert.equal(calls.filter(([name]) => name === 'takeover').length, 0);
    // 经授权的新司机主动接管同一轮，确认前原调度权不变。
    const offer = await workflow.execute({action: 'takeover', run_id: run, dispatcher: replacement.id,
      reason: '原调度会话不可用'}, execution(boss));
    assert.equal(offer.status, 'handover_pending');
    assert.equal(offer.dispatcher, root.id);
    assert.equal(offer.assigned, false);
    const taken = await workflow.execute({action: 'takeover', run_id: run,
      handover_id: offer.pending_handover.handover_id}, execution(replacement));
    assert.equal(taken.dispatcher, 'new-driver');
    assert.equal(taken.takeover_generation, 4);
    const takeoverCall = calls.find(([name]) => name === 'takeover');
    assert.ok(takeoverCall, '接管应调用平台接管入口');
    assert.equal(takeoverCall[1].dispatcher, 'new-driver');
    assert.equal(takeoverCall[1].requested_by, boss.id);
    assert.equal(takeoverCall[1].conversation, boss.id);
    const confirm = calls.filter(([name]) => name === 'takeover').at(-1)[1];
    assert.equal(confirm.conversation, replacement.id);
    assert.equal(confirm.dispatcher, replacement.id);
    assert.equal(confirm.handover_id, offer.pending_handover.handover_id);
    assert.equal(confirm.target_resolution.agent_id, replacement.id);
    assert.equal(calls.filter(([name]) => name === 'claim').length, 0, '接管不冒领作者任务');
    assert.equal(calls.filter(([name]) => name === 'snapshot').length, 1, '接管不按作者改派重新领取');
  } finally {
    globalThis.fetch = originalFetch;
    await cleanupRun(run, ['takeover-root']);
  }
});

test('插件启动时只续接本宿主可执行的落盘轮次：自动核对并建立监督，不需用户再次触发恢复', async () => {
  const root = {id: 'boot-root', name: '总控', status: 'idle'};
  const child = {id: 'boot-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  const run = '5ABCDE';
  const task = '6BCDEF';
  const nextTask = '7CDEFG';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const recoverCalls = [];
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '写第一场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence: 9, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 4,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'running', auto_resume_allowed: true, blocked_by: [],
      eligibility: {advance: {allowed: true}}, supervisor_established: false},
    recovery: {state: 'running', auto_resume_allowed: true, blocked_by: [],
      eligibility: {advance: {allowed: true}}, supervisor_established: false,
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') { recoverCalls.push(body); return ok(view()); }
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T00:20:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length, state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'query') return ok({runs: [], tasks: [], summary: {}});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '写第二场',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 4, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: {receipt_id: 'R-BOOT', task_id: nextTask, content_digest: 'boot-digest'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const recoveryLog = () => readRecoveryState(root.id);
  await cleanupRecoveryFiles();
  // 预置上一进程落盘的待恢复轮次，模拟插件重启；启动后不应再要求用户手动点恢复。
  await writeFile(join(spool, `drama-pipeline-recovery-${root.id}.json`), JSON.stringify({
    conversation: root.id, updated_at: new Date().toISOString(), cursor: 'c0',
    watchers: [{run_id: run, run_code: run, conversation: root.id, dispatcher: root.id,
      created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      source: 'event', status: 'running', active: true, supervisor_state: 'exited',
      recovery_state: view().recovery_state, recovery: view().recovery,
      auto_resume_allowed: true, blocked_by: [], responsible: {dispatcher: root.id, author: child.id}}],
    notices: [],
  }), 'utf8');
  const {tools} = setup({subagents: runtime, agents});
  const workflow = tools.get('woai_run_director_workflow');
  try {
    await until(() => recoverCalls.length >= 1 && watchCalls.length === 1 && directorStreams.length === 1,
      '插件启动后没有续接本宿主可执行的落盘轮次', 4000);
    assert.equal(watchCalls[0].dispatcher, root.id);
    assert.equal(watchCalls[0].conversation, root.id);
    directorStreams[0].send({...view(), status: 'running', sequence: 9,
      active: [{task_id: nextTask, task_code: nextTask, agent: child.id, name: '写第二场'}],
      recovery_state: {...view().recovery_state, supervisor_established: true},
      recovery: {...view().recovery, supervisor_established: true}});
    await until(() => claimCalls.length === 1, '启动续接后没有领取下一任务');
    await until(async () => (await recoveryLog())?.watcher?.next_task_claimed === true,
      '启动续接后没有登记下一任务已领取');
    assert.equal(recoverCalls.some(body => body.conversation === root.id), true);
    assert.ok((await recoveryLog()).notices.some(item => item.kind === 'next_task_claimed'));
    const state = await workflow.execute({action: 'overview'}, {agent: root, signal: AbortSignal.timeout(3000)});
    assert.equal(state.recovery?.active, 1, '总览应带出本地恢复状态');
    assert.equal(state.recovery?.runs?.[0]?.run_id, run);
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['boot-root']);
  }
});

test('等待诊断与窄守卫：无人可等时拒绝超长等待，短等/有作者/无法确认放行；超时与用户打断分开，日志不写正文与凭证', async () => {
  const root = {id: 'wait-guard-root', name: '总控', status: 'idle'};
  const child = {id: 'wait-guard-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  await cleanupRecoveryFiles();
  const {tools, listeners, guards} = setup({subagents: runtime, agents});
  const run = '4GUARD';
  const task = '5TASKX';
  const originalFetch = globalThis.fetch;
  const calls = [];
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '写第三场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'paused', run_status: 'paused', sequence: 10,
    active: [{task_id: task, task_code: task, agent: child.id, name: '写第三场'}], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'paused', status: 'paused', auto_resume_allowed: false,
      auto_dispatch_allowed: false, blocked_by: ['RELEASE_STOP'],
      eligibility: {advance: {allowed: false, reason_code: 'RELEASE_STOP'}},
      supervisor_established: false,
      next_task: {task_id: task, task_code: task, agent: child.id, name: '写第三场', state: 'ready'}},
    recovery: {state: 'paused', status: 'paused', auto_resume_allowed: false,
      auto_dispatch_allowed: false, blocked_by: ['RELEASE_STOP'],
      eligibility: {advance: {allowed: false, reason_code: 'RELEASE_STOP'}},
      supervisor_established: false,
      next_task: {task_id: task, task_code: task, agent: child.id, name: '写第三场', state: 'ready'},
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    calls.push([name, body]);
    if (name === 'recover') return ok(view());
    throw new Error(`等待诊断用例不应调用 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(6000)};
  const recoveryLog = () => readRecoveryState(root.id);
  const preExecute = listeners.get('tools/pre-execute');
  const toolResult = listeners.get('tools/result');
  const sessionEvent = listeners.get('session/event');
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(async () => (await recoveryLog())?.watcher?.status === 'paused',
      '暂停轮次没有登记');
    assert.equal(guards.length, 1, '窄守卫应默认注册，且不改宿主 profile');
    assert.equal(typeof preExecute, 'function', '等待工具执行前钩子未安装');
    assert.equal(typeof toolResult, 'function', '等待工具结果钩子未安装');

    // 作者不在线、监督已退出、没有待处理恢复：超长等待由守卫拒绝，并给出替代步骤。
    agents.delete(child.id);
    const longWait = {name: 'wait_agent', agent: root, callId: 'guard-long-1',
      arguments: {timeout_ms: 61000}, signal: new AbortController().signal};
    const denied = guards[0](longWait);
    assert.equal(denied?.info?.code, 'DIRECTOR_WAIT_UNATTENDED');
    assert.equal(denied?.info?.reason, 'NO_AUTHOR_NO_SUPERVISOR_NO_RECOVERY');
    assert.match(denied.reason, /WAIT_UNATTENDED/);
    assert.match(denied.reason, /wait_agent 只等调用方自己的新消息/);
    assert.equal(calls.filter(([name]) => name === 'watch' || name === 'claim').length, 0,
      '无人可等时只拒绝长等，不得悄悄重建监督或派工');
    // 短等始终放行；无法确认归属的会话放行；有作者在跑时放行。
    assert.equal(guards[0]({...longWait, callId: 'guard-short-1', arguments: {timeout_ms: 5000}}),
      undefined, '30 秒以内一律放行');
    assert.equal(guards[0]({...longWait, callId: 'guard-unknown-1', agent: {id: 'unrelated-session'}}),
      undefined, '无法确认是本轮负责人时放行，不做目标校验');
    agents.set(child.id, child);
    assert.equal(guards[0]({...longWait, callId: 'guard-author-1'}), undefined,
      '有明确作者在运行时只做短等建议，不拒绝');
    agents.delete(child.id);
    // 普通超时：记录预期回复方、任务、起止、最近业务变化；无人可等计入 unattended。
    const timeoutExec = {...longWait, callId: 'wait-timeout-1',
      arguments: {timeout_ms: 30000, text: 'SECRET-BODY-不得写日志', token: 'SECRET-TOKEN-不得写日志'}};
    await preExecute(timeoutExec, async () => ({}));
    toolResult(timeoutExec, {value: {timedOut: true}});
    // 用户打断：与超时分开记账，不算 unattended，也不自动解锁暂停轮次。
    const interruptExec = {...longWait, callId: 'wait-user-1', arguments: {timeout_ms: 30000}};
    await preExecute(interruptExec, async () => ({}));
    sessionEvent({id: root.id}, {type: 'turn/end', reason: {kind: 'aborted', reason: {kind: 'user'}}});
    toolResult(interruptExec, {isError: true, error: {info: {code: 'ABORTED'}, message: 'user aborted'}});
    await sleep(180);
    const state = await recoveryLog();
    const guardRecord = state.waits.find(item => item.call_id === 'guard-long-1');
    const timeoutRecord = state.waits.find(item => item.call_id === 'wait-timeout-1');
    const interruptRecord = state.waits.find(item => item.call_id === 'wait-user-1');
    assert.equal(guardRecord?.outcome, 'guard_denied');
    assert.equal(guardRecord?.end_reason, 'unattended_leader_wait');
    assert.equal(guardRecord?.guard_reason, 'NO_AUTHOR_NO_SUPERVISOR_NO_RECOVERY');
    assert.equal(guardRecord?.unattended, true);
    assert.equal(timeoutRecord?.outcome, 'timeout', '正常超时应记为 timeout');
    assert.equal(timeoutRecord?.end_reason, 'timeout');
    assert.equal(timeoutRecord?.unattended, true);
    assert.equal(Number.isFinite(timeoutRecord?.unattended_ms), true, '登记无人可等耗时');
    assert.equal(typeof timeoutRecord?.unattended_ms, 'number');
    assert.deepEqual(timeoutRecord?.expected_responder, [child.id], '记录预期回复方');
    assert.equal(timeoutRecord?.task_id, task, '记录关联任务');
    assert.ok(timeoutRecord?.started_at && timeoutRecord?.ended_at, '记录等待起止');
    assert.ok(timeoutRecord?.last_business_change_at, '记录最近业务变化时间');
    assert.equal(interruptRecord?.outcome, 'user_interrupt', '用户打断必须与超时分开');
    assert.equal(interruptRecord?.end_reason, 'user_interrupt');
    assert.equal(interruptRecord?.interrupted, true);
    assert.equal(interruptRecord?.unattended, false, '用户打断不算无人可等');
    assert.equal(state.watcher.status, 'paused', '用户打断不得自动解除暂停');
    assert.equal(calls.filter(([name]) => name === 'watch' || name === 'claim').length, 0,
      '用户打断不得自动重建监督或领取任务');

    // 回读给负责人/树根的等待引导与汇总：含预期回复方、阈值和替代步骤，不承诺任务变化会唤醒等待。
    const report = await workflow.execute({action: 'recovery', run_id: run}, execution);
    assert.equal(report.wait_summary.timeouts, 1);
    assert.equal(report.wait_summary.user_interrupts, 1);
    assert.equal(report.wait_summary.guard_denied, 1);
    assert.equal(report.wait_summary.unattended, 2, '只有守卫拒绝与超时计入无人可等');
    assert.equal(report.runs[0].wait_guidance.guard_enabled, true);
    assert.equal(report.runs[0].wait_guidance.max_safe_timeout_ms, 30000);
    assert.match(report.runs[0].wait_guidance.notes, /wait_agent 没有等待对象参数/);
    assert.match(report.runs[0].wait_guidance.notes, /任务、成员或监督变化不会唤醒等待/);
    // 日志与恢复记录只留诊断字段，不保存正文、凭证或自定义参数。
    const logText = await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => '');
    assert.equal(/SECRET-BODY|SECRET-TOKEN/.test(logText), false, '日志不得写入等待正文或凭证');
    const stateText = JSON.stringify(state);
    assert.equal(/SECRET-BODY|SECRET-TOKEN/.test(stateText), false, '恢复记录不得写入等待正文或凭证');
  } finally {
    await sleep(180);
    globalThis.fetch = originalFetch;
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['wait-guard-root']);
  }
});

test('首帧只跟踪已领取任务，收稿后才领取下一批；平台暂拒登记等待，新事件再试', async () => {
  const root = {id: 'stale-root', name: '总控', status: 'idle'};
  const child = {id: 'stale-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  await cleanupRecoveryFiles();
  const {tools} = setup({subagents: runtime, agents});
  const run = '6STALE';
  const rel1 = '7REL11';
  const rel2 = '8REL22';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  let claimAttempts = 0;
  let sequence = 10;
  const active = [{task_id: rel1, task_code: rel1, agent: child.id, name: '写第一场'}];
  const nextTask = {task_id: rel2, task_code: rel2, agent: child.id, name: '下一批稿', state: 'ready',
    claimed: false};
  // 真实恢复/观察回包不带当前任务列表；只有 director 快照才明确给出 active。
  const lifecycleFor = ({claimed = false, received = false} = {}) => ({
    next_task_claimed: {known: claimed, task_id: rel2, task_code: rel2,
      at: claimed ? '2026-12-15T01:00:01+08:00' : null, by: claimed ? 'sup-1' : null, generation: 1},
    platform_accepted: {known: true, mode: 'claim', task_id: claimed ? rel2 : rel1,
      task_code: claimed ? rel2 : rel1, at: '2026-12-15T01:00:00+08:00', by: 'sup-1', generation: 0},
    receipt_received: received ? {known: true, task_id: rel1, task_code: rel1,
      receipt_id: 'R-REL1', at: '2026-12-15T01:00:02+08:00', agent: child.id}
      : {known: false, task_id: null, task_code: null, receipt_id: null, at: null, agent: null}});
  const view = () => ({run_id: run, run_code: run, task_id: rel1, task_code: rel1, name: '写第一场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', run_status: 'running', sequence,
    receipts: [], input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    task: {task_id: rel1, task_code: rel1, agent: child.id, state: 'running', claimed: true},
    dispatch_binding: {run_id: run, run_code: run, task_id: rel1, task_code: rel1, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 2,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTask},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTask, lifecycle: lifecycleFor(),
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    // 真实旧监督中断的恢复回包：top-level claimed=true，但 active 缺失、已受理 rel1 尚未收稿。
    if (name === 'recover') return ok({...view(), claimed: true});
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T01:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      claimAttempts += 1;
      if (claimAttempts === 1) {
        return Response.json({ok: false, error: {code: 'SUPERVISOR_NOT_ESTABLISHED',
          message: '监督尚未建立，暂不能领取下一任务'}});
      }
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: rel2, task_code: rel2, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '下一批稿',
        dispatch_binding: {run_id: run, run_code: run, task_id: rel2, task_code: rel2,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 2, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: {receipt_id: 'R-STALE', task_id: rel2, content_digest: 'stale-digest'}});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(7000)};
  const recoveryLog = () => readRecoveryState(root.id);
  // 真实快照形状：首帧明确 active=[rel1] 且已受理未收；收稿帧 receipts=[rel1]；领取后 next_task claimed/running。
  const sendSnapshot = (seq = sequence, {claimed = false, received = false} = {}) => {
    const priorReceived = received || claimed;
    const receipt = {task_id: rel1, task_code: rel1, receipt_id: 'R-REL1',
      content_digest: 'rel1-digest', at: '2026-12-15T01:00:02+08:00'};
    const task = claimed ? {...nextTask, claimed: true, state: 'running'}
      : priorReceived ? {...nextTask, claimed: false, state: 'ready'}
        : {task_id: rel1, task_code: rel1, agent: child.id, state: 'running', claimed: true};
    const activeNow = claimed ? [{task_id: rel2, task_code: rel2, agent: child.id, name: '下一批稿'}]
      : priorReceived ? [] : active;
    const lifecycle = lifecycleFor({claimed, received: priorReceived});
    const nextNow = claimed ? {...nextTask, claimed: true, state: 'running'}
      : priorReceived ? nextTask : nextTask;
    const dispatch_binding = claimed || priorReceived ? undefined : {
      run_id: run, run_code: run, task_id: rel1, task_code: rel1, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 2,
      input_revision: 1, delivery_mode: 'tool', claimed: true};
    directorStreams[0].send({...view(), sequence: seq, active: activeNow,
      receipts: priorReceived ? [receipt] : [], last_receipt: priorReceived ? receipt : null,
      task, next_task: nextNow,
      ...(dispatch_binding ? {dispatch_binding} : {}),
      recovery_state: {...view().recovery_state, next_task: nextNow},
      recovery: {...view().recovery, last_receipt: priorReceived ? receipt : null,
        next_task: nextNow, lifecycle}});
  };
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1, '监督没有建立');
    // 首帧未到：recover/watch 只有 next_task ready、active 未知，且平台记录 rel1 已受理未收；
    // 只能登记待办与“等待首帧确认”，不得领 rel2，也不得显示成已领取。
    await until(async () => {
      const state = await recoveryLog();
      return Boolean(state?.watcher?.next_task_waiting) && /等待首帧确认当前已领取任务/.test(
        String(state?.watcher?.next_step ?? ''));
    }, '首帧前没有登记等待首帧的下一步');
    let state = await recoveryLog();
    assert.equal(state.watcher.next_task?.task_id, rel2);
    assert.equal(state.watcher.next_task_claimed ?? false, false, '首帧前不得把下一任务标成已领取');
    assert.ok(state.notices.some(item => item.kind === 'next_task_waiting'),
      '应记录“等待首帧确认当前已领取任务”');
    await sleep(200);
    assert.equal(claimCalls.length, 0, '首帧前不得领取下一批');

    // 首帧：旧监督已领取 rel1 且平台仍在执行，另一任务 rel2 明确 ready 未领取。
    sendSnapshot();
    await until(async () => {
      const current = await recoveryLog();
      return current?.watcher?.existing_claims?.some(item => item.task_id === rel1);
    }, '首帧后没有把已领取的 rel1 登记为只跟踪');
    await sleep(320);
    assert.equal(claimCalls.length, 0, 'rel1 已领取未收时不得提前领取 rel2');
    state = await recoveryLog();
    assert.match(String(state.watcher.next_step), /只跟踪、不重复领取或派发/);
    assert.equal(state.watcher.next_task?.task_id, rel2);
    assert.equal(state.watcher.next_task_claimed ?? false, false, '只跟踪期间不得显示成已领取');
    assert.ok(state.notices.some(item => item.kind === 'existing_claim_tracked'),
      '应记录“已领取任务只跟踪、不重复派发”');
    // 同序号重复快照：仍只跟踪，不领取。
    sendSnapshot();
    await sleep(220);
    assert.equal(claimCalls.length, 0, '同一状态内不得提前领取已领取任务的下一批');

    // rel1 正式收稿后（receipts 含 rel1、active 明确为空）：平台暂拒一次，只登记等待与下一步。
    sequence = 11;
    sendSnapshot(11, {received: true});
    await until(async () => {
      const current = await recoveryLog();
      return current?.watcher?.claim_deferred?.task_id === rel2;
    }, '收稿后没有尝试领取下一批，或平台暂拒未登记等待');
    assert.equal(claimCalls.length, 1, '收稿后只应尝试领取下一批一次');
    assert.equal(claimCalls[0].task_id, rel2, '只领取未领取的下一任务');
    assert.equal(claimCalls.some(call => call.task_id === rel1), false,
      '平台记录已领取且仍在执行的任务不得再次领取');
    state = await recoveryLog();
    assert.equal(state.watcher.claim_deferred.reason_code, 'SUPERVISOR_NOT_ESTABLISHED');
    assert.match(state.watcher.claim_deferred.next_action, /不会重复领取已领取任务/);
    assert.match(state.watcher.next_step, /平台暂不允许领取任务/);
    assert.equal(state.watcher.next_task_claimed ?? false, false, '暂拒领取不得标记为已领取');
    assert.ok(state.notices.some(item => item.kind === 'claim_deferred'), '应记录平台暂拒原因与下一步');
    // 同一业务序号重复快照：不反复重试同一领取。
    sendSnapshot(11, {received: true});
    await sleep(220);
    assert.equal(claimCalls.length, 1, '同一状态内不得重复尝试领取');
    // 新快照（业务序号推进）才重试；此时平台放行，领取一次。
    sequence = 12;
    sendSnapshot(12, {received: true});
    await until(() => claimCalls.length === 2, '新事件后没有再次尝试领取');
    assert.equal(claimCalls[1].task_id, rel2);
    assert.equal(claimCalls[1].expected_sequence, 12);
    assert.equal(claimCalls[1].supervisor_generation, 1);
    await until(async () => (await recoveryLog())?.watcher?.next_task_claimed === true,
      '领取成功后没有登记下一任务已领取');
    await sleep(150);
    // 领取成功后的同一业务序号快照（真实形状：next_task 已 claimed，lifecycle 记录已领取）再到达：
    // 不得再次领取，且已领取事实不能被冲掉。
    sendSnapshot(12, {claimed: true});
    await sleep(220);
    assert.equal(claimCalls.length, 2, '已领取的下一任务不得重复领取');
    assert.equal(claimCalls.some(call => call.task_id === rel1), false,
      '整个过程中都不得重新领取平台已在执行的 rel1');
    state = await recoveryLog();
    assert.equal(state.watcher.next_task?.task_id, rel2);
    assert.equal(state.watcher.next_task_claimed, true);
    assert.equal(state.watcher.next_task_waiting ?? null, null, '领取成功后应清掉等待首帧的临时事实');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['stale-root']);
  }
});

test('宿主重启后已领取任务作者回合中断：在原任务、原作者上自动续写，不重新领取或换人', async () => {
  const root = {id: 'resume-root', name: '总控', status: 'idle'};
  const child = {id: 'resume-author', name: '写手', status: 'inactive', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const sent = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, parts, options) => {
      sent.push({from: sender?.id ?? null, to: target, parts, options});
    }};
  await cleanupRecoveryFiles();
  const {tools, listeners} = setup({subagents: runtime, agents});
  const run = '9RECV2';
  const rel1 = '7NTR22';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const checkCalls = [];
  const submits = [];
  const receipts = [];
  const interrupted = '子 Agent 已结束，任务尚无回执（max-tokens）；失败步骤：等待原作者交稿；'
    + '待补交范围：本任务全部未交内容；进度保留在平台，收到恢复事件后继续';
  const binding = {run_id: run, run_code: run, task_id: rel1, task_code: rel1, author: child.id,
    dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
    takeover_generation: 0, input_revision: 2, delivery_mode: 'document', claimed: true,
    claimed_at: '2026-12-15T05:10:00+08:00', scope: {batch: 0, units: ['单元01', '单元02']}};
  const recoveryFields = () => ({state: 'resumed', run_resumed: true, supervisor_established: true,
    next_task_claimed: false, auto_resume_allowed: false, auto_dispatch_allowed: true,
    blocked_by: [], eligibility: {advance: {allowed: true}},
    error: interrupted, waiting: {state: 'waiting_author', reason_code: 'AWAITING_AUTHOR_DELIVERY',
      task_id: rel1, task_code: rel1}, target: {task_id: rel1, task_code: rel1, claimed: true,
      agent: child.id, dispatcher: root.id}, responsible: {dispatcher: root.id, author: child.id}});
  const view = () => ({run_id: run, run_code: run, task_id: rel1, task_code: rel1, name: '写第一批',
    stage: 'storyboard', phase: 'production', project: scope, dispatcher: root.id,
    conversation: root.id, status: 'running', run_status: 'running', sequence: 20,
    receipts: [...receipts], input_revision: 2, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_bindings: [binding],
    recovery_state: recoveryFields(), recovery: {...recoveryFields(), lifecycle: {
      next_task_claimed: {known: false}}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok({...view(), claimed: true});
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T05:10:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id, supervisor_generation: 3,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'snapshot') return ok({...view(), active: [], last_receipt: receipts.at(-1) ?? null});
    if (name === 'check') { checkCalls.push(body); return ok({valid: true}); }
    if (name === 'submit') {
      submits.push(body);
      const receipt = {task_id: rel1, task_code: rel1, receipt_id: 'R-RECOV', phase: 'production'};
      receipts.push(receipt);
      return ok(receipt);
    }
    if (name === 'claim') { claimCalls.push(body); throw new Error('恢复续写不得重新领取任务'); }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(7000)};
  const recoveryLog = () => readRecoveryState(root.id);
  const emit = data => listeners.get('session/event')?.({id: child.id}, data);
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1, '监督没有建立');
    // 首帧才带 active 与中断原因：平台记录 rel1 的作者回合因 max-tokens 结束且尚无回执，作者当前不在运行。
    directorStreams[0].send({...view(), sequence: 21,
      active: [{task_id: rel1, task_code: rel1, agent: child.id, name: '写第一批'}],
      recovery: {...view().recovery, error: interrupted}});
    await until(() => sent.length === 1, '已领取任务作者中断后没有在原任务上自动续写');
    await until(async () => (await recoveryLog())?.watcher?.waiting_host?.reason_code
      === 'RECOVERY_AUTHOR_CONTINUE', '续写后没有登记等待作者交回正文');
    await sleep(220);
    assert.equal(sent.length, 1, '同一中断事实只应续写一次');
    assert.equal(sent[0].from, root.id, '负责人不在时由树根在原任务上续写');
    assert.equal(sent[0].to, child.id, '必须发给原任务的原作者，不得换人');
    const continuation = sent[0].parts[0].text;
    assert.match(continuation, new RegExp(`任务编号:${rel1}`), '续写消息必须带原任务编号');
    assert.match(continuation, /宿主重启后上一回合中断（不是用户叫停）/);
    assert.match(continuation, /不要重新领取、不要换任务、不要另开轮次/);
    assert.match(continuation, /直接输出最终完整正文/);
    assert.equal(claimCalls.length, 0, '恢复续写不得重新领取已领取任务');
    const entries = (await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => ''))
      .split('\n').filter(Boolean).map(line => { try { return JSON.parse(line); } catch { return null; } })
      .filter(entry => entry?.run === run && entry.operation === 'recovery_continue');
    const continued = entries.find(entry => entry.step === 'recovery_continue');
    assert.ok(continued, '续写须留下可回读的恢复日志');
    assert.equal(continued.counts_as_delivery, false, '续写不是交付，不得计作已收稿');
    assert.equal(continued.send_result, 'sent');
    assert.equal(continued.continuation_count, 1);
    assert.equal(continued.dispatch_generation, 1, '必须沿用原派工代次，不产生新派工');
    assert.equal(Object.hasOwn(continued, 'body'), false, '续写日志不得包含正文');
    const state = await recoveryLog();
    assert.equal(state.watcher.waiting_host.reason_code, 'RECOVERY_AUTHOR_CONTINUE');
    assert.ok(state.notices.some(item => item.kind === 'recovery_continue'),
      '恢复记录应显示原任务续写事实');
    assert.equal(state.watcher.next_task_claimed ?? false, false, '只续写原任务，不得把下一批标成已领取');
    // 原作者在原任务上回复完整分镜正文：缺旧场次快照时交平台校验，不被本地“无法确认场次”误拦。
    const body = {首部: {剧名: '测试', 集数: 1},
      场: [{场号: '第1场', 组: [{镜: [{镜号: '1-1'}]}]}], 二_制作交接: []};
    emit({type: 'turn/start', data: {}});
    emit({type: 'user/message', data: {content: [{type: 'text', text: continuation}]}});
    emit({type: 'assistant/message', data: {message: {content: [{type: 'text', text: JSON.stringify(body)}]}}});
    emit({type: 'turn/end', data: {reason: {kind: 'completed'}}});
    await until(() => submits.length === 1, '原作者续写后的正文没有按原任务提交');
    await sleep(200);
    assert.equal(checkCalls.length, 1, '恢复续写正文应先走平台预检');
    assert.equal(submits[0].task_id, rel1, '续写后的正文仍须提交到原任务');
    assert.equal(submits[0].result?.['首部']?.剧名, '测试', '提交的是原作者本次交回的完整正文');
    assert.equal(claimCalls.length, 0, '收稿后不得重新领取原任务');
    assert.equal(receipts.length, 1, '原任务只应生成一份回执');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['resume-root']);
  }
});

test('宿主重启后旧作者会话不可投递：按原责任人重建一次并带原任务说明续写，不重新领取', async () => {
  const root = {id: 'rebuild-root', name: '总控', status: 'idle'};
  const child = {id: 'rebuild-author', name: '写手', status: 'inactive', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const body = {首部: {剧名: '重建测试', 集数: 1},
    场: [{场号: '第1场', 组: [{镜: [{镜号: '1-1'}]}]}], 二_制作交接: []};
  const sendAttempts = [];
  const activations = [];
  let observedSession = null;
  let disposed = false;
  let finishActivation;
  const activationResult = new Promise(resolve => { finishActivation = resolve; });
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target) => {
      sendAttempts.push({from: sender?.id ?? null, to: target});
      throw new Error('inactive context: 旧子会话上下文已结束，宿主拒绝投递');
    },
    startActivation: async spec => {
      activations.push(spec);
      return {result: activationResult};
    }};
  const sessionQuery = {observeSession: async agent => {
    observedSession = agent;
    return {
      events: [
        {type: 'user/message', data: {content: [{type: 'text',
          text: `<system-reminder>任务编号:${'7NREB2'} 系统提醒不算原任务说明</system-reminder>`}]}},
        {type: 'user/message', data: {content: [{type: 'text',
          text: `固定任务编号\n{"run_id":"9REBU2","task_id":"7NREB2"}\n原始派工资料：只依据原资料写第一批分镜，原始标记-REBUILD-ORIGINAL。`}]}},
        {type: 'assistant/message', data: {message: {content: [{type: 'text', text: '旧的半截分析不应带入重建'}]}}},
      ],
      [Symbol.dispose]() { disposed = true; },
    };
  }};
  await cleanupRecoveryFiles();
  const {tools, listeners} = setup({subagents: runtime, agents, sessionQuery});
  const run = '9REBU2';
  const rel1 = '7NREB2';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const checkCalls = [];
  const submits = [];
  const receipts = [];
  const failCalls = [];
  const interrupted = '子 Agent 已结束，任务尚无回执（max-tokens）；失败步骤：等待原作者交稿；'
    + '待补交范围：本任务全部未交内容；进度保留在平台，收到恢复事件后继续';
  const binding = {run_id: run, run_code: run, task_id: rel1, task_code: rel1, author: child.id,
    dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
    takeover_generation: 0, input_revision: 2, delivery_mode: 'document', claimed: true,
    claimed_at: '2026-12-15T05:50:00+08:00', scope: {batch: 0, units: ['单元01', '单元02']}};
  const settings = {provided: true, provider: 'deepseek-official', model: 'deepseek-flash',
    reasoning_effort: 'high', reasoning_state: 'level', source: 'user'};
  const recoveryFields = () => ({state: 'resumed', run_resumed: true, supervisor_established: true,
    next_task_claimed: false, auto_resume_allowed: false, auto_dispatch_allowed: true,
    blocked_by: [], eligibility: {advance: {allowed: true}},
    error: interrupted, waiting: {state: 'waiting_author', reason_code: 'AWAITING_AUTHOR_DELIVERY',
      task_id: rel1, task_code: rel1}, target: {task_id: rel1, task_code: rel1, claimed: true,
      agent: child.id, dispatcher: root.id}, responsible: {dispatcher: root.id, author: child.id}});
  const view = () => ({run_id: run, run_code: run, task_id: rel1, task_code: rel1, name: '写第一批',
    stage: 'storyboard', phase: 'production', project: scope, dispatcher: root.id,
    conversation: root.id, status: 'running', run_status: 'running', sequence: 30,
    receipts: [...receipts], input_revision: 2, check_version: 1,
    task_settings: settings,
    task_settings_effective: {...settings, basis: 'task', scope: 'run', verified: 'verified'},
    settings_verification: {verified: 'verified', blocked: []},
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_bindings: [binding],
    recovery_state: recoveryFields(), recovery: {...recoveryFields(), lifecycle: {
      next_task_claimed: {known: false}}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const payload = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok({...view(), claimed: true});
    if (name === 'watch') {
      watchCalls.push(payload);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T05:50:00+08:00',
        watch: {active: true, supervisor_id: payload.supervisor_id, supervisor_generation: 3,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'snapshot') return ok({...view(), active: [], last_receipt: receipts.at(-1) ?? null});
    if (name === 'check') { checkCalls.push(payload); return ok({valid: true}); }
    if (name === 'submit') {
      submits.push(payload);
      const receipt = {task_id: rel1, task_code: rel1, receipt_id: 'R-REBUILD', phase: 'production'};
      receipts.push(receipt);
      return ok(receipt);
    }
    if (name === 'claim') { claimCalls.push(payload); throw new Error('恢复重建不得重新领取任务'); }
    if (name === 'fail') { failCalls.push(payload); return ok({paused: true}); }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(7000)};
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1, '监督没有建立');
    directorStreams[0].send({...view(), sequence: 31,
      active: [{task_id: rel1, task_code: rel1, agent: child.id, name: '写第一批'}],
      recovery: {...view().recovery, error: interrupted}});
    await until(() => activations.length === 1, '旧作者会话不可投递后没有按原责任人重建');
    await until(async () => (await recoveryLog())?.watcher?.waiting_host?.reason_code
      === 'RECOVERY_AUTHOR_REBUILT', '重建续写后没有登记等待作者交回正文');
    const state = await recoveryLog();
    assert.equal(state.watcher.waiting_host.reason_code, 'RECOVERY_AUTHOR_REBUILT');
    assert.equal(state.watcher.next_task_claimed ?? false, false, '只续写原任务，不得把下一批标成已领取');
    finishActivation({stopReason: 'completed',
      output: [{type: 'text', text: JSON.stringify(body)}]});
    await until(() => submits.length === 1, '重建后续写的正文没有按原任务提交');
    await sleep(220);
    assert.equal(sendAttempts.length, 1, '应先尝试原会话，失败后只重建一次');
    assert.equal(sendAttempts[0].from, root.id);
    assert.equal(sendAttempts[0].to, child.id);
    assert.equal(observedSession, child.id, '重建前必须读取原作者旧会话里的原任务说明');
    assert.equal(disposed, true, '读取完旧会话后应释放只读副本');
    assert.equal(activations.length, 1, '只允许按原责任人重建一次，不反复重建');
    const rebuilt = activations[0];
    assert.equal(rebuilt.parent.id, root.id, '重建由当前在线的树根发起');
    assert.equal(rebuilt.childId, child.id, '重建沿用平台登记的原责任人编号，不换人');
    assert.equal(rebuilt.replaces, child.id, '替代关系指向原作者会话');
    assert.equal(rebuilt.delivery, 'caller');
    assert.deepEqual(rebuilt.agentOptions, {provider: 'deepseek-official', model: 'deepseek-flash',
      reasoningEffort: 'high'}, '重建沿用平台原任务执行设置，不退回默认模型或默认思考强度');
    const rebuildPrompt = rebuilt.prompt[0].text;
    assert.match(rebuildPrompt, /原始标记-REBUILD-ORIGINAL/, '重建必须带旧会话里的原任务说明');
    assert.match(rebuildPrompt, new RegExp(`任务编号:${rel1}`));
    assert.match(rebuildPrompt, /宿主重启后的续写说明/);
    assert.match(rebuildPrompt, /不要重新领取、不要换任务、不要另开轮次/);
    assert.equal(rebuildPrompt.includes('<system-reminder>'), false, '系统提醒不得当作原任务说明带入重建');
    assert.equal(rebuildPrompt.includes('旧的半截分析不应带入重建'), false, '旧回合半截分析不得带入重建');
    assert.match(rebuildPrompt, /平台当前记录的执行设置：服务商 deepseek-official、模型 deepseek-flash、思考强度 等级 high/);
    assert.equal(claimCalls.length, 0, '恢复重建不得重新领取已领取任务');
    const entries = (await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => ''))
      .split('\n').filter(Boolean).map(line => { try { return JSON.parse(line); } catch { return null; } })
      .filter(entry => entry?.run === run && entry.operation === 'recovery_continue');
    const rebuiltLog = entries.find(entry => entry.step === 'recovery_continue');
    assert.ok(rebuiltLog, '重建续写须留下可回读的恢复日志');
    assert.equal(rebuiltLog.send_result, 'rebuilt');
    assert.equal(rebuiltLog.counts_as_delivery, false, '重建续写不是交付，不得计作已收稿');
    assert.equal(rebuiltLog.continuation_count, 1);
    assert.equal(rebuiltLog.rebuilt, true);
    assert.equal(rebuiltLog.replaced, child.id);
    assert.equal(rebuiltLog.dispatch_generation, 1, '必须沿用原派工代次，不产生新派工');
    assert.equal(Object.hasOwn(rebuiltLog, 'body'), false, '续写日志不得包含正文');
    assert.equal(checkCalls.length, 1, '重建后续写的正文应先走平台预检');
    assert.equal(submits[0].task_id, rel1, '重建后的正文仍须提交到原任务');
    assert.equal(submits[0].result?.['首部']?.剧名, '重建测试', '提交的是重建后作者交回的完整正文');
    assert.equal(receipts.length, 1, '原任务只应生成一份回执');
    assert.equal(failCalls.length, 0, '一次重建成功不得把原任务判失败');
    assert.equal(claimCalls.length, 0, '收稿后不得重新领取原任务');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['rebuild-root']);
  }
});

test('监督重建时原作者已交回完整回答：直接取回收稿，不重复续写或重建', async () => {
  const root = {id: 'collect-root', name: '总控', status: 'idle'};
  const child = {id: 'collect-author', name: '写手', status: 'inactive', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const body = {首部: {剧名: '取回测试', 集数: 1},
    场: [{场号: '第1场', 组: [{镜: [{镜号: '1-1'}]}]}], 二_制作交接: []};
  const sendAttempts = [];
  const activations = [];
  let observed = false;
  let disposed = false;
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target) => {
      sendAttempts.push({from: sender?.id ?? null, to: target});
      throw new Error('监督重建时已有完成回答，不应再发续写');
    },
    startActivation: async spec => {
      activations.push(spec);
      throw new Error('监督重建时已有完成回答，不应重建作者');
    }};
  const sessionQuery = {observeSession: async agent => {
    observed = true;
    assert.equal(agent, child.id);
    return {
      events: [
        {type: 'user/message', data: {content: [{type: 'text',
          text: `固定任务编号\n{"run_id":"9CR333","task_id":"7NCR33"}\n原始派工资料：写第一批分镜。`}]}},
        {type: 'assistant/message', data: {message: {content: [{type: 'text', text: JSON.stringify(body)}]}}},
        {type: 'turn/end', data: {reason: {kind: 'completed'}}},
      ],
      [Symbol.dispose]() { disposed = true; },
    };
  }};
  await cleanupRecoveryFiles();
  const {tools} = setup({subagents: runtime, agents, sessionQuery});
  const run = '9CR333';
  const rel1 = '7NCR33';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const submits = [];
  const failCalls = [];
  const receipts = [];
  const binding = {run_id: run, run_code: run, task_id: rel1, task_code: rel1, author: child.id,
    dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 1,
    takeover_generation: 0, input_revision: 2, delivery_mode: 'document', claimed: true,
    claimed_at: '2026-12-15T06:10:00+08:00', scope: {batch: 0, units: ['单元01', '单元02']}};
  const recoveryFields = () => ({state: 'resumed', run_resumed: true, supervisor_established: true,
    next_task_claimed: false, auto_resume_allowed: false, auto_dispatch_allowed: true,
    blocked_by: [], eligibility: {advance: {allowed: true}},
    error: '子 Agent 已结束，任务尚无回执（max-tokens）；失败步骤：等待原作者交稿；待补交范围：本任务全部未交内容；进度保留在平台，收到恢复事件后继续',
    waiting: {state: 'waiting_author', reason_code: 'AWAITING_AUTHOR_DELIVERY', task_id: rel1,
      task_code: rel1}, target: {task_id: rel1, task_code: rel1, claimed: true,
      agent: child.id, dispatcher: root.id}, responsible: {dispatcher: root.id, author: child.id}});
  const view = () => ({run_id: run, run_code: run, task_id: rel1, task_code: rel1, name: '写第一批',
    stage: 'storyboard', phase: 'production', project: scope, dispatcher: root.id,
    conversation: root.id, status: 'running', run_status: 'running', sequence: 30,
    receipts: [...receipts], input_revision: 2, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_bindings: [binding],
    recovery_state: recoveryFields(), recovery: {...recoveryFields(), lifecycle: {
      next_task_claimed: {known: false}}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const payload = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok({...view(), claimed: true});
    if (name === 'watch') {
      watchCalls.push(payload);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T06:10:00+08:00',
        watch: {active: true, supervisor_id: payload.supervisor_id, supervisor_generation: 3,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'snapshot') return ok({...view(), active: [], last_receipt: receipts.at(-1) ?? null});
    if (name === 'check') return ok({valid: true});
    if (name === 'submit') {
      submits.push(payload);
      const receipt = {task_id: rel1, task_code: rel1, receipt_id: 'R-COLLECT', phase: 'production'};
      receipts.push(receipt);
      return ok(receipt);
    }
    if (name === 'claim') { claimCalls.push(payload); throw new Error('取回已完成回答不得重新领取'); }
    if (name === 'fail') { failCalls.push(payload); return ok({paused: true}); }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(7000)};
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1, '监督没有建立');
    directorStreams[0].send({...view(), sequence: 31,
      active: [{task_id: rel1, task_code: rel1, agent: child.id, name: '写第一批'}],
      recovery: {...view().recovery, error: recoveryFields().error}});
    await until(() => submits.length === 1, '已结束的作者回答没有被取回并按原任务提交');
    await sleep(220);
    assert.equal(observed, true, '监督重建时必须回读原作者会话');
    assert.equal(disposed, true, '读取完作者会话后应释放只读副本');
    assert.equal(sendAttempts.length, 0, '已有完成回答时不得再发续写让作者重写');
    assert.equal(activations.length, 0, '已有完成回答时不得重建作者会话');
    assert.equal(claimCalls.length, 0, '取回已完成回答不得重新领取任务');
    assert.equal(failCalls.length, 0, '取回成功不得把原任务判失败');
    assert.equal(submits[0].task_id, rel1, '必须提交到原任务');
    assert.equal(submits[0].result?.['首部']?.剧名, '取回测试', '提交的是作者已完成回答的完整正文');
    assert.equal(receipts.length, 1, '原任务只应生成一份回执');
    const entries = (await readFile(join(spool, 'drama-pipeline-收件日志.jsonl'), 'utf8').catch(() => ''))
      .split('\n').filter(Boolean).map(line => { try { return JSON.parse(line); } catch { return null; } })
      .filter(entry => entry?.run === run && entry.operation === 'recovery_continue');
    const collected = entries.find(entry => entry.step === 'recovery_collect');
    assert.ok(collected, '取回已完成回答须留下可回读的恢复日志');
    assert.equal(collected.reason_code, 'FINISHED_REPLY_COLLECTED');
    assert.equal(collected.counts_as_delivery, true);
    assert.equal(Object.hasOwn(collected, 'body'), false, '取回日志不得包含正文');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await readRecoveryState(root.id))?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['collect-root']);
  }
});

test('启动时负责人与树根都不在：登记等待宿主并保留待办；上线事件后自动恢复监督并领取，不硬失败', async () => {
  const root = {id: 'boot-gap-root', name: '总控', status: 'idle'};
  const child = {id: 'boot-gap-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, parts) => { sends.push([sender?.id, target, parts]); }};
  const run = '9BOOTG';
  const rel1 = 'ABOOT1';
  const rel2 = 'BBOOT2';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const recoverCalls = [];
  const sequence = 10;
  const nextTask = {task_id: rel2, task_code: rel2, agent: child.id, name: '第二场', state: 'ready',
    claimed: false};
  const view = () => ({run_id: run, run_code: run, task_id: rel1, task_code: rel1, name: '第一场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence, active: [],
    receipts: [], input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: rel1, task_code: rel1, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 3,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTask},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTask,
      lifecycle: {next_task_claimed: {known: false, task_id: rel2, task_code: rel2}},
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') { recoverCalls.push(body); return ok(view()); }
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T02:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: rel2, task_code: rel2, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '第二场',
        dispatch_binding: {run_id: run, run_code: run, task_id: rel2, task_code: rel2,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 3, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  await cleanupRecoveryFiles();
  // 预置上一进程落盘记录，但负责人和树根都尚未上线。
  await writeFile(join(spool, `drama-pipeline-recovery-${root.id}.json`), JSON.stringify({
    conversation: root.id, updated_at: new Date().toISOString(), cursor: 'c0',
    watchers: [{run_id: run, run_code: run, conversation: root.id, dispatcher: root.id,
      root_session: root.id, created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      source: 'event', status: 'running', active: true, supervisor_state: 'exited',
      recovery_state: view().recovery_state, recovery: view().recovery,
      auto_resume_allowed: false, blocked_by: [],
      responsible: {dispatcher: root.id, author: child.id},
      next_step: '等待宿主恢复后继续领取下一任务'}], notices: [],
  }), 'utf8');
  const host = hostJobs();
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service});
  const workflow = tools.get('woai_run_director_workflow');
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    await until(async () => (await recoveryLog())?.watcher?.waiting_host?.reason_code === 'HOST_SESSION_NOT_READY',
      '启动时负责人不在线却没有登记等待宿主', 4000);
    let state = await recoveryLog();
    assert.equal(state.watcher.status, 'running', '等待宿主时不得把运行中轮次降级或失败');
    assert.match(state.watcher.waiting_host.next_action, /宿主事件.*不轮询|宿主下一次可用事件/);
    assert.equal(state.watcher.responsible?.dispatcher, root.id, '等待期间保留责任人');
    assert.ok(state.watcher.next_step, '等待期间保留下一步说明');
    assert.equal(watchCalls.length, 0, '没有可执行上下文时不得登记监督');
    assert.equal(claimCalls.length, 0, '没有可执行上下文时不得领取任务');

    // 负责人与树根上线：新的宿主事件应自动续接，不需要用户再次点恢复。
    agents.set(root.id, root);
    listeners.get('agent/created')?.({agent: root});
    await until(() => recoverCalls.length >= 1 && watchCalls.length === 1 && directorStreams.length === 1,
      '负责人上线后没有自动恢复监督');
    assert.ok(recoverCalls.some(body => body.conversation === root.id), '恢复应针对负责人所在对话');
    assert.equal(watchCalls[0].dispatcher, root.id);
    assert.equal(watchCalls[0].conversation, root.id);
    directorStreams[0].send({...view(), sequence, active: [],
      recovery_state: {...view().recovery_state, supervisor_established: true},
      recovery: {...view().recovery, supervisor_established: true}});
    await until(() => claimCalls.length === 1, '恢复后没有领取下一任务');
    await until(async () => (await recoveryLog())?.watcher?.next_task_claimed === true,
      '恢复后没有登记下一任务已领取');
    await until(() => sends.length === 1, '领取后没有把任务派给作者', 4000);
    await sleep(120);
    assert.equal(sends.length, 1, '领取后只派工一次');
    state = await recoveryLog();
    assert.equal(claimCalls[0].task_id, rel2);
    assert.equal(state.watcher.waiting_host ?? null, null, '恢复受理后应清掉等待宿主记录');
    assert.equal(state.watcher.supervisor_state, 'established');
    assert.equal(state.watcher.supervisor_generation, 1);
    assert.equal(sends.length, 1, '领取后应由负责人在线派工一次');
    assert.equal(sends[0][0], root.id, '负责人本人在线时由负责人本人发送');
    assert.equal(sends[0][1], child.id, '派工对象是作者');
    assert.match(JSON.stringify(sends[0][2]), /第二场|BBOOT2|写/, '派工消息应带任务信息');
    assert.equal(watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery
      && !call.author_started).length, 1, '同一轮次只建立一个监督；派工/作者事实复用原监督上报');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['boot-gap-root']);
  }
});

test('负责人正常结束后监督继续：树根先唤醒负责人，超时后由树根直接联系作者兜底；平台调度身份不变、只领取一次', async () => {
  const root = {id: 'handoff-root', name: '总控', status: 'idle'};
  const leader = {id: 'handoff-leader', name: '调度会话', status: 'idle', whenIdle: async () => {}};
  const child = {id: 'handoff-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [leader.id, leader], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: () => root, resolveMaxDepth: () => 2,
    listDescendants: async () => [leader, child],
    sendMessage: async (sender, target, parts) => { sends.push({sender: sender?.id ?? null, target, parts}); }};
  await cleanupRecoveryFiles();
  const host = hostJobs();
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service},
    {dispatcherWakeWaitMs: 1000});
  const run = 'HNDOFF';
  const task = 'HNDT1';
  const nextTask = 'HNDT2';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  // 派工投递/作者开始事实复用 watch 上报，不新起监督；监督登记只数没有事实上报的 watch。
  const watchRegistrations = () => watchCalls.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  const claimCalls = [];
  let sequence = 10;
  let pending = false;
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '下一批稿', state: 'ready', claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '当前场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: leader.id,
    conversation: root.id, status: 'running', sequence, active: [],
    receipts: [], input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: leader.id, conversation: root.id, writer_generation: 1, dispatch_generation: 4,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: pending ? nextTaskView() : null},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: pending ? nextTaskView() : null,
      lifecycle: {next_task_claimed: {known: false, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: leader.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T03:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '下一批稿',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: leader.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 4, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(9000)};
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1, '监督没有建立');
    directorStreams[0].send({...view(), sequence: 10, active: []});
    await sleep(120);
    assert.equal(watchCalls[0].dispatcher, leader.id, '平台调度身份是负责人');
    // 负责人正常结束（宿主释放）：监督本身必须继续运行，不能被一起带走。
    agents.delete(leader.id);
    listeners.get('agent/disposed')?.({agent: leader});
    await sleep(280);
    let state = await recoveryLog();
    assert.equal(watchCalls.length, 1, '负责人释放后不得重建第二条监督');
    assert.equal(state.watcher.supervisor_state, 'established', '负责人结束后后台监督应继续存在');
    assert.equal(state.watcher.supervisor_exit?.reason ?? null, null, '负责人结束不等于监督退出');
    // 新快照出现待领取任务：负责人离线，树根先唤醒负责人，不直接派工。
    pending = true;
    sequence = 11;
    directorStreams[0].send({...view(), sequence: 11, active: []});
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.dispatcher_wake?.status === 'sent'
        && latest?.watcher?.dispatcher_wake?.mode === 'root_wake_dispatcher';
    }, '负责人离线时没有由树根唤醒负责人');
    await until(() => sends.length === 1, '没有发出唤醒负责人的消息');
    assert.equal(sends[0].sender, root.id);
    assert.equal(sends[0].target, leader.id);
    assert.equal(claimCalls.length, 0, '负责人尚未回来时不得抢跑领取');
    // 等待超时：树根直接联系作者兜底；平台调度身份仍为负责人，只领取一次。
    await until(() => claimCalls.length === 1 && sends.length === 2, '等待超时后没有由树根兜底派工', 5000);
    assert.equal(claimCalls[0].dispatcher, leader.id, '树根兜底不得改变平台调度身份');
    assert.equal(claimCalls[0].conversation, root.id);
    assert.equal(claimCalls[0].expected_sequence, 11);
    assert.equal(claimCalls[0].supervisor_generation, 1);
    assert.equal(sends[1].sender, root.id, '兜底消息由树根发出');
    assert.equal(sends[1].target, child.id, '兜底消息发给作者');
    const fallbackText = JSON.stringify(sends[1].parts);
    assert.match(fallbackText, new RegExp(`当前由树根 ${root.id} 代发本任务`));
    assert.match(fallbackText, new RegExp(`平台调度身份仍是 ${leader.id}`));
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.next_task_claimed === true;
    }, '兜底领取后没有登记下一任务已领取');
    await sleep(250);
    state = await recoveryLog();
    assert.equal(claimCalls.length, 1, '兜底后不得重复领取');
    assert.equal(watchRegistrations().length, 1, '兜底后不得另起监督；派工事实只复用原监督上报');
    assert.equal(state.watcher.dispatcher, leader.id, '看板上的调度责任人仍是负责人');
    assert.equal(state.watcher.dispatcher_wake?.status, 'fallback');
    assert.equal(state.watcher.dispatcher_wake?.mode, 'root_direct_fallback');
    assert.ok(state.watcher.dispatcher_wake?.fallback_at, '记录何时从唤醒等待转为树根兜底');
    assert.equal(state.watcher.waiting_host ?? null, null, '兜底领取成功后等待记录应清除');
    assert.equal(state.watcher.supervisor_state, 'established');
    assert.ok(state.notices.some(item => item.kind === 'dispatcher_fallback'), '应记录兜底原因');
    assert.ok(state.notices.some(item => item.kind === 'next_task_claimed'));
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['handoff-root']);
  }
});

test('派工投递与作者开始：送达不等于开工，作者回合并补；平台未上报/纠正不覆盖本地已确认事实', async () => {
  const root = {id: 'delivery-root', name: '总控', status: 'idle'};
  const child = {id: 'delivery-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, parts) => { sends.push({sender: sender?.id ?? null, target, parts}); }};
  await cleanupRecoveryFiles();
  const host = hostJobs();
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service});
  const run = 'DLVRY2';
  const task = 'DLVT22';
  const nextTask = 'DLVT23';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  let sequence = 10;
  let recoverDelivery = null;
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '下一批稿', state: 'ready', claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '投递场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 3,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView()},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView(),
      lifecycle: {next_task_claimed: {known: false, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: root.id, author: child.id}}});
  const registrationCalls = () => watchCalls.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') {
      return ok({...view(), ...(recoverDelivery ? {dispatch_delivery: recoverDelivery} : {})});
    }
    if (name === 'watch') {
      watchCalls.push(body);
      // 模拟最终契约：回包顶层 dispatch_delivery 永远是对象；本次未上报时 recorded=false。
      const echo = body.dispatch_delivery ? {...body.dispatch_delivery, recorded: true,
        known: body.dispatch_delivery.state !== 'unknown',
        ...(body.dispatch_delivery.state === 'unknown' ? {state_label: '派工投递结果未知'} : {})} : null;
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T06:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: registrationCalls().length, state: 'established'},
        ...(echo ? {dispatch_delivery: echo} : {}),
        ...(body.author_started ? {author_started: true,
          author_started_at: body.author_started_at, author_started_source: 'plugin_report',
          author_session: body.author_session, ...(body.turn_id ? {turn_id: body.turn_id} : {})} : {})});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '下一批稿',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 4, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const recoveryLog = () => readRecoveryState(root.id);
  const emitSession = data => listeners.get('session/event')?.({id: child.id}, data);
  try {
    void workflow.execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(3000)}).catch(() => null);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1,
      '恢复后没有登记监督并打开事件流', 4000);
    const registration = watchCalls[0];
    directorStreams[0].send({...view(), sequence, active: []});
    await until(async () => {
      const state = await recoveryLog();
      return sends.length === 1 && state?.watcher?.next_task_claimed === true
        && state?.watcher?.dispatch_delivery?.state === 'delivered';
    }, '派工消息已发出，但未记录已送达', 5000);
    await sleep(120);

    // 1) 未发出 → 已发出 → 已送达，三步都以同一监督身份上报；已领取不等于已发出，已送达不等于已开工。
    const deliveryCalls = watchCalls.filter(call => call.dispatch_delivery);
    assert.deepEqual(deliveryCalls.map(call => call.dispatch_delivery.state).slice(0, 3),
      ['not_sent', 'sent', 'delivered']);
    assert.deepEqual(deliveryCalls.slice(0, 3).map(call => call.dispatch_delivery.state_label),
      ['派工尚未发出', '派工已发出，尚未确认送达', '派工已送达']);
    for (const call of deliveryCalls) {
      const delivery = call.dispatch_delivery;
      assert.equal(delivery.task_id, nextTask);
      assert.equal(delivery.task_code, nextTask);
      assert.equal(delivery.author_session, child.id, '投递事实带实际作者会话');
      assert.equal(delivery.dispatch_generation, 4, '投递事实带本次派工代次');
      assert.equal(call.supervisor_id, registration.supervisor_id, '投递上报复用同一监督身份');
      assert.equal(call.supervisor_generation, 1, '投递上报不新建监督代次');
      assert.ok(Number.isInteger(delivery.at) && delivery.at > 1700000000, '投递时间用 epoch 秒');
      assert.ok(!('author_started' in call) || call.author_started === undefined,
        '投递上报不混入作者已开始');
    }
    let state = await recoveryLog();
    assert.equal(state.watcher.dispatch_delivery.state, 'delivered');
    assert.equal(state.watcher.dispatch_delivery.state_label, '派工已送达');
    assert.equal(state.watcher.dispatch_delivery.recorded, true, '采用平台回包记录');
    assert.equal(state.watcher.author_started_at ?? null, null, '已送达不等于作者已开始');
    assert.equal(state.watcher.author_started_source ?? null, null);
    assert.equal(registrationCalls().length, 1, '派工与作者事实复用原监督，不另建第二条');
    assert.equal(claimCalls.length, 1);

    // 2) 作者回合开始：才登记开始事实并上报，已送达时不再重复改投递状态。
    emitSession({type: 'turn/start', data: {turn_id: 'delivery-turn-1'}});
    await until(() => watchCalls.some(call => call.author_started === true), '作者回合开始后没有上报', 4000);
    await until(async () => (await recoveryLog())?.watcher?.author_started_at, '作者开始事实没有落盘', 3000);
    await sleep(80);
    const startedCall = watchCalls.find(call => call.author_started === true);
    assert.equal(startedCall.author_started, true);
    assert.equal(startedCall.author_session, child.id);
    assert.equal(startedCall.turn_id, 'delivery-turn-1');
    assert.ok(Number.isInteger(startedCall.author_started_at) && startedCall.author_started_at > 1700000000,
      '作者开始时间用 epoch 秒');
    assert.equal(startedCall.supervisor_generation, 1);
    assert.equal(startedCall.supervisor_id, registration.supervisor_id);
    assert.equal(startedCall.dispatch_delivery, undefined, '已送达后只上报作者开始，不改写投递状态');
    state = await recoveryLog();
    assert.ok(Number.isFinite(Date.parse(state.watcher.author_started_at)));
    assert.equal(state.watcher.author_started_source, 'host_turn');
    assert.equal(state.watcher.author_started_session, child.id);
    assert.equal(state.watcher.author_started_evidence?.turn_id, 'delivery-turn-1');
    assert.equal(state.watcher.dispatch_delivery.state, 'delivered');
    assert.equal(registrationCalls().length, 1);
    assert.equal(sends.length, 1, '作者已开始后不得重复派工');

    // 3) 平台未上报（recorded=false）时不得把本地已确认送达改回未知。
    recoverDelivery = {recorded: false, known: false, state: 'unknown',
      state_label: '派工投递情况尚未上报', at: 0, source: 'platform'};
    await workflow.execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(3000)});
    await sleep(100);
    state = await recoveryLog();
    assert.equal(state.watcher.dispatch_delivery.state, 'delivered',
      '平台未记录派工投递时应保留本地已确认送达，不能覆盖成未知');
    assert.equal(state.watcher.author_started_at ? true : false, true);

    // 4) 平台明确纠正 author_started=false：清除旧开始时间、来源与会话；投递事实保留。
    directorStreams[0].send({...view(), sequence: 12, active: [],
      author_started: false, author_started_at: null});
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.author_started_at === null && latest?.watcher?.author_started_cleared_at;
    }, '平台纠正作者未开始后没有清除旧开始事实', 4000);
    state = await recoveryLog();
    assert.equal(state.watcher.author_started_at, null);
    assert.equal(state.watcher.author_started_source ?? null, null);
    assert.equal(state.watcher.author_started_session ?? null, null);
    assert.ok(state.watcher.author_started_cleared_at, '记录清除时间，便于核对纠正');
    assert.equal(state.watcher.dispatch_delivery.state, 'delivered', '作者未开始不等于派工未送达');
    assert.equal(await host.calls.kill.length, 0, '未手动停止监督作业');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['delivery-root']);
  }
});

test('派工投递未知：不判失败、不重复领取，登记等待；作者回合到达后回补送达并清除等待、不重复派工', async () => {
  const root = {id: 'unknown-root', name: '总控', status: 'idle'};
  const child = {id: 'unknown-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  let sendAttempts = 0;
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async () => { sendAttempts += 1; throw new Error('transport lost after host accepted'); }};
  await cleanupRecoveryFiles();
  const host = hostJobs();
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service});
  const run = 'DLVRY3';
  const task = 'DLVT24';
  const nextTask = 'DLVT25';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  let sequence = 10;
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '未知投递稿', state: 'ready', claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '投递场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 5,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView()},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView(),
      lifecycle: {next_task_claimed: {known: false, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: root.id, author: child.id}}});
  const registrationCalls = () => watchCalls.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      const echo = body.dispatch_delivery ? {...body.dispatch_delivery,
        recorded: true, known: body.dispatch_delivery.state !== 'unknown'} : null;
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T06:30:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: registrationCalls().length, state: 'established'},
        ...(echo ? {dispatch_delivery: echo} : {}),
        ...(body.author_started ? {author_started: true,
          author_started_at: body.author_started_at, author_started_source: 'plugin_report',
          author_session: body.author_session} : {})});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '未知投递稿',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 5, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const recoveryLog = () => readRecoveryState(root.id);
  const emitSession = data => listeners.get('session/event')?.({id: child.id}, data);
  try {
    void workflow.execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(3000)}).catch(() => null);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1,
      '恢复后没有登记监督并打开事件流', 4000);
    const registration = watchCalls[0];
    directorStreams[0].send({...view(), sequence, active: []});
    await until(async () => {
      const state = await recoveryLog();
      return state?.watcher?.dispatch_delivery?.state === 'unknown'
        && state?.watcher?.waiting_host?.reason_code === 'DISPATCH_DELIVERY_UNKNOWN';
    }, '投递异常后没有登记结果未知与等待', 5000);
    await sleep(200);
    let state = await recoveryLog();
    const deliveryCalls = watchCalls.filter(call => call.dispatch_delivery);
    assert.deepEqual(deliveryCalls.map(call => call.dispatch_delivery.state).slice(0, 3),
      ['not_sent', 'sent', 'unknown'], '先记已领取未发出，再记已发出与结果未知，不冒充失败或送达');
    const unknownCall = deliveryCalls.find(call => call.dispatch_delivery.state === 'unknown');
    assert.equal(unknownCall.dispatch_delivery.state_label, '派工投递结果未知');
    assert.equal(unknownCall.dispatch_delivery.error, 'transport lost after host accepted');
    assert.equal(unknownCall.dispatch_delivery.author_session, child.id);
    assert.equal(unknownCall.dispatch_delivery.dispatch_generation, 5);
    assert.equal(unknownCall.supervisor_id, registration.supervisor_id);
    assert.equal(state.watcher.dispatch_delivery.state, 'unknown');
    assert.equal(state.watcher.dispatch_delivery.known, false, '平台确认“结果未上报/未知”，不伪装成已知');
    assert.equal(state.watcher.waiting_host.reason_code, 'DISPATCH_DELIVERY_UNKNOWN');
    assert.match(state.watcher.waiting_host.reason, /不重复领取、不判失败/);
    assert.match(state.watcher.waiting_host.next_action, /收到作者回合\/回执即按事实更新/);
    assert.match(state.watcher.next_step, /派工投递结果未知/);
    assert.ok(state.notices.some(item => item.kind === 'dispatch_delivery_unknown'
      && item.result === 'unknown'), '应留痕投递结果未知');
    assert.ok(!state.notices.some(item => ['dispatch_failed', 'job_failed'].includes(item.kind)),
      '投递结果未知不得判失败');
    assert.equal(state.watcher.supervisor_state, 'established');
    assert.equal(sendAttempts, 1, '结果未知时只尝试一次，不立即重发');
    assert.equal(claimCalls.length, 1, '结果未知时不得重复领取');
    assert.equal(registrationCalls().length, 1);

    // 作者回合到达：回补“已送达”并登记作者已开始，清除“结果未知”等待；不再派工。
    emitSession({type: 'turn/start', data: {turn_id: 'unknown-turn-1'}});
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.dispatch_delivery?.state === 'delivered'
        && latest?.watcher?.author_started_at && latest?.watcher?.waiting_host === null;
    }, '作者回合到达后没有回补送达、登记开始并清除等待', 4000);
    await sleep(150);
    state = await recoveryLog();
    const startedCall = watchCalls.find(call => call.author_started === true);
    assert.equal(startedCall.dispatch_delivery?.state, 'delivered', '作者回合回补投递为已送达');
    assert.equal(startedCall.author_started, true);
    assert.equal(startedCall.author_started_at > 1700000000, true);
    assert.equal(startedCall.author_session, child.id);
    assert.equal(state.watcher.dispatch_delivery.state, 'delivered');
    assert.equal(state.watcher.author_started_source, 'host_turn');
    assert.equal(state.watcher.waiting_host, null, '投递结果已由作者回合确认，等待应清除');
    assert.match(state.watcher.next_step, /作者回合或平台事实确认/);
    assert.equal(state.watcher.dispatch_delivery_history.slice(-2).map(item => item.state).join(','),
      'unknown,delivered', '投递历史保留未知与回补送达的先后事实');
    assert.equal(sendAttempts, 1, '确认作者已开始后不得重复派工');
    assert.equal(claimCalls.length, 1, '确认作者已开始后不得重复领取');
    assert.equal(registrationCalls().length, 1);
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['unknown-root']);
  }
});

test('负责人已结束且下一批已领取未送达：恢复时先唤醒负责人，再按同一任务重派，不由树根越级代发', async () => {
  const root = {id: 'redlv-root', name: '总控', status: 'idle'};
  const lead = {id: 'redlv-lead', name: '分集负责人', status: 'inactive'};
  let childIdleWaited = false;
  const child = {id: 'redlv-author', name: '写手', status: 'inactive',
    whenIdle: async () => { childIdleWaited = true; }};
  const agents = new Map([[root.id, root], [lead.id, lead], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => root, resolveMaxDepth: () => 3,
    listDescendants: async id => (id === root.id ? [lead, child] : id === lead.id ? [child] : []),
    sendMessage: async (sender, target, parts) => {
      const from = sender?.id ?? null;
      if (target === lead.id && from === root.id) {
        sends.push({from, to: target, parts});
        return;
      }
      if (target === child.id && from === root.id) {
        throw new Error('subagent tree access requires the exact live caller');
      }
      if (target === child.id && from === lead.id) {
        if (lead.status === 'inactive') throw new Error('subagent tree access requires the exact live caller');
        sends.push({from, to: target, parts});
        return;
      }
      throw new Error(`unexpected send ${from} -> ${target}`);
    }};
  await cleanupRecoveryFiles();
  const host = hostJobs();
  const run = 'RDVY44';
  const task = 'RDV424';
  const nextTask = 'RDV425';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  const recoverCalls = [];
  let sequence = 10;
  const dispatchUnknown = () => ({task_id: nextTask, task_code: nextTask, state: 'unknown',
    state_label: '派工投递结果未知', at: 1797316493, step: '投递任务说明',
    error: 'subagent tree access requires the exact live caller', source: 'plugin',
    author_session: child.id, supervisor_generation: 26, dispatch_generation: 1});
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '待重派稿', state: 'running', claimed: true});
  const waiting = () => ({state: 'waiting_author', reason_code: 'AWAITING_AUTHOR_DELIVERY',
    task_id: nextTask, task_code: nextTask, dispatch_delivery: dispatchUnknown()});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '已领未送达场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: lead.id,
    conversation: lead.id, status: 'running', sequence, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: lead.id, conversation: lead.id, writer_generation: 1, dispatch_generation: 1,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    waiting: waiting(),
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView(), next_task_claimed: true},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView(), next_task_claimed: true, waiting: waiting(),
      lifecycle: {next_task_claimed: {known: true, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: lead.id, author: child.id}}});
  const registrationCalls = () => watchCalls.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') { recoverCalls.push(body); return ok(view()); }
    if (name === 'watch') {
      watchCalls.push(body);
      const echo = body.dispatch_delivery ? {...body.dispatch_delivery,
        recorded: true, known: body.dispatch_delivery.state !== 'unknown'} : null;
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T06:40:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: registrationCalls().length, state: 'established'},
        ...(echo ? {dispatch_delivery: echo} : {}),
        ...(body.author_started ? {author_started: true,
          author_started_at: body.author_started_at, author_started_source: 'plugin_report',
          author_session: body.author_session} : {})});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '待重派稿',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: lead.id, conversation: lead.id, writer_generation: 1,
          dispatch_generation: 2, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  await writeFile(join(spool, `drama-pipeline-recovery-${lead.id}.json`), JSON.stringify({
    conversation: lead.id, updated_at: new Date().toISOString(), cursor: 'c0',
    watchers: [{run_id: run, run_code: run, conversation: lead.id, dispatcher: lead.id,
      root_session: root.id, created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
      source: 'event', status: 'running', active: true, supervisor_state: 'exited',
      next_task: nextTaskView(), next_task_claimed: true,
      // 真实运行中旧监督在宿主重启前已转成树根兜底的记录：没有本代次标记时不得沿用，
      // 新监督必须重新唤醒负责人，而不是继续越过负责人向作者派工。
      dispatcher_wake: {at: '2026-12-15T07:27:12.648Z', attempts: 1, target: lead.id,
        sender: root.id, status: 'fallback', mode: 'root_direct_fallback',
        fallback_at: '2026-12-15T07:33:59.727Z', fallback_sender: root.id},
      dispatch_delivery: dispatchUnknown(),
      recovery_state: view().recovery_state, recovery: view().recovery,
      auto_resume_allowed: false, blocked_by: [],
      responsible: {dispatcher: lead.id, author: child.id},
      next_step: '已领取任务等待作者交稿'}], notices: [],
  }), 'utf8');
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service});
  const workflow = tools.get('woai_run_director_workflow');
  const recoveryLog = () => readRecoveryState(lead.id);
  try {
    void workflow.execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(4000)}).catch(() => null);
    await until(() => recoverCalls.length >= 1 && watchCalls.length >= 1 && directorStreams.length === 1,
      '恢复后没有读取待恢复轮次或登记监督', 5000);
    directorStreams[0].send({...view(), sequence, active: []});
    await until(() => sends.some(item => item.from === root.id && item.to === lead.id
      && JSON.stringify(item.parts).includes('后台监督仍在运行')), '负责人已结束但没有先唤醒负责人', 5000);
    await sleep(150);
    assert.equal(claimCalls.length, 0, '负责人尚未回来时不得抢先领取');
    assert.equal(sends.some(item => item.to === child.id), false, '不得由树根越级向作者派工');
    await until(async () => {
      const current = await recoveryLog();
      return current?.watcher?.dispatcher_wake?.status === 'sent';
    }, '唤醒记录没有落盘');
    const waking = await recoveryLog();
    assert.match(waking.watcher.dispatcher_wake?.mode ?? '', /root_wake_dispatcher/);
    const wakeText = JSON.stringify(sends.find(item => item.from === root.id && item.to === lead.id).parts);
    assert.match(wakeText, /保持当前回合在线/, '唤醒消息必须明确请负责人保持在线，不能只发笼统的继续通知');
    assert.match(wakeText, /wait_agent/, '唤醒消息要告诉负责人如何保持在线等待派工');
    assert.equal(waking.watcher.dispatch_delivery?.state, 'unknown', '唤醒前保留未送达的原始事实');
    assert.equal(waking.watcher.dispatch_delivery?.error, 'subagent tree access requires the exact live caller');

    // 负责人恢复执行后继续作为派工方：按原任务补派，不换任务、不换作者、不判失败。
    lead.status = 'idle';
    listeners.get('agent/created')?.({agent: lead});
    await until(() => claimCalls.length === 1, '负责人回来后没有重新派发原任务', 6000);
    await until(() => sends.some(item => item.from === lead.id && item.to === child.id),
      '负责人回来后没有向作者送达派工', 5000);
    await sleep(180);
    let state = await recoveryLog();
    assert.equal(claimCalls.length, 1, '只重派原任务一次，不另开任务');
    assert.equal(claimCalls[0].task_id, nextTask, '重派沿用原已领取任务');
    assert.equal(claimCalls[0].dispatcher, lead.id);
    assert.equal(sends.filter(item => item.from === lead.id && item.to === child.id).length, 1,
      '同一任务只向作者发一次派工');
    assert.equal(sends.some(item => item.from === root.id && item.to === child.id), false,
      '不得由树根越级代发');
    assert.equal(childIdleWaited, false, '作者已结束/休眠时不应再等它空闲，避免耗掉负责人短暂在线时间');
    assert.equal(state.watcher.dispatch_delivery.state, 'delivered');
    assert.equal(state.watcher.waiting_host ?? null, null);
    assert.equal(state.watcher.author_started_at ?? null, null, '已送达不等于作者已开始');
    assert.equal(state.watcher.next_task?.task_id, nextTask);
    assert.equal(host.calls.kill.length, 0, '未手动停止监督作业');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, [lead.id, root.id, child.id]);
  }
});

test('无后台作业服务：进程内续接明确标为降级，不报监督已建立、不发建立事件，等待说明能力限制', async () => {
  const root = {id: 'degraded-root', name: '总控', status: 'idle'};
  const child = {id: 'degraded-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, parts) => { sends.push({sender: sender?.id ?? null, target, parts}); }};
  await cleanupRecoveryFiles();
  // 不提供 jobs 服务：模拟旧宿主/极端环境，走进程内降级续接。
  const {tools} = setup({subagents: runtime, agents});
  const run = 'DGRAD2';
  const task = 'DGRT22';
  const nextTask = 'DGRT23';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const claimCalls = [];
  let sequence = 10;
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '降级续接稿', state: 'ready', claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '降级场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 6,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView()},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView(),
      lifecycle: {next_task_claimed: {known: false, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: root.id, author: child.id}}});
  const registrationCalls = () => watchCalls.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      const echo = body.dispatch_delivery ? {...body.dispatch_delivery, recorded: true,
        known: body.dispatch_delivery.state !== 'unknown'} : null;
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T07:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: registrationCalls().length, state: 'established'},
        ...(echo ? {dispatch_delivery: echo} : {}),
        ...(body.author_started ? {author_started: true, author_started_at: body.author_started_at,
          author_session: body.author_session} : {})});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '降级续接稿',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 6, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    void workflow.execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(3000)}).catch(() => null);
    await until(() => watchCalls.length === 1 && directorStreams.length === 1,
      '无作业服务时没有进入进程内续接', 4000);
    assert.equal(watchCalls[0].supervisor_id ? true : false, true);
    directorStreams[0].send({...view(), sequence, active: []});
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'degraded',
      '无作业服务时没有标为降级', 4000);
    await sleep(250);
    let state = await recoveryLog();
    assert.equal(state.watcher.supervisor_state, 'degraded', '无作业服务只能是降级，不是 pending/established');
    assert.equal(state.watcher.supervisor_established, false, '条件不齐不得声称监督已建立');
    assert.equal(state.watcher.supervisor_capability, 'in_process_only');
    assert.equal(state.watcher.supervisor_stage, 'in_process_only');
    assert.equal(state.watcher.supervisor_establishment_basis, 'in_process_only');
    assert.equal(state.watcher.supervisor_degraded, true);
    assert.equal(state.watcher.supervisor_degraded_reason, 'HOST_JOB_SERVICE_UNAVAILABLE');
    assert.equal(state.watcher.supervisor_job_id ?? null, null, '不得伪造后台作业编号');
    assert.equal(state.watcher.supervisor_host_tracked, false, '宿主作业可追踪条件不成立');
    assert.equal(state.watcher.supervisor_platform_confirmed, true, '平台当前代次确认仍如实记录');
    assert.equal(state.watcher.supervisor_established_at ?? null, null, '降级不记监督建立时间');
    assert.deepEqual(state.watcher.supervisor_established_conditions, {host_job_service: false,
      host_job_tracked: false, platform_confirmed: true, first_snapshot: true});
    assert.equal(state.watcher.waiting_host.reason_code, 'HOST_JOB_SERVICE_UNAVAILABLE');
    assert.match(state.watcher.waiting_host.reason, /当前环境无后台作业服务：仅在进程内续接，不保证跨释放持续/);
    assert.match(state.watcher.waiting_host.next_action, /等待宿主提供后台作业服务后再建立可持续监督/);
    assert.match(state.watcher.next_step, /当前环境无后台作业服务：仅在进程内续接，不保证跨释放；平台不显示监督已建立/);
    assert.ok(state.notices.some(item => item.kind === 'supervision_degraded'
      && item.result === 'degraded' && item.reason_code === 'HOST_JOB_SERVICE_UNAVAILABLE'),
    '应如实留痕降级原因');
    assert.ok(!state.notices.some(item => item.kind === 'supervisor_established'),
      '无后台作业服务时不得发监督已建立事件');
    assert.ok(!state.notices.some(item => item.kind === 'supervision_pending' && item.reason_code === 'JOB_CONTROLLER_UNAVAILABLE'),
      '不是作业控制器失败，应明确是降级能力');
    // 进程内仍可按平台事件续接并派工（当前进程内有效），但这不是“自动派工通过/监督已建立”。
    assert.equal(claimCalls.length, 1, '进程内续接仍应领取下一批待办');
    assert.equal(sends.length, 1, '进程内续接仍应派工');
    assert.equal(state.watcher.next_task_claimed, true);
    assert.equal(state.watcher.supervisor_established, false,
      '即使进程内已派工，也不得把降级续接当成自动派工/监督建立通过');
    assert.ok(state.watcher.waiting_host, '能力限制的等待说明应保留');
    assert.match(state.watcher.waiting_host.reason, /不保证跨释放持续/);
    const registrations = registrationCalls();
    assert.equal(registrations.length, 1);
    const deliveries = watchCalls.filter(call => call.dispatch_delivery);
    assert.ok(deliveries.some(call => call.dispatch_delivery.state === 'delivered'));
    assert.ok(deliveries.every(call => call.supervisor_generation === 1));
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时进程内续接未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['degraded-root']);
  }
});

test('树根未上线导致无主作业不可用：普通宿主事件不反复重试；树根上线事件后按实际托管归属重建并建立监督', async () => {
  const root = {id: 'owner-root', name: '总控', status: 'idle'};
  const leader = {id: 'owner-leader', name: '分集负责人', status: 'idle', whenIdle: async () => {}};
  // 初始只有分集负责人在线；树根尚未登记，负责人不是顶层会话，不能拿负责人冒充持久托管。
  const agents = new Map([[leader.id, leader]]);
  const runtime = {rootOf: agent => root, resolveMaxDepth: () => 2, listDescendants: async () => []};
  await cleanupRecoveryFiles();
  const host = hostJobs({controllerAvailable: false});
  const {tools, listeners} = setup({subagents: runtime, agents, jobs: host.service});
  const run = 'RTRY22';
  const task = 'RTRT22';
  const originalFetch = globalThis.fetch;
  const directorStreams = [];
  const watchCalls = [];
  const recoverCalls = [];
  let sequence = 10;
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '托管归属场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: leader.id,
    conversation: leader.id, status: 'running', sequence, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: leader.id, display_name: '分集负责人', roles: ['director']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: leader.id,
      dispatcher: leader.id, conversation: leader.id, writer_generation: 1, dispatch_generation: 2,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      lifecycle: {},
      responsible: {dispatcher: leader.id, author: leader.id}}});
  const registrationCalls = () => watchCalls.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') { recoverCalls.push(body); return ok(view()); }
    if (name === 'resume') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T07:30:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: registrationCalls().length, state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      directorStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    throw new Error(`未预期请求 ${path}`);
  };
  const workflow = tools.get('woai_run_director_workflow');
  // 恢复状态查询按负责人所属树根归属轮次：树根未上线时记录落在树根会话名下，等它上线后重建。
  // 托管作业归属树根；恢复文件和平台调度会话仍归实际负责人。
  const recoveryLog = () => readRecoveryState(leader.id);
  const execution = {agent: leader, signal: AbortSignal.timeout(9000)};
  try {
    await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(async () => (await recoveryLog())?.watcher?.waiting_host?.reason_code
      === 'JOB_CONTROLLER_UNAVAILABLE', '树根未上线时没有登记作业控制器不可用', 4000);
    let state = await recoveryLog();
    assert.equal(host.calls.start.length, 1);
    assert.equal(host.calls.start[0].owner ?? null, null, '树根未上线不应拿负责人或空归属冒充持久的托管');
    assert.equal(state.watcher.supervisor_state, 'pending');
    assert.equal(state.watcher.supervisor_established, false);
    assert.equal(state.watcher.supervisor_start_error.reason_code, 'JOB_CONTROLLER_UNAVAILABLE');
    assert.equal(state.watcher.supervisor_start_error.owner ?? null, null);
    assert.equal(state.watcher.supervisor_start_error.attempts, 1);
    assert.equal(state.watcher.waiting_host.reason_code, 'JOB_CONTROLLER_UNAVAILABLE');
    assert.match(state.watcher.waiting_host.reason, /无主作业不可用，且树根\/总负责人未托管/);
    assert.match(state.watcher.waiting_host.next_action, /等待宿主提供可用作业控制器或树根\/总负责人上线/);
    assert.equal(watchCalls.length, 0);
    assert.equal(directorStreams.length, 0);
    const firstAttemptAt = state.watcher.supervisor_start_error.last_attempt_at;

    // 普通宿主事件（用户消息/回合等自动跟随）同一归属、同一能力：不反复尝试建作业，也不占用回合。
    const recoverBefore = recoverCalls.length;
    listeners.get('session/event')?.({id: leader.id},
      {type: 'user/message', data: {content: [{type: 'text', text: '继续'}]}});
    await sleep(600);
    state = await recoveryLog();
    assert.ok(recoverCalls.length > recoverBefore, '宿主事件应触发一次恢复核对');
    assert.equal(host.calls.start.length, 1, '能力与归属未变化的普通宿主事件不得反复尝试建作业');
    assert.equal(state.watcher.supervisor_start_error.attempts, 1, '跳过重试不应累加尝试次数');
    assert.equal(state.watcher.supervisor_start_error.last_attempt_at, firstAttemptAt);
    assert.equal(state.watcher.waiting_host?.reason_code ?? null, 'JOB_CONTROLLER_UNAVAILABLE',
      '跳过重试后仍保留作业控制器等待说明');
    assert.equal(watchCalls.length, 0);

    // 树根上线事件：归属变为真实树根；同源事件允许重试，并按树根托管建立作业。
    agents.set(root.id, root);
    listeners.get('agent/created')?.({agent: root});
    await until(() => host.calls.start.length === 2 && watchCalls.length === 1 && directorStreams.length === 1,
      '树根上线事件后没有按树根托管重建监督', 5000);
    assert.equal(host.calls.start[1].owner, root.id, '重建必须按实际树根归属托管');
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.supervisor_job_id && latest?.watcher?.supervisor_job_owner === root.id;
    }, '重建后没有记录树根托管归属', 4000);
    state = await recoveryLog();
    assert.equal(state.watcher.supervisor_state, 'pending', '首帧未到前仍为 pending');
    assert.equal(state.watcher.supervisor_established, false);
    assert.equal(state.watcher.supervisor_job_owner, root.id);
    assert.equal(state.watcher.supervisor_owner_attempted, root.id);
    assert.equal(state.watcher.waiting_host ?? null, null, '重试成功进入等待首帧，不再挂作业控制器失败');
    assert.equal(host.jobs.get(state.watcher.supervisor_job_id)?.owner, root.id);

    directorStreams[0].send({...view(), sequence, active: []});
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'established',
      '树根托管且首帧到达后监督没有建立', 4000);
    state = await recoveryLog();
    assert.equal(state.watcher.supervisor_established, true);
    assert.equal(state.watcher.supervisor_establishment_basis, 'host_job');
    assert.equal(state.watcher.supervisor_capability, 'host_job');
    assert.deepEqual(state.watcher.supervisor_established_conditions, {host_job_service: true,
      host_job_tracked: true, platform_confirmed: true, first_snapshot: true});
    assert.equal(state.watcher.supervisor_job_owner, root.id);
    assert.equal(state.watcher.waiting_host ?? null, null);
    assert.ok(state.notices.some(item => item.kind === 'supervisor_established'
      && item.result === 'established'));
    assert.equal(host.calls.start.length, 2, '一次成功重建后不重复建作业');
    assert.equal(registrationCalls().length, 1);
    assert.equal(directorStreams.length, 1);
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of directorStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    for (const [, hooks] of host.hooks) {
      try { hooks?.cancel?.('测试收尾'); } catch { /* 已结束 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['owner-root', 'owner-leader']);
  }
});

test('插件重载后接管仍在运行的旧无主监督：不另起第二条，作业结束事件如实登记退出原因与时间', async () => {
  const root = {id: 'reload-root', name: '总控', status: 'idle'};
  const child = {id: 'reload-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child], sendMessage: async () => {}};
  const run = 'RLDADP';
  const task = 'RLDT01';
  const originalFetch = globalThis.fetch;
  const watchCalls = [];
  const claimCalls = [];
  let jobListener = null;
  let jobList = [{id: 'job-old-1', kind: 'drama-pipeline', label: `短剧监督 ${run}`,
    owner: root.id, status: 'running', startedAt: Date.now() - 5000, output: ''}];
  const killed = [];
  const started = [];
  const listCallers = [];
  const jobs = {
    start(spec) { started.push(spec); return 'job-new-should-not-start'; },
    // 宿主 jobs.list(caller) 只回无主作业 + 调用者自己的作业；树根名下作业必须按树根查询才能看到。
    list(caller) {
      listCallers.push(caller ?? null);
      return caller ? jobList.filter(job => job.owner === caller || job.owner == null)
        : jobList.filter(job => job.owner == null);
    },
    get(id, caller) {
      const job = jobList.find(item => item.id === id) ?? null;
      if (!job || (job.owner != null && caller != null && job.owner !== caller)) return null;
      return job;
    },
    kill(id, _signal, reason) {
      killed.push({id, reason});
      jobList = jobList.filter(job => job.id !== id);
    },
    events: {subscribe(_options, listener) { jobListener = listener; return () => { jobListener = null; }; }},
  };
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '续接场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence: 7, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 3,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: true},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: true,
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') { watchCalls.push(JSON.parse(options.body ?? '{}')); return ok({...view(), cursor: 'c1'}); }
    if (path.includes('/director-events/')) {
      return new Response(new ReadableStream({start(controller) { controller.enqueue(new TextEncoder().encode('')); }}),
        {headers: {'content-type': 'text/event-stream'}});
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(JSON.parse(options.body ?? '{}'));
      throw new Error('接管旧作业时不应重新领取');
    }
    throw new Error(`未预期请求 ${path}`);
  };
  await cleanupRecoveryFiles();
  await writeFile(join(spool, `drama-pipeline-recovery-${root.id}.json`), JSON.stringify({
    conversation: root.id, updated_at: new Date().toISOString(), cursor: 'c0',
    watchers: [{run_id: run, run_code: run, conversation: root.id, dispatcher: root.id,
      root_session: root.id, parent_session: root.id, created_at: new Date(Date.now() - 5000).toISOString(),
      updated_at: new Date().toISOString(), source: 'event', status: 'running', active: true,
      supervisor_state: 'established', supervisor_established: true, established_at: new Date(Date.now() - 5000).toISOString(),
      supervisor_id: 'sup-old', supervisor_job_id: 'job-old-1', supervisor_generation: 3,
      supervisor_job_owner: root.id, recovery_state: view().recovery_state, recovery: view().recovery,
      auto_resume_allowed: false, blocked_by: [],
      responsible: {dispatcher: root.id, author: child.id}}], notices: [],
  }), 'utf8');
  const {tools} = setup({subagents: runtime, agents, jobs});
  const workflow = tools.get('woai_run_director_workflow');
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    await until(async () => (await recoveryLog())?.watcher?.adopted_after_reload === true,
      '启动时没有接管仍在运行的旧无主作业', 4000);
    let state = await recoveryLog();
    assert.equal(state.watcher.supervisor_job_id, 'job-old-1', '接管后保留原监督作业编号');
    assert.equal(state.watcher.adopted_supervisor_id, 'sup-old', '接管后保留原监督身份供退出留痕');
    assert.equal(state.watcher.supervisor_id ?? null, null, '旧实例不在内存，不冒充当前有效监督');
    assert.equal(state.watcher.supervisor_generation, 3);
    assert.equal(state.watcher.supervisor_state, 'established');
    assert.equal(state.watcher.supervisor_job_owner, root.id,
      '接管后保留宿主作业的真实归属（树根托管），不再写死无主');
    assert.ok(listCallers.includes(root.id), '重载接管必须按记录的归属调用者查询作业，不能只查无主列表');
    assert.equal(started.length, 0, '已接管的旧作业仍在运行，不得再起第二条监督');
    assert.equal(killed.length, 0, '仍在运行的旧监督不得被误杀');
    assert.equal(watchCalls.length, 0, '接管旧监督后不再重复建立新监督');
    await sleep(180);
    // 旧作业结束事件：即使本进程没有启动它，也要把退出原因、时间与代次写清楚。
    const finishedAt = Date.now();
    jobList = [];
    jobListener?.({type: 'settled', job: {id: 'job-old-1', kind: 'drama-pipeline',
      label: `短剧监督 ${run}`, status: 'completed', finishedAt}, cause: 'producer'});
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '旧作业结束后没有登记监督退出', 4000);
    state = await recoveryLog();
    assert.equal(state.watcher.supervisor_exit_reason, 'job_completed', '退出原因应为作业正常结束');
    assert.equal(state.watcher.supervisor_exited_at, new Date(finishedAt).toISOString(),
      '退出时间应取作业完成时间');
    assert.equal(state.watcher.supervisor_exit_time_known, true);
    assert.ok((state.watcher.supervisor_exits ?? []).some(item => item.job_id === 'job-old-1'
      && item.supervisor_id === 'sup-old' && item.supervisor_generation === 3
      && item.exit === 'job_completed'),
      '退出历史应保留作业编号、代次与原因');
    assert.equal(started.length, 0);
    assert.equal(killed.length, 0);
  } finally {
    globalThis.fetch = originalFetch;
    await sleep(150);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['reload-root']);
  }
});

test('插件重载后旧监督未确认建立：先按重载标记停旧代次再重建，旧作业迟到不重复领取', async () => {
  const root = {id: 'reload-kill-root', name: '总控', status: 'idle'};
  const child = {id: 'reload-kill-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, parts) => { sends.push({sender: sender?.id ?? null, target, parts}); }};
  const run = 'RLDKIL';
  const task = 'RLDT02';
  const nextTask = 'RLDT03';
  const originalFetch = globalThis.fetch;
  const watchCalls = [];
  const claimCalls = [];
  const killCalls = [];
  const postEvents = [];
  let listener = null;
  let jobList = [{id: 'job-old-2', kind: 'drama-pipeline', label: `短剧监督 ${run}`,
    owner: undefined, status: 'running', startedAt: Date.now() - 4000}];
  const hooksById = new Map();
  let jobSeq = 0;
  const jobs = {
    start(spec) {
      const id = `job-new-${++jobSeq}`;
      const hooks = spec.run({id, append() {}, updateProgress() {}});
      hooksById.set(id, hooks);
      jobList.push({id, kind: 'drama-pipeline', label: spec.label, owner: spec.owner ?? null,
        status: 'running', startedAt: Date.now()});
      void Promise.resolve(hooks?.done).then(outcome => {
        const found = jobList.find(job => job.id === id);
        if (found) { found.status = 'completed'; found.finishedAt = Date.now(); }
        postEvents.push({id, outcome});
      }).catch(() => {});
      return id;
    },
    list() { return jobList; },
    get(id) { return jobList.find(job => job.id === id) ?? null; },
    kill(id, _signal, reason) {
      killCalls.push({id, reason});
      jobList = jobList.filter(job => job.id !== id);
    },
    events: {subscribe(_options, fn) { listener = fn; return () => { listener = null; }; }},
  };
  let pending = false;
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '重建后的下一批', state: 'ready', claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '重建场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence: 10, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 2,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: pending ? nextTaskView() : null},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: pending ? nextTaskView() : null,
      lifecycle: {next_task_claimed: {known: false, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T04:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.filter(call => call.state !== 'exited' && !call.dispatch_delivery && !call.author_started).length,
          state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      eventStreams.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '重建后的下一批',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 2, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  const eventStreams = [];
  await cleanupRecoveryFiles();
  await writeFile(join(spool, `drama-pipeline-recovery-${root.id}.json`), JSON.stringify({
    conversation: root.id, updated_at: new Date().toISOString(), cursor: 'c0',
    watchers: [{run_id: run, run_code: run, conversation: root.id, dispatcher: root.id,
      root_session: root.id, parent_session: root.id, created_at: new Date(Date.now() - 4000).toISOString(),
      updated_at: new Date().toISOString(), source: 'event', status: 'running', active: true,
      supervisor_state: 'pending', supervisor_established: false,
      established_at: new Date(Date.now() - 4000).toISOString(),
      supervisor_id: 'sup-old2', supervisor_job_id: 'job-old-2', supervisor_generation: 2,
      supervisor_job_owner: root.id, recovery_state: view().recovery_state, recovery: view().recovery,
      auto_resume_allowed: false, blocked_by: [],
      responsible: {dispatcher: root.id, author: child.id}}], notices: [],
  }), 'utf8');
  setup({subagents: runtime, agents, jobs});
  const recoveryLog = () => readRecoveryState(root.id);
  try {
    await until(() => killCalls.length === 1, '启动时没有停止未确认建立的旧监督', 4000);
    assert.equal(killCalls[0].id, 'job-old-2');
    assert.match(killCalls[0].reason, /^__drama_pipeline_plugin_reload__:/,
      '旧作业必须带内部重载标记停止，不能算作人工停止');
    await until(() => watchCalls.length === 1 && eventStreams.length === 1, '停旧代次后没有重建监督', 4000);
    await until(() => jobList.some(job => job.id.startsWith('job-new-')), '重建后没有新的树根托管作业', 4000);
    // 新监督先待首帧确认：未收到有效首帧前不能宣称已建立。
    let beforeFrame = await recoveryLog();
    assert.equal(beforeFrame.watcher.supervisor_state, 'pending', '首帧确认前监督应保持待确认');
    assert.equal(beforeFrame.watcher.supervisor_platform_confirmed, true, '平台已登记监督');
    assert.equal(beforeFrame.watcher.supervisor_host_tracked, true, '宿主作业应可追踪');
    assert.equal(beforeFrame.watcher.supervisor_first_snapshot_at ?? null, null, '尚无首帧快照');
    eventStreams[0].send({...view(), sequence: 9, active: []});
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'established',
      '首帧确认后监督没有建立', 4000);
    let state = await recoveryLog();
    const newJobId = state.watcher.supervisor_job_id;
    assert.match(newJobId, /^job-new-/);
    assert.equal(state.watcher.supervisor_state, 'established');
    assert.ok(state.watcher.supervisor_first_snapshot_at, '建立必须记录首帧快照时间');
    assert.equal(state.watcher.supervisor_generation, 1, '重建后使用新的监督代次');
    assert.equal(state.watcher.manual_stop ?? null, null, '重载停旧监督不得留下人工停止标记');
    assert.equal(state.watcher.supervisor_job_owner, root.id, '新监督由树根托管，归属写实际会话而不是无主');
    assert.equal(jobList.find(job => job.id === newJobId)?.owner, root.id,
      '宿主作业应以树根会话为 owner，负责人释放不会结束它');
    assert.ok((state.watcher.supervisor_exits ?? []).some(item => item.job_id === 'job-old-2'
      && item.exit === 'plugin_reloaded'), '旧代次退出原因应留痕为重载');
    assert.equal(claimCalls.length, 0, '重建监督本身不领取任务');
    // 旧作业的迟到结束事件不能影响新监督，也不能触发重复领取。
    listener?.({type: 'settled', job: {id: 'job-old-2', kind: 'drama-pipeline', status: 'completed',
      finishedAt: Date.now()}, cause: 'kill'});
    await sleep(120);
    assert.equal(claimCalls.length, 0, '旧作业迟到不得自行触发领取');
    assert.equal(sends.length, 0, '旧作业迟到不得触发重复派工');
    // 重建后的新监督按新代次领取一次；平台侧仍按负责人身份。
    pending = true;
    eventStreams[0].send({...view(), sequence: 10, active: []});
    await until(() => claimCalls.length === 1, '新监督没有领取下一任务');
    await until(() => sends.length === 1, '新监督没有派工', 4000);
    await sleep(180);
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.supervisor_job_id === newJobId
        && latest?.watcher?.next_task_claimed === true;
    }, '领取后没有落盘当前监督与领取记录', 3000);
    state = await recoveryLog();
    assert.equal(claimCalls.length, 1, '旧作业迟到后不得出现第二次领取');
    assert.equal(claimCalls[0].dispatcher, root.id);
    assert.equal(claimCalls[0].supervisor_generation, 1, '领取必须使用新监督代次');
    assert.equal(claimCalls[0].supervisor_id, state.watcher.supervisor_id ?? claimCalls[0].supervisor_id);
    assert.equal(state.watcher.supervisor_job_id, newJobId);
    assert.equal(sends[0].sender, root.id);
    assert.equal(sends[0].target, child.id);
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of eventStreams) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    for (const [id, hooks] of hooksById) {
      try { hooks?.cancel?.('jobs service disposed'); } catch { /* 已结束 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['reload-kill-root']);
  }
});

test('无主后台作业额度已满：不进入同步长等、不占负责人回合；登记监督未建立并在下一次事件后重建', async () => {
  const root = {id: 'limit-root', name: '总控', status: 'idle'};
  const child = {id: 'limit-author', name: '写手', status: 'idle', whenIdle: async () => {}};
  const agents = new Map([[root.id, root], [child.id, child]]);
  const sends = [];
  const runtime = {rootOf: agent => agent, resolveMaxDepth: () => 2,
    listDescendants: async () => [child],
    sendMessage: async (sender, target, parts) => { sends.push({sender: sender?.id ?? null, target, parts}); }};
  const run = 'LIMRUN';
  const task = 'LIMT01';
  const nextTask = 'LIMT02';
  const originalFetch = globalThis.fetch;
  const watchCalls = [];
  const claimCalls = [];
  const startCalls = [];
  const streamEvents = [];
  let limitFull = true;
  let listener = null;
  let jobList = [];
  const hooksById = new Map();
  let jobSeq = 0;
  const jobs = {
    start(spec) {
      startCalls.push(spec.label);
      if (limitFull) {
        throw Object.assign(new Error('unowned job bucket is full (limit 10)'),
          {code: 'JOB_LIMIT_REACHED'});
      }
      const id = `job-limit-${++jobSeq}`;
      const hooks = spec.run({id, append() {}, updateProgress() {}});
      hooksById.set(id, hooks);
      jobList.push({id, kind: 'drama-pipeline', label: spec.label, owner: spec.owner ?? null,
        status: 'running', startedAt: Date.now()});
      void Promise.resolve(hooks?.done).catch(() => {});
      return id;
    },
    list() { return jobList; },
    get(id) { return jobList.find(job => job.id === id) ?? null; },
    kill(id) { jobList = jobList.filter(job => job.id !== id); },
    events: {subscribe(_options, fn) { listener = fn; return () => { listener = null; }; }},
  };
  const nextTaskView = () => ({task_id: nextTask, task_code: nextTask, agent: child.id,
    name: '额度恢复后的下一批', state: 'ready', claimed: false});
  const view = () => ({run_id: run, run_code: run, task_id: task, task_code: task, name: '额度场',
    stage: 'script', phase: 'production', project: scope, delivery: 'tool', dispatcher: root.id,
    conversation: root.id, status: 'running', sequence: 20, active: [], receipts: [],
    input_revision: 1, check_version: 1,
    members: [{agent: child.id, display_name: '写手', roles: ['writer']}],
    dispatch_binding: {run_id: run, run_code: run, task_id: task, task_code: task, author: child.id,
      dispatcher: root.id, conversation: root.id, writer_generation: 1, dispatch_generation: 5,
      input_revision: 1, delivery_mode: 'tool', claimed: true},
    recovery_state: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView()},
    recovery: {state: 'ready', auto_resume_allowed: false, auto_dispatch_allowed: true,
      blocked_by: [], eligibility: {advance: {allowed: true}}, supervisor_established: false,
      next_task: nextTaskView(),
      lifecycle: {next_task_claimed: {known: false, task_id: nextTask, task_code: nextTask}},
      responsible: {dispatcher: root.id, author: child.id}}});
  const ok = data => Response.json({ok: true, data});
  globalThis.fetch = async (url, options = {}) => {
    const path = new URL(url).pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test'});
    const body = JSON.parse(options.body ?? '{}');
    const name = path.split('/').at(-1);
    if (name === 'recover') return ok(view());
    if (name === 'watch') {
      watchCalls.push(body);
      return ok({...view(), cursor: 'c1', established_at: '2026-12-15T05:00:00+08:00',
        watch: {active: true, supervisor_id: body.supervisor_id,
          supervisor_generation: watchCalls.length, state: 'established'}});
    }
    if (path.includes('/director-events/')) {
      const stream = sseStream({signal: options.signal});
      streamEvents.push(stream);
      return stream.response;
    }
    if (name === 'director-recovery-events') return new Response('not found', {status: 404});
    if (name === 'claim') {
      claimCalls.push(body);
      return ok({sequence: body.expected_sequence + 1, run_id: run, run_code: run,
        task_id: nextTask, task_code: nextTask, agent: child.id, project: scope, phase: 'production',
        production_stage: 'script', delivery: 'tool', name: '额度恢复后的下一批',
        dispatch_binding: {run_id: run, run_code: run, task_id: nextTask, task_code: nextTask,
          author: child.id, dispatcher: root.id, conversation: root.id, writer_generation: 1,
          dispatch_generation: 5, input_revision: 1, delivery_mode: 'tool', claimed: true},
        receipt: null});
    }
    throw new Error(`未预期请求 ${path}`);
  };
  await cleanupRecoveryFiles();
  const {tools} = setup({subagents: runtime, agents, jobs});
  const workflow = tools.get('woai_run_director_workflow');
  const execution = {agent: root, signal: AbortSignal.timeout(9000)};
  const recoveryLog = () => readRecoveryState(root.id);
  let first;
  try {
    first = await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(async () => (await recoveryLog())?.watcher?.waiting_host?.reason_code === 'JOB_LIMIT_REACHED',
      '额度已满时没有登记监督未建立与等待原因', 4000);
    let state = await recoveryLog();
    assert.equal(state.watcher.supervisor_state, 'pending');
    assert.equal(state.watcher.supervisor_job_id ?? null, null, '额度已满不得留下虚假监督作业编号');
    assert.equal(state.watcher.supervisor_start_error?.reason_code, 'JOB_LIMIT_REACHED');
    assert.equal(state.watcher.waiting_host.reason_code, 'JOB_LIMIT_REACHED');
    assert.match(state.watcher.waiting_host.reason, /后台作业额度已满/);
    assert.match(state.watcher.waiting_host.reason, /同一托管会话或无主作业/);
    assert.match(state.watcher.waiting_host.next_action, /下一次宿主事件|额度释放/);
    assert.match(state.watcher.waiting_host.next_action, /不要用长等待代替推进/);
    assert.match(state.watcher.next_step, /不会?占用当前回合/);
    assert.equal(state.watcher.supervisor_owner_attempted, root.id, '额度满时记录尝试的托管归属（树根），不写死无主');
    await sleep(250);
    assert.equal(watchCalls.length, 0, '监督未建立时不得建立事件流或接口监督');
    assert.equal(streamEvents.length, 0, '不得用同步长等或占用回合代替后台监督');
    assert.equal(claimCalls.length, 0, '监督未建立时不得领取任务');
    assert.equal(sends.length, 0);
    assert.equal(startCalls.length, 1);
    assert.equal(first.runs?.[0]?.waiting_host?.reason_code ?? null, 'JOB_LIMIT_REACHED',
      '恢复查询结果应直接暴露额度等待原因');
    assert.match(first.next_action ?? '', /等待宿主恢复/);
    // 下一次事件（额度释放后的恢复查询）才重试；成功后监督建立并领取一次。
    limitFull = false;
    const second = await workflow.execute({action: 'recovery', run_id: run}, execution);
    await until(() => watchCalls.length === 1 && streamEvents.length === 1, '额度恢复后没有重建监督', 5000);
    // 监督建立必须等有效首帧确认；首帧同时触发下一批领取与派工。
    streamEvents[0].send({...view(), sequence: 20, active: []});
    await until(() => claimCalls.length === 1 && sends.length === 1, '重建监督后没有领取并派工', 5000);
    await until(async () => {
      const latest = await recoveryLog();
      return latest?.watcher?.supervisor_state === 'established'
        && Boolean(latest?.watcher?.supervisor_job_id);
    }, '额度恢复后监督状态没有建立', 4000);
    state = await recoveryLog();
    assert.equal(state.watcher.waiting_host ?? null, null, '监督建立后应清除额度等待记录');
    assert.equal(state.watcher.supervisor_job_owner, root.id, '额度恢复后的监督由树根托管，归属写实际会话');
    assert.ok(second.runs?.[0]?.supervisor_state !== 'pending', '第二次恢复查询应反映已重建的监督');
    await sleep(150);
    assert.equal(claimCalls.length, 1);
    assert.equal(claimCalls[0].dispatcher, root.id);
    assert.equal(claimCalls[0].expected_sequence, 20);
    assert.equal(sends[0].sender, root.id);
    assert.equal(sends[0].target, child.id);
    assert.equal(streamEvents.length, 1, '下一次事件只重建一条监督');
  } finally {
    globalThis.fetch = originalFetch;
    for (const stream of streamEvents) {
      try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
    }
    for (const [, hooks] of hooksById) {
      try { hooks?.cancel?.('jobs service disposed'); } catch { /* 已结束 */ }
    }
    await until(async () => (await recoveryLog())?.watcher?.supervisor_state === 'exited',
      '收尾时监督未退出', 3000).catch(() => {});
    await sleep(200);
    await cleanupRecoveryFiles();
    await cleanupRun(run, ['limit-root']);
  }
});
