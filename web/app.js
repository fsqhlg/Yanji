import { icon, landscape } from './icons.js';
import {
  $,
  el,
  div,
  btn,
  small,
  phases,
  date,
  active,
  api,
  perform,
  notify,
  showGuide,
  showEnvironment,
  empty,
} from './ui.js';
import { renderRun, renderMemory } from './run.js';
import { replay } from './replay.js';
import { showChanges } from './compare.js';

const examples = [
  [
    ['history', '执行与恢复', '长任务中断后，怎样恢复执行并避免重复请求？'],
    ['layers', '上下文管理', '怎样控制智能体的上下文长度，保留关键信息？'],
    ['shield', '工具安全', '如何防范检索结果中的提示词注入？'],
  ],
  [
    ['trace', '可观测性', '怎样定位智能体执行过程中的耗时步骤？'],
    ['book', '记忆系统', '短期记忆和长期记忆各自解决什么问题？'],
    ['bulb', '质量评估', '怎样评测智能体的表现，避免只看最终答案？'],
  ],
  [
    ['refresh', '故障处理', '请求超时后如何重试，才能避免重复副作用？'],
    ['file', '工具协议', '函数调用与 MCP 的职责有什么不同？'],
    ['layers', '并发控制', 'SQLite 的 WAL 能解决多写者并发问题吗？'],
  ],
];
let group = 0,
  config,
  items = [],
  memories = [],
  memoryRead = 0,
  baseline,
  current,
  view = '',
  feed,
  retry,
  expiry,
  reading = 0,
  revision = 0;
// Send only a change notice. Other tabs re-read the task under their own credentials.
const changes = 'BroadcastChannel' in window ? new BroadcastChannel('yanji-jobs') : null;
// A tab holds one unacknowledged operation ID. Only the server compares payloads.
const submissionSlot = 'yanji.pendingCreate';
let operationKey = null;
let tabStorage = true;
try {
  operationKey = sessionStorage.getItem(submissionSlot);
} catch {
  tabStorage = false;
}
function rememberSubmission(key) {
  operationKey = key;
  try {
    if (key) sessionStorage.setItem(submissionSlot, key);
    else sessionStorage.removeItem(submissionSlot);
  } catch {
    tabStorage = false;
  }
}
function showRetry() {
  $('#pendingCreate').hidden = !operationKey && tabStorage;
  $('#separate').hidden = !operationKey;
  $('#retryMessage').textContent =
    (operationKey
      ? '上次提交尚未确认，请先查看历史记录。按原问题、文件、设置和启动方式重试。另建可能重复执行。'
      : '') +
    (tabStorage ? '' : '浏览器无法保存请求编号。若提交中断，请留在本页重试，刷新后先核对历史。');
}
$('#separate').onclick = () => {
  if ($('#study').inert) return;
  rememberSubmission(null);
  showRetry();
};
const isMobile = () => matchMedia('(max-width:940px)').matches;
const topic = $('#topic');
const budget = $('#tokenBudget');
const source = $('#source');

