import { icon } from './icons.js';
import {
  $,
  div,
  el,
  btn,
  title,
  small,
  modal,
  link,
  api,
  p,
  active,
  empty,
  phases,
  sources,
  tools,
  time,
  date,
  notify,
} from './ui.js';
const eventLabels = {
  create: '建立检查点',
  decision: '选择工具',
  tool: '工具结果',
  control: '用户操作',
  review: '人工核对',
  expired: '回收工作租约',
  failure: '执行失败',
  rejected: '决策被拒绝',
  approval: '等待授权',
  retry: '等待重试',
  throttle: '请求限流',
  abstain: '证据不足',
  limit: '达到执行边界',
};
let selectedTab = 'report',
  lastJob;

// Match the executed finish to its saved decision, allowing intervening pauses
// and later human reviews. An earlier proposal or reconstructed prompt won't do.
function synthesisSpan(s, e) {
  const [decision, result] = s.events
    .filter((event) => ['decision', 'approval', 'tool'].includes(event.kind))
    .slice(-2);
  if (
    decision?.kind !== 'decision' ||
    decision.tool !== 'finish' ||
    decision.replayed_seq != null ||
    result?.kind !== 'tool' ||
    result.tool !== 'finish' ||
    !result.binding ||
    decision.binding !== result.binding ||
    decision.step + 1 !== result.step
  )
    return null;
  const span = decision.context?.spans?.[e.id];
  if (!Array.isArray(span) || span.length !== 2 || !span.every(Number.isInteger)) return null;
  // The API independently recomputes the same receipt as Markdown. A
  // historical recording may predate digests and is labelled separately.
  if (!s.example && (
    decision.usage?.calls !== 1 ||
    !result.evidence_digest ||
    result.evidence_digest !== decision.context.evidence_digest ||
    !s.synthesis_spans ||
    Object.keys(s.synthesis_spans).length !== s.evidence.length ||
    s.evidence.some(({ id }) => {
      const pair = s.synthesis_spans[id];
      const saved = decision.context.spans[id];
      return !Array.isArray(pair) || !Array.isArray(saved) || saved.length !== 2 ||
        pair.length !== 2 || pair[0] !== saved[0] || pair[1] !== saved[1];
    })
  )) return null;
  const [lo, hi] = span;
  return 0 <= lo && lo < hi && hi <= Array.from(e.text).length ? span : null;
}

function excerptView(s, e, valid) {
  const synthesized = s.status === 'done' && s.end_reason === '模型归纳';
  const span = synthesized && valid && synthesisSpan(s, e);
  if (!span) {
    return {
      note: synthesized ? small('无法确认归纳请求范围，仅显示已读摘录。') : null,
      text: el('mark', '', e.text),
    };
  }
  const chars = Array.from(e.text);
  const [lo, hi] = span;
  const base = e.offset + e.start;
  const size = hi - lo === chars.length ? '完整摘录' : ` ${hi - lo} / ${chars.length} 字`;
  return {
    note: div(
      'requestRange',
      el('span', 'rangeKey', s.example ? '历史归纳请求' : '归纳请求'),
      `送入${size} · 原文 [${base + lo}, ${base + hi})`,
    ),
    text: el(
      'span',
      'readSpan',
      chars.slice(0, lo).join(''),
      el('mark', '', chars.slice(lo, hi).join('')),
      chars.slice(hi).join(''),
    ),
  };
}

