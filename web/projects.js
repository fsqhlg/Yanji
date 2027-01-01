import { icon } from './icons.js';
import { renderExplorer } from './explorer.js';
import { renderInvestigation } from './investigate.js';

const el = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const glyphs = {
  chat: 'M4 4h16v13H9l-5 4V4Zm4 5h8m-8 4h5',
  code: 'M8 6l-6 6 6 6M16 6l6 6-6 6M14 3l-4 18',
  flow: 'M3 3h7v6H3zM14 15h7v6h-7zM14 6h4v5M6 13v5h4',
  git: 'M6 8a3 3 0 1 0 0-6 3 3 0 1 0 0 6Zm0 14a3 3 0 1 0 0-6 3 3 0 1 0 0 6ZM6 8v8m0-1c2-6 11 0 11-7m0 0a3 3 0 1 0 0-6 3 3 0 1 0 0 6Z',
  db: 'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 1 0 16 0V6M4 12a8 3 0 1 0 16 0',
  talk: 'M9 6a3 3 0 1 1 6 0v6a3 3 0 1 1-6 0ZM5 11a7 7 0 1 0 14 0M12 18v4M9 22h6',
};
const ico = (name) =>
  glyphs[name]
    ? `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${glyphs[name]}"/></svg>`
    : icon(name).outerHTML;
const nav = {
  home: ['项目总览', 'layers'],
  trace: ['源码追踪', 'flow'],
  ask: ['源码问答', 'chat'],
  investigate: ['深度调查', 'search'],
  audit: ['简历核对', 'shield'],
  interview: ['模拟面试', 'talk'],
};
const btn = (action, label, glyph = '', arg = '', cls = 'link') =>
  `<button type="button" data-do="${action}" data-v="${esc(arg)}" class="${cls}">${glyph ? ico(glyph) : ''}${esc(label)}</button>`;
const modal = el('modal');
let projects = [],
  model = '',
  data,
  map,
  page = 'home',
  chunks,
  active = '',
  tab = 'flow',
  index = 0,
  busy = false,
  pin = '',
  parent = '',
  pendingText = '',
  version = 0;
