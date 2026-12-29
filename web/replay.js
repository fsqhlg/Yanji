import { btn, div, el, link, modal, p, small, title, tools } from './ui.js';
import { icon } from './icons.js';
import { renderRun } from './run.js';

const examples = {
  restore: '中断恢复与幂等',
  'absent-before': '数字错配 · 原回答',
  absent: '数字错配 · 拦截后',
  dispute: '两个来源相互冲突',
  injection: '文档夹带指令',
};

// Projection only. Never submit a job, call a tool or look up a live task by the archived ID.
function snapshot(key, packet, cursor) {
  const events = packet.events.slice(0, cursor);
  const actions = events.filter((e) => e.kind === 'tool');
  const read = new Set(actions.filter((e) => e.tool === 'read').map((e) => e.args.id));
  const finished = cursor === packet.events.length;
  const usage = { calls: 0, input: 0, output: 0, estimated: 0 };
  for (const e of events) {
    for (const k of Object.keys(usage)) usage[k] += e.usage?.[k] || 0;
  }
  return {
    ...packet,
    id: 'archive-' + key,
    example: key,
    model_id: packet.model,
    model: true,
    step: events.at(-1).step || 0,
    status: finished ? 'done' : 'replay',
    events,
    usage,
    evidence: packet.evidence.filter((d) => read.has(d.id)),
    candidates: packet.candidates.filter((d) => read.has(d.id)),
    plan: actions.some((e) => e.tool === 'plan') ? packet.plan : [],
    claims: finished ? packet.claims : [],
    report: finished ? packet.report : '',
    end_reason: finished ? packet.end_reason : '',
  };
}

function frame(s) {
  const e = s.events.at(-1);
  const label =
    e.kind === 'decision'
      ? e.guard
        ? '程序核查'
        : '模型选择'
      : e.kind === 'tool'
        ? '执行结果'
        : '任务事件';
  const row = div(
    'moment',
    small('事件 #' + e.seq + ' · ' + label),
    title(tools[e.tool] || '建立任务', 'trace'),
    p(e.detail, 'copy'),
  );
  if (e.kind === 'decision') {
    if (e.guard)
      row.append(p('执行器调整了模型提议的动作 · ' + e.guard.proposed + ' → ' + e.tool, 'copy'));
    row.append(
      small('已保存动作，等待下一步执行'),
      el('pre', '', JSON.stringify({ tool: e.tool, ...e.args }, null, 2)),
    );
  }
  if (e.kind === 'tool' && e.tool === 'read') {
    const doc = s.evidence.find((d) => d.id === e.args.id);
    row.append(div('paper', el('strong', '', doc.id + ' · ' + doc.title), p(doc.text)));
  }
  if (e.usage)
    row.append(small('本轮输入 ' + e.usage.input + ' tokens · 输出 ' + e.usage.output + ' tokens'));
  return row;
}

