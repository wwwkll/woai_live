import {createHash, randomUUID} from 'node:crypto';
import {open, readFile, readdir, rename, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

export const name = 'woai-drama-pipeline';
export const inject = ['tools'];

const spool = fileURLToPath(new URL('../temp/', import.meta.url));
const runPattern = /^drama-pipeline-[a-f0-9]{32}$/;
const taskPattern = /^[a-f0-9]{32}$/;
const objectSchema = {type: 'object', properties: {}, additionalProperties: true};

function pendingPrefix(runId) {
  if (!runPattern.test(runId)) throw new Error('无效的导演工作流编号');
  return `${runId}-receipt-`;
}

async function saveBatchDelivery(status) {
  const batch = status.documents?.batch_delivery;
  if (status.stage !== 'image_prepare' || status.status !== 'released' || !batch) return status;
  if (!runPattern.test(status.run_id)) throw new Error('生图批次编号不正确');
  const base = join(spool, `生图批次-${status.run_id}`);
  const files = {script: `${base}.ps1`, instructions: `${base}-说明.md`};
  await Promise.all(Object.keys(files).map(async key => {
    const temporary = `${files[key]}.${randomUUID()}.tmp`;
    try {
      await writeFile(temporary, batch[key], {encoding: 'utf8', flag: 'wx'});
      await rename(temporary, files[key]);
    } finally {
      await unlink(temporary).catch(error => { if (error.code !== 'ENOENT') throw error; });
    }
  }));
  return {...status, documents: {...status.documents, batch_delivery: {...batch, files}}};
}

async function saveSubmission(runId, submission) {
  if (!taskPattern.test(submission.task_id)) throw new Error('无效的导演任务编号');
  const hash = createHash('sha256').update(JSON.stringify(submission.result)).digest('hex');
  const file = join(spool, `${pendingPrefix(runId)}${submission.task_id}-${hash}.json`);
  const temporary = `${file}.${randomUUID()}.tmp`;
  const handle = await open(temporary, 'wx');
  try {
    await handle.writeFile(JSON.stringify(submission), 'utf8');
    await handle.sync();
  } finally {
    await handle.close();
  }
  try {
    await rename(temporary, file);
  } catch (error) {
    await unlink(temporary).catch(() => {});
    if (!['EEXIST', 'EPERM'].includes(error.code) ||
        JSON.stringify(JSON.parse(await readFile(file, 'utf8'))) !== JSON.stringify(submission)) throw error;
  }
  return file;
}

async function* eventFrames(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) return;
      pending += value;
      let boundary;
      while ((boundary = pending.indexOf('\n\n')) !== -1) {
        const frame = pending.slice(0, boundary);
        pending = pending.slice(boundary + 2);
        if (frame.startsWith('data: ')) yield JSON.parse(frame.slice(6));
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export function taskMessage(runId, conversation, task) {
  const review = `只独立审核当前条款。交 clause（固定写 "${task.clause?.number}"）、verdict（pass / issues / not_applicable）、reason 和 issues。每条问题写 location、evidence、change。通过或不适用时 issues 为空列表。`;
  const world = `交 outputs 中的两个对象。${task.outputs[0]}含 assets 和 relations 两个列表。每项资产写 name、type，新资产还写 description、initial_state，概念资产填 abstract: true。沿用资产写已有档案的 profile_id，保留已有说明和初始状态；有变化填 episode_end_state。每条关联写 from、to（使用资产的 name）、label、description。${task.outputs[1] ?? ''}含 scenes（每条填 scene、handoff，交代场级群体、资产、已知一致性要求或缺项）和 pending（每条填 location、evidence、next_step、blocking 布尔值）。不编辑上游。逐场反查导演稿和剧本交接。此阶段交文字记录，实际图片需求由分镜提出。`;
  const worldChanges = `changes 是对象数组，每项严格为 {"batch":1,"path":["${task.outputs[0]}","assets",0,"description"],"value":"修订后的文字"}。path 直接复制初稿键名，数组从 0 起。改名或删档同时修正关联两端。也可在 world 交完整记录。`;
  const worldChecks = 'checks 是由 check_numbers 中实际检查编号到 {result,evidence} 的对象。result 填 passed、failed 或 not_applicable。9.15、9.16 必须通过。未进入分镜后素材规划时，缺定妆或白模、实测衣料效果可留到生图，只要已有文字足以供分镜使用则记不阻挡。';
  const imagePreflight = '每条 requests 须另交图号绑定表（每行 {number,order,asset_id,purpose,version}，从 1 按实际传入图组顺序编号，无参考图交空列表）、路线记录（{category,world_tier,skill,reason}）和生成前检查表。检查表按以下键逐项填 {result,evidence}：路线与可用资产、底图来源与复用、参考图与用途、白模颜色与人物、主角完整入画、朝向与方位、入画人数、道具与持物、可见面与机位高度、文字与白模冲突。result 填 passed 或 not_applicable，并写实际依据；未核对或仍有冲突留在 waiting。实际有图时正文按顺序明确点名每一图号。';
  const production = {
    script: '按本批实际原文逐行续写。交 {script, start, end, episode_complete, handoff}。script 是正文字符串，start/end 是本批实际转写的起止行号，episode_complete 表示是否确实写完本集。handoff 给结束状态、后续接续及已知场地道具。',
    storyboard: '逐一承接 scope 中的实际导演单元。提交规则 8.1 的标准 JSON，包括首部、场和二_制作交接。各场包含组，各组包含镜。每镜写实际导演单元原编号及采用整数秒，镜号沿用上一批之后的连续序号。分批时同场可以沿用，但为后续组分配独立组号。',
    image_plan: '沿用以下 JSON 顶层键名和数组类型：{"本集素材规划表":[],"复用关系":[],"待生成素材":[],"生成段":[],"机位档案":[]}。规划表每镜一行，镜头字段以实际镜号开头，再写形态、场景档位、机位、已有实图及需求。路线字段填 {category,skill,reason,world_tier}，category 取 A/B/C/D/E/F/G/G2/H，计划采用白模的镜头必须写实际路线。生成段填写 scene、duration、shot_coverage；scene 和 shot 逐字复制 inputs.shot_manifest 中的编号，不能加地名。覆盖项用 {shot,start,end}；每个原镜从 0 秒开始，拆段时才从上一段的同镜 end 接续，直到该镜的 source_duration。按采用镜序完整覆盖，段总秒数为各覆盖项 end 减 start 之和，且不超过 max_seconds。机位档案每项填实际 profile_id、state_id、camera_id、position、view、direction、angle_group；档案和状态编号从 inputs.scene_profiles 复制。已有历史资料从 inputs.historical_images 核对来源。需要回填图片的规划行及空景复用关系填写对应 camera（profile_id、state_id、camera_id）。',
    image_prepare: '交 {requests,waiting,reused}。只处理 inputs.segments 中列出的生成段。requests 为当前可登记的实际生图需求，各条填写 segment_id、type、cat1、need、desc、gen_prompt、gen_mode、image_no、references 和目标镜号 shot 及帧序 frame。gen_mode 为 text_to_image、image_to_image 或 reference_to_image。段级格图使用 grid 登记格位。有已登记机位时写 camera，沿用规划中的 profile_id、state_id、camera_id。使用白模截图的 reference 须以 asset_id 和 white_model_capture_id 绑定 inputs.white_model_captures 中同一镜帧已登记的文件。缺少实际参考、截图或影响提示词的条件时，只在该生成段范围内交 waiting（每项填实际 segment_id、scope 和 reason，已知具体镜帧时填写 shot 和 frame）。续作按 inputs.pending_preparation 补齐，inputs.registered_images 中的需求直接沿用。按 inputs.historical_images 打开实际图片，比对机位、场地状态和人物动作，满足本镜要求时在 reused 交 {kind,asset_id,version,camera,segment_id,shot,frame,reason}，kind 填空景底图或关键帧。同一帧复用成品后沿用该图。inputs.recheck_requests 中的需求按实际采用的新素材重新选路线和参考图，保留 image_no。回判后改为复用时，在 reused 填受影响图片的原 image_no。' + imagePreflight,
    image_review: '本轮按任务附带的实际成品和参考图核对。原作者回读后在 candidate 内交 {approved,waiting}，approved 是可提交用户确认的实际生图需求编号，需返修或缺实图的需求在 waiting 说明。',
    video_prompt: '交 {prompt,slots,refs}。prompt 是根据本段分镜编写的 H3 实际正文，slots 为素材槽位对象，ref_image_1 固定使用 inputs.first_picture 的确认成品，其他槽位及 refs 只引用实际可用素材编号。',
    adopted_review: '原作者在 candidate.body 交自检后的完整正文，保留未受意见影响的内容；涉及视频提示词时按 inputs.first_picture 核对实际起始画面。',
  }[task.production_stage];
  const productionEdits = '只改实际受影响字段，changes 每项为 {batch,path,value}，batch 从 1 起、除剧本外填 1。path 采用当前稿件里的实际键。分镜依据 storyboard_locations 中的真实编号，可用 ["场",{"场号":"场01"},"组",{"组号":"G01"},"镜",{"镜号":"S01"},"接续"] 指向原位。制作交接行用 handoff_locations 给出的从 0 起的实际位置，例如 ["二_制作交接",0,"状态"]。保留成立的镜号与组号，H3 生成时长限制由素材规划登记同镜内覆盖，成片采用镜头可保留其实际时长。已有采用依据与审核意见不符时，在该条处理中给出事实和定位。';
  const revisionDelivery = task.production_stage === 'storyboard'
    ? '优先交 {edits,resolution_groups}。edits 是按稿件编号填写的对象，例如 {"S01":{"接续":"实际修订的正文"},"G01":{"组级补充":"实际修订的正文"},"交接0":{"状态":"实际状态"}}。交接编号取 handoff_locations。只需改现有字段，编号本身不改。确需改结构时提交 changes。'
    : '交 {changes,resolution_groups}。';
  const instruction = {
    ideas: '同一任务先按创意探索写，再按创意发展处理。分别交发展版独立创意库和独立创意发展记录。',
    analysis: '按采用剧本及发展版创意提交《导演分析稿》。',
    design: '按分析稿写当前分派范围的正式导演设计和制作交接。无素材时交空列表。',
    review,
    world,
    world_review: review + ' 如资料不足，在 issues 中注明缺少的证据和影响范围。只判断与本次任务有关的文字记录，白模检查按分镜后实际需求开展。',
    world_revision: `处理本批 ${task.issues?.length} 条独立审核意见。交 {changes,resolution_groups}。${worldChanges} resolution_groups 每项填 {numbers:[实际问题序号],note:"实际处理结果"}。issues 中的 no 必须各出现一次。完成当前批后平台以修订结果派发下一批。`,
    world_release: task.revisions_complete
      ? `多批返修回执已经收齐。回读 candidate，交 {checks,self_checked:true}，无需重复问题列表。必要的收尾校正用 changes 提交。${worldChanges} ${worldChecks}`
      : `处理同一轮的 ${task.issues?.length} 条意见，交 {changes,resolution_groups,checks,self_checked:true}。${worldChanges} resolution_groups 每项填 {numbers:[实际问题序号],note:"实际处理结果"}。issues 的每个 no 须出现一次。${worldChecks}`,
    production,
    production_evidence_review: review + ' 按 scope 核对主白模、单个派生摆位与截图，或同场各帧和机位的关系。用资料清单领取对应模型，打开实际图片核对。需要补拍时，用 woai_read_drama_material 对该模型提供 camera，以透视机位取证，可同时填 label_objects 生成物件标注图。仍缺证据时报告缺件和受影响的镜帧。',
    production_evidence_release: `由原作者处理本轮白模与摆位意见，打开最终采用的实际截图自检。交 {candidate,self_checked:true,resolution_groups}，每条意见序号在 resolution_groups 中出现一次。没有意见交空列表。更新截图时用同一生成段、镜头及帧序的已登记新版本；条件仍不足的需求移到 waiting。审核通过的白模与摆位再交生图提示词审核。${production}`,
    production_review: task.production_stage === 'image_review'
      ? review + ' 审核对象以 candidate.images 为准，inputs.comparison_images 仅用于同场或跨镜对照。'
      : review,
    production_revision: `处理本批实际审核意见并回读。${revisionDelivery} ${productionEdits} resolution_groups 每项填 {numbers,note}，本批 issues 中各 no 必须出现一次。`,
    production_release: task.revisions_complete
      ? `已处理同一轮全部审核意见。请回读已修订的 candidate 并自检，确认后交 {self_checked:true}，必要的收尾修改可用 changes。${productionEdits}`
      : `处理同一轮全部意见，回读完整产物后交 {candidate,resolutions,self_checked:true}。candidate 沿用初稿结构。正文较长时用 changes 代替 candidate。${productionEdits} 可以用 resolution_groups 代替 resolutions，每项为 {numbers,note}，issues 中各 no 只能填一次；没有问题交空对象。${production}`,
    release: '由你处理同一轮全部意见后回读最终稿。交 changes（逐处修订，每项含从 1 起的 batch、字段路径数组 path、替换后的 value），或交 design（按原批次顺序的完整成稿）。scene_locations_by_batch 按批次列出原稿里的场段和设计单元，第一项为第 1 批。逐处修订优先按原稿编号定位，例如 ["正式导演设计","一_逐段连续拍法",{"场段":"场01-段03"},"设计单元",{"单元编号":"单元09"},"角色状态"]。每个选择项在它所在的数组中须恰好匹配一项；用数字时从所在数组的 0 位算起，不能用场段或设计单元的全局编号作下标。若提供了非空 delivery_error，先核对原稿中的对应位置。另交 resolutions 和 self_checked: true。resolutions 的键必须与 issues 中的所有 id 完全一致，值为实际修订和核对说明。交稿退回原因仅用于定位校验问题，不添加到 resolutions。',
  }[task.phase];
  const delivery = task.delivery === 'document'
    ? '将实际交付写成一个完整合法的 JSON 对象，作为最终回答的全部内容。插件负责落盘、交稿并核对回执。'
    : '完成后调用 woai_submit_director_task，把实际交付放在 result 并确认收到回执。';
  const creative = !task.artistic_flow && ['ideas', 'analysis', 'design'].includes(task.phase)
    ? '以 outputs 中的名称为 JSON 对象的键，对应值是结构化对象或列表。' : '';
  const materials = task.materials?.length
    ? '按实际需要打开资料和图片。未随任务附带的资料调用 woai_read_drama_material，material_id 使用当前任务 materials 中的实际编号。可按 start/end 读行段，Skill 可用 file 指定文件。\n' : '';
  const directorInstruction = {
    review: review + ' 如缺少本次实际采用的原文范围或其他证据，说明受影响的判断。',
    release: '处理并回读同一轮审核意见。交 self_checked=true 与 resolutions，逐项写实际处理结果。正式稿原位修订用 changes，batch 为 1，path 以 design 中显示的实际顶层键开头，也可按 design 的批次结构交完整正式稿。分析稿需同步改动时，在 analysis 交修订后的完整分析稿。',
  }[task.phase];
  const guide = task.artistic_flow ? [task.instruction, directorInstruction].filter(Boolean).join('\n') : instruction;
  return `你是平台已指派到本任务的子 Agent。平台已完成开工并固定本次采用资料。${guide}\n` +
    creative + delivery + '\n' + materials + '固定任务编号\n' +
    JSON.stringify({run_id: runId, conversation, task_id: task.task_id}) + '\n任务资料\n' + JSON.stringify(task);
}

export function documentResult(candidate) {
  const text = candidate.trim();
  const fenced = /^```(?:json)?\s*\n([\s\S]*?)\n```$/i.exec(text);
  const raw = (fenced?.[1] ?? text).trim();
  try {
    return JSON.parse(raw);
  } catch (cause) {
    const boundary = /after JSON at position (\d+)/.exec(cause.message);
    if (boundary) {
      const offset = Number(boundary[1]);
      // A complete top-level object followed by a comma can have one premature closing brace.
      if (raw.slice(offset - 1, offset + 1) === '},') {
        const head = JSON.parse(raw.slice(0, offset));
        const tail = JSON.parse(`{${raw.slice(offset + 1)}`);
        if (head && !Array.isArray(head) && typeof head === 'object' &&
            Object.keys(tail).every(key => !Object.hasOwn(head, key))) return {...head, ...tail};
      }
    }
    // Some model responses append one closing brace after an otherwise complete object.
    if (!raw.endsWith('}}')) throw cause;
    return JSON.parse(raw.slice(0, -1));
  }
}

function taskOutput(events, taskId) {
  const marker = `"task_id":"${taskId}"`;
  let active = false;
  let text = '';
  let completed = '';
  for (const event of events) {
    if (event.type === 'turn/start') {
      active = false;
      text = '';
    } else if (event.type === 'user/message' && event.data.content.some(block =>
      block.type === 'text' && block.text.includes(marker))) {
      active = true;
    } else if (active && event.type === 'assistant/message') {
      text = (event.data.message?.content ?? []).filter(block => block.type === 'text').map(block => block.text).join('');
    } else if (active && event.type === 'turn/end') {
      if (event.data.reason.kind === 'completed') completed = text;
      active = false;
    }
  }
  return completed;
}

async function modelView(chain, material, camera, labelObjects) {
  const {position, target, fov = 50} = camera;
  const validVector = vector => Array.isArray(vector) && vector.length === 3 && vector.every(Number.isFinite);
  if (!validVector(position) || !validVector(target) || position.every((value, index) => value === target[index]) ||
      !Number.isFinite(fov) || fov < 10 || fov > 120) {
    throw new Error('补拍须指定不同的机位和看向坐标，视角范围为 10 至 120 度');
  }
  const [{mergeSceneLayout}, {renderCameras, renderLabelColors}] = await Promise.all([
    import('../blockout-studio/lib/store.mjs'), import('../blockout-studio/lib/renderer.mjs'),
  ]);
  const merged = chain.map(model => ({...model, objects: model.objects ?? [], cameras: model.cameras ?? []}))
    .reduce(mergeSceneLayout);
  if (merged.objects.some(object => object.modelId && !/^[a-zA-Z0-9_-]+$/.test(object.modelId))) {
    throw new Error('采用白模含无法读取的模型引用，请核对登记资料');
  }
  const view = {id: 'review', projection: 'perspective', position, target, fov};
  const size = {width: 960, height: 540};
  const {shots} = await renderCameras({merged, cameras: [view], ...size});
  const image = (name, png) => ({type: 'image', name, mediaType: 'image/png', data: png.toString('base64')});
  const media = [image(`${material.name} ${material.version} 核对截图`, shots[0].png)];
  let legend;
  if (labelObjects) {
    const labels = await renderLabelColors({merged, camera: view, mode: 'object', ...size});
    legend = labels.legend;
    media.push(image(`${material.name} ${material.version} 物件标注`, labels.png));
  }
  return {...material, camera: view, legend, media};
}

export function apply(ctx, config = {}) {
  const port = config.port ?? 8765;
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('短剧平台端口必须是 1 到 65535 之间的整数');
  }
  const base = `http://127.0.0.1:${port}`;
  const output = {
    schema: objectSchema,
    render: (_args, result) => [{type: 'text', text: JSON.stringify(result)}],
  };

  async function request(path, args, signal, stream = false) {
    const requestSignal = stream ? signal : AbortSignal.any([signal, AbortSignal.timeout(15000)]);
    const bootstrap = await fetch(`${base}/api/bootstrap`, {signal: requestSignal, redirect: 'error'});
    if (!bootstrap.ok) {
      throw new Error(`无法连接本机短剧平台（${bootstrap.status}）`);
    }
    const {token} = await bootstrap.json();
    if (typeof token !== 'string' || !token) {
      throw new Error('本机短剧平台未返回控制凭证');
    }
    const response = await fetch(`${base}/api/drama-mcp/${path}`, {
      method: 'POST',
      headers: {'content-type': 'application/json', 'x-control-token': token},
      body: JSON.stringify(args),
      signal: requestSignal,
      redirect: 'error',
    });
    if (!response.ok) {
      throw new Error(`工作流读取失败（${response.status}）`);
    }
    if (stream && response.headers.get('content-type')?.includes('text/event-stream')) return response;
    const result = await response.json();
    if (!result.ok) {
      const error = new Error(result.error?.message ?? '短剧平台未能处理工作流请求');
      error.rejected = ['INVALID_ARGUMENT', 'SCOPE_MISMATCH'].includes(result.error?.code);
      error.alreadyReceived = result.error?.code === 'ALREADY_RECEIVED';
      throw error;
    }
    return result.data;
  }

  function query(action, args, execution) {
    return request('query', {...args, action}, execution.signal);
  }

  async function upload(runId, submission, signal, file) {
    const receipt = await request(`director-run/${runId}/submit`, submission, signal);
    await unlink(file).catch(error => { if (error.code !== 'ENOENT') throw error; });
    return receipt;
  }

  async function replay(runId, conversation, signal) {
    const prefix = pendingPrefix(runId);
    for (const item of await readdir(spool)) {
      if (!item.startsWith(prefix) || !item.endsWith('.json')) continue;
      const file = join(spool, item);
      const submission = JSON.parse(await readFile(file, 'utf8'));
      if (submission.conversation !== conversation) continue;
      try {
        await upload(runId, submission, signal, file);
      } catch (cause) {
        if (!cause.alreadyReceived) throw cause;
        await rename(file, `${file}.rejected`);
      }
    }
  }

  const supervisors = new Map();
  const assigned = new Map();
  const restricted = new WeakMap();
  const pendingTurns = new Map();

  function scopeSubmission(agent) {
    const mode = assigned.get(agent.id)?.delivery;
    const previous = restricted.get(agent);
    if (!mode || previous?.mode === mode) return;
    previous?.release();
    const allow = ['woai_read_drama_material'];
    if (mode !== 'document') allow.push('woai_submit_director_task');
    const release = agent.ctx.tools.restrict({allow});
    restricted.set(agent, {mode, release});
  }

  ctx.on('agent/created', ({agent}) => scopeSubmission(agent));
  ctx.on('session/event', (session, event) => {
    const pending = pendingTurns.get(session.id);
    if (!pending) return;
    if (event.type === 'turn/start') {
      pending.hasTask = false;
      pending.candidate = '';
    }
    if (event.type === 'user/message' && event.data.content.some(block =>
      block.type === 'text' && block.text.includes(`"task_id":"${pending.taskId}"`))) pending.hasTask = true;
    if (event.type === 'assistant/message' && pending.hasTask && pending.delivery === 'document') {
      pending.candidate = (event.data.message?.content ?? []).filter(block => block.type === 'text')
        .map(block => block.text).join('');
    }
    if (event.type === 'turn/end' && pending.hasTask) {
      pendingTurns.delete(session.id);
      const reason = event.data.reason;
      void pending.finish(reason.error?.message ?? `子 Agent 已结束，任务尚无回执（${reason.kind}）`,
        reason.kind === 'completed' ? pending.candidate : undefined);
    }
  });

  async function supervise(runId, parent, signal) {
    const conversation = parent.id;
    const subagents = ctx.get('subagents');
    const observed = new Set();
    const running = new Map();
    const deadlines = new Map();
    const activeTurns = new Map();
    const controller = new AbortController();
    const workSignal = AbortSignal.any([signal, controller.signal]);
    let error;
    let latest;

    async function fail(taskId, reason) {
      if (workSignal.aborted) return;
      try {
        await request(`director-run/${runId}/fail`, {conversation, task_id: taskId, error: reason}, workSignal);
      } catch (cause) {
        error = cause;
        controller.abort(cause);
      }
    }

    async function submitDocument(taskId, agent, candidate) {
      const submission = {conversation, task_id: taskId, agent, result: documentResult(candidate)};
      const file = await saveSubmission(runId, submission);
      try {
        await upload(runId, submission, workSignal, file);
      } catch (cause) {
        if (cause.rejected) await unlink(file).catch(() => {});
        if (cause.alreadyReceived) {
          await rename(file, `${file}.rejected`);
          return;
        }
        throw cause;
      }
    }

    async function verifyTurn(taskId, agent, reason, candidate) {
      if (workSignal.aborted) return;
      try {
        const status = await request(`director-run/${runId}/snapshot`, {conversation}, workSignal);
        if (status.receipts.some(receipt => receipt.task_id === taskId)) return;
        if (candidate) {
          try {
            await submitDocument(taskId, agent, candidate);
            return;
          } catch (cause) {
            reason = cause.message;
          }
        }
        await fail(taskId, reason);
      } catch (cause) {
        if (!workSignal.aborted) {
          error = cause;
          controller.abort(cause);
        }
      }
    }

    function schedule() {
      if (workSignal.aborted || latest?.status !== 'running') return;
      for (const receipt of latest.receipts) {
        clearTimeout(deadlines.get(receipt.task_id));
        deadlines.delete(receipt.task_id);
      }
      for (const task of latest.active) {
        if (observed.has(task.task_id) || running.has(task.agent)) continue;
        observed.add(task.task_id);
        running.set(task.agent, task.task_id);
        deadlines.set(task.task_id, setTimeout(() => {
          void fail(task.task_id, '子 Agent 未在本次任务的等待时间内交稿');
        }, config.taskTimeoutMs ?? 600000));
        void dispatch(task.task_id).catch(cause => fail(task.task_id, cause.message)).finally(() => {
          running.delete(task.agent);
          schedule();
        });
      }
    }

    async function dispatch(taskId) {
      const claim = {conversation, task_id: taskId};
      let task = await request(`director-run/${runId}/claim`, claim, workSignal);
      if (task.receipt) return;
      assigned.set(task.agent, {runId, conversation, taskId, delivery: task.delivery});
      const live = ctx.get('agents')?.get(task.agent);
      const descendants = live ? [] : await subagents.listDescendants(parent.id, workSignal);
      if (live && live.status !== 'idle') await live.whenIdle();
      if (task.delivery === 'document' && (live || descendants.some(item => item.id === task.agent))) {
        const reader = ctx.get('sessionQuery');
        const session = await reader?.observeSession(task.agent, {signal: workSignal});
        if (session) {
          try {
            const candidate = taskOutput(session.events, taskId);
            if (candidate) {
              await submitDocument(taskId, task.agent, candidate);
              return;
            }
          } catch (cause) {
            if (workSignal.aborted) throw cause;
          } finally {
            session[Symbol.dispose]();
          }
        }
      }
      const pending = {taskId, hasTask: false, delivery: task.delivery,
        finish: (reason, candidate) => verifyTurn(taskId, task.agent, reason, candidate)};
      activeTurns.set(task.agent, pending);
      pendingTurns.set(task.agent, pending);
      if (!live && !descendants.some(item => item.id === task.agent) && !task.project && task.phase !== 'release') {
        task = await request(`director-run/${runId}/claim`, {...claim, full_context: true}, workSignal);
        if (task.receipt) return;
      }
      let parts = [{type: 'text', text: taskMessage(runId, conversation, task)}];
      if (task.media_count) {
        const attachments = ctx.get('attachments');
        if (!attachments?.admitPromptContent) throw new Error('当前 Harness 缺少图像附件服务，图片审核等待恢复');
        const evidence = await request(`director-run/${runId}/evidence`, claim, workSignal);
        parts = await attachments.admitPromptContent([...parts, ...evidence]);
      }
      if (live || descendants.some(item => item.id === task.agent)) {
        if (live) scopeSubmission(live);
        await subagents.sendMessage(parent, task.agent, parts, {signal: workSignal});
      } else {
        const active = await subagents.startActivation({parent, childId: task.agent, provider: config.provider ?? 'spawn',
          label: task.name, prompt: parts,
          signal: workSignal, delivery: 'caller',
          agentOptions: {reasoningEffort: task.reasoning_effort, ...(task.model ? {model: task.model} : {}),
            ...(task.max_output_tokens ? {maxTokens: task.max_output_tokens} : {})}});
        void active.result.then(result => {
          if (pendingTurns.get(task.agent) !== pending) return;
          pendingTurns.delete(task.agent);
          const candidate = task.delivery === 'document' && result.stopReason === 'completed'
            ? result.output?.filter(block => block.type === 'text').map(block => block.text).join('') : undefined;
          return pending.finish(result.diagnostic ?? `子 Agent 已结束，任务尚无回执（${result.stopReason}）`, candidate);
        }).catch(() => {});
      }
    }

    try {
      await replay(runId, conversation, workSignal);
      for (let reconnect = 0; reconnect <= 3; reconnect += 1) {
        try {
          const response = await request(`director-events/${runId}`, {conversation}, workSignal, true);
          for await (const status of eventFrames(response)) {
            latest = status;
            if (status.status !== 'running') return status;
            schedule();
          }
        } catch (cause) {
          if (workSignal.aborted || reconnect === 3) throw error ?? cause;
        }
        if (reconnect < 3) await replay(runId, conversation, workSignal);
      }
      throw new Error('平台事件流已中断，可按原工作流编号继续');
    } finally {
      controller.abort();
      for (const deadline of deadlines.values()) clearTimeout(deadline);
      for (const [agent, pending] of activeTurns) {
        if (pendingTurns.get(agent) === pending) pendingTurns.delete(agent);
      }
      for (const [agent, task] of assigned) {
        if (task.runId === runId) assigned.delete(agent);
      }
    }
  }

  ctx.tools.register({
    name: 'woai_get_drama_workflow',
    description: '读取短剧平台配置的完整工作流，取得可用的开工方式、工序依赖、交付要求和审核口径。',
    parameters: {type: 'object', properties: {}, additionalProperties: false},
    output,
    timeoutMs: 15000,
    async execute(_args, execution) {
      const workflow = await query('get_workflow', {}, execution);
      if (workflow?.schema_version !== 1) {
        throw new Error('短剧平台返回了不兼容的工作流格式');
      }
      return workflow;
    },
  });

  ctx.tools.register({
    name: 'woai_prepare_drama_workflow',
    description: '按项目和所选采用剧本、导演稿或原文检查短剧工作流开工条件，返回实际起点或待补资料。',
    parameters: {
      type: 'object', additionalProperties: false, required: ['project_id'],
      properties: {
        project_id: {type: 'string', description: '短剧项目编号'},
        episode_id: {type: 'string', description: '采用剧本所属的集编号'},
        script_document_id: {type: 'string', description: '采用剧本编号'},
        director_document_id: {type: 'string', description: '物理世界整理采用的导演稿编号'},
        document_id: {type: 'string', description: '选定原文编号'},
        revision: {type: 'integer', minimum: 1, description: '所选原文、采用剧本或导演稿的修订号'},
        start: {type: 'integer', minimum: 1, description: '原文起始行'},
        end: {type: 'integer', minimum: 1, description: '原文结束行'},
      },
    },
    output,
    timeoutMs: 15000,
    execute(args, execution) {
      return query('prepare_workflow', args, execution);
    },
  });

  async function runWorkflow(args, execution, requestId) {
    const parent = execution.agent;
    const runtime = ctx.get('subagents');
    const {signal} = execution;
    if (!parent || !runtime || runtime.rootOf(parent) !== parent) {
      throw new Error('请在主 Agent 的 Harness 对话中开工');
    }
    if (args.stage === 'image' && !args.run_id) {
      const scope = {...args, conversation: parent.id};
      let status = await request('director-image-jobs', scope, signal);
      while (args.wait_for_images && status.status === 'generating') {
        const stream = await request('director-image-events', scope, signal, true);
        if (!stream?.body) return stream;
        for await (const view of eventFrames(stream)) status = view;
        if (status.status === 'waiting') status = await request('director-image-jobs', scope, signal);
      }
      return {...status, stage: 'image', run_id: args.image_preparation_run_id};
    }
    if (args.run_id) pendingPrefix(args.run_id);
    const status = args.run_id
      ? await request(`director-run/${args.run_id}/resume`, {conversation: parent.id}, signal)
      : await request('director-run/start', {...args, conversation: parent.id, request_id: requestId}, signal);
    if (!status.review_runs) {
      const view = await followWorkflow(status, parent, signal);
      if (status.batch_waiting?.length && view.documents) {
        return {...view, documents: {...view.documents, waiting: [...(view.documents.waiting ?? []), ...status.batch_waiting]}};
      }
      return saveBatchDelivery(view);
    }
    const reviews = await Promise.all(status.review_runs.map(review => followWorkflow(review, parent, signal)));
    const pending = reviews.find(review => review.status !== 'released');
    const frames = reviews.flatMap(review => review.documents?.keyframes ?? []);
    return {...(pending ?? reviews[0]), review_runs: reviews, receipts: reviews.flatMap(review => review.receipts ?? []),
      documents: {keyframes: [...new Map(frames.map(frame => [frame.id, frame])).values()],
        waiting: [...reviews.flatMap(review => review.documents?.waiting ?? []), ...(status.batch_waiting ?? [])]}};
  }

  async function followWorkflow(status, parent, signal) {
    if (status.status !== 'running') return status;
    if (!supervisors.has(status.run_id)) {
      supervisors.set(status.run_id, supervise(status.run_id, parent, signal)
        .finally(() => supervisors.delete(status.run_id)));
    }
    try {
      return await supervisors.get(status.run_id);
    } catch (cause) {
      if (signal.aborted) throw cause;
      return {run_id: status.run_id, stage: status.stage, status: 'disconnected', error: cause.message};
    }
  }

  async function continueVideoPrompts(scope, storyboard, review, execution) {
    const segments = new Set((review.documents?.keyframes ?? []).map(frame => frame.segment_id));
    return Promise.all([...segments].map(async segmentId => {
      const reviews = (review.review_runs ?? [review]).filter(item =>
        item.documents?.keyframes?.some(frame => frame.segment_id === segmentId));
      const source = reviews.length <= 1 ? (reviews[0]?.run_id ?? review.run_id) :
        createHash('sha256').update(JSON.stringify(reviews.map(item => item.run_id).sort())).digest('hex');
      const prompt = await runWorkflow({...scope, stage: 'video_prompt', segment_id: segmentId,
        storyboard_document_id: storyboard}, execution, `${source}:video:${segmentId}`);
      return {...prompt, stage: 'video_prompt', segment_id: segmentId};
    }));
  }

  async function reviewImageBatch(scope, storyboard, generation, id, execution) {
    const review = await runWorkflow({...scope, stage: 'image_review', storyboard_document_id: storyboard,
      image_preparation_run_id: id}, execution, `${id}:image_review`);
    if (!generation.reused_keyframes?.length) return review;
    const frames = [...(review.documents?.keyframes ?? []), ...generation.reused_keyframes];
    return {...review, run_id: review.run_id ?? id, documents: {...review.documents,
      keyframes: [...new Map(frames.map(frame => [frame.id, frame])).values()]}};
  }

  async function runThrough(args, execution, firstRequest) {
    const workflow = await query('get_workflow', {}, execution);
    const result = [];
    let current = await runWorkflow({...args, wait_for_images: true}, execution, firstRequest);
    result.push(current);
    const scope = {project_id: current.project_id ?? args.project_id, episode_id: current.episode_id ?? args.episode_id,
      workflow_profile_id: args.workflow_profile_id};
    if (current.stage === 'image' && current.status === 'waiting' &&
        (current.reviewable?.length || current.reused_keyframes?.length)) {
      const storyboard = current.adopted?.document_id ?? args.storyboard_document_id;
      const review = await reviewImageBatch(scope, storyboard, current, current.run_id, execution);
      const prompts = await continueVideoPrompts(scope, storyboard, review, execution);
      return {...current, review, steps: [...result, review, ...prompts]};
    }
    if (current.stage === 'image_review' && current.status === 'paused' && current.documents?.keyframes?.length) {
      const ready = await continueVideoPrompts(scope, current.adopted?.document_id ?? args.storyboard_document_id, current, execution);
      return {...current, steps: [...result, ...ready]};
    }
    while (['released', 'ready'].includes(current.status)) {
      const next = workflow.chain?.[workflow.chain.indexOf(current.stage) + 1];
      if (!next) break;
      const id = current.run_id ?? args.image_preparation_run_id;
      const documents = current.documents ?? {};
      const storyboard = documents.storyboard?.id ?? current.adopted?.document_id ?? args.storyboard_document_id;
      const step = {
        director: {script_document_id: documents.script?.id, revision: documents.script?.revision},
        world: {director_document_id: documents.director_design?.id, revision: documents.director_design?.revision},
        storyboard: {stage: 'storyboard'},
        image_plan: {stage: 'image_plan', storyboard_document_id: storyboard},
        image_prepare: {stage: 'image_prepare', storyboard_document_id: storyboard, image_plan_document_id: documents.image_plan?.id,
          segment_id: args.segment_id},
        image: {stage: 'image', image_preparation_run_id: id, wait_for_images: true},
        image_review: {stage: 'image_review', storyboard_document_id: storyboard, image_preparation_run_id: id},
      }[next];
      if (next === 'keyframe_confirm') {
        const prompts = await continueVideoPrompts(scope, storyboard, current, execution);
        const missing = [...(documents.waiting ?? []), ...prompts.flatMap(item => item.missing ?? [])];
        if (!prompts.length && !missing.length) missing.push('没有已自检放行的关键帧');
        return {status: !missing.length && prompts.every(item => item.status === 'released') ? 'released' : 'waiting',
          stage: 'image_review', run_id: id, steps: [...result, ...prompts], ...(missing.length ? {missing} : {})};
      }
      if (!step) break;
      if (next === 'image') {
        const generation = await runWorkflow({...scope, ...step}, execution, `${id}:image`);
        result.push(generation);
        const partial = generation.status === 'waiting';
        if (generation.status !== 'ready' && (!partial || !generation.reviewable?.length && !generation.reused_keyframes?.length)) {
          return {...generation, run_id: id, steps: result};
        }
        current = await reviewImageBatch(scope, storyboard, generation, id, execution);
        if (partial || current.status === 'paused') {
          const prompts = await continueVideoPrompts(scope, storyboard, current, execution);
          if (partial) return {...generation, run_id: id, review: current, steps: [...result, current, ...prompts]};
          return {...current, steps: [...result, current, ...prompts]};
        }
      } else {
        current = await runWorkflow({...scope, ...step}, execution, `${id ?? firstRequest}:${next}`);
      }
      result.push(current);
    }
    return {...current, steps: result};
  }

  ctx.tools.register({
    name: 'woai_run_director_workflow',
    description: '从采用的资料开工短剧制作环节，也可在原对话恢复该次工作流。',
    parameters: {type: 'object', additionalProperties: false, properties: {
      project_id: {type: 'string'}, episode_id: {type: 'string'}, script_document_id: {type: 'string'},
      director_document_id: {type: 'string', description: '物理世界整理采用的导演稿编号'},
      stage: {type: 'string', enum: ['script', 'storyboard', 'image_plan', 'image_prepare', 'image', 'image_review', 'video_prompt', 'adopted_review']},
      review_request_id: {type: 'string', description: '短剧平台提交审核返回的交接编号'},
      author_session_id: {type: 'string', description: '当前主对话下实际创作该稿件的原子会话编号'},
      source_document_id: {type: 'string'}, start: {type: 'integer', minimum: 1}, end: {type: 'integer', minimum: 1},
      storyboard_document_id: {type: 'string'}, image_plan_document_id: {type: 'string'},
      image_preparation_run_id: {type: 'string'}, image_request_id: {type: 'string'},
      workflow_profile_id: {type: 'string'}, segment_id: {type: 'string'},
      revision: {type: 'integer', minimum: 1, description: '本次采用的导演稿或剧本的修订'},
      run_id: {type: 'string'}, through: {type: 'boolean', description: '沿平台配置继续后续工序'},
    }},
    output,
    timeoutMs: 1800000,
    async execute(args, execution) {
      const id = String(execution.rootCallId ?? randomUUID());
      if (args.stage === 'adopted_review' && !args.run_id) {
        const subagents = ctx.get('subagents');
        const parent = execution.agent && subagents?.rootOf(execution.agent);
        if (!parent || !args.review_request_id || !args.author_session_id ||
            !(await subagents.listDescendants(parent.id, execution.signal)).some(agent => agent.id === args.author_session_id)) {
          throw new Error('请在原主对话提供审核交接编号和实际创作该稿的原子会话');
        }
        return runWorkflow(args, execution, id);
      }
      return args.through ? runThrough(args, execution, id) : runWorkflow(args, execution, id);
    },
  });

  ctx.tools.register({
    name: 'woai_read_drama_material',
    description: '按任务资料编号补领采用版本的规则、Skill、文稿、原文行段、白模或实际图片。',
    parameters: {type: 'object', additionalProperties: false, required: ['material_id'], properties: {
      material_id: {type: 'string'}, start: {type: 'integer', minimum: 1}, end: {type: 'integer', minimum: 1},
      file: {type: 'string'},
      camera: {type: 'object', additionalProperties: false, required: ['position', 'target'], properties: {
        position: {type: 'array', minItems: 3, maxItems: 3, items: {type: 'number'}},
        target: {type: 'array', minItems: 3, maxItems: 3, items: {type: 'number'}},
        fov: {type: 'number', minimum: 10, maximum: 120},
      }},
      label_objects: {type: 'boolean'},
    }},
    output: {schema: objectSchema, render: (_args, {media, ...info}) => [
      {type: 'text', text: JSON.stringify(info)}, ...(media ?? []),
    ]},
    timeoutMs: 22000,
    async execute({camera, label_objects, ...args}, execution) {
      const agent = execution.agent;
      const scope = agent && assigned.get(agent.id);
      if (!scope || ctx.get('subagents')?.rootOf(agent)?.id !== scope.conversation) {
        throw new Error('请在当前任务的子 Agent 会话中领取资料');
      }
      const {model_chain, ...material} = await request(`director-run/${scope.runId}/material`,
        {...args, ...(camera ? {view_model: true} : {}), task_id: scope.taskId,
         conversation: scope.conversation, agent: agent.id}, execution.signal);
      const result = camera ? await modelView(model_chain, material, camera, label_objects) : material;
      if (!result.media?.length) return result;
      const attachments = ctx.get('attachments');
      if (!attachments?.admitPromptContent) throw new Error('当前 Harness 缺少图像附件服务');
      return {...result, media: await attachments.admitPromptContent(result.media)};
    },
  });

  ctx.tools.register({
    name: 'woai_submit_director_task',
    description: '由收到任务的导演工作流子 Agent 交稿。按原任务编号提交 JSON 产物，平台返回受理回执。',
    parameters: {type: 'object', required: ['run_id', 'conversation', 'task_id', 'result'],
      additionalProperties: false, properties: {
        run_id: {type: 'string'}, conversation: {type: 'string'}, task_id: {type: 'string'}, result: objectSchema,
      }},
    output,
    timeoutMs: 22000,
    async execute({run_id, conversation, task_id, result}, execution) {
      const agent = execution.agent;
      const runtime = ctx.get('subagents');
      if (!agent || !runtime || runtime.rootOf(agent).id !== conversation || agent.id === conversation) {
        throw new Error('交稿须来自原任务所属对话中的子 Agent');
      }
      const submission = {conversation, task_id, agent: agent.id, result};
      const file = await saveSubmission(run_id, submission);
      try {
        return await upload(run_id, submission, execution.signal, file);
      } catch (cause) {
        // Keep uncertain deliveries for replay. Rejected payloads need an author correction.
        if (cause.rejected) await unlink(file).catch(() => {});
        if (cause.alreadyReceived) await rename(file, `${file}.rejected`);
        throw cause;
      }
    },
  });
}