function inspect(s, e) {
  return async () => {
    const owner = $('#studyPage h1');
    const { document: doc, valid } = s.example
      ? { document: s.candidates.find((d) => d.id === e.id), valid: s.verification.spans[e.id] }
      : await api('/jobs/' + s.id + '/evidence/' + e.id);
    if (!owner?.isConnected) return;
    // Python indexes Unicode code points. JS String.slice uses UTF-16 code units.
    const chars = Array.from(doc.text);
    const view = excerptView(s, e, valid);
    const body = div(
      'previewText',
      chars.slice(0, e.start).join(''),
      valid ? view.text : el('mark', '', chars.slice(e.start, e.end).join('')),
      chars.slice(e.end).join(''),
    );
    const buttons = div('flex');
    if (!s.portable && doc.url.startsWith('https://')) {
      const a = link(s.source === 'library' ? '打开延伸阅读' : '原始出处', doc.url, 'diag');
      a.target = '_blank';
      a.rel = 'noreferrer noopener';
      buttons.append(a);
    }
    const start = e.offset + e.start,
      end = e.offset + e.end;
    modal(
      e.id + ' · ' + e.title,
      small(sources[e.origin] + ' · 已读摘录 [' + start + ', ' + end + ')'),
      view.note,
      e.bookmark
        ? p(
            '来自研究 #' +
              e.bookmark.from_job +
              ' · 收藏于 ' +
              date(e.bookmark.saved) +
              '。请核对资料时效。',
            'muted',
          )
        : null,
      body,
      p(
        valid ? '指纹和片段位置一致。请逐句判断结论是否得到支持。' : '警告：当前快照与引用不一致。',
        valid ? 'muted' : 'danger',
      ),
      small('SHA-256 · ' + doc.digest),
      buttons,
    );
    body.querySelector('mark').scrollIntoView({ block: 'center' });
  };
}
function evidenceCard(s, e, memories, hooks) {
  const saved = memories?.find((m) => m.doc.memory_id === e.memory_id);
  const button = btn(
    '',
    'icon' + (saved ? ' saved' : ''),
    async () => {
      if (saved) {
        await hooks.memory('/memory/' + saved.id, null);
        notify('已从收藏中移除');
      } else {
        await hooks.memory('/jobs/' + s.id + '/memory/' + e.id, {});
        notify('已收藏该片段');
      }
    },
    'bookmark',
  );
  button.disabled = !memories;
  button.setAttribute('aria-label', !memories ? '收藏状态未知' : saved ? '移除收藏' : '收藏证据');
  button.title = button.getAttribute('aria-label');
  return div(
    'paper',
    div('row', el('h3', '', btn(e.id, 'cite', inspect(s, e)), e.title), s.example ? null : button),
    p(e.text),
    div('row', small(sources[e.origin]), btn('核对原文', 'link', inspect(s, e), 'book')),
  );
}
const labels = { supported: '支持', partial: '部分支持', unsupported: '不支持', clear: '撤销标记' };
function rate(s, index, hooks) {
  const c = s.claims[index];
  const buttons = div('flex');
  for (const [key, label] of Object.entries(labels)) {
    if (key === 'clear' && !s.reviews?.[index]) continue;
    buttons.append(
      btn(label, s.reviews?.[index] === key ? 'primary' : 'secondary', async () => {
        $('#modal').close();
        await hooks.review(index, key, s.version);
      }),
    );
  }
  const sources = c.refs.map((ref) => s.evidence.find((e) => e.id === ref)).filter(Boolean);
  modal(
    '核对第 ' + (index + 1) + ' 条结论',
    p(c.text, 'copy'),
    ...sources.map((e) => {
      const view = excerptView(s, e, s.verification.spans[e.id]);
      return div(
        'paper',
        el('strong', '', e.id + ' · ' + e.title),
        view.note,
        p(view.note ? view.text : e.text),
      );
    }),
    p('这些片段对结论的支持程度如何？', 'muted'),
    buttons,
  );
}
function sourcePanel(s, summary) {
  const docs = new Map(s.evidence.map((e) => [e.id, e]));
  const gap = summary.required - summary.read;
  const message = gap > 0
    ? '还缺 ' + gap + ' 个出处。同一文档读多段也只算一次。'
    : '同一文档的片段已合并计数。不同出处仍可能互相转述。';
  const panel = div(
    'sourcePanel',
    div('row', el('strong', '', '出处核对'), small('至少 ' + summary.required + ' 个出处')),
    p('已读 ' + summary.read + ' 个出处 · 实际引用 ' + summary.cited + ' 个'),
  );
  for (const group of summary.groups) {
    const evidence = group.refs.map((id) => docs.get(id)).filter(Boolean);
    if (!evidence.length) continue;
    const positions = s.claims.flatMap((claim, i) =>
      claim.refs.some((id) => group.cited.includes(id)) ? [i + 1] : [],
    );
    panel.append(div(
      'sourceLine',
      el('strong', '', evidence[0].title),
      div('flex', ...evidence.map((d) => btn(d.id, 'cite', inspect(s, d)))),
      small(positions.length ? '第 ' + positions.join('、') + ' 条引用' : '未引用'),
    ));
  }
  panel.append(small(message));
  return panel;
}

