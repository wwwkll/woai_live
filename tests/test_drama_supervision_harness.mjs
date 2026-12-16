/**
 * 任务 56 插件侧验收：监督持续性与等待诊断。
 *
 * 只模拟宿主（agents / jobs / 工具守卫）与平台接口，不访问真实后端、不启动真实服务、
 * 不调用模型。平台回包结构取自 tests/test_drama_supervision.py 运行后落盘的
 * temp/drama-supervision-contract.json；因此运行前必须先执行该 pytest 用例。
 * 真实 Harness 会话下的宿主释放、插件重载与设备重启仍须单独实测，不能用本文件替代。
 */
import test from './drama_harness_inbox.mjs';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {readdirSync} from 'node:fs';
import {readFile, readdir, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

const spool = fileURLToPath(new URL('../temp/', import.meta.url));
// 真实轮次的恢复记录与测试共用 temp/：测试只清理自己产生的记录，启动前已存在的真实记录不动。
const existingRecoveryFiles = new Set(readdirSync(spool)
  .filter(name => name.startsWith('drama-pipeline-recovery-') && name.endsWith('.json')));
const originalFetch = globalThis.fetch;
const pluginUrl = new URL('../scripts/drama-pipeline-harness.mjs', import.meta.url).href;
const contractFile = join(spool, 'drama-supervision-contract.json');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const clone = value => JSON.parse(JSON.stringify(value));
let pluginSeq = 0;
let contractCache = null;
const scenarios = [];

/**
 * 每个场景在独立子进程里执行：插件模块的后台循环和定时器会随进程退出而消失，
 * 避免前一个场景的无主监督实例在下一个场景里继续重连、写回恢复文件或误领任务。
 * 父进程只负责逐个拉起子进程并把失败堆栈带出来。
 */
function scenario(name, fn) {
  scenarios.push({name, fn});
}

async function contract() {
  if (!contractCache) contractCache = JSON.parse(await readFile(contractFile, 'utf8'));
  return contractCache;
}

async function until(predicate, message, timeout = 6000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await predicate();
    if (value) return value;
    await sleep(10);
  }
  assert.fail(message);
}

async function cleanupRecoveryFiles() {
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const names = await readdir(spool).catch(() => []);
    for (const name of names) {
      if (name.startsWith('drama-pipeline-recovery-') && name.endsWith('.json')
        && !existingRecoveryFiles.has(name)) {
        await unlink(join(spool, name)).catch(() => {});
      }
    }
    await sleep(25);
  }
}

async function readRecoveryState(conversation) {
  for (let attempt = 0; attempt < 12; attempt += 1) {
    try {
      return JSON.parse(await readFile(join(spool, `drama-pipeline-recovery-${conversation}.json`), 'utf8'));
    } catch {
      await sleep(10);
    }
  }
  return null;
}

async function readWatcher(conversation, runId) {
  const state = await readRecoveryState(conversation);
  const watcher = state?.watchers?.find(item => item.run_id === runId)
    ?? state?.watchers?.[0] ?? null;
  return state ? {state, watcher} : null;
}

async function seedRecovery(conversation, watchers, waits = []) {
  const file = join(spool, `drama-pipeline-recovery-${conversation}.json`);
  await writeFile(file, JSON.stringify({conversation, updated_at: new Date().toISOString(),
    cursor: null, channel: {connected: false, supported: null, waiting_host: null, last_error: null},
    watchers, notices: [], waits}, null, 2), 'utf8');
}

function watcherSeed({runId, runCode, conversation, dispatcher, rootId, state = 'exited', jobId = null,
  lastReceipt = null, nextTask = null, nextTaskClaimed = false, event = 'receipt_received', eventAt = null}) {
  const now = new Date().toISOString();
  return {
    run_id: runId, run_code: runCode, conversation, dispatcher, owner: dispatcher,
    parent_session: conversation, root_session: rootId, status: 'running', active: true,
    source: 'seed', created_at: now, updated_at: now, established_at: now,
    supervisor_state: state, supervisor_id: state === 'established' ? 'old-sup' : null,
    supervisor_generation: 2, supervisor_job_id: jobId,
    supervisor_job_owner: jobId ? 'none' : null,
    manual_stop: null, waiting_host: null, last_error: null,
    last_event: event, last_event_at: eventAt ?? now,
    last_receipt: lastReceipt, next_task: nextTask, next_task_claimed: nextTaskClaimed,
    recovery_state: {next_task_claimed: nextTaskClaimed, supervisor_established: state === 'established'},
    responsible: {dispatcher, author: nextTask?.agent ?? null, root_session: rootId},
    next_step: '平台待办保留，按下一次宿主事件继续',
    next_step_owner: dispatcher,
    notifications: [], supervisor_exits: [],
  };
}

/** 可写入、可中止的 SSE 流。 */
function sseStream(options = {}) {
  let controllerRef;
  const response = new Response(new ReadableStream({
    start(controller) {
      controllerRef = controller;
      options.start?.(controller);
      options.signal?.addEventListener('abort', () => {
        try { controller.error(Object.assign(new Error('aborted'), {name: 'AbortError'})); } catch { /* 已结束 */ }
      }, {once: true});
    },
  }), {status: 200, headers: {'content-type': 'text/event-stream'}});
  const encoder = new TextEncoder();
  return {
    response,
    send(data) {
      try { controllerRef.enqueue(encoder.encode(`data: ${JSON.stringify(data)}\n\n`)); } catch { /* 流已关闭 */ }
    },
    close() { try { controllerRef.close(); } catch { /* 已关闭 */ } },
    fail(error) { try { controllerRef.error(error); } catch { /* 已关闭 */ } },
  };
}

function publicJob(job) {
  return {id: job.id, kind: job.kind, label: job.label, owner: job.owner, status: job.status,
    detail: job.detail ?? null, settleCause: job.settleCause ?? null,
    startedAt: job.startedAt, finishedAt: job.finishedAt ?? null};
}