for (const node of document.querySelectorAll('[data-icon]')) node.replaceWith(icon(node.dataset.icon));
landscape($('#contour'));
$('#menu').onclick = () => document.body.classList.toggle(isMobile() ? 'expanded' : 'collapsed');
$('#shade').onclick = () => document.body.classList.remove('expanded');
$('#close').onclick = () => $('#modal').close();
$('#guide').onclick = showGuide;
$('#diagnostics').onclick = () => showEnvironment(config);
$('#find').onclick = () => {
  const filter = $('#filter');
  filter.classList.toggle('hide');
  if (!filter.classList.contains('hide')) filter.focus();
  else {
    filter.value = '';
    historyList();
  }
};
$('#filter').oninput = historyList;
function canStartFresh() {
  return !operationKey || confirm('上次提交可能已创建任务。确定另建任务吗？取消可返回原提交重试。');
}
function resetComposer() {
  $('#study').reset();
  $('#settings').hidden = true;
  $('#options').setAttribute('aria-expanded', 'false');
  rememberSubmission(null);
  showRetry();
  updateComposer();
}
$('#new').onclick = () => {
  if ($('#study').inert || !config) return;
  if (canStartFresh()) resetComposer();
  location.hash = 'new';
  route();
};
$('#memory').onclick = () => (location.hash = 'memory');
$('#replay').onclick = () => (location.hash = 'replay/restore');
window.onkeydown = (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !$('#modal').open) {
    e.preventDefault();
    $('#new').click();
    topic.focus();
  }
  if (e.key === 'Escape') document.body.classList.remove('expanded');
};
function sampleList() {
  $('#examples').replaceChildren(
    ...examples[group].map(([symbol, label, sample]) => {
      const n = btn('', 'example', () => {
        topic.value = sample;
        source.value = 'library';
        updateComposer();
        topic.focus();
      });
      n.append(el('span', '', icon(symbol), label), el('strong', '', sample), icon('diag'));
      return n;
    }),
  );
}
$('#shuffle').onclick = () => {
  group = (group + 1) % examples.length;
  sampleList();
};
$('#options').onclick = () => {
  const box = $('#settings');
  box.hidden = !box.hidden;
  $('#options').setAttribute('aria-expanded', String(!box.hidden));
};
function updateComposer() {
  const files = [...$('#files').files];
  const notes = source.value === 'notes';
  $('#attachments').hidden = !notes;
  $('#filelist').textContent = files.map((f) => f.name).join(' · ');
  $('#count').textContent = topic.value.length + ' / 200';
  const useModel = $('#model').checked;
  $('#budgetSetting').hidden = budget.disabled = !useModel;
  const filled = !!topic.value.trim() && (!notes || files.length);
  $('#start').disabled = $('#stepStart').disabled = !filled;
  $('#policy').textContent =
    (useModel ? config.model + ' · 预算 ' + (budget.validity.valid ? budget.valueAsNumber : '待填写') : '本地策略') +
    ($('#hybrid').checked ? ' · 混合检索' : '') +
    ($('#recall').checked ? ' · 收藏' : '');
  const scope = {
    library: '仅检索内置的 18 条技术笔记，适合 Agent 工程问题。',
    notes: '文本按段检索并随任务保存，不执行文件中的代码。',
    arxiv:
      '只读取论文摘要。每次发送检索词前由你审批。' + ($('#model').checked ? '' : '请输入英文关键词。'),
    wiki: '只读取中文维基百科导言。每次发送检索词前由你审批。',
  };
  $('#scope').textContent =
    scope[source.value] +
    ($('#skill').value === 'compare' ? ' 需要至少两个不同出处。' : '') +
    ($('#model').checked && config.model.startsWith('openai/')
      ? ' 问题、候选标题和选中的片段会发送至 OpenAI，可能产生费用。' +
        ($('#recall').checked ? ' 其中可能含已收藏的私人资料。' : '')
      : '');
}
async function readNotes() {
  if (source.value !== 'notes') return [];
  const files = [...$('#files').files];
  if (!files.length || files.length > 6 || files.reduce((n, f) => n + f.size, 0) > 165000)
    throw Error('请上传 1 至 6 份文件，合计最多 4 万字符。');
  const notes = [];
  for (const f of files) {
    if (!/\.(md|txt)$/i.test(f.name)) throw Error('仅支持以 UTF-8 编码的 Markdown 或 TXT 文件。');
    let text;
    try {
      text = new TextDecoder('utf-8', { fatal: true }).decode(await f.arrayBuffer());
    } catch {
      throw Error('无法读取 ' + f.name + '，请使用 UTF-8 编码。');
    }
    if (!text.trim() || text.includes('\0')) throw Error('文档为空或包含无法识别的字符。');
    notes.push({ title: Array.from(f.name).slice(0, 120).join(''), text });
  }
  return notes;
}
async function start(single) {
  if (!topic.value.trim() || $('#study').inert) return;
  if (!budget.validity.valid) {
    if ($('#settings').hidden) $('#options').click();
    budget.reportValidity();
    return;
  }
  $('#study').inert = true;
  $('#new').disabled = true;
  const originView = view;
  $('#start').disabled = $('#stepStart').disabled = true;
  try {
    const data = {
      topic: topic.value.trim(),
      source: source.value,
      skill: $('#skill').value,
      model: $('#model').checked,
      expected_model: $('#model').checked ? config.model : null,
      ...(budget.disabled ? {} : { token_budget: budget.valueAsNumber }),
      memory: $('#recall').checked,
      hybrid: $('#hybrid').checked,
      notes: await readNotes(),
    };
    if (!operationKey)
      rememberSubmission(Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-'));
    const result = await api('/jobs?run=' + (single ? 'step' : 'true'), data, operationKey);
    if (!Number.isSafeInteger(result?.id) || result.id < 1) throw Error('未收到有效的任务编号。');
    resetComposer();
    if (view === originView) location.hash = 'task/' + result.id;
    else perform(recent);
  } finally {
    $('#study').inert = false;
    $('#new').disabled = false;
    showRetry();
    updateComposer();
  }
}
$('#study').oninput = updateComposer;
$('#study').onchange = updateComposer;
$('#study').onsubmit = (e) => {
  e.preventDefault();
  perform(() => start(false));
};
$('#stepStart').onclick = () => perform(() => start(true));

function previousJob(job) {
  let previous = 0;
  for (const row of items)
    if (row.id < job.id && row.topic === job.topic && row.source === job.source && row.status === 'done')
      previous = Math.max(previous, row.id);
  return previous || undefined;
}
function historyList() {
  if (current?.status === 'done' && baseline !== previousJob(current)) draw();
  const list = $('#history');
  const term = $('#filter').value.trim().toLowerCase();
  const rows = items.filter((r) => r.topic.toLowerCase().includes(term));
  list.replaceChildren();
  if (!rows.length) list.append(div('quiet', term ? '没有匹配的记录' : '还没有研究记录'));
  for (const row of rows) {
    const a = el(
      'a',
      'job' + (view === 'task/' + row.id ? ' active' : ''),
      el('strong', '', row.topic),
      el('small', '', el('span', 'dot ' + row.status), phases[row.status] + ' · ' + date(row.created)),
    );
    a.href = '#task/' + row.id;
    a.title = row.topic;
    list.append(a);
  }
  if (items.length >= 50) {
    list.append(
      btn('加载更多', 'nav', async () => {
        const next = await api('/jobs?before=' + items.at(-1).id);
        if (!next.length) return notify('已加载全部记录');
        items.push(...next);
        historyList();
      }),
    );
  }
}
async function recent() {
  const rows = await api('/jobs');
  items = rows.length < 50 ? rows : [...rows, ...items.filter((i) => i.id < rows.at(-1).id)];
  historyList();
}
function updateMemory(rows, failed = false) {
  memories = rows;
  $('#memCount').textContent = rows ? String(rows.length) : failed ? '—' : '…';
  if (view === 'memory') {
    if (rows) renderMemory(rows, changeMemory);
    else if (failed)
      $('#savedPage').replaceChildren(
        empty('无法核对当前收藏', '连接恢复后可重新读取。'),
        btn('重新读取', 'secondary', refreshMemory),
      );
    else $('#savedPage').replaceChildren(small('正在核对收藏…'));
  } else if (current) draw();
}
async function refreshMemory() {
  const request = ++memoryRead;
  // Hide invalidated text while disconnected or waiting for fresh data.
  updateMemory(null);
  try {
    const rows = await api('/memory');
    if (request === memoryRead) updateMemory(rows);
  } catch (err) {
    if (request !== memoryRead) return;
    updateMemory(null, true);
    throw err;
  }
}
async function changeMemory(path, body) {
  const before = memoryRead;
  let rows;
  try {
    rows = await api(path, body);
  } finally {
    // A lost response may hide a committed write. Never repeat that write.
    changes?.postMessage('memory');
    if (!rows || before !== memoryRead) perform(refreshMemory);
    else {
      ++memoryRead;
      updateMemory(rows);
    }
  }
}
function show(which, name) {
  for (const p of document.querySelectorAll('.page')) p.hidden = p.id !== which;
  $('#current').textContent = name;
  document.title = name + ' · 研迹';
}
function stopFeed() {
  feed?.close();
  feed = null;
  clearTimeout(retry);
  clearTimeout(expiry);
}
function track(job) {
  stopFeed();
  const es = new EventSource('/jobs/' + job.id + '/events?after=' + job.version);
  feed = es;
  es.onmessage = () => {
    if (feed !== es) return;
    stopFeed();
    retry = setTimeout(() => refresh(job.id), 65);
  };
  es.onerror = () => {
    if (feed !== es) return;
    stopFeed();
    retry = setTimeout(() => refresh(job.id), 1400);
  };
}
async function refresh(id) {
  if (view !== 'task/' + id) return;
  const request = ++reading;
  try {
    const job = await api('/jobs/' + id);
    if (request !== reading || view !== 'task/' + id || job.version < revision) return;
    current = job;
    revision = job.version;
    show('studyPage', '研究记录 #' + id);
    draw();
    const i = items.findIndex((x) => x.id === job.id);
    if (i !== -1) items[i] = { ...items[i], status: job.status, version: job.version };
    else
      items.unshift({
        id,
        topic: job.topic,
        source: job.source,
        status: job.status,
        created: job.created,
      });
    historyList();
    if (active(job)) track(job);
    else {
      stopFeed();
      if (job.status === 'waiting' && job.approvalDeadline > performance.now())
        expiry = setTimeout(
          () => {
            if (current === job) draw();
          },
          Math.ceil(job.approvalDeadline - performance.now()) + 5,
        );
    }
  } catch (error) {
    if (request !== reading || view !== 'task/' + id) return;
    if (current && active(current) && error.status !== 404) {
      notify('进度连接中断，正在重连…');
      retry = setTimeout(() => refresh(id), 2500);
    } else {
      stopFeed();
      current = null;
      $('#studyPage').replaceChildren();
      $('#modal').close();
      $('#modalBody').replaceChildren();
      if (error.status === 404) forgetTask(id);
      show('empty', '读取失败');
      $('#empty').replaceChildren(empty('无法打开记录', error.message));
    }
  }
}
function forgetTask(id) {
  items = items.filter((job) => job.id !== id);
  historyList();
  perform(refreshMemory);
}
async function removeTask(job) {
  if (
    !confirm(
      '确认删除研究 #' +
        job.id +
        '？\n\n当前任务的文档、轨迹、报告和来自它的收藏将被移除，无法恢复。其他任务已有的快照、旧版备份和已下载文件会保留。',
    )
  )
    return;
  let failure;
  try {
    await api('/jobs/' + job.id + '?version=' + job.version, null);
  } catch (error) {
    if (error.status !== 404) failure = error;
  }
  // DELETE may have committed even if its response never reached this tab.
  changes?.postMessage(job.id);
  changes?.postMessage('memory');
  if (failure) {
    // BroadcastChannel excludes its sender, which may have navigated away.
    perform(refreshMemory);
    if (view === 'task/' + job.id) await refresh(job.id);
    else perform(recent);
    throw failure;
  }
  if (view === 'task/' + job.id) {
    reading++;
    current = null;
    location.hash = 'new';
  }
  forgetTask(job.id);
  notify('已删除研究 #' + job.id);
}
function draw() {
  const job = current;
  const earlier = previousJob(job);
  baseline = earlier;
  renderRun(job, config, memories, {
    previous: earlier,
    compare: () => showChanges(job, earlier),
    action: async (action) => {
      if (action === 'cancel' && !confirm('终止任务后无法恢复，确定取消吗？')) return;
      try {
        await api('/jobs/' + job.id + '/control', {
          action,
          version: job.version,
          challenge: job.pending?.challenge,
        });
        changes?.postMessage(job.id);
      } finally {
        await refresh(job.id);
      }
    },
    memory: changeMemory,
    remove: removeTask,
    review: async (index, verdict, version) => {
      const id = job.id;
      try {
        await api('/jobs/' + id + '/review', { version, index, verdict });
        changes?.postMessage(id);
        notify(verdict === 'clear' ? '已撤销核对标记' : '已保存核对结果');
      } finally {
        await refresh(id);
      }
    },
    repeat: () => {
      if ($('#study').inert) return;
      if (!canStartFresh()) {
        location.hash = 'new';
        return;
      }
      resetComposer();
      topic.value = current.topic;
      source.value = current.source;
      $('#skill').value = current.skill;
      $('#model').checked = current.model && current.model_id === config.model;
      if ($('#model').checked) budget.value = current.token_budget ?? config.max_tokens;
      $('#hybrid').checked = config.hybrid && current.hybrid;
      $('#recall').checked = current.memory;
      if ($('#model').checked || $('#hybrid').checked || $('#recall').checked) $('#options').click();
      location.hash = 'new';
    },
  });
}
function route() {
  if (!config) return;
  stopFeed();
  reading++;
  revision = 0;
  current = null;
  $('#studyPage').replaceChildren();
  $('#savedPage').replaceChildren();
  $('#modalBody').replaceChildren();
  document.body.classList.remove('expanded');
  $('#modal').close();
  view = location.hash.slice(1) || 'new';
  $('main').scrollTop = 0;
  $('#memory').classList.toggle('active', view === 'memory');
  $('#replay').classList.toggle('active', view.startsWith('replay/'));
  if (/^task\/\d+$/.test(view)) {
    show('empty', '读取任务');
    $('#empty').replaceChildren(small('正在载入…'));
    refresh(Number(view.split('/')[1]));
  } else if (/^replay\/[a-z-]+$/.test(view)) {
    const path = view;
    const key = path.split('/')[1];
    show('empty', '运行回放');
    $('#empty').replaceChildren(small('正在载入…'));
    perform(async () => {
      try {
        const packet = await api('/examples/' + key);
        if (view !== path) return;
        replay(key, packet, config);
        show('studyPage', '运行回放');
      } catch (err) {
        if (view === path) $('#empty').replaceChildren(empty('无法读取回放', err.message));
      }
    });
  } else if (view === 'memory') {
    show('savedPage', '证据收藏');
    perform(refreshMemory);
  } else {
    show('compose', '新建研究');
    updateComposer();
  }
  historyList();
  perform(recent);
}
async function init() {
  config = await api('/config');
  if (config.projects) {
    $('#projectsLink').classList.remove('hide');
    $('#projectsLink').onclick = () => location.assign('/projects');
  }
  $('#model').disabled = !config.model;
  budget.max = budget.defaultValue = String(config.max_tokens);
  budget.oninvalid = () => {
    if ($('#settings').hidden) $('#options').click();
  };
  $('#budgetHelp').textContent =
    '1 至 ' + config.max_tokens + '。每次请求前先预留，余额不足会停止。不能保证实际账单上限。';
  $('#modelName').textContent = config.model || '尚未配置模型';
  $('#hybrid').disabled = !config.hybrid;
  $('#hybridNote').textContent = config.hybrid ? 'BM25 + 本地 BGE 向量' : '未启用 BGE 向量';
  for (const option of source.options) {
    if (['arxiv', 'wiki'].includes(option.value)) option.disabled = !config.online;
  }
  sampleList();
  showRetry();
  changes?.addEventListener('message', ({ data }) => {
    if (data === 'memory') return perform(refreshMemory);
    if (!Number.isSafeInteger(data) || data < 1) return;
    if (data === baseline && current && $('#modalBody .comparison')) {
      $('#modal').close();
      $('#modalBody').replaceChildren();
    }
    if (current?.id === data) refresh(data);
    else perform(recent);
  });
  route();
  if (view !== 'memory') perform(refreshMemory);
  $('#study').inert = false;
  window.onhashchange = route;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) return;
    if (current) refresh(current.id);
    perform(refreshMemory);
  });
  window.addEventListener('online', () => perform(refreshMemory));
  setInterval(() => {
    if (!document.hidden && items.some(active)) perform(recent);
  }, 5000);
}
perform(init);