function reportBody(s, hooks) {
  const box = div();
  if (s.example && s.status === 'replay') return hooks.frame(s);
  if (!s.example && s.source_coverage) box.append(sourcePanel(s, s.source_coverage));
  if (!s.claims.length) {
    const finished = s.status === 'done';
    box.append(
      empty(
        finished
          ? s.evidence.length
            ? s.result_label || s.end_reason
            : '未形成结论'
          : s.status === 'cancelled'
            ? '本次研究已终止'
            : '等待研究结果',
        finished
          ? s.report
          : s.status === 'waiting'
            ? '请先审批待执行的检索。'
            : '当前已保留 ' + s.evidence.length + ' 份证据。可以在执行轨迹中查看每一步。',
        'layers',
      ),
    );
    if (finished && s.evidence.length) {
      box.append(
        ...s.evidence.map((e) =>
          div('paper', el('h3', '', btn(e.id, 'cite', inspect(s, e)), e.title), p(e.text)),
        ),
      );
    }
  } else {
    if (s.model && s.end_reason !== '模型归纳') {
      box.append(p('本次未生成模型结论。以下为可核对的原文摘录。', 'muted'));
    }
    if (s.review_hint && s.claims.some((_, i) => !s.reviews?.[i])) {
      const { ref, matched, terms } = s.review_hint;
      box.append(
        div(
          'reviewHint',
          div('flex', icon('info'), el('strong', '', '建议优先核对原文')),
          p(
            ref +
              ' 中的一句话最多匹配问题里的 ' +
              matched +
              ' / ' +
              terms +
              ' 个检索词项。请核对材料是否直接回答了问题。同义改写也可能触发提示。',
          ),
        ),
      );
    }
    for (const [index, c] of s.claims.entries()) {
      const row = p(c.text, 'copy');
      for (const ref of c.refs) {
        const e = s.evidence.find((d) => d.id === ref);
        if (e) row.append(btn(ref, 'cite', inspect(s, e)));
      }
      const verdict = s.reviews?.[index];
      box.append(
        div(
          'finding',
          row,
          s.example
            ? null
            : btn(
                verdict ? '人工核对 · ' + labels[verdict] : '核对结论',
                'link verdict ' + (verdict || ''),
                () => rate(s, index, hooks),
                verdict ? 'check' : 'search',
              ),
        ),
      );
    }
    const v = s.verification;
    box.append(
      div(
        'evidenceMeta',
        div('flex', icon('shield'), s.end_reason, ' · ' + v.linked + ' / ' + v.claims + ' 条已关联原文'),
        small(
          v.intact
            ? '引用与快照一致。已人工核对 ' +
                Object.keys(s.reviews || {}).length +
                ' / ' +
                v.claims +
                ' 条。'
            : '有引用未通过完整性检查，请逐条复核。',
        ),
      ),
    );
  }
  if (s.status === 'done' && !s.example) {
    const md = link('下载 Markdown', '/jobs/' + s.id + '/export/md', 'save');
    const data = link('导出证据包', '/jobs/' + s.id + '/export/json', 'file');
    const row = div('row', md, data);
    row.classList.add('downloads');
    box.append(row);
  }
  return box;
}
function contextDetails(s, event) {
  const ctx = event.context;
  if (!ctx?.spans) return [];
  const names = {
    window: '保留最近三步',
    last_feedback: '精简历史反馈',
    compact_index: '缩短候选和检索词',
    focus_evidence: '选取相关原文',
    compact_plan: '精简计划',
    minimum_fields: '仅保留关键字段',
  };
  const docs = [];
  const final = s.end_reason === '模型归纳' &&
    s.events.findLast((e) => e.kind === 'decision') === event;
  if (final && s.evidence.some((e) => !synthesisSpan(s, e)))
    return [small('无法确认归纳请求范围，请核对原始事件。')];
  for (const [id, span] of Object.entries(ctx.spans)) {
    if (!Array.isArray(span)) continue;
    const [lo, hi] = span;
    const source = s.evidence.find((item) => item.id === id);
    if (!source) continue;
    const text = Array.from(source.text).slice(lo, hi).join('');
    docs.push(
      div(
        'paper',
        el('strong', '', id + ' · ' + source.title),
        p(text),
        small('摘录内字符范围 [' + lo + ', ' + hi + ')'),
      ),
    );
  }
  return [
    title('本轮上下文', 'layers'),
    p(ctx.before_bytes + ' → ' + ctx.bytes + ' 字节 · 可用工具 ' + ctx.tools.join(' / ')),
    small(ctx.stages.map((k) => names[k] || k).join(' · ') || '无需压缩'),
    ...(docs.length
      ? [title(event.usage ? '放入请求的证据片段' : '构建的证据窗口 · 无发送计量', 'book'), ...docs]
      : [p('本轮尚未加入证据。', 'muted')]),
    title('事件记录', 'trace'),
  ];
}
const tokens = (n) => n.toLocaleString('zh-CN');
const charged = (u) => u.input + u.output + u.estimated;