const kinds = (k) => data?.entries.filter((e) => e.kind === k) || [];
const short = (path) => path.split('/').at(-1);
const file = (ref) => data.files[chunks[ref].file];
const effective = (x) => x.review || x;
const nick = (x) => (x === 'yanji-qwen3-4b' ? 'Qwen3 4B' : x);
const jump = (to, id = '') => '#' + data.id + '/' + to + (id ? '/' + id : '');
const when = (n) =>
  new Date(n * 1000).toLocaleString('zh-CN', {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
function cite(ids) {
  return `<div class="refs">${[...new Set(ids)]
    .filter((id) => chunks[id])
    .map((id) => {
      const c = chunks[id];
      return `<button type="button" data-do="source" data-v="${id}" class="ref" title="${esc(file(id).path + ' · ' + c.name)}">${ico('code')}<span>${esc(short(file(id).path))}</span><i>L${c.start}–${c.end}</i></button>`;
    })
    .join('')}</div>`;
}
function evidence(x) {
  if (!x.grounding) return '';
  if (x.grounding !== 'verified' || !x.anchors?.length)
    return '<small class="notLocated">未定位到支撑原句，建议复查相关片段。</small>';
  return `<div class="anchors"><small>已定位原文 · 请对照代码核实解释</small>${x.anchors.map((a) => `<div class="spread wrap"><small>${esc(short(file(a.ref).path))}</small>${btn('trace', '追踪此处', 'flow', a.ref)}</div><button class="lineJump" data-do="line" data-v="${a.ref}:${a.line}"><i>L${a.line}</i><code>${esc(a.quote)}</code>${ico('diag')}</button>`).join('')}</div>`;
}
function badge(status) {
  const [cls, iconName] = {
    源码支持: ['', 'check'],
    部分支持: ['warn', 'info'],
    待实测: ['neutral', 'clock'],
    存在出入: ['bad', 'x'],
  }[status] || ['neutral', 'help'];
  return `<span class="pill ${cls}">${ico(iconName)}${esc(status)}</span>`;
}
function original(x) {
  if (x.steps)
    return (
      `<p>${esc(x.summary)}</p>` +
      x.steps.map((s) => `<p><b>${esc(s.title)}</b> · ${esc(s.detail)}</p>${cite([s.ref])}`).join('')
    );
  if (x.kind === 'ask') return answerBody(x);
  return `${badge(x.status)}<p>${esc(x.finding)}</p><p>${esc(x.suggestion)}</p>${cite(x.refs)}`;
}
function trail(x, run = x) {
  return `<details class="detail"><summary>${esc(nick(run.model))} · ${x.review ? 'Codex 已复核，查看模型原稿与阅读记录' : '查看模型阅读记录'} · ${run.seconds} 秒</summary>
    ${x.review ? `<div class="review"><p><b>模型原稿 · 可能含误判</b></p>${original(x)}</div>` : ''}
    <p><b>本次推理</b>　${run.calls} 次调用 · ${run.tokens.toLocaleString()} tokens</p>
    ${run.trace.map((line) => `<p class="small">${esc(line)}</p>`).join('')}
    <p>模型读过的片段</p>${cite(x.read)}
  </details>`;
}

async function api(path = '', body, method = body ? 'POST' : 'GET') {
  const response = await fetch('/api/projects' + path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw Error(result.detail || '请求失败，请检查工作台服务。');
  return result;
}
const go = (target, replace = false) => {
  history[replace ? 'replaceState' : 'pushState']({}, '', target);
  return render().catch(fail);
};
function fail(e) {
  if (modal.open) modal.close();
  el('error').hidden = false;
  el('error').innerHTML = `<div class="spread">${esc(e.message)}${btn('dismiss', '关闭', 'x')}</div>`;
  el('error').scrollIntoView({ block: 'nearest' });
}
async function render() {
  const ticket = ++version;
  const [pid, view, id] = location.hash.slice(1).split('/');
  const dest = projects.find((x) => x.id === pid) || projects[0];
  if (dest?.id !== data?.id) {
    const fresh = dest ? await api('/' + dest.id) : null;
    if (ticket !== version) return;
    data = fresh;
    index = 0;
    tab = 'flow';
    pin = '';
    parent = '';
  }
  page = data && Object.hasOwn(nav, view) ? view : 'home';
  active = id || '';
  if (data) {
    chunks = Object.fromEntries(data.chunks.map((c) => [c.id, c]));
    map = tab === 'raw' ? data.map : effective(data.map);
    if (data.id !== pid || view !== page) history.replaceState({}, '', jump(page));
  }
  const title = data ? short(data.repo) : '导入项目';
  document.title = title + ' · ' + nav[page][0] + ' · 研迹';
  el('pages').innerHTML = data
    ? Object.entries(nav)
        .map(
          ([key, [name, g]]) =>
            `<a href="${jump(key)}" ${key === page ? 'class="active" aria-current="page"' : ''}>${ico(g)}${name}${key === 'audit' && kinds('audit').length ? `<em>${kinds('audit').length}</em>` : ''}</a>`,
        )
        .join('')
    : '';
  el('library').innerHTML =
    `<div class="cap">我的仓库</div>${projects.map((p) => `<a class="railitem ${p.id === data?.id ? 'active' : ''}" title="${esc(p.repo)} · ${when(p.created)}" href="#${p.id}/home">${ico('git')}<span><b>${esc(short(p.repo))}</b><small>${p.sha.slice(0, 7)} · ${when(p.created).split(' ')[0]}</small></span></a>`).join('')}`;
  el('foot').innerHTML =
    `<div class="row"><span class="dot"></span><span><b>${esc(nick(model) || '未配置')}</b><br><small>本机模型 · 本地保存</small></span></div><a href="/">${ico('book')}返回研究工作台</a>`;
  el('top').innerHTML = `<div class="row"><span class="mobilehide">项目研究 ${ico('right')}</span>
    ${data ? `<a class="mobilehide" href="${jump('home')}">${esc(title)}</a><span class="mobilehide">${ico('right')}</span>` : ''}
    <b>${data ? nav[page][0] : title}</b></div><div class="actions">
    ${data ? btn('files', '浏览源码', 'search', '', 'btn') : ''}${data ? btn('import', '导入仓库', 'plus', '', 'btn') : ''}${btn('library', '切换', 'git', '', 'btn mobileonly')}</div>`;
  el('app').innerHTML = data
    ? {
        home,
        ask,
        audit,
        interview,
        trace: () => '<div id="explorer"></div>',
        investigate: () => '<div id="investigate"></div>',
      }[page]()
    : `<section class="panel pad stack"><h1>从一个公开仓库开始</h1>${importForm()}</section>`;
  if (page === 'ask' && pendingText) {
    el('question').value = pendingText;
    pendingText = '';
  }
  lock();
  window.scrollTo(0, 0);
  if (page === 'audit' && active) el('item-' + active)?.scrollIntoView({ block: 'center' });
  if (page === 'investigate')
    await renderInvestigation(el('investigate'), {
      data,
      api,
      esc,
      ico,
      btn,
      fail,
      lock,
      active,
      map,
      chunks,
      file,
      short,
      jump,
      when,
      nick,
      cite,
    });
  if (page === 'trace')
    await renderExplorer(el('explorer'), {
      data,
      api,
      esc,
      ico,
      btn,
      fail,
      lock,
      active,
      map,
      chunks,
      file,
      short,
      jump,
    });
}
function details() {
  const step = map.steps[index];
  return `<div class="grow"><h3>${String(index + 1).padStart(2, '0')}　${esc(step.title)}</h3><p>${esc(step.detail)}</p>${cite([step.ref, ...(step.also || [])])}</div>
    <div class="actions">${btn('trace', '追踪此处', 'flow', step.ref)}${btn('pin', '问这段代码', 'chat', step.ref)}${btn('investigate', '深度调查', 'search', step.ref)}${btn('start', '用它出题', 'talk', step.ref)}</div>`;
}
function graph() {
  if (tab === 'modules') {
    const byFolder = new Map();
    data.files.forEach((f, i) => {
      const folder = f.path.slice(0, -short(f.path).length) || '/';
      const group = byFolder.get(folder) || { count: 0, lines: 0 };
      group.count++;
      group.lines += f.length;
      byFolder.set(folder, group);
    });
    return `<div class="modules">${Array.from(byFolder)
      .sort((a, b) => b[1].lines - a[1].lines)
      .map(
        ([key, x]) =>
          `<button data-do="files" data-v="${esc(key === '/' ? '' : key)}">${ico('layers')}<span class="grow"><b>${esc(key.split('/').at(-2) || '根目录')}</b> · ${x.count} 个文件 · ${x.lines} 行<br><small class="path">${esc(key)}</small></span></button>`,
      )
      .join('')}</div>`;
  }
  return `<div class="graph">${map.steps
    .map((s, i) => {
      const c = chunks[s.ref];
      return `<button type="button" data-do="node" data-v="${i}" class="node ${index === i ? 'chosen' : ''}" aria-pressed="${index === i}">
      <span class="row"><span class="ico t${i}">${ico(['step', 'code', 'layers', 'arrow', 'trace', 'db'][i])}</span><b>${esc(s.title)}</b><span class="num">0${i + 1}</span></span>
      <code title="${esc(file(s.ref).path)}">${esc(c.fn ? c.name + '()' : short(file(s.ref).path))}${
        c.fn && map.steps.filter((t) => chunks[t.ref].name === c.name).length > 1
          ? ' · ' +
            esc(
              short(file(s.ref).path)
                .replace(/\..+$/, '')
                .match(/(Controller|ServiceImpl|Service|Handler|Repository)$/)?.[0] ||
                short(file(s.ref).path),
            )
          : ''
      }</code></button>`;
    })
    .join('')}</div>`;
}
const topics = () =>
  map.questions
    .map(
      (q, i) =>
        `<button class="question" data-do="topic" data-v="${i}"><span>${esc(q)}</span>${ico('arrow')}</button>`,
    )
    .join('');
const label = (x) => x.claim.split(/[\s，。；：]/)[0].slice(0, 21);
function home() {
  const audits = kinds('audit'),
    qa = kinds('ask');
  return `<div class="spread title"><div>
    <h1>${esc(short(data.repo))}</h1>
    <div class="meta"><a href="https://github.com/${esc(data.repo)}/tree/${data.sha}" target="_blank" rel="noreferrer">${ico('git')}${esc(data.repo)} <code>${data.sha.slice(0, 7)}</code>${ico('diag')}</a>
      <span>${ico('file')}<b>${data.files.length}</b> 个源码文件</span><span>${ico('code')}<b>${data.functions}</b> 个函数</span><span><b>${data.lines.toLocaleString()}</b> 行源码</span></div>
  </div><div class="actions"><a class="btn" href="${jump('trace')}">${ico('flow')}追踪调用链</a><a class="btn primary" href="${jump('interview')}">${ico('talk')}${kinds('interview').length ? '进入模拟面试' : '开始模拟面试'}${ico('arrow')}</a></div></div>
  <section class="panel"><div class="paneltop"><h2>${ico('flow')}${esc(map.title)}</h2>
    <div class="tabs">${(data.map.review ? ['flow', 'raw', 'modules'] : ['flow', 'modules']).map((v) => btn('tab', { flow: data.map.review ? 'Codex 复核' : '业务流程', raw: '模型原稿', modules: '模块分布' }[v], '', v, tab === v ? 'on' : '')).join('')}</div></div>
    <div class="canvas">${graph()}</div>
    <div class="describe" id="describe">${
      tab !== 'modules'
        ? details()
        : `<p>${esc(
            Object.entries(data.languages)
              .map(([key, n]) => key + ' ' + n)
              .join('　·　'),
          )}　按源码目录统计，点击目录查看文件。</p>`
    }</div>
  </section>
  <div class="grid2">
    <section class="panel"><div class="paneltop"><h2>${ico('chat')}源码问答</h2><a class="link" href="${jump('ask')}">去提问 ${ico('arrow')}</a></div>
      <div class="questions">${qa
        .slice(0, 2)
        .map(
          (x) =>
            `<a class="question" href="${jump('ask', x.id)}"><span>${esc(x.question)}</span>${ico('right')}</a>`,
        )
        .join(
          '',
        )}${qa.length ? '' : topics()}${qa.length ? `<p class="tip">点击问题看回答和对应代码，或在上方选一个节点追问。</p>` : ''}</div>
    </section>
    <section class="panel"><div class="paneltop"><h2>${ico('shield')}简历核对 <small>${audits.length} 条</small></h2><a class="link" href="${jump('audit')}">全部核对记录 ${ico('arrow')}</a></div>
      <div class="questions">${
        audits.length
          ? audits
              .slice(0, 5)
              .reverse()
              .map(
                (x) =>
                  `<a class="statusRow" href="${jump('audit', x.id)}"><span class="grow">${esc(label(x))}</span>${badge(effective(x).status)}${ico('right')}</a>`,
              )
              .join('')
          : `<p class="tip">粘贴项目经历，逐条查看实现依据、表述建议和需要补测的部分。</p>`
      }</div>
    </section>
  </div>
  <section class="stack auditTrail"><p class="summary">${esc(map.summary)}</p>
    ${trail(data.map, data)}
    <div class="spread wrap"><small>只读快照 · ${data.parsed} 个文件使用语法解析 · ${data.skipped} 个候选文件跳过 · 流程图表示业务顺序</small>${btn('removeProject', '移除此快照', 'trash', '', 'link danger')}</div>
  </section>`;
}

function top(title, subtitle) {
  return `<div class="spread title"><div><h1>${title}</h1><p>${subtitle}</p></div><a class="btn" href="${jump('home')}">${ico('layers')}回到总览</a></div>`;
}
const remove = (id) => btn('remove', '删除记录', 'trash', id, 'small');
const submit = (text) => `<button type="submit" class="btn primary">${text}${ico('arrow')}</button>`;
const attribution = (x) =>
  `<small>${x.review ? 'Codex 复核 · ' : ''}${esc(nick(x.model))} · ${when(x.created)}</small>`;
function answerBody(x) {
  return `<div class="softbox">${esc(x.summary)}</div>${x.points.map((point) => `<div><p>${esc(point.text)}</p>${evidence(point)}${cite(point.refs)}</div>`).join('')}
    <p class="small">本轮限制　${esc(x.limit)}</p>`;
}
function ask() {
  const all = kinds('ask'),
    chosen = all.find((x) => x.id === active) || all[0],
    a = chosen && effective(chosen);
  const last = all.find((x) => x.id === parent);
  return (
    top('源码问答', '从具体问题出发，查看模型读过的文件和判断依据。') +
    `<div class="columns"><div class="stack">
      <form data-action="ask" class="panel pad compose">
        ${pin || last ? `<div class="spread"><div class="grow">${pin ? cite([pin]) : `<small>追问 · ${esc(last.question)}</small>`}</div>${btn('unpin', '取消关联', 'x')}</div>` : ''}
        <textarea id="question" name="text" required maxlength="1500" aria-label="源码问题" placeholder="例如，返回订单号时，订单就已经落库了吗？"></textarea>
        <div class="formrow"><small>仅使用本次快照 · ${data.sha.slice(0, 7)}</small>${submit('提问')}</div>
      </form>
      ${
        chosen
          ? `<section class="entry panel"><div class="spread">${attribution(chosen)}${remove(chosen.id)}</div>
        <h2>${esc(chosen.question)}</h2>${answerBody(a)}
        <div>${btn('follow', '继续追问', 'chat', chosen.id)}<p class="tip">${esc(a.next)}</p></div>
        ${trail(chosen)}</section>`
          : ''
      }
    </div>
    <aside class="side">
      ${all.length ? `<section class="panel pad"><h3>问答记录</h3>${all.map((x) => `<a class="question ${chosen === x ? 'on' : ''}" href="${jump('ask', x.id)}">${esc(x.question)}</a>`).join('')}</section>` : ''}
      <section class="panel pad"><h3>试着问一问</h3>${topics()}</section>
    </aside></div>`
  );
}
function pathEvidence(w) {
  if (!w) return '';
  const link = (i) => jump('trace', w.ref + '/branches/' + i);
  const missing = Array.from({ length: w.total }, (_, i) => i).filter(
    (i) => !w.instances.some((hit) => hit.index === i),
  );
  const symbol = esc(chunks[w.target].name) + '()';
  return `<div class="witness">
    <div class="spread wrap"><h3>${ico('git')}　核对限制条件</h3><small>${esc(chunks[w.ref].name)}() · ${w.sites.length} 处 ${symbol}</small></div>
    <p>在可展开的 ${w.total} 条静态路径中，${w.instances.length} 条经过 ${symbol}。下方展示各路径的最后一个判断，可能发生在调用之后。点击查看完整路径。</p>
    ${w.instances
      .map(
        (hit) => `<div class="witnessRow">
    <a href="${link(hit.index)}" class="grow"><small>${hit.guard ? (hit.guard.value ? '成立' : '不成立') : '直接调用'}</small> <code>${esc(hit.guard?.text || '无条件')}</code>${ico('arrow')}</a>
    <div class="actions">${hit.lines.map((n) => btn('line', 'L' + n, 'code', w.ref + ':' + n, 'ref')).join('')}</div>
    </div>`,
      )
      .join('')}
    ${missing.length ? `<a href="${link(missing[0])}" class="link">查看未经过 ${symbol} 的路径 ${ico('arrow')}</a>` : ''}
    <small>多处调用可能受同一条件限制。请检查前置条件，确认原句是否成立。</small>
    </div>`;
}
function audit() {
  const all = kinds('audit');
  const totals = new Map();
  all.map(effective).forEach(({ status }) => totals.set(status, 1 + (totals.get(status) || 0)));
  return (
    top('简历核对', '逐条比对项目经历。源码能说明实现，个人贡献和运行数据需要另附证据。') +
    `<div class="columns"><div class="stack">
     <form data-action="audit" class="panel pad compose">
       <label class="field">项目经历<textarea name="text" maxlength="7500" required placeholder="每行粘贴一条项目描述，一次最多 5 条。请省略姓名和联系方式。"></textarea></label>
       <div class="formrow"><small>仅保存在本机 · 每条最多 1,500 字</small>${submit('开始核对')}</div>
     </form>
     ${all
       .map((x) => {
         const r = effective(x);
         const finding = `<div><p>${esc(r.finding)}</p>${evidence(r)}${cite(r.refs)}</div>`;
         const suggestion = `<div class="softbox"><b>建议表述</b><p>${esc(r.suggestion)}</p></div>`;
         const needsReview = r.witness && !x.review;
         return `<section id="item-${x.id}" class="panel entry ${x.id === active ? 'target' : ''}">
         <div class="spread"><h2>${esc(label(x))}</h2>${badge(r.status)}</div>
         <div class="quote">${esc(x.claim)}</div>
         ${pathEvidence(r.witness)}
         ${needsReview ? `<details class="detail"><summary>对照模型初判和建议，需核实例外分支</summary>${finding}${suggestion}</details>` : finding}
         ${r.related?.length ? `<details><summary>另有 ${r.related.length} 处相关实现可供核对</summary>${cite(r.related)}</details>` : ''}
         ${needsReview ? '' : suggestion}
         <div class="spread wrap">${attribution(x)}<div class="actions">${btn('checkAsk', '就这条提问', 'chat', x.id)}${remove(x.id)}</div></div>
         ${trail(x)}</section>`;
       })
       .join('')}
   </div><aside class="side"><section class="panel pad stack"><h3>已核对 ${all.length} 条</h3>
     ${[...totals].map(([status, n]) => `<div class="spread">${badge(status)}<b>${n}</b></div>`).join('')}
     ${all.map((x) => `<a class="listlink" href="${jump('audit', x.id)}">${ico('file')}${esc(label(x))}</a>`).join('')}
     <small>引用可展开到文件行号。模型可能漏读异常分支，请以实现为准。</small>
   </section></aside></div>`
  );
}
function interview() {
  const all = kinds('interview'),
    chosen = all.find((x) => x.id === active) || all[0];
  const turns = chosen?.turns || [],
    current = turns.at(-1);
  const done = !!current?.answer,
    n = turns.length;
  const opener = `<form class="compose" data-action="start"><label class="field">选择出题位置<select name="ref">${map.steps.map((s) => `<option value="${s.ref}" ${(chosen?.node || map.steps[index].ref) === s.ref ? 'selected' : ''}>${esc(s.title)}</option>`).join('')}</select></label>${submit(chosen ? '另开一场' : '生成第一题')}</form>`;
  return (
    top('模拟面试', '每场 3 轮，围绕同一段源码提问。作答后查看反馈、代码依据和下一题。') +
    `<div class="columns"><div class="stack">
   ${
     !chosen
       ? `<section class="panel pad stack"><h2>从哪一段开始？</h2>${opener}</section>`
       : `
    ${
      done
        ? `<section class="panel pad stack"><h2>已完成 3 轮练习</h2><p>下面是每一轮的作答和反馈。可从其他节点再开一场。</p></section>`
        : `<section class="prompt">
      <div class="spread"><small>第 ${n} / 3 题　·　${esc(short(file(chosen.node).path))}</small><div class="row">${[1, 2, 3].map((i) => `<span class="pip ${i <= n ? 'live' : ''}"></span>`).join('')}</div></div>
      <h2>${esc(current.question)}</h2></section>
      <form class="panel pad compose" data-action="reply">
        <input type="hidden" name="parent" value="${chosen.id}"/><input type="hidden" name="turn" value="${n}"/>
        <label class="field">你的回答<textarea name="text" maxlength="1500" rows="5" required placeholder="先说你的判断，再解释代码是怎么做的。"></textarea></label>
        <div class="formrow">${btn('source', '查看出题源码', 'code', chosen.node)}${submit(n === 3 ? '提交并复盘' : '提交回答')}</div></form>`
    }
    ${turns
      .map((t, i) =>
        t.answer
          ? `<section class="panel entry">
      <div class="spread"><h3>第 ${i + 1} 题反馈</h3><span class="pill ${t.verdict === '回答完整' ? '' : 'warn'}">${esc(t.verdict)}</span></div>
      <h2>${esc(t.question)}</h2><div class="quote">${esc(t.answer)}</div>
      ${t.evidence && t.evidence !== t.answer ? `<small>回答原文　“${esc(t.evidence)}”</small>` : ''}
      ${t.missing ? `<p><b>还需补充</b>　${esc(t.missing)}</p>` : `<p>${esc(t.feedback)}</p>`}
      <div class="softbox"><b>参考回答</b><p>${esc(t.reference)}</p></div>${evidence(t)}${cite(t.refs)}
    </section>`
          : '',
      )
      .reverse()
      .join('')}
    <div class="spread">${attribution(chosen)}${remove(chosen.id)}</div>${trail(chosen)}`
   }
   </div>
   <aside class="side">${
     chosen
       ? `<section class="panel pad">${opener}</section>
    <section class="panel pad"><h3>练习记录</h3>${all.map((x) => `<a class="question ${chosen === x ? 'on' : ''}" href="${jump('interview', x.id)}"><div>${esc(chunks[x.node].name)}<br><small>${when(x.created)} · 已答 ${x.turns.filter((t) => t.answer).length}/3</small></div></a>`).join('')}</section>`
       : ''
   }
    <small>反馈由本机模型生成，可能有误。遇到疑问请点开源码核对。</small>
   </aside></div>`
  );
}

function popup(title, html, viewer = false) {
  modal.className = viewer ? 'viewer' : '';
  modal.innerHTML = `<div class="paneltop"><h2>${esc(title)}</h2>${btn('close', '关闭', 'x')}</div>${html}`;
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
  lock();
}
function importForm() {
  return `<form class="compose" data-action="import">
    <label class="field">公开 GitHub 仓库<input type="text" name="text" maxlength="190" required placeholder="https://github.com/owner/repo" autocomplete="off"/></label>
    <label class="field">希望重点了解什么（选填）<textarea name="focus" maxlength="320" placeholder="例如，跟踪从请求进入到异步建单的流程。"></textarea></label>
    <small>读取默认分支的当前提交，仅静态分析，不运行仓库代码。支持压缩包 28 MiB 以内的仓库，最多索引 450 个文件。仓库名会发送给 GitHub。</small>
    ${model ? submit('导入并分析') : '<p>请先配置本机代码模型。</p>'}
  </form>`;
}
function listFiles(term) {
  const q = term.toLowerCase().trim();
  const found = new Set(),
    matches = [];
  for (const c of data.chunks) {
    const f = file(c.id),
      path = f.path.toLowerCase();
    if (!q || path.includes(q)) {
      if (found.has(path)) continue;
      found.add(path);
    } else if (!c.name.toLowerCase().includes(q)) continue;
    matches.push(
      `<button data-do="source" data-v="${c.id}">${ico('file')}<span>${esc(c.fn && q ? c.name + '()' : short(f.path))}<small>${esc(f.path)}</small></span><small>${f.lang} · L${c.start}</small></button>`,
    );
  }
  el('fileList').innerHTML = matches.join('') || '<p>没有匹配的文件或方法。</p>';
}
function highlight(line) {
  const token =
    /(\/\/.*|-- .*|# .*|\/\*.*|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\b(?:package|import|from|if|then|else|return|end|def|class|void|boolean|public|private|override|protected|final|static|new|try|catch|throw|function|for|in|let|const|local|null|true|false)\b|@\w+|\b\w+(?=\())/g;
  return line
    .split(token)
    .map((s, i) => {
      if (!(i % 2)) return esc(s);
      const style = /^(\/|--|#)/.test(s)
        ? 'comment'
        : /^['"]/.test(s)
          ? 'lit'
          : /^(@|[A-Z])/.test(s)
            ? 'func'
            : 'kw';
      return `<span class="${style}">${esc(s)}</span>`;
    })
    .join('');
}
async function source(id, line = 0) {
  const pid = data.id;
  const f = await api('/' + pid + '/source/' + id);
  if (data.id !== pid) return;
  const { start, end } = f.section;
  const specific = Number.isInteger(line) && line > 0 && line <= f.lines.length;
  const here = specific ? `第 ${line} 行` : `L${start}–${end}`;
  const link = specific ? f.url.split('#')[0] + '#L' + line : f.url;
  popup(
    short(f.path),
    `<div class="modalfoot path">${esc(f.path)} · ${here}</div>
    <div class="code" tabindex="0" aria-label="源码">${f.lines.map((row, i) => `<div class="${(specific ? i + 1 === line : i + 1 >= start && i + 1 <= end) ? 'sel' : ''}"><i>${i + 1}</i>${highlight(row)}</div>`).join('')}</div>
    <div class="modalfoot formrow"><a class="link" href="${esc(link)}" target="_blank" rel="noreferrer">GitHub · ${data.sha.slice(0, 7)} ${ico('diag')}</a>
    <div class="actions">${btn('trace', '追踪此处', 'flow', id, 'btn')}${btn('pin', '问这段代码', 'chat', id, 'btn')}${btn('investigate', '深度调查', 'search', id, 'btn')}${btn('start', '用它出题', 'talk', id, 'btn primary')}</div></div>`,
    true,
  );
  const box = modal.querySelector('.code');
  box.scrollTop = Math.max(
    0,
    box.querySelector('.sel').getBoundingClientRect().top - box.getBoundingClientRect().top - 55,
  );
}
function lock() {
  document
    .querySelectorAll(
      'button[type=submit],[data-do=start],[data-do=remove],[data-do=removeProject],[data-do=import]',
    )
    .forEach((b) => (b.disabled = busy));
}
async function refresh() {
  const result = await api();
  projects = result.projects;
  model = result.model;
}
async function run(batch, recover = '') {
  if (busy) return;
  busy = true;
  lock();
  el('error').hidden = true;
  if (modal.open) modal.close();
  let last;
  try {
    for (const [n, task] of batch.entries()) {
      const start = Date.now();
      el('progress').hidden = false;
      el('progress').innerHTML = '<div class="row"><span class="spin"></span>正在提交任务…</div>';
      el('progress').scrollIntoView({ block: 'nearest' });
      const id = recover || (await api('/tasks', task)).id;
      sessionStorage.setItem('yanjiTask', id);
      while (true) {
        const state = await api('/tasks/' + id);
        if (state.status === 'error') throw Error(state.error);
        if (state.status === 'done') {
          last = state;
          break;
        }
        const count = batch.length > 1 ? `${n + 1} / ${batch.length} · ` : '';
        el('progress').innerHTML =
          `<div class="row"><span class="spin"></span><div class="grow">${count}${esc(state.trace.at(-1) || '准备读取源码')}</div><small>${Math.round((Date.now() - start) / 1000)} 秒</small></div>`;
        await new Promise((resolve) => setTimeout(resolve, 800));
      }
    }
  } finally {
    sessionStorage.removeItem('yanjiTask');
    busy = false;
    lock();
    el('progress').hidden = true;
    if (last) {
      const dest = { import: 'home', start: 'interview', reply: 'interview' }[last.action] || last.action;
      pin = '';
      parent = '';
      pendingText = '';
      await refresh();
      data = null;
      await go('#' + last.project + '/' + dest + (last.entry ? '/' + last.entry : ''));
    }
  }
}

modal.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    e.preventDefault();
    modal.close();
  }
});
document.addEventListener('submit', async (e) => {
  const form = e.target;
  e.preventDefault();
  if (busy) return;
  const action = form.dataset.action;
  const args = Object.fromEntries(new FormData(form));
  const req = { action, project: data?.id || '', ...args };
  try {
    if (action === 'reply') req.turn = Number(req.turn);
    if (action === 'ask') Object.assign(req, { parent, ref: pin });
    if (action === 'audit') {
      const lines = req.text
        .split(/\r?\n/)
        .map((x) => x.trim())
        .filter(Boolean);
      if (!lines.length || lines.length > 5 || lines.some((l) => l.length > 1500))
        throw Error('请填写 1 到 5 条经历，每行最多 1,500 字。');
      await run(lines.map((text) => ({ ...req, text })));
    } else await run([req]);
  } catch (err) {
    fail(err);
  }
});
async function action(key, v) {
  switch (key) {
    case 'close':
      modal.close();
      break;
    case 'dismiss':
      el('error').hidden = true;
      break;
    case 'library':
      popup(
        '我的仓库',
        `<div class="pad">${el('library').innerHTML}<a href="/" class="railitem">返回研究工作台</a></div>`,
      );
      break;
    case 'import':
      popup('导入仓库', `<div class="pad">${importForm()}</div>`);
      modal.querySelector('input').focus();
      break;
    case 'tab':
      tab = v;
      map = tab === 'raw' ? data.map : effective(data.map);
      if (!map.steps[index]) index = 0;
      el('app').innerHTML = home();
      lock();
      break;
    case 'node':
      index = Number(v);
      document.querySelectorAll('.node').forEach((n, i) => {
        n.classList.toggle('chosen', i === index);
        n.setAttribute('aria-pressed', String(i === index));
      });
      el('describe').innerHTML = details();
      lock();
      el('describe').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      break;
    case 'source':
      await source(v);
      break;
    case 'line': {
      const [id, line] = v.split(':');
      await source(id, Number(line));
      break;
    }
    case 'trace':
    case 'investigate':
      if (modal.open) modal.close();
      await go(jump(key, v));
      break;
    case 'files':
      popup(
        '浏览源码',
        `<div class="pad stack"><input type="search" id="search" placeholder="搜索文件名、路径或方法" aria-label="搜索源码" value="${esc(v)}"/><div id="fileList" class="fileList"></div></div>`,
        true,
      );
      el('search').oninput = (e) => listFiles(e.target.value);
      listFiles(v);
      el('search').focus();
      break;
    case 'topic':
    case 'checkAsk':
    case 'pin':
    case 'unpin':
    case 'follow': {
      if (modal.open) modal.close();
      pin = key === 'pin' ? v : '';
      parent = key === 'follow' ? v : '';
      if (key === 'topic') pendingText = map.questions[Number(v)];
      else if (key === 'checkAsk') {
        const x = kinds('audit').find((a) => a.id === v);
        pin = effective(x).refs[0] || '';
        pendingText = '请分析这条简历描述有哪些例外情况。' + x.claim.slice(0, 1450);
      } else pendingText = el('question')?.value || '';
      await go(jump('ask', parent));
      el('question')?.focus();
      break;
    }
    case 'start':
      await run([{ action: 'start', project: data.id, ref: v }]);
      break;
    case 'remove':
    case 'removeProject': {
      const all = key === 'removeProject';
      if (!confirm(all ? '从本机移除此快照和全部问答、练习与调查记录？' : '从本机删除这一条记录？')) return;
      await api('/' + data.id + (all ? '' : '/entries/' + v), null, 'DELETE');
      const target = all ? '#' : jump(page);
      data = null;
      parent = '';
      pin = '';
      await refresh();
      await go(target, true);
      break;
    }
  }
}
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-do]');
  if (b) action(b.dataset.do, b.dataset.v).catch(fail);
  if (modal.open && e.target.closest('a.railitem')) modal.close();
});
window.addEventListener('hashchange', () => {
  if (modal.open) modal.close();
  render().catch(fail);
});
async function init() {
  await refresh();
  await render();
  const saved = sessionStorage.getItem('yanjiTask');
  if (saved) await run([{}], saved);
}
init().catch(fail);