/** 模拟 DSH 宿主：无主作业、负责人释放只终止自己名下作业、树根消息与工具守卫。 */
function createHost() {
  const agents = new Map();
  const roots = new Map();
  const listeners = new Map();
  const guards = [];
  const jobsMap = new Map();
  const jobLog = new Map();
  const jobSubscribers = new Set();
  const messages = [];
  const events = [];
  let jobSeq = 0;
  let streamSeq = 0;

  function on(name, handler) {
    const list = listeners.get(name) ?? [];
    list.push(handler);
    listeners.set(name, list);
  }
  async function emit(name, ...args) {
    for (const handler of [...(listeners.get(name) ?? [])]) {
      await handler(...args);
    }
  }
  function emitJob(type, job, extra = {}) {
    const event = {type, job: publicJob(job), ...extra};
    events.push(event);
    for (const subscriber of [...jobSubscribers]) {
      try { subscriber(event); } catch { /* 测试记录 */ }
    }
  }
  function addAgent({id, name, root, status = 'idle'}) {
    const agent = {id, name: name ?? id, status, ctx: {tools: {restrict() {}, deny() {}}},
      whenIdle: async () => {}};
    agents.set(id, agent);
    if (root) roots.set(id, root);
    return agent;
  }
  function removeAgent(id) {
    agents.delete(id);
  }
  function settleJob(id, cause, result) {
    const job = jobsMap.get(id);
    if (!job || !['running', 'stopping'].includes(job.status)) return;
    job.status = 'settled';
    job.settleCause = cause;
    job.finishedAt = Date.now();
    if (result && typeof result === 'object') {
      if (result.detail !== undefined) job.detail = result.detail;
      if (result.status !== undefined && !job.detail) job.detail = result.status;
    }
    emitJob('settled', job, {cause, awaited: false});
    const timer = setTimeout(() => {
      if (jobsMap.get(id) !== job) return;
      const published = publicJob(job);
      jobsMap.delete(id);
      emitJob('removed', {...job, status: 'removed'});
      void published;
    }, 8);
    timer.unref?.();
  }
  function registerJob({id, kind, label, owner, run}) {
    const job = {id, kind, label, owner: owner ?? null, status: 'running', startedAt: Date.now(),
      detail: null};
    jobsMap.set(id, job);
    jobLog.set(id, job);
    const handle = run({id});
    job.cancelFn = handle?.cancel;
    emitJob('registered', job);
    Promise.resolve(handle?.done).then(result => {
      settleJob(id, job.pendingCause ?? 'producer', result);
      return result;
    }, cause => {
      settleJob(id, job.pendingCause ?? 'producer', {detail: String(cause?.message ?? cause)});
    });
    return id;
  }
  function killJob(id, _caller, reason = '') {
    const job = jobsMap.get(id);
    if (!job || !['running', 'stopping'].includes(job.status)) return false;
    const hostRelease = /owner disposed|jobs service disposed|owner released/i.test(String(reason));
    job.pendingCause = hostRelease ? 'teardown' : 'kill';
    job.stopReason = reason;
    job.status = 'stopping';
    emitJob('stopping', job, {reason});
    try { job.cancelFn?.(reason); } catch { /* 测试作业 */ }
    const timer = setTimeout(() => {
      if (jobsMap.get(id)?.status === 'stopping') settleJob(id, job.pendingCause ?? 'kill');
    }, 25);
    timer.unref?.();
    return true;
  }
  async function releaseAgent(id) {
    for (const job of [...jobsMap.values()]) {
      if (job.owner !== id) continue;
      killJob(job.id, id, 'owner disposed');
    }
    const agent = agents.get(id);
    agents.delete(id);
    if (agent) await emit('agent/disposed', {agent});
  }
  function startOwnedJob(ownerId, label = '负责人自己发起的后台作业') {
    return registerJob({id: `owned-${++jobSeq}`, kind: 'test-owned', label, owner: ownerId,
      run: () => {
        let resolveDone;
        const done = new Promise(resolve => { resolveDone = resolve; });
        return {done, cancel: reason => resolveDone({status: 'canceled', detail: String(reason ?? '')})};
      }});
  }
  function seedUnownedJob({id, kind = 'drama-pipeline', label = '短剧监督 R-旧作业'}) {
    return registerJob({id, kind, label, owner: null,
      run: () => ({done: new Promise(() => {}), cancel: () => {}})});
  }
  function finishJob(id, detail = 'producer finished') {
    settleJob(id, 'producer', {status: 'completed', detail});
  }
  function teardownJobs() {
    for (const job of [...jobsMap.values()]) {
      if (['running', 'stopping'].includes(job.status)) killJob(job.id, undefined, 'jobs service disposed');
    }
  }
  const jobsService = {
    start(spec) {
      // 当前 Web 宿主的行为：无主作业控制器不可用；托管会话必须在线，作业 owner 取实际会话。
      if (!spec.owner) {
        throw Object.assign(new Error('unowned jobs unavailable: job controller unavailable'),
          {code: 'JOB_CONTROLLER_UNAVAILABLE'});
      }
      if (!agents.has(spec.owner)) {
        throw Object.assign(new Error('owner session is not live'), {code: 'JOB_OWNER_NOT_LIVE'});
      }
      const id = `job-${++jobSeq}`;
      return registerJob({id, kind: spec.kind, label: spec.label,
        owner: spec.owner, run: spec.run});
    },
    // 与宿主一致：list/get/kill 按调用者隔离，只能看到无主作业与调用者自己的作业。
    list(caller) {
      return [...jobsMap.values()]
        .filter(job => job.owner == null || (caller != null && job.owner === caller))
        .map(publicJob);
    },
    get(id, caller) {
      const job = jobsMap.get(id);
      if (!job) return null;
      if (job.owner != null && caller !== job.owner) return null;
      return publicJob(job);
    },
    kill(id, caller, reason) {
      const job = jobsMap.get(id);
      if (!job) return false;
      if (job.owner != null && caller !== job.owner) return false;
      return killJob(id, caller, reason);
    },
    events: {
      subscribe(filter, listener) {
        jobSubscribers.add(listener);
        return () => jobSubscribers.delete(listener);
      },
    },
  };
  const host = {
    agents, jobs: jobsService, messages, events, jobLog, guards, on, emit,
    rootOf: agent => roots.get(agent?.id) ?? agent,
    listDescendants: async id => [...agents.values()].filter(agent => agent.id !== id),
    sendMessage: async (from, to, parts) => {
      const sender = typeof from === 'string' ? from : from?.id;
      const target = typeof to === 'string' ? to : to?.id;
      const text = Array.isArray(parts) ? parts.map(item => item?.text ?? '').join('') : String(parts ?? '');
      messages.push({from: sender, to: target, text, at: Date.now()});
      return {delivered: true};
    },
    startActivation: async spec => {
      const id = spec?.name ?? `activation-${++streamSeq}`;
      addAgent({id, name: spec?.name ?? id});
      return {id, whenIdle: async () => {}, result: Promise.resolve({stopReason: 'completed'})};
    },
    addAgent, removeAgent, releaseAgent, startOwnedJob, seedUnownedJob, finishJob,
    killJob, teardownJobs,
    jobList: () => [...jobsMap.values()].map(publicJob),
  };
  return host;
}

async function freshPlugin() {
  pluginSeq += 1;
  return import(`${pluginUrl}?supervision-harness=${pluginSeq}`);
}

function applyPlugin(apply, host) {
  const tools = new Map();
  apply({
    get: key => {
      if (key === 'agents') return {get: id => host.agents.get(id) ?? null};
      if (key === 'jobs') return host.jobs;
      if (key === 'subagents') return {
        rootOf: host.rootOf,
        listDescendants: host.listDescendants,
        sendMessage: host.sendMessage,
        startActivation: host.startActivation,
        resolveMaxDepth: () => 4,
      };
      return null;
    },
    on: (name, handler) => host.on(name, handler),
    tools: {
      register: tool => tools.set(tool.name, tool),
      guard: guard => host.guards.push(guard),
      restrict() {},
    },
  });
  return tools;
}

/** 给平台接口统一装配：记录请求、bootstrap、SSE；其余按名称交给路由。 */
function fetchMock(env, routes) {
  return async (url, options = {}) => {
    const path = new URL(url, 'http://local').pathname;
    if (path === '/api/bootstrap') return Response.json({token: 'test-token'});
    const body = options.body ? JSON.parse(options.body) : {};
    const name = path.split('/').at(-1);
    env.requests.push({path, name, body});
    if (name === 'director-recovery-events') {
      env.recoveryBodies.push(body);
      const stream = sseStream({signal: options.signal});
      env.recoveryStreams.push(stream);
      return stream.response;
    }
    if (path.includes('/director-events/')) {
      env.directorBodies.push(body);
      const stream = sseStream({signal: options.signal});
      env.directorStreams.push(stream);
      return stream.response;
    }
    const handler = routes[name];
    if (!handler) return new Response('not found', {status: 404});
    return handler(body, {path, name});
  };
}

function createEnv() {
  return {requests: [], directorStreams: [], directorBodies: [], recoveryStreams: [],
    recoveryBodies: [], claims: [], watches: [], fails: [], submits: [], checks: [], corrects: [],
    recoverCalls: [], recoveryToolBodies: []};
}

async function runWait(host, agent, {callId, timeoutMs, result = {value: {timedOut: true}},
  delayMs = 0, interruptEvent = null}) {
  const execution = {name: 'wait_agent', callId, rootCallId: callId, agent,
    arguments: {timeout_ms: timeoutMs}, signal: new AbortController().signal};
  await host.emit('tools/pre-execute', execution, async () => ({decision: 'allow'}));
  let denial = null;
  for (const guard of host.guards) {
    const value = await guard(execution);
    if (value) { denial = value; break; }
  }
  if (denial) {
    const reason = typeof denial === 'string' ? denial : denial.reason;
    const info = typeof denial === 'string' ? null : denial.info;
    const response = {isError: true, content: [{type: 'text', text: `Error: ${reason}`}],
      error: {message: String(reason), ...(info ? {info} : {})}};
    await host.emit('tools/result', execution, response);
    return {denied: true, reason: String(reason), info, response};
  }
  if (interruptEvent) await host.emit('session/event', {id: agent.id}, interruptEvent);
  if (delayMs) await sleep(delayMs);
  const response = result?.error
    ? {isError: true, content: [], error: result.error}
    : {isError: false, content: [], value: result?.value};
  await host.emit('tools/result', execution, response);
  return {denied: false, response};
}

async function waitForWaitRecord(conversation, callId, predicate, message, timeout = 4000) {
  return until(async () => {
    const state = await readRecoveryState(conversation);
    const record = state?.waits?.find(item => item.call_id === callId);
    return record && predicate(record) ? record : null;
  }, message, timeout);
}

function claimPacketFor(contractCase) {
  const packet = clone(contractCase.claim_packet);
  // 真实回包来自未指定执行设置的轮次；本条验收关注派工与重复派发，按用户已授权设置补齐，
  // 避免在“缺少用户执行设置”处被正确拦下而掩盖下一批派发逻辑。
  packet.task_settings_effective = {...packet.task_settings_effective, provided: true,
    basis: 'user', provider: 'deepseek', model: 'deepseek-chat', reasoning_state: 'auto'};
  packet.settings_verification = {...packet.settings_verification, blocked: [],
    verified: 'verified', source: 'user_authorized'};
  packet.task_settings = {...packet.task_settings, provided: true, provider: 'deepseek',
    model: 'deepseek-chat', reasoning_state: 'auto'};
  return packet;
}

async function stopStreams(env) {
  for (const stream of [...env.directorStreams, ...env.recoveryStreams]) {
    try { stream.fail(new Error('测试收尾')); } catch { /* 已关闭 */ }
  }
}

function adaptWatchResponse(base, body, {runId, runCode, dispatcher} = {}) {
  const view = clone(base);
  if (runId) view.run_id = runId;
  if (runCode) view.run_code = runCode;
  if (dispatcher) {
    view.dispatcher = dispatcher;
    if (view.recovery?.responsible) {
      view.recovery.responsible = {...view.recovery.responsible, dispatcher};
    }
  }
  if (view.watch) {
    view.watch = {...view.watch, active: true, state: 'established', supervisor_id: body.supervisor_id,
      exit_reason: null, exit_reason_label: null, exited_at: null, last_exit: null, interrupted: false};
  }
  if (view.supervisor) {
    view.supervisor = {...view.supervisor, active: true, exit_reason: null, exit_reason_label: null,
      exited_at: null, supervisor_id: body.supervisor_id};
  }
  return view;
}