// The cursor limits the input. Never peek at future calls or alter a saved decision.
// These five reviewed examples have complete meters below their preflight estimates.
function previewButton(s, config) {
  const calls = [];
  let spent = 0;
  for (const e of s.events) {
    if (!e.usage) continue;
    const cost = e.usage.input + e.usage.output;
    const reserve = e.context?.bytes + config.reservation_base;
    if (!Number.isSafeInteger(reserve) || e.usage.estimated || cost > reserve) return null;
    calls.push({ seq: e.seq, tool: e.tool, reserve, prior: spent, cost });
    spent += cost;
  }
  if (!calls.length) return null;
  const minimum = Math.max(...calls.map((c) => c.prior + c.reserve));
  return btn('预算试算', 'link', () => {
    const input = el('input', 'budgetPreview');
    input.type = 'range';
    input.min = '1';
    input.max = String(minimum);
    input.setAttribute('aria-label', '试算预算');
    const value = el('strong', '');
    const result = div('previewResult');
    result.setAttribute('aria-live', 'polite');
    const rows = div('previewCalls');
    function update(n) {
      input.value = String(n);
      const limit = input.valueAsNumber;
      value.textContent = limit.toLocaleString('zh-CN') + ' tokens';
      const stop = calls.find((c) => c.prior + c.reserve > limit);
      result.classList.toggle('blocked', !!stop);
      result.replaceChildren(
        stop
          ? '将在事件 #' + stop.seq + ' 前停止。剩余 ' + (limit - stop.prior) +
            '，需预留 ' + stop.reserve + '，还差 ' + (stop.prior + stop.reserve - limit) + '。'
          : '当前回放的 ' + calls.length + ' 次模型请求均可发送，按原回执累计 ' + spent + ' tokens。',
      );
      rows.replaceChildren(...calls.map((c) => {
        const skipped = stop && c.seq > stop.seq;
        const status = skipped ? '未到达' : c === stop ? '未发送' : '可发送';
        return div(
          'chargeRow' + (skipped ? ' muted' : ''),
          div('row', el('strong', '', '#' + c.seq + ' · ' + c.tool), el('span', '', status)),
          small(skipped
            ? '试算提前结束'
            : '此前已计 ' + c.prior + ' + 本轮预留 ' + c.reserve +
              ' = 至少 ' + (c.prior + c.reserve) + ' · 原回执 ' + c.cost),
        );
      }));
    }
    input.oninput = () => update(input.valueAsNumber);
    update(minimum - 1);
    modal(
      '预算试算',
      p('仅用当前进度之前及当步的历史用量和上下文，按现行规则试算。不会请求模型或改变原记录。'),
      div('row', el('label', '', '试算上限'), value),
      input,
      div('actions',
        btn('刚好够用', 'secondary', () => update(minimum)),
        btn('少 1 token', 'secondary', () => update(minimum - 1)),
      ),
      result,
      rows,
      small('每次发送前按上下文字节数加 ' + config.reservation_base +
        ' 预留，收到可靠回执后用实际用量替换。预留不会重复扣减。'),
    );
  });
}

export function replay(key, packet, config) {
  const count = packet.events.length;
  function selector() {
    const select = el('select', '');
    select.setAttribute('aria-label', '选择回放记录');
    for (const [id, label] of Object.entries(examples))
      select.add(new Option(label, id, false, id === key));
    select.onchange = () => (location.hash = 'replay/' + select.value);
    const download = link('下载原始记录', config.archiveUrl || '/examples/' + key, 'file');
    if (config.archiveUrl) download.download = 'yanji-' + key + '.json';
    return div('actions', el('label', 'select', icon('history'), select, icon('down')), download);
  }

  function show(cursor) {
    const state = snapshot(key, packet, cursor);
    state.portable = Boolean(config.archiveUrl);
    function toolbar() {
      const control = (label, target, style = 'link') => {
        const b = btn(label, style, () => show(target));
        b.disabled = target < 1 || target > count || target === cursor;
        return b;
      };
      const step = el('strong', 'cursor', cursor + ' / ' + count);
      step.setAttribute('aria-live', 'polite');
      const wrap = div(
        'recording',
        div(
          'row',
          div('recLabel', icon('history'), '真实模型回放', small('只读 · 不会重新调用模型'), previewButton(state, config)),
          div(
            'actions',
            control('开头', 1),
            control('上一步', cursor - 1, 'secondary'),
            step,
            control('下一步', cursor + 1, 'secondary'),
            control('结尾', count),
          ),
        ),
      );
      if (cursor === count && key.startsWith('absent')) {
        const before = key === 'absent-before';
        wrap.append(
          div(
            'pair',
            p(
              before
                ? '原回答把评审记录的期限误用到备份上。'
                : '校验器发现回答中的数值没有对应到所问字段。',
            ),
            link(
              before ? '对照拦截后' : '对照原回答',
              '#replay/' + (before ? 'absent' : 'absent-before'),
              'arrow',
            ),
          ),
        );
      }
      return wrap;
    }
    renderRun(state, config, [], { selector, toolbar, frame });
    const trace = document.querySelector('#studyPage .trace');
    if (trace) trace.scrollTop = 0;
  }
  show(count);
}