function budgetPanel(s, config) {
  if (!s.model || s.example) return null;
  const limit = s.token_budget ?? config.max_tokens;
  const used = charged(s.usage);
  const left = limit - used;
  const progress = el('progress', '');
  progress.max = limit;
  progress.value = Math.min(limit, used);
  progress.setAttribute('aria-label', '已用任务预算');
  const block = s.events.findLast((e) => e.required_tokens != null);
  const message = block
    ? '剩余 ' + tokens(left) + '，需预留 ' + tokens(block.required_tokens) + '，未发送。'
    : left < 0
      ? '回执或估算超出上限 ' + tokens(-left) + '，后续请求已停止。'
      : '剩余 ' + tokens(left) + ' tokens';
  return div(
    'budgetPanel' + (block || left < 0 ? ' limited' : ''),
    div('row', el('strong', '', '任务预算'), small(tokens(used) + ' / ' + tokens(limit))),
    progress,
    div('row', small(message), s.usage.estimated ? small('含估算 ' + tokens(s.usage.estimated)) : null),
  );
}

function usageBreakdown(s) {
  const items = [];
  let total = 0;
  for (const e of s.events) {
    const u = e.usage;
    if (!u && e.required_tokens == null) continue;
    if (u) total += charged(u);
    const label = !u ? '未发送' : e.unconfirmed ? '回执丢失' : u.estimated ? '保守估算' : '已计量';
    const note = !u
      ? '需要预留 ' + tokens(e.required_tokens) + '，本次未扣减'
      : u.estimated
        ? '估算 ' + tokens(u.estimated) + (e.unconfirmed ? ' · 请求可能已执行' : '')
        : '输入 ' + tokens(u.input) + ' · 输出 ' + tokens(u.output);
    const facts = [
      ['reported_minimum', '已知分项'],
      ['reported_parts', '分项之和'],
      ['reported_total', '服务端总数'],
    ].filter(([key]) => e[key] != null);
    items.push(
      div(
        'chargeRow',
        div('row', el('strong', '', '#' + e.seq + ' · ' + label), small('累计 ' + tokens(total))),
        p(note),
        facts.length ? small(facts.map(([key, name]) => name + ' ' + tokens(e[key])).join(' · ')) : null,
        e.context ? small('上下文 ' + e.context.before_bytes + ' → ' + e.context.bytes +
          ' 字节 · 省略 ' + e.context.omitted + ' 条旧观察') : null,
      ),
    );
  }
  return items;
}

