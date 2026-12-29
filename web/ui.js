import { icon } from './icons.js';
export const $ = (selector) => document.querySelector(selector);
export const phases = {
  replay: '回放中',
  paused: '已暂停',
  running: '运行中',
  once: '单步执行',
  waiting: '等待审批',
  pausing: '暂停中',
  cancelled: '已取消',
  done: '已完成',
  failed: '执行异常',
};
export const sources = {
  library: '内置技术笔记',
  notes: '自带文档',
  arxiv: 'arXiv 摘要',
  wiki: '中文维基导言',
  memory: '收藏快照',
};
export const tools = {
  plan: '拆解问题',
  read: '读取资料',
  search: '检索资料',
  recall: '调用记忆',
  finish: '生成报告',
  abstain: '保留证据并停止',
};
export const active = (s) => ['running', 'once', 'pausing'].includes(s.status);
export const time = (ts) => new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false });
export const date = (ts) =>
  new Date(ts * 1000).toLocaleString('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
export function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}
export const div = (cls, ...content) => el('div', cls, ...content);
export const small = (text) => el('small', '', text);
export const p = (text, cls) => el('p', cls, text);
export const title = (text, symbol) => el('h2', '', symbol ? icon(symbol) : null, text);
export function btn(label, cls, action, key) {
  const node = el('button', cls, key ? icon(key) : null, label);
  node.type = 'button';
  node.onclick = () => perform(action, node);
  return node;
}
export function link(label, href, symbol) {
  const a = el('a', 'link', symbol ? icon(symbol) : null, label);
  a.href = href;
  return a;
}
export function modal(label, ...content) {
  $('#caption').textContent = label;
  $('#modalBody').replaceChildren(...content.filter((item) => item != null));
  $('#modal').showModal();
}
let noticeTimer;
export function notify(text, bad = false) {
  const n = $('#notice');
  n.textContent = text;
  n.hidden = false;
  n.classList.toggle('bad', bad);
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => (n.hidden = true), bad ? 6500 : 2500);
}
export async function perform(action, button) {
  if (button) button.disabled = true;
  try {
    await action();
  } catch (e) {
    notify(e.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}
export async function api(url, body, key) {
  const headers = {};
  if (key) headers['Idempotency-Key'] = key;
  const init = { headers, signal: AbortSignal.timeout(30000) };
  if (body === null) init.method = 'DELETE';
  else if (body !== undefined) {
    init.method = 'POST';
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let response;
  const started = performance.now();
  try {
    response = await fetch(url, init);
  } catch {
    throw Error('连接中断，请检查服务状态后重试。');
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const error = Error(payload.detail || '请求失败 · HTTP ' + response.status);
    error.status = response.status;
    throw error;
  }
  const data = await response.json();
  const ttl = response.headers.get('Yanji-Approval-TTL-Ms');
  if (ttl !== null && data.status === 'waiting') data.approvalDeadline = started + Number(ttl);
  return data;
}
export function empty(heading, message, symbol = 'file') {
  return div('emptyBox', icon(symbol), el('h3', '', heading), p(message));
}
export function showEnvironment(config) {
  modal(
    '运行环境',
    title('执行策略', 'layers'),
    p(
      config.model
        ? '可使用 ' + config.model + ' 或本地确定性策略。'
        : '当前仅启用本地确定性策略，按规则检索并提取原文。配置模型后可由模型选择工具和归纳结论。',
    ),
    title('检索与隔离', 'shield'),
    p(
      config.online
        ? '通过 ' + config.transport + ' 检索，隔离解析可用。arXiv 和中文维基每次检索前均需确认。'
        : '当前无法保证解析隔离，联网检索已关闭。内置笔记和自带文档可正常使用。',
    ),
    p(config.hybrid ? '可选本地 BGE 向量与 BM25 结合的混合检索。' : '当前使用 BM25 检索。'),
    title('任务边界', 'trace'),
    p(
      '单次任务最多 ' +
        config.max_steps +
        ' 步、3 次检索、5 份证据。模型用量预算 ' +
        config.max_tokens +
        ' tokens，实际返回值和缺失估算分别记录。',
    ),
    small('数据保存在当前服务的 SQLite 文件中。服务休眠时任务暂停，服务重启后恢复运行。'),
  );
}
export function showGuide() {
  modal(
    '如何使用研迹',
    title('1 · 选择问题和资料来源'),
    p(
      '内置资料适合研究 Agent 工程。也可以添加自己的 TXT 或 Markdown 文档。上传内容保存在本次任务中。联网模式只读取摘要或导言。',
    ),
    title('2 · 控制执行过程'),
    p(
      '开始研究会在后台执行。单步运行一次只完成一个工具动作。启用模型后，任务目标和被选中的资料片段会交给配置的模型处理。',
    ),
    title('3 · 核查证据'),
    p(
      '点击 D1 等编号即可对照保存的原文。系统检查引用和位置，结论是否成立仍需你判断。导出的 JSON 包含研究问题、摘录和事件记录，请谨慎分享。',
    ),
    title('4 · 选择长期记忆'),
    p(
      '新建任务可以在设置中调用收藏。任务创建后新增的收藏不会加入本次研究，已移除或过期的收藏也无法新召回。已保存的候选和引用仍会保留。',
    ),
  );
}