/** 收尾：先发停止事件，再关闭流、清理作业与恢复记录，避免测试之间互相影响。 */
/**
 * 收尾：先让本轮监督收到停止事件，再切断旧插件实例的网络入口。
 * 每个测试都会新导入一份插件模块，旧实例的后台循环仍可能在退避后重连；
 * 若此时它还能访问全局 fetch，就会误用下一个测试的平台模拟，互相污染。
 * 因此收尾把后续平台请求统一变成 404（恢复通道按不支持退出），等旧循环退避醒来并退出后，
 * 再清空恢复文件，保证下一个测试从干净状态开始。
 */
const teardownFetch = async () => new Response('test teardown', {status: 404});

async function cleanupHarness(env, host, runId) {
  try {
    env.recoveryStreams.at(-1)?.send({event: 'run_stopped', run_id: runId, run_code: 'CLEANUP',
      status: 'stopped', cursor: 'cleanup-1', source: 'test_cleanup',
      recovery: {state: 'stopped', status: 'stopped', auto_resume_allowed: false, blocked_by: []}});
    await sleep(80);
  } catch { /* 通道可能已关闭 */ }
  // 子进程马上退出，旧实例不会再跨场景重连；停止流、释放作业并清掉本场景的恢复文件即可。
  await stopStreams(env);
  globalThis.fetch = teardownFetch;
  await sleep(120);
  host.teardownJobs();
  await sleep(80);
  await cleanupRecoveryFiles();
  await sleep(80);
}

