import { $, api, div, el, small, date, link, p, modal } from './ui.js';

function quote(evidence) {
  return el(
    'details',
    'basis',
    el('summary', '', evidence.id + ' · ' + evidence.title + ' · ' + evidence.key.slice(0, 8)),
    small('原文字符区间 [' + evidence.start + ', ' + evidence.end + ')'),
    p(evidence.text),
  );
}

function column(side, earlier) {
  const labels = {
    same: '文字和依据相同',
    relinked: '同一句话，引用有变',
    only: earlier ? '仅见于上次' : '仅见于本次',
  };
  const column = div(
    'edition',
    el('strong', '', (earlier ? '上次' : '本次') + ' · #' + side.id + ' · ' + side.end_reason),
    small(date(side.created) + ' · ' + (side.model === 'offline' ? '本地策略' : side.model)),
    small(
      (side.skill === 'compare' ? '交叉核对' : '证据简报') + (side.hybrid ? ' · 混合检索' : ' · BM25'),
    ),
  );
  const seen = new Set();
  for (const claim of side.claims) {
    const block = div(
      'statement ' + claim.change,
      el('strong', '', labels[claim.change]),
      claim.segments
        ? el(
            'p',
            '',
            ...claim.segments.map(([text, changed]) => (changed ? el('mark', '', text) : text)),
          )
        : p(claim.text),
    );
    for (const ref of claim.refs) {
      block.append(quote(side.evidence[ref]));
      seen.add(ref);
    }
    column.append(block);
  }
  if (!side.claims.length) column.append(p('未形成结论。', 'muted'));
  const rest = Object.values(side.evidence).filter((e) => !seen.has(e.id));
  if (rest.length) column.append(div('statement', small('其余已读片段'), ...rest.map(quote)));
  return column;
}

export async function showChanges(job, previous) {
  const owner = $('#studyPage h1');
  const data = await api('/jobs/' + job.id + '/changes/' + previous + '?version=' + job.version);
  if (!owner?.isConnected || $('#modal').open) return;
  const columns = div('comparison', column(data.before, true), column(data.after, false));
  modal(
    '同题报告对照',
    el('strong', '', job.topic),
    p(
      '文字和依据相同 ' +
        data.same +
        ' 条 · 仅引用有变 ' +
        data.relinked +
        ' 条 · 共有证据 ' +
        data.common_evidence +
        ' 段',
      'muted',
    ),
    columns,
    p(
      '点编号展开原文。片段指纹前八位用于区分证据。这里逐字比较两次结果，改写也算变化，需自行核对含义。',
      'muted',
    ),
    link('打开上次研究 #' + previous, '#task/' + previous, 'arrow'),
  );
}