function timeline(s, config) {
  const trace = div('trace');
  const total = charged(s.usage);
  const elapsed = s.events.reduce((sum, e) => sum + (e.ms || 0), 0);
  const metric = (label, value) => div('metric', small(label), el('strong', '', value));
  for (const e of s.events.slice().reverse()) {
    const label = e.guard
      ? '程序核查'
      : (e.kind === 'tool' ? tools[e.tool] : eventLabels[e.kind]) || e.kind;
    const entry = div('entry ' + e.kind, div('title', el('strong', '', label), small(time(e.at))));
    if (e.kind === 'decision') entry.append(p(e.detail + ' · ' + e.tool));
    else entry.append(p(e.detail));
    const duration = e.ms !== undefined ? ' · ' + (e.ms < 1 ? '<1' : Math.round(e.ms)) + ' ms' : '';
    entry.append(
      btn('#' + e.seq + duration + ' · 查看详情', 'link', () => {
        modal(
          '事件 #' + e.seq + ' · ' + label,
          small((s.example ? '存档回放' : '研究 #' + s.id) + ' · ' + date(e.at)),
          ...contextDetails(s, e),
          el('pre', '', JSON.stringify(e, null, 2)),
        );
      }),
    );
    trace.append(entry);
  }
  const summary = btn('用量明细', 'link', () => {
    const charges = usageBreakdown(s);
    modal(
      '用量明细',
      small((s.example ? '历史回放' : '研究 #' + s.id) + ' · ' + s.model_id + ' · 事件 #' + s.events.at(-1).seq),
      budgetPanel(s, config),
      p('已确认输入 ' + tokens(s.usage.input) + ' · 输出 ' + tokens(s.usage.output) +
        ' · 估算 ' + tokens(s.usage.estimated) + ' tokens'),
      small('按已保存的事件累计，估算不代表实际账单。操作耗时 ' +
        (elapsed / 1000).toFixed(2) + ' 秒，不含排队与人工等待。'),
      ...(charges.length ? charges : [p('当前没有模型调用记录。', 'muted')]),
    );
  });
  return div(
    'card tracker',
    div('row', title('执行轨迹', 'trace'), summary),
    div(
      'metrics',
      metric('完成步骤', s.step + ' / ' + config.max_steps),
      metric('模型调用', s.usage.calls),
      metric('已计 Tokens', tokens(total)),
    ),
    budgetPanel(s, config),
    trace,
  );
}
function controls(s, hooks) {
  if (s.example) return hooks.selector();
  const bar = div('actions');
  const add = (action, text, style, key) =>
    bar.append(btn(text, style, () => hooks.action(action), key));
  if (['paused', 'failed'].includes(s.status)) {
    add('step', '执行一步', 'secondary', 'step');
    add('run', s.status === 'failed' ? '从检查点重试' : '继续运行', 'primary', 'play');
  } else if (active(s) && s.status !== 'pausing') add('pause', '暂停', 'secondary', 'pause');
  if (['cancelled', 'done'].includes(s.status)) {
    if (s.status === 'done' && hooks.previous)
      bar.append(btn('对照 #' + hooks.previous, 'secondary', hooks.compare, 'layers'));
    bar.append(btn('复用设置', 'secondary', hooks.repeat, 'refresh'));
    const remove = btn('删除研究', 'link danger', () => hooks.remove(s), 'trash');
    bar.append(remove);
  } else add('cancel', '终止', 'link danger', 'x');
  return bar;
}
function approval(s, hooks) {
  const pnd = s.pending;
  const host = s.source === 'arxiv' ? 'export.arxiv.org' : 'zh.wikipedia.org';
  const expired = performance.now() >= s.approvalDeadline;
  return div(
    'approval',
    title('确认外部检索', 'shield'),
    p(
      '目标 ' +
        host +
        ' · ' +
        (expired
          ? '审批已到期，刷新不会发送查询。'
          : '仅授权本次查询及其有限重试，' + time(pnd.expires) + ' 到期。'),
    ),
    el('pre', '', pnd.args.query),
    div(
      'actions',
      expired
        ? btn('刷新审批', 'primary', () => hooks.action('renew'), 'refresh')
        : btn('允许检索', 'primary', () => hooks.action('approve'), 'check'),
      btn('拒绝并暂停', 'secondary', () => hooks.action('deny'), 'x'),
    ),
  );
}
export function renderRun(s, config, memories, hooks) {
  const page = $('#studyPage');
  const same = lastJob === s.id;
  if (!same) {
    lastJob = s.id;
    selectedTab = 'report';
  }
  const prior = page.querySelector('.trace')?.scrollTop || 0;
  const planOpen = same ? page.querySelector('details')?.open : undefined;
  const status = div('status ' + s.status, el('span', 'dot ' + s.status), phases[s.status]);
  const meta = div(
    'meta',
    status,
    sources[s.source],
    '·',
    s.skill === 'brief' ? '证据简报' : '交叉核对',
    '·',
    s.model ? s.model_id : '本地策略',
    s.hybrid ? '· 混合检索' : '',
  );
  page.replaceChildren(div('row', meta, controls(s, hooks)), el('h1', '', s.topic));
  if (s.example) page.append(hooks.toolbar());
  if (s.status === 'waiting') page.append(approval(s, hooks));
  if (s.status === 'failed')
    page.append(div('failure', title('任务保留在上一检查点', 'info'), p(s.error)));
  if (active(s) && s.due > Date.now() / 1000)
    page.append(small('计划于 ' + time(s.due) + ' 继续执行。'));
  const left = div('results');
  if (s.plan.length) {
    const plan = el(
      'details',
      'card',
      el('summary', 'expand', '研究问题 · ' + s.plan.length),
      el('ol', '', ...s.plan.map((q) => el('li', '', q))),
    );
    plan.open = planOpen ?? s.status !== 'done';
    left.append(plan);
  }
  const tabs = div('tabs');
  for (const [key, label] of [
    ['report', '研究报告'],
    ['evidence', '证据'],
  ]) {
    const tab = btn(label, selectedTab === key ? 'active' : '', () => {
      selectedTab = key;
      renderRun(s, config, memories, hooks);
    });
    if (key === 'evidence') tab.append(el('span', 'tabCount', String(s.evidence.length)));
    tabs.append(tab);
  }
  const body = div('card', tabs);
  if (selectedTab === 'report') body.append(reportBody(s, hooks));
  else if (s.evidence.length) body.append(...s.evidence.map((e) => evidenceCard(s, e, memories, hooks)));
  else body.append(p('尚未读取资料。', 'muted'));
  left.append(body);
  if (s.candidates.length) {
    const candidates = el(
      'details',
      'card',
      el('summary', 'expand', (s.example ? '已读资料 · ' : '检索候选 · ') + s.candidates.length),
      ...s.candidates.map((d) =>
        p(d.id + ' · ' + d.title + (s.evidence.some((x) => x.id === d.id) ? '（已读）' : '')),
      ),
    );
    left.append(candidates);
  }
  page.append(div('workspace', left, timeline(s, config)));
  if (same) page.querySelector('.trace').scrollTop = prior;
}
export function renderMemory(memories, update) {
  const page = $('#savedPage');
  page.replaceChildren(
    el('h1', '', '证据收藏'),
    p(
      '新任务需在设置中开启调用。仅召回 30 天内最近的 40 个收藏。移除后，已保存到任务的候选和引用仍会保留。',
      'muted',
    ),
  );
  if (!memories.length)
    page.append(empty('还没有收藏', '完成研究后，在证据列表中点击书签图标。', 'bookmark'));
  for (const item of memories) {
    const source = link('来自研究 #' + item.doc.from_job, '#task/' + item.doc.from_job, 'file');
    page.append(
      div(
        'paper',
        div('row', title(item.doc.title), small(date(item.saved))),
        p(item.doc.text),
        div(
          'row',
          source,
          btn('移除', 'link', () => update('/memory/' + item.id, null), 'trash'),
        ),
      ),
    );
  }
}