scenario('任务56-1：负责人释放后树根托管监督存活；树根释放后作业结束、待办保留，下一次上线重建且下一批只领一次', async () => {
  const contractData = await contract();
  const nb = contractData.cases.next_batch;
  const run = 'run-next';
  const rootId = 'root-wake';
  const leadId = 'chat';
  const authorId = 'author-1';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  let lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  host.addAgent({id: authorId, name: '写手', root: rootId});
  const recoverView = clone(nb.recover_after_exit);
  const seed = watcherSeed({runId: run, runCode: recoverView.run_code, conversation: leadId,
    dispatcher: leadId, rootId, state: 'exited',
    lastReceipt: recoverView.recovery?.last_receipt ?? null,
    nextTask: recoverView.recovery?.next_task ?? null});
  seed.root_session = rootId;
  await seedRecovery(leadId, [seed]);
  const env = createEnv();
  // 监督登记只数没有事实（派工投递/作者开始）上报的 watch；派工事实复用原监督上报，不新起监督。
  const registrations = () => env.watches.filter(call => call.state !== 'exited'
    && !call.dispatch_delivery && !call.author_started);
  let recoverReady = false;
  globalThis.fetch = fetchMock(env, {
    recover: body => {
      env.recoverCalls.push(body);
      if (!recoverReady) return new Response('not found', {status: 404});
      return Response.json({ok: true, data: clone(recoverView)});
    },
    watch: body => {
      env.watches.push(body);
      const view = clone(nb.reestablished_response);
      view.run_id = run;
      view.watch = {...view.watch, active: true, state: 'established',
        supervisor_id: body.supervisor_id,
        generation: body.supervisor_generation ?? 2,
        supervisor_generation: body.supervisor_generation ?? 2,
        exit_reason: null, exited_at: null, last_exit: null, interrupted: false};
      return Response.json({ok: true, data: view});
    },
    claim: body => {
      env.claims.push(body);
      return Response.json({ok: true, data: {...claimPacketFor(nb), sequence: 7}});
    },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取待恢复轮次');
    assert.equal(host.jobList().length, 0, '恢复查询失败时不得凭空建立监督');

    recoverReady = true;
    await tools.get('woai_run_director_workflow').execute(
      {action: 'recovery', run_id: run}, {agent: root, signal: AbortSignal.timeout(10000)});
    await until(() => env.watches.length === 1 && env.directorStreams.length === 1
      && host.jobList().length === 1, '监督作业或观察流没有建立', 8000);
    const job = host.jobList()[0];
    assert.equal(job.owner, rootId, '监督作业必须以树根/总负责人会话为 owner，负责人释放不会结束它');
    assert.match(String(job.label), /短剧监督/, '监督作业应可被插件事件识别');
    // 建立前先发一个无待领取任务的当前状态首帧：三条件（宿主可追踪、平台确认、首帧）齐备才建立。
    const firstFrame = clone(recoverView);
    firstFrame.status = 'running';
    firstFrame.sequence = 5;
    firstFrame.active = [];
    firstFrame.recovery_state = {...firstFrame.recovery_state, next_task: null, next_task_claimed: false};
    firstFrame.recovery = {...firstFrame.recovery, next_task: null, next_task_claimed: false};
    env.directorStreams[0].send(firstFrame);
    await until(async () => (await readWatcher(leadId, run))?.watcher?.supervisor_state === 'established',
      '首帧确认后监督没有建立');
    let {state, watcher} = await readWatcher(leadId, run);
    assert.equal(watcher.supervisor_state, 'established');
    assert.equal(watcher.supervisor_job_id, job.id);
    assert.equal(watcher.supervisor_job_owner, rootId, '监督归属写实际树根会话，不写死无主');
    assert.equal(watcher.supervisor_established_conditions?.host_job_service, true);
    assert.equal(watcher.supervisor_established_conditions?.host_job_tracked, true);
    assert.equal(watcher.supervisor_established_conditions?.platform_confirmed, true);
    assert.equal(watcher.supervisor_established_conditions?.first_snapshot, true);
    assert.equal(env.claims.length, 0, '第一帧状态到达前不应领取');
    assert.equal(env.watches[0].state, 'established');

    // 首帧后会先重放暂存稿；等重放完成（后续帧被处理）再开始长等待，避免把重放耗时算进等待观测。
    const pingFrame = clone(recoverView);
    pingFrame.status = 'running';
    pingFrame.sequence = 6;
    pingFrame.active = [];
    pingFrame.recovery_state = {...pingFrame.recovery_state, next_task: null, next_task_claimed: false};
    pingFrame.recovery = {...pingFrame.recovery, next_task: null, next_task_claimed: false};
    env.directorStreams.at(-1).send(pingFrame);
    await until(async () => (await readWatcher(leadId, run))?.watcher?.sequence === 6,
      '首帧后的重放没有结束，后续事件帧未被处理', 6000);

    // 有效监督存在时，负责人长等待放行；等待期间收到回执，业务变化记为 receipt_received。
    const waitPromise = runWait(host, lead, {callId: 'wait-supervised', timeoutMs: 60000,
      delayMs: 160, result: {value: {timedOut: true}}});
    // 等守卫登记等待记录后再送来回执帧，验证等待中的业务变化仍被登记。
    await sleep(40);
    const receiptFrame = clone(recoverView);
    receiptFrame.status = 'running';
    receiptFrame.sequence = 7;
    receiptFrame.active = [];
    receiptFrame.recovery_state = {...receiptFrame.recovery_state, next_task: null, next_task_claimed: false};
    receiptFrame.recovery = {...receiptFrame.recovery, next_task: null, next_task_claimed: false,
      last_receipt: {...receiptFrame.recovery.last_receipt, receipt_id: 'receipt-during-wait'}};
    env.directorStreams.at(-1).send(receiptFrame);
    const supervisedWait = await waitPromise;
    assert.equal(supervisedWait.denied, false, '有效监督下长等待不应被守卫拒绝');
    const supervised = await waitForWaitRecord(leadId, 'wait-supervised',
      item => item.ended_at && item.outcome === 'timeout', '有效监督下的等待没有结束记录');
    assert.equal(supervised.unattended, false);
    assert.equal(supervised.counted, true);
    assert.equal(supervised.supervisor_active_at_end, true);
    assert.equal(supervised.expected_responder.includes(authorId), true);
    assert.equal(supervised.associated_task?.task_id, 'rel2');
    assert.equal(supervised.last_business_change, 'receipt_received');
    assert.ok(supervised.started_at && supervised.ended_at, '等待记录必须有起止时间');
    assert.equal(supervised.timeout_ms, 60000);
    assert.equal(supervised.end_reason, 'timeout');

    // 负责人正常结束：宿主只终止它名下的作业；无主监督作业继续存活。
    const ownedJob = host.startOwnedJob(leadId);
    await host.releaseAgent(leadId);
    await until(() => host.jobLog.get(ownedJob)?.status === 'settled',
      '负责人释放时宿主没有终止其名下作业');
    assert.equal(host.jobLog.get(ownedJob).settleCause, 'teardown');
    assert.equal(host.jobList().some(item => item.id === job.id && item.status === 'running'), true,
      '无主监督作业不应随负责人释放被终止');
    ({state, watcher} = await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.last_event === 'dispatcher_released' ? current : null;
    }, '负责人释放没有留下可追踪记录'));

    // 负责人离线、树根在线：下一批状态到达后先由树根冷唤醒负责人，不直接领取、不重复派发。
    const reestablishedFrame = clone(nb.snapshot_after_reestablish);
    env.directorStreams[0].send(reestablishedFrame);
    await until(() => host.messages.some(item => item.from === rootId && item.to === leadId
      && item.text.includes('后台监督仍在运行')), '树根没有向离线负责人发出唤醒消息', 5000);
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.dispatcher_wake?.status === 'sent';
    }, '唤醒记录没有落盘');
    ({state, watcher} = await readWatcher(leadId, run));
    assert.equal(env.claims.length, 0, '负责人尚未回来时不得抢先领取');
    assert.equal(watcher.waiting_host?.reason_code, 'WAITING_DISPATCHER');
    assert.match(watcher.dispatcher_wake.mode, /root_wake_dispatcher/);
    assert.equal(host.messages.find(item => item.from === rootId && item.to === leadId
      && item.text.includes('后台监督仍在运行')).text.includes('回执仍按平台工具提交'), true);

    // 负责人被宿主冷恢复后继续作为派工方：只领取一次下一批，只发一次派工消息。
    await sleep(300);
    lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
    await host.emit('agent/created', {agent: lead});
    await until(() => env.claims.length === 1, '负责人回来后没有领取下一批', 6000);
    assert.equal(env.claims[0].task_id, 'rel2');
    assert.equal(env.claims[0].dispatcher, leadId);
    assert.equal(env.claims[0].conversation, leadId);
    assert.equal(env.claims[0].expected_sequence, 6);
    assert.ok(env.claims[0].supervisor_generation >= 2);
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.next_task_claimed === true ? current : null;
    }, '领取下一批后恢复记录没有标记 next_task_claimed');
    await until(() => host.messages.some(item => item.from === leadId && item.to === authorId),
      '领取下一批后没有向作者派工', 5000);
    assert.equal(env.fails.length, 0, '正常派工不应产生失败登记');
    assert.equal(env.submits.length, 0, '本段只核验领取与派工，不应重交旧稿');

    // 状态继续推进；树根是监督作业的 owner，树根释放会结束作业并留下待恢复事实，不重复领取同一批。
    const reclaimFrame = clone(nb.snapshot_after_reclaim);
    env.directorStreams[0].send(reclaimFrame);
    await sleep(80);
    await host.releaseAgent(rootId);
    await until(() => host.jobLog.get(job.id)?.status === 'settled',
      '树根释放后宿主没有结束树根名下的监督作业', 4000);
    assert.equal(host.jobLog.get(job.id).settleCause, 'teardown');
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.supervisor_state === 'exited'
        && current?.watcher?.waiting_host?.reason_code === 'HOST_SESSION_NOT_READY' ? current : null;
    }, '树根释放后没有登记监督退出与待恢复', 4000);
    assert.equal(env.claims.length, 1, '同一任务只应领取一次，不得重复派发');
    const authorMessages = host.messages.filter(item => item.to === authorId);
    assert.equal(authorMessages.length, 1, '同一作者同一任务只应收到一次派工消息');
    ({state, watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.last_receipt?.receipt_id, nb.snapshot_after_reclaim.receipts[0].receipt_id);
    assert.equal(watcher.status, 'running', '监督退出但轮次仍在运行时不得被记成完成');
    assert.ok(watcher.waiting_host?.next_action, '平台待办保留并写明下一次宿主事件再重建');

    // 下一次树根上线事件：按同一轮次重建监督、接管平台待办，不重复领取已领取任务。
    const rootAgain = host.addAgent({id: rootId, name: '总控'});
    await host.emit('agent/created', {agent: rootAgain});
    await until(() => registrations().length >= 2 && env.directorStreams.length >= 2
      && host.jobList().some(item => item.status === 'running' && item.owner === rootId),
    '树根重新上线后没有重建树根托管监督', 7000);
    env.directorStreams.at(-1).send(clone(nb.snapshot_after_reclaim));
    await until(async () => (await readWatcher(leadId, run))?.watcher?.supervisor_state === 'established',
      '树根上线重建后首帧没有确认监督建立', 4000);
    await sleep(180);
    assert.equal(env.claims.length, 1, '重建监督不得重复领取已领取的任务');
    assert.equal(host.messages.filter(item => item.to === authorId).length, 1,
      '重建监督不得重复派发同一任务');
    ({state, watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.status, 'running');
    assert.equal(watcher.waiting_host ?? null, null, '监督重建后应清除等待宿主记录');
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-2：插件重载接管旧无主监督作业，不新建第二条；作业结束不等于业务完成', async () => {
  const contractData = await contract();
  const nb = contractData.cases.next_batch;
  const run = 'run-next';
  const rootId = 'root-adopt';
  const leadId = 'chat';
  const authorId = 'author-1';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  const lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  host.addAgent({id: authorId, name: '写手', root: rootId});
  host.seedUnownedJob({id: 'job-old', label: '短剧监督 R7ADOPT'});
  const recoverView = clone(nb.recover_after_reclaim);
  const seed = watcherSeed({runId: run, runCode: recoverView.run_code, conversation: leadId,
    dispatcher: leadId, rootId, state: 'established', jobId: 'job-old',
    lastReceipt: recoverView.recovery?.last_receipt ?? null,
    nextTask: recoverView.recovery?.next_task ?? null});
  seed.supervisor_id = recoverView.supervisor?.supervisor_id ?? 'old-sup';
  seed.supervisor_generation = recoverView.supervisor?.generation ?? 2;
  await seedRecovery(leadId, [seed]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => {
      env.recoverCalls.push(body);
      return Response.json({ok: true, data: clone(recoverView)});
    },
    watch: body => { env.watches.push(body); return new Response('unexpected watch', {status: 500}); },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {...claimPacketFor(nb), sequence: 7}}); },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '重载后没有读取待恢复轮次');
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.adopted_after_reload ? current : null;
    }, '重载后没有接管旧无主监督作业', 5000);
    let {watcher} = await readWatcher(leadId, run);
    assert.equal(watcher.adopted_after_reload, true);
    assert.equal(watcher.supervisor_job_id, 'job-old');
    assert.equal(watcher.waiting_host, null);
    await sleep(350);
    assert.equal(host.jobList().filter(item => item.status === 'running').length, 1);
    assert.equal(host.jobList()[0].id, 'job-old', '重载后不应另起一条新的监督作业');
    assert.equal(env.watches.length, 0, '接管旧作业后不应再登记第二条监督');
    assert.equal(env.claims.length, 0, '重载不应重复领取已领取的下一批');
    assert.equal(host.messages.filter(item => item.to === authorId).length, 0, '重载不应重复派工');

    // 旧无主作业由生产者正常结束：只记录监督退出，不把作业结束当成业务完成，也不改写回执。
    host.finishJob('job-old', 'producer finished');
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.last_exit === 'job_completed' ? current : null;
    }, '旧监督作业结束后没有留下可追踪退出记录', 5000);
    ({watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.supervisor_state, 'exited');
    assert.equal(watcher.supervisor_exit_reason, 'job_completed');
    assert.equal(watcher.status, 'running', '业务仍未完成，不能因监督作业结束标记完成');
    assert.equal(watcher.last_receipt?.receipt_id, recoverView.recovery.last_receipt.receipt_id);
    assert.match(String(watcher.next_step), /平台待办与回执记录保留/);
    assert.equal(env.claims.length, 0);
    assert.equal(env.submits.length, 0, '监督作业结束不应重交稿件');
    assert.equal(env.checks.length, 0);
    assert.equal(env.corrects.length, 0);
    assert.equal(env.fails.length, 0);
    assert.equal(host.messages.filter(item => item.to === authorId).length, 0);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-3：重载找不到旧无主作业时登记等待宿主，不凭空新建监督或重复领取', async () => {
  const contractData = await contract();
  const nb = contractData.cases.next_batch;
  const run = 'run-next';
  const rootId = 'root-missing';
  const leadId = 'chat';
  await cleanupRecoveryFiles();
  const host = createHost();
  const recoverView = clone(nb.recover_after_exit);
  await seedRecovery(leadId, [watcherSeed({runId: run, runCode: recoverView.run_code,
    conversation: leadId, dispatcher: leadId, rootId, state: 'established', jobId: 'job-gone',
    lastReceipt: recoverView.recovery?.last_receipt ?? null,
    nextTask: recoverView.recovery?.next_task ?? null})]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
    watch: body => { env.watches.push(body); return Response.json({ok: true, data: {}}); },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {...claimPacketFor(nb), sequence: 6}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    // 负责人与树根都不在线：不重建监督，只登记等待宿主，保留旧作业缺失的退出事实。
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.supervisor_exit_reason === 'job_missing' ? current : null;
    }, '重载后没有记录旧监督作业缺失', 5000);
    let {watcher} = await readWatcher(leadId, run);
    assert.equal(watcher.supervisor_job_id, null);
    assert.equal(watcher.supervisor_exits.at(-1)?.exit, 'job_missing');
    assert.equal(watcher.supervisor_exits.at(-1)?.reason_code, 'JOB_MISSING');
    assert.match(String(watcher.next_step), /旧监督作业已不在/);
    assert.ok(watcher.waiting_host, '负责人与树根都不在线时必须登记等待宿主');
    assert.equal(watcher.next_step_owner, leadId);
    assert.equal(host.jobList().length, 0, '旧作业缺失时不得凭空新建监督作业');
    assert.equal(env.watches.length, 0);
    assert.equal(env.claims.length, 0);
    assert.equal(env.recoveryStreams.length, 0, '无人可执行时不应建立恢复观察流');

    // 下一次可用入口（树根上线）才重建监督；遇到旧作业缺失也不会重复领取已领取任务。
    const root = host.addAgent({id: rootId, name: '总控'});
    const lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
    const watchRoute = body => {
      env.watches.push(body);
      const view = adaptWatchResponse(nb.reestablished_response, body, {runId: run,
        runCode: recoverView.run_code, dispatcher: leadId});
      view.sequence = 6;
      return Response.json({ok: true, data: view});
    };
    globalThis.fetch = fetchMock(env, {
      recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
      watch: watchRoute,
      claim: body => { env.claims.push(body); return Response.json({ok: true, data: {...claimPacketFor(nb), sequence: 7}}); },
      fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    });
    // 新一次请求由树根触发：先冷唤醒负责人，再在负责人上线后重建监督。
    await host.emit('agent/created', {agent: root});
    await host.emit('agent/created', {agent: lead});
    await until(() => env.watches.filter(call => !call.dispatch_delivery && !call.author_started
      && call.state !== 'exited').length === 1 && host.jobList().length === 1,
    '下一次宿主事件后没有重建监督', 6000);
    await until(() => env.claims.length >= 1, '负责人上线后没有按平台待办领取下一批', 6000);
    await sleep(250);
    assert.equal(env.watches.filter(call => !call.dispatch_delivery && !call.author_started
      && call.state !== 'exited').length, 1,
    '重载后只应重建一条监督；派工投递事实复用原监督上报');
    assert.equal(env.claims.length, 1, '下一批只应领取一次');
    assert.equal(env.claims[0].task_id, 'rel2');
    assert.ok(env.claims[0].supervisor_generation >= 2);
    assert.equal(env.claims.some(item => item.task_id === 'rel1'), false,
      '已领取过的旧任务不得重复领取');
    ({watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.next_task_claimed, true);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-4：旧监督被平台判为中断后，新监督只跟踪已领取任务，收稿后才领取下一批', async () => {
  const contractData = await contract();
  const stale = contractData.cases.stale_detected;
  const nb = contractData.cases.next_batch;
  const run = 'run-stale';
  const runCode = stale.recover_view.run_code;
  const rootId = 'root-stale';
  const leadId = 'chat';
  const authorId = 'author-1';
  const rel1Code = stale.director_snapshot_after_watch.recovery?.lifecycle?.platform_accepted?.task_code;
  const rel2Code = stale.director_snapshot_after_watch.recovery?.next_task?.task_code;
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  const lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  host.addAgent({id: authorId, name: '写手', root: rootId});
  const recoverView = clone(stale.recover_view);
  await seedRecovery(leadId, [watcherSeed({runId: run, runCode: recoverView.run_code,
    conversation: leadId, dispatcher: leadId, rootId, state: 'exited',
    lastReceipt: null, nextTask: stale.director_snapshot_after_watch.recovery?.next_task ?? null,
    event: 'supervisor_exit'})]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
    watch: body => {
      env.watches.push(body);
      const view = adaptWatchResponse(stale.new_watch, body, {runId: run, runCode, dispatcher: leadId});
      view.sequence = 6;
      return Response.json({ok: true, data: view});
    },
    claim: body => {
      env.claims.push(body);
      const packet = {...claimPacketFor(nb), run_code: runCode, task_code: rel2Code, task_id: 'rel2',
        sequence: 7};
      return Response.json({ok: true, data: packet});
    },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.watches.length === 1 && env.directorStreams.length === 1
      && host.jobList().length === 1, '重连后没有重建监督', 8000);
    // 第一帧真实的“旧监督中断、rel1 仍在执行、rel2 待领取”状态：只跟踪 rel1，不重复领取也不派工。
    env.directorStreams.at(-1).send(clone(stale.director_snapshot_after_watch));
    await until(async () => {
      const current = await readWatcher(leadId, run);
      const tracked = current?.watcher?.existing_claims ?? [];
      return tracked.some(item => item.task_id === 'rel1') ? current : null;
    }, '新监督没有把已领取的 rel1 登记为只跟踪', 5000);
    await sleep(350);
    let {watcher} = await readWatcher(leadId, run);
    assert.equal(env.claims.length, 0, 'rel1 仍在执行时不得重复领取或领取其他任务'
      + `；实际领取=${JSON.stringify(env.claims.map(item => ({task: item.task_id, agent: item.dispatcher})))}
      监督=${JSON.stringify({state: watcher.supervisor_state, job: watcher.supervisor_job_id,
        next: watcher.next_task, claimed: watcher.next_task_claimed, tracked: watcher.tracked_claims})}`);
    assert.equal(host.messages.filter(item => item.to === authorId).length, 0,
      '不得向作者重复派发已在执行的 rel1');
    assert.match(String(watcher.next_step), /只跟踪、不重复领取或派发/);
    assert.equal(watcher.next_task?.task_id, 'rel2');

    // rel1 正式回执到达、rel2 成为唯一待领取任务：只领取一次 rel2，不重领 rel1。
    const receiptFrame = clone(nb.snapshot_after_receipt);
    receiptFrame.run_id = run;
    receiptFrame.code = runCode;
    receiptFrame.sequence = 7;
    receiptFrame.receipts = receiptFrame.receipts.map(item => ({...item,
      task_code: rel1Code ?? item.task_code}));
    receiptFrame.recovery = {...receiptFrame.recovery,
      next_task: {...receiptFrame.recovery.next_task, task_id: 'rel2', task_code: rel2Code,
        state: 'ready', claimed: false}};
    if (receiptFrame.recovery?.lifecycle?.receipt_received?.task_id === 'rel1') {
      receiptFrame.recovery.lifecycle.receipt_received = {...receiptFrame.recovery.lifecycle.receipt_received,
        task_code: rel1Code ?? receiptFrame.recovery.lifecycle.receipt_received.task_code};
    }
    if (receiptFrame.recovery?.lifecycle?.platform_accepted?.task_id === 'rel1') {
      receiptFrame.recovery.lifecycle.platform_accepted = {...receiptFrame.recovery.lifecycle.platform_accepted,
        task_code: rel1Code ?? receiptFrame.recovery.lifecycle.platform_accepted.task_code};
    }
    if (Array.isArray(receiptFrame.dispatch_bindings)) {
      receiptFrame.dispatch_bindings = receiptFrame.dispatch_bindings.map(item => ({
        ...item, run_id: run, run_code: runCode,
        task_code: item.task_id === 'rel2' ? rel2Code : (rel1Code ?? item.task_code)}));
    }
    if (receiptFrame.dispatch_binding) {
      receiptFrame.dispatch_binding = {...receiptFrame.dispatch_binding, run_id: run, run_code: runCode,
        task_code: receiptFrame.dispatch_binding.task_id === 'rel2' ? rel2Code : rel1Code};
    }
    env.directorStreams.at(-1).send(receiptFrame);
    await until(() => env.claims.length === 1, 'rel1 收稿后没有领取 rel2', 6000);
    await until(() => host.messages.some(item => item.to === authorId), '领取 rel2 后没有派工', 5000);
    await sleep(250);
    assert.equal(env.claims.length, 1, 'rel2 只应领取一次');
    assert.equal(env.claims[0].task_id, 'rel2');
    assert.equal(env.claims[0].expected_sequence, 7);
    assert.equal(env.claims.some(item => item.task_id === 'rel1'), false);
    assert.equal(host.messages.filter(item => item.to === authorId).length, 1);
    ({watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.next_task_claimed, true);
    assert.equal(watcher.last_receipt?.task_id, 'rel1');
    assert.equal(env.fails.length, 0);
    assert.equal(env.submits.length, 0);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-5：负责人离线时迟到的正文只按已收稿保留，不重写、不重交、不重开审核', async () => {
  const contractData = await contract();
  const late = contractData.cases.late_delivery;
  const run = 'run-late-delivery';
  const rootId = 'root-late';
  const leadId = 'chat';
  const authorId = 'author-1';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  host.addAgent({id: authorId, name: '写手', root: rootId});
  // 负责人 chat 离线，只有树根在线；迟到正文已由平台收下并签发回执。
  const recoverView = clone(late.recover_after_receipt);
  const lastReceipt = recoverView.recovery.last_receipt;
  await seedRecovery(leadId, [watcherSeed({runId: run, runCode: recoverView.run_code,
    conversation: leadId, dispatcher: leadId, rootId, state: 'exited', event: 'receipt_received',
    lastReceipt, nextTask: null})]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
    watch: body => {
      env.watches.push(body);
      return Response.json({ok: true, data: adaptWatchResponse(late.late_watch, body, {
        runId: run, runCode: recoverView.run_code, dispatcher: leadId})});
    },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {}}); },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取已收稿轮次');
    await tools.get('woai_run_director_workflow').execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(10000)});
    await until(() => env.watches.length === 1 && env.directorStreams.length === 1
      && host.jobList().length === 1, '负责人离线时没有建立接管监督', 7000);
    env.directorStreams.at(-1).send(clone(late.snapshot_after_receipt));
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.last_event === 'status' ? current : null;
    }, '已收稿状态没有进入恢复记录', 5000);
    await sleep(300);
    const {watcher} = await readWatcher(leadId, run);
    assert.equal(watcher.status, 'running', '已收稿但有后续审核时轮次不得被记成完成');
    assert.equal(watcher.last_receipt?.receipt_id, lastReceipt.receipt_id);
    assert.equal(watcher.last_receipt?.task_id, 'rel1');
    assert.equal(watcher.next_task, null, '迟到收稿后没有新的待办任务');
    assert.equal(env.claims.length, 0, '不应为已收稿任务重新领取或派工');
    assert.equal(host.messages.filter(item => item.to === authorId).length, 0,
      '不应要求作者重写或重交已收下的正文');
    assert.equal(env.submits.length, 0, '不得重复提交或重写正文');
    assert.equal(env.checks.length, 0, '迟到收稿不得重跑审核预检');
    assert.equal(env.corrects.length, 0, '迟到收稿不得走纠正补交');
    assert.equal(env.fails.length, 0, '迟到收稿不得把任务判失败');
    // 平台侧事实：回执与监督状态分离，重复提交已被 409/403 拒绝且只保留一份回执。
    assert.equal(late.receipt.supervision_separate, true);
    assert.equal(late.tasks[0].has_receipt, true);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-6：无订阅者时通知保留落盘，按已确认位置续接，负责人回来只送达一次', async () => {
  const contractData = await contract();
  const late = contractData.cases.late_delivery;
  const run = 'run-late-delivery';
  const rootId = 'root-notify';
  const leadId = 'chat';
  await cleanupRecoveryFiles();
  const host = createHost();
  let root = host.addAgent({id: rootId, name: '总控'});
  let lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  const recoverView = clone(late.recover_after_receipt);
  // 起始回包尚未带回执：回执稍后在负责人与树根都不在线时经恢复通道到达。
  recoverView.recovery = {...recoverView.recovery, last_receipt: null};
  if (recoverView.recovery.lifecycle?.receipt_received) {
    recoverView.recovery.lifecycle.receipt_received = {at: null, known: false, receipt_id: null,
      task_id: null, task_code: null, agent: null};
  }
  const seed = watcherSeed({runId: run, runCode: recoverView.run_code, conversation: leadId,
    dispatcher: leadId, rootId, state: 'exited', lastReceipt: null, nextTask: null,
    event: 'supervisor_exit'});
  await seedRecovery(leadId, [seed]);
  const env = createEnv();
  const routes = {
    recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
    watch: body => {
      env.watches.push(body);
      return Response.json({ok: true, data: adaptWatchResponse(late.late_watch, body, {
        runId: run, runCode: recoverView.run_code, dispatcher: leadId})});
    },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  };
  globalThis.fetch = fetchMock(env, routes);
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取待恢复轮次');
    await tools.get('woai_run_director_workflow').execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(10000)});
    await until(() => env.watches.length === 1 && env.directorStreams.length === 1
      && host.jobList().length === 1, '恢复通道没有建立', 7000);

    // 负责人与树根都离开：无订阅者，回执通知必须保留在待查看列表，不得声称已送达。
    await host.releaseAgent(leadId);
    await host.releaseAgent(rootId);
    await until(() => host.agents.size === 0, '模拟宿主未进入无人在线状态');
    await sleep(120);
    const messagesBeforeReceipt = host.messages.length;
    const receiptFrame = clone(late.snapshot_after_receipt);
    receiptFrame.event = 'receipt_received';
    receiptFrame.cursor = 'evt-receipt-1';
    receiptFrame.source = 'recovery';
    receiptFrame.dispatcher = leadId;
    receiptFrame.at = new Date().toISOString();
    env.recoveryStreams.at(-1).send(receiptFrame);
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return (current?.watcher?.notifications ?? []).some(item => item.kind === 'receipt_received')
        ? current : null;
    }, '无订阅者时回执通知没有落盘', 5000);
    let {watcher} = await readWatcher(leadId, run);
    let notice = watcher.notifications.find(item => item.kind === 'receipt_received');
    assert.equal(notice.delivery, 'pending');
    assert.equal(notice.delivered_at, null);
    assert.equal(watcher.pending_notifications.some(item => item.kind === 'receipt_received'), true);
    assert.equal(host.messages.length, messagesBeforeReceipt,
      '无人在线时不应产生新消息或把通知记成已送达');
    assert.equal(watcher.last_receipt?.receipt_id, receiptFrame.recovery.last_receipt.receipt_id);

    // 观察流断开后从最后一次确认位置续接，不能从旧位置重放或漏掉已确认事件。
    env.recoveryStreams.at(-1).close();
    await until(() => env.recoveryBodies.length >= 2
      && env.recoveryBodies.at(-1).since === 'evt-receipt-1', '重连没有从最后确认位置续接', 6000);

    // 负责人先回来，再让树根回来：待查看通知只送达一次，不重复记通知条目。
    lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
    await host.emit('agent/created', {agent: lead});
    root = host.addAgent({id: rootId, name: '总控'});
    await host.emit('agent/created', {agent: root});
    await sleep(250);
    // 从最后确认位置续接后重放同一回执事件：待查看通知此时才送达，且不得新增条目或重复发送。
    env.recoveryStreams.at(-1).send(receiptFrame);
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return (current?.watcher?.notifications ?? []).some(item => item.kind === 'receipt_received'
        && item.delivered_at) ? current : null;
    }, '负责人回来后待查看通知没有送达', 6000);
    env.recoveryStreams.at(-1).send(receiptFrame);
    await sleep(400);
    ({watcher} = await readWatcher(leadId, run));
    const receiptNotices = watcher.notifications.filter(item => item.kind === 'receipt_received');
    assert.equal(receiptNotices.length, 1, '同一回执只应有一条通知记录');
    notice = receiptNotices[0];
    assert.ok(notice.delivered_at, '负责人回来后通知应标记已送达');
    assert.equal(notice.delivery, 'root_message');
    assert.equal(notice.delivery_target, leadId);
    assert.equal(watcher.pending_notifications.some(item => item.kind === 'receipt_received'), false);
    const receiptMessages = host.messages.filter(item => item.to === leadId
      && item.text.includes('已取得正式回执'));
    assert.equal(receiptMessages.length, 1, '同一回执通知只应送达一次');
    assert.equal(env.claims.length, 0);
    assert.equal(env.submits.length, 0);
    assert.equal(env.checks.length, 0);
    assert.equal(env.fails.length, 0);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-7：接管后只由当前调度者接收监督通知，其他轮次/其他集消息不产生通知或推进', async () => {
  const contractData = await contract();
  const late = contractData.cases.late_delivery;
  const run = 'run-take';
  const runCode = late.recover_after_receipt.run_code;
  const rootId = 'root-take';
  const leadId = 'chat';
  const newLeadId = 'sub-1';
  const authorId = 'author-1';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  const lead = host.addAgent({id: leadId, name: '原负责人', root: rootId});
  const newLead = host.addAgent({id: newLeadId, name: '接手负责人', root: rootId});
  host.addAgent({id: authorId, name: '写手', root: rootId});
  const recoverView = clone(late.recover_after_receipt);
  recoverView.run_id = run;
  recoverView.run_code = runCode;
  recoverView.recovery = {...recoverView.recovery, last_receipt: null};
  if (recoverView.recovery.lifecycle?.receipt_received) {
    recoverView.recovery.lifecycle.receipt_received = {at: null, known: false, receipt_id: null,
      task_id: null, task_code: null, agent: null};
  }
  await seedRecovery(leadId, [watcherSeed({runId: run, runCode, conversation: leadId,
    dispatcher: leadId, rootId, state: 'exited', lastReceipt: null, nextTask: null,
    event: 'supervisor_exit'})]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
    watch: body => {
      env.watches.push(body);
      const dispatcher = env.watches.length > 1 ? newLeadId : leadId;
      return Response.json({ok: true, data: adaptWatchResponse(late.late_watch, body, {
        runId: run, runCode, dispatcher})});
    },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取待恢复轮次');
    await tools.get('woai_run_director_workflow').execute({action: 'recovery', run_id: run},
      {agent: root, signal: AbortSignal.timeout(10000)});
    await until(() => env.watches.length === 1 && env.directorStreams.length === 1
      && host.jobList().length === 1, '原调度者监督没有建立', 7000);
    const oldJob = host.jobList()[0].id;

    // 平台接管：旧监督退出，新调度者 sub-1 接手；后续观察与通知只归当前调度者。
    const messagesBeforeTakeover = host.messages.length;
    const takeoverFrame = {event: 'takeover', run_id: run, run_code: runCode,
      dispatcher: newLeadId, status: 'running', cursor: 'evt-takeover-1', source: 'recovery',
      takeover_generation: 1,
      recovery: {...clone(late.recover_after_receipt.recovery), dispatcher: newLeadId,
        responsible: {...(late.recover_after_receipt.recovery.responsible ?? {}), dispatcher: newLeadId},
        last_receipt: null},
      lifecycle: clone(late.recover_after_receipt.recovery.lifecycle)};
    env.recoveryStreams.at(-1).send(takeoverFrame);
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.dispatcher === newLeadId && env.watches.length >= 2
        && host.jobList().some(item => item.status === 'running') ? current : null;
    }, '接管后没有切到新调度者并重建监督', 8000);
    await sleep(350);
    let {watcher} = await readWatcher(leadId, run);
    assert.equal(watcher.dispatcher, newLeadId);
    assert.equal(watcher.owner, newLeadId);
    assert.equal(host.jobLog.get(oldJob)?.status === 'running', false, '旧监督作业应随接管退出');
    const activeJobs = host.jobList().filter(item => item.status === 'running');
    assert.equal(activeJobs.length, 1, '接管后只能有一条有效监督作业');
    assert.notEqual(activeJobs[0].id, oldJob);
    assert.ok(env.watches[1].dispatcher === newLeadId || env.watches[1].parent === newLeadId
      || env.watches[1].supervisor_id, '第二条监督应由新调度者登记');
    const afterTakeover = host.messages.slice(messagesBeforeTakeover);
    assert.equal(afterTakeover.filter(item => item.to === leadId).length, 0,
      '接管后不得再把监督通知发给原调度者');
    assert.ok(afterTakeover.some(item => item.to === newLeadId && /监督|接管/.test(item.text)),
      '接管后的监督通知应只发给当前调度者');
    assert.equal(env.claims.length, 0, '接管本身不应领取或重复派工');
    assert.equal(host.messages.filter(item => item.to === authorId).length, 0);

    // 其他轮次/其他集的消息即使送达同一通道，也不得变成当前轮次的进度或通知。
    const messagesBeforeOther = host.messages.length;
    env.recoveryStreams.at(-1).send({event: 'task_claimed', run_id: 'run-other',
      run_code: 'OTHER1', episode_id: 'episode-other', dispatcher: leadId, task_id: 'other-1',
      task_code: 'OTH1', status: 'running', cursor: 'other-1', source: 'recovery',
      recovery: {state: 'ready', status: 'running', auto_resume_allowed: false, blocked_by: [],
        next_task: {task_id: 'other-1', task_code: 'OTH1', agent: 'author-1', state: 'claimed'}}});
    await sleep(450);
    assert.equal(host.messages.length, messagesBeforeOther,
      '其他轮次/其他集的消息不得向当前成员产生通知');
    ({watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.next_task_claimed, false, '其他轮次的任务不得写成当前轮次已领取');
    assert.equal(env.claims.length, 0, '其他轮次消息不得触发当前轮次领取');
    assert.equal(watcher.notifications.some(item => item.run_id === 'run-other'), false,
      '当前负责人的通知里不得混入其他轮次');
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-8：等待诊断区分无人可等、短等超时、作者在跑、结果未知与用户打断', async () => {
  const run = 'run-wait';
  const runCode = 'WAIT56';
  const rootId = 'root-wait';
  const leadId = 'chat';
  const authorId = 'author-1';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  const lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  const seed = watcherSeed({runId: run, runCode, conversation: leadId, dispatcher: leadId,
    rootId, state: 'exited', event: 'receipt_received',
    nextTask: {task_id: 'rel2', task_code: 'NEXT56', name: '下一场', phase: 'release',
      agent: authorId, state: 'ready', claimed: false}});
  await seedRecovery(leadId, [seed]);
  const env = createEnv();
  // 恢复查询不可用：监督不会自动重建，作者也不在线，用来观察“无人可等”的等待诊断。
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return new Response('not found', {status: 404}); },
    watch: body => { env.watches.push(body); return new Response('unexpected', {status: 500}); },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取待恢复轮次');

    // 1) 长等待、无作者、无监督、无待恢复：守卫直接拒绝，并说明原因与可执行下一步。
    const denied = await runWait(host, lead, {callId: 'wait-denied', timeoutMs: 90000});
    assert.equal(denied.denied, true, '无人可等的长等待应被拒绝');
    assert.match(denied.reason, /WAIT_UNATTENDED/);
    assert.match(denied.reason, /不会被任务、成员或回执变化唤醒/);
    assert.match(denied.reason, /30 秒以内/);
    assert.equal(denied.info?.code, 'DIRECTOR_WAIT_UNATTENDED');
    assert.equal(denied.info?.reason, 'NO_AUTHOR_NO_SUPERVISOR_NO_RECOVERY');
    const deniedRecord = await waitForWaitRecord(leadId, 'wait-denied',
      item => item.ended_at && item.outcome === 'guard_denied', '长等待被拒绝后没有等待记录');
    assert.equal(deniedRecord.end_reason, 'unattended_leader_wait');
    assert.equal(deniedRecord.guard_reason, 'NO_AUTHOR_NO_SUPERVISOR_NO_RECOVERY');
    assert.equal(deniedRecord.unattended, true);
    assert.equal(deniedRecord.counted, true);
    assert.equal(deniedRecord.timeout_ms, 90000);
    assert.ok(deniedRecord.started_at && deniedRecord.ended_at);
    assert.ok(deniedRecord.expected_responder.includes(authorId));
    assert.equal(deniedRecord.associated_task?.task_id, 'rel2');
    assert.equal(deniedRecord.last_business_change, 'receipt_received');

    // 2) 短等（30 秒以内）放行；无人可等导致超时，计入无执行者等待时长。
    const shortWait = await runWait(host, lead, {callId: 'wait-short', timeoutMs: 30000,
      delayMs: 30, result: {value: {timedOut: true}}});
    assert.equal(shortWait.denied, false, '短等不应被长等守卫拒绝');
    const shortRecord = await waitForWaitRecord(leadId, 'wait-short',
      item => item.ended_at, '短等没有结束记录');
    assert.equal(shortRecord.outcome, 'timeout');
    assert.equal(shortRecord.end_reason, 'timeout');
    assert.equal(shortRecord.unattended, true, '无作者、无监督的超时应标记无人值守');
    assert.equal(shortRecord.counted, true);
    assert.ok(shortRecord.unattended_ms >= 0);
    assert.equal(shortRecord.author_running_at_end, false);
    assert.equal(shortRecord.supervisor_active_at_end, false);
    assert.equal(shortRecord.interrupted, false);

    // 3) 作者在跑：长等待放行，消息返回与超时分开记账，不标记无人值守。
    const author = host.addAgent({id: authorId, name: '写手', root: rootId});
    await sleep(120);
    const longWithAuthor = await runWait(host, lead, {callId: 'wait-author', timeoutMs: 90000,
      delayMs: 30, result: {value: {timedOut: false}}});
    assert.equal(longWithAuthor.denied, false, '有作者在跑时长等待应放行');
    const authorRecord = await waitForWaitRecord(leadId, 'wait-author',
      item => item.ended_at, '作者在跑时的等待没有结束记录');
    assert.equal(authorRecord.outcome, 'message');
    assert.equal(authorRecord.end_reason, 'message');
    assert.equal(authorRecord.unattended, false);
    assert.equal(authorRecord.counted, true);
    assert.equal(authorRecord.author_running_at_start, true);
    assert.equal(authorRecord.expected_responder.includes(authorId), true);

    // 4) 没有可靠结束证据：明确记为未知，不能猜成超时、消息或用户打断。
    const unknownWait = await runWait(host, lead, {callId: 'wait-unknown', timeoutMs: 30000,
      delayMs: 20, result: {}});
    assert.equal(unknownWait.denied, false);
    const unknownRecord = await waitForWaitRecord(leadId, 'wait-unknown',
      item => item.ended_at, '未知结束的等待没有记录');
    assert.equal(unknownRecord.outcome, 'unknown');
    assert.equal(unknownRecord.end_reason, 'no_wait_result_evidence');
    assert.equal(unknownRecord.unattended, false);

    // 5) 用户打断与超时分开：即使记录先被回合结束事件关闭，也不计入无人值守。
    const interrupted = await runWait(host, lead, {callId: 'wait-interrupt', timeoutMs: 90000,
      delayMs: 40, interruptEvent: {type: 'turn/end',
        reason: {kind: 'aborted', reason: {kind: 'user'}}}});
    assert.equal(interrupted.denied, false);
    const interruptRecord = await waitForWaitRecord(leadId, 'wait-interrupt',
      item => item.ended_at, '用户打断的等待没有记录');
    assert.equal(interruptRecord.outcome, 'user_interrupt');
    assert.equal(interruptRecord.end_reason, 'user_interrupt');
    assert.equal(interruptRecord.interrupted, true);
    assert.equal(interruptRecord.unattended, false);
    assert.equal(interruptRecord.counted, true);

    // 恢复工具输出汇总：各类结束原因分开计数，未结束/未知不会被算成已完成或无人等待。
    const overview = await tools.get('woai_run_director_workflow').execute(
      {action: 'recovery', run_id: run}, {agent: lead, signal: AbortSignal.timeout(10000)});
    const result = overview.result ?? overview;
    assert.ok(Array.isArray(result.waits), '恢复工具没有返回等待记录');
    const summary = result.wait_summary;
    assert.equal(summary.total, 5);
    assert.equal(summary.guard_denied, 1);
    assert.equal(summary.timeouts, 1);
    assert.equal(summary.messages, 1);
    assert.equal(summary.unknown, 1);
    assert.equal(summary.user_interrupts, 1);
    assert.equal(summary.unattended, 2, '仅无作者无监督的长等拒绝与短等超时计入无人值守');
    assert.ok(summary.unattended_ms >= 0);
    const timeoutRecord = result.waits.find(item => item.call_id === 'wait-short');
    assert.ok(timeoutRecord.started_at && timeoutRecord.ended_at);
    assert.equal(timeoutRecord.expected_responder.includes(authorId), true);
    assert.equal(timeoutRecord.expected_responders[0].agent, authorId);
    assert.equal(timeoutRecord.associated_task?.task_id, 'rel2');
    assert.equal(timeoutRecord.last_business_change, 'receipt_received');
    assert.ok(timeoutRecord.last_business_change_at);
    assert.equal(timeoutRecord.role, 'leader');
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-9：用户叫停保持暂停与阻塞原因，不因恢复查询自动解锁或重建监督', async () => {
  const contractData = await contract();
  const stop = contractData.cases.user_stop_and_manual_stop;
  const recoverView = clone(stop.user_stop_recover);
  const run = recoverView.run_id ?? 'run-stop';
  const rootId = 'root-stop';
  const leadId = 'chat';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  const lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  await seedRecovery(leadId, [watcherSeed({runId: run, runCode: recoverView.run_code,
    conversation: leadId, dispatcher: leadId, rootId, state: 'exited',
    lastReceipt: null, nextTask: stop.user_stop_waiting?.task_id ? {
      task_id: stop.user_stop_waiting.task_id,
      task_code: stop.user_stop_waiting.task_code ?? null,
      agent: 'author-1', state: 'ready', claimed: false} : null,
    event: 'run_paused'})]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return Response.json({ok: true, data: clone(recoverView)}); },
    watch: body => { env.watches.push(body); return new Response('unexpected watch', {status: 500}); },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {}}); },
    submit: body => { env.submits.push(body); return Response.json({ok: true, data: {}}); },
    check: body => { env.checks.push(body); return Response.json({ok: true, data: {}}); },
    fail: body => { env.fails.push(body); return Response.json({ok: true, data: {}}); },
    correct: body => { env.corrects.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取用户叫停轮次');
    await tools.get('woai_run_director_workflow').execute({action: 'recovery', run_id: run},
      {agent: lead, signal: AbortSignal.timeout(10000)});
    await until(async () => {
      const current = await readWatcher(leadId, run);
      return current?.watcher?.supervisor_blocked ? current : null;
    }, '用户叫停后没有记录阻塞原因', 6000);
    await sleep(350);
    let {watcher} = await readWatcher(leadId, run);
    assert.equal(watcher.status, 'paused', '用户叫停必须保持暂停，不得改写成运行中');
    assert.equal(watcher.active, true, '暂停轮次仍保留待恢复身份');
    assert.ok(Array.isArray(watcher.blocked_by) && watcher.blocked_by.includes('USER_STOPPED'),
      '用户叫停必须保留 USER_STOPPED 阻塞原因');
    assert.equal(watcher.supervisor_blocked?.reason_code, 'USER_STOPPED');
    assert.match(String(watcher.supervisor_blocked?.reason), /不自动解锁|需用户或当前调度者明确继续/);
    assert.equal(host.jobList().length, 0, '用户叫停不得自动重建监督作业');
    assert.equal(env.watches.length, 0, '用户叫停不得自动登记新监督');
    assert.equal(env.claims.length, 0);
    assert.equal(env.submits.length, 0);
    assert.equal(env.checks.length, 0);
    assert.equal(env.corrects.length, 0);

    // 再次查询恢复：仍返回暂停/阻止与下一步，不把“查一次”当成用户继续。
    const overview = await tools.get('woai_run_director_workflow').execute(
      {action: 'recovery', run_id: run}, {agent: lead, signal: AbortSignal.timeout(10000)});
    const result = overview.result ?? overview;
    await sleep(300);
    ({watcher} = await readWatcher(leadId, run));
    assert.equal(watcher.status, 'paused');
    assert.equal(watcher.supervisor_blocked?.reason_code, 'USER_STOPPED');
    assert.equal(host.jobList().length, 0);
    assert.equal(env.watches.length, 0);
    assert.equal(env.claims.length, 0);
    assert.equal(env.fails.length, 0);
    assert.equal(result.runs?.[0]?.status, 'paused');
    assert.ok((result.runs?.[0]?.blocked_by ?? []).includes('USER_STOPPED'));
    assert.ok(result.next_action && /继续|叫停|暂停|阻止|不自动/.test(result.next_action),
      `恢复查询应给出暂停/继续下一步：${result.next_action}`);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

scenario('任务56-10：手动停止监督后长等待被守卫拒绝，短等超时计入无人值守', async () => {
  const run = 'run-manual';
  const runCode = 'MAN56';
  const rootId = 'root-manual';
  const leadId = 'chat';
  await cleanupRecoveryFiles();
  const host = createHost();
  const root = host.addAgent({id: rootId, name: '总控'});
  const lead = host.addAgent({id: leadId, name: '分集负责人', root: rootId});
  const seed = watcherSeed({runId: run, runCode, conversation: leadId, dispatcher: leadId,
    rootId, state: 'exited', event: 'supervisor_exit',
    nextTask: {task_id: 'rel1', task_code: 'TASK56', name: '原稿放行', phase: 'release',
      agent: 'author-1', state: 'ready', claimed: false}});
  seed.manual_stop = {at: new Date().toISOString(), by: leadId, reason: '用户要求停止监督'};
  seed.supervisor_exit_reason = 'manual_stop';
  seed.next_step = '监督已手动停止；待办保留，需明确恢复事件后继续';
  await seedRecovery(leadId, [seed]);
  const env = createEnv();
  globalThis.fetch = fetchMock(env, {
    recover: body => { env.recoverCalls.push(body); return new Response('not found', {status: 404}); },
    watch: body => { env.watches.push(body); return new Response('unexpected', {status: 500}); },
    claim: body => { env.claims.push(body); return Response.json({ok: true, data: {}}); },
  });
  const {apply} = await freshPlugin();
  const tools = applyPlugin(apply, host);
  try {
    await until(() => env.recoverCalls.length >= 1, '插件启动时没有读取手动停止轮次');
    // 手动停止后没有作者也没有有效监督：长等待应说明“已手动停止、待办保留”，不能静默空等。
    const denied = await runWait(host, lead, {callId: 'manual-denied', timeoutMs: 90000});
    assert.equal(denied.denied, true);
    assert.match(denied.reason, /WAIT_UNATTENDED/);
    assert.match(denied.reason, /已手动停止、待办保留/);
    assert.match(denied.reason, /30 秒以内/);
    assert.equal(denied.info?.code, 'DIRECTOR_WAIT_UNATTENDED');
    assert.equal(denied.info?.reason, 'SUPERVISOR_MANUAL_STOP');
    const deniedRecord = await waitForWaitRecord(leadId, 'manual-denied',
      item => item.ended_at && item.outcome === 'guard_denied', '手动停止长等被拒绝后没有记录');
    assert.equal(deniedRecord.guard_reason, 'SUPERVISOR_MANUAL_STOP');
    assert.equal(deniedRecord.unattended, true);
    assert.equal(deniedRecord.counted, true);
    assert.ok(deniedRecord.expected_responder.includes('author-1'));
    assert.equal(deniedRecord.associated_task?.task_id, 'rel1');
    assert.equal(host.jobList().length, 0, '手动停止后不得自动重建监督');
    assert.equal(env.watches.length, 0);
    assert.equal(env.claims.length, 0);

    const shortWait = await runWait(host, lead, {callId: 'manual-short', timeoutMs: 30000,
      delayMs: 25, result: {value: {timedOut: true}}});
    assert.equal(shortWait.denied, false);
    const shortRecord = await waitForWaitRecord(leadId, 'manual-short',
      item => item.ended_at, '手动停止后的短等没有记录');
    assert.equal(shortRecord.outcome, 'timeout');
    assert.equal(shortRecord.unattended, true);
    assert.equal(shortRecord.counted, true);
    assert.ok(shortRecord.unattended_ms >= 0);
    const overview = await tools.get('woai_run_director_workflow').execute(
      {action: 'recovery', run_id: run}, {agent: lead, signal: AbortSignal.timeout(10000)});
    const result = overview.result ?? overview;
    assert.equal(result.wait_summary.guard_denied, 1);
    assert.equal(result.wait_summary.timeouts, 1);
    assert.equal(result.wait_summary.unattended, 2);
    await sleep(250);
    assert.equal(host.jobList().length, 0);
    assert.equal(env.watches.length, 0);
  } finally {
    await cleanupHarness(env, host, run);
  }
});

// 直接以 `node tests/test_drama_supervision_harness.mjs --scenario=N` 运行时只执行一个场景；
// 正常 `node --test` 时由父进程为每个场景单独拉起子进程，测试名与报告仍由 node:test 输出。
const scenarioArg = process.argv.find(arg => arg.startsWith('--scenario='));
if (scenarioArg) {
  const index = Number(scenarioArg.slice('--scenario='.length));
  const item = scenarios[index];
  if (!item) {
    console.error(`未知场景编号：${scenarioArg}`);
    process.exit(2);
  }
  try {
    await item.fn();
    process.exit(0);
  } catch (error) {
    console.error(error?.stack ?? error);
    process.exit(1);
  }
} else {
  for (const [index, item] of scenarios.entries()) {
    test(item.name, () => {
      const result = spawnSync(process.execPath,
        [fileURLToPath(import.meta.url), `--scenario=${index}`],
        {stdio: 'inherit', timeout: 180000});
      if (result.error) throw result.error;
      assert.equal(result.status, 0, `${item.name} 子进程失败（退出码 ${result.status}，信号 ${result.signal ?? '无'}）`);
    });
  }
}

