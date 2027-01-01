// All views below are deterministic over a pinned snapshot. No model or external requests.
export async function renderExplorer(
  root,
  { data, api, esc, ico, btn, fail, lock, active, map, chunks, file, short, jump },
) {
  const elements = (id) => root.querySelector('#' + id);
  const params = location.hash.slice(1).split('/');
  const mode = ['branches', 'assessment', 'search'].includes(params[3]) ? params[3] : 'path';
  const base = Object.hasOwn(chunks, active) ? active : map.steps[0].ref;
  const symbol = (key) => (chunks[key].fn ? chunks[key].name + '()' : short(file(key).path));
  const filename = (key) => short(file(key).path);
  const uri = (key, tab = 'path', suffix = '') =>
    jump('trace', key) + '/' + tab + (suffix !== '' ? '/' + suffix : '');
  const action = (name, value, label, cls = '', extra = '') =>
    `<button type="button" data-trace="${name}" data-arg="${esc(value)}" class="${cls}" ${extra}>${label}</button>`;
  const anchor = (ref, line, text) =>
    `<button type="button" class="lineJump" data-do="line" data-v="${ref}:${line}" title="打开 ${esc(file(ref).path)} 第 ${line} 行"><i>L${line}</i><code>${esc(text)}</code>${ico('diag')}</button>`;
  const entry = (key, title, cls = 'link', tab = 'path') =>
    `<a class="${cls}" href="${uri(key, tab)}">${title}</a>`;
  const inspect = (key) =>
    `<div class="actions inspect">${btn('source', '打开源码', 'code', key, 'btn')}${btn('pin', '带着代码提问', 'chat', key, 'btn')}${btn('start', '用它出题', 'talk', key, 'btn')}</div>`;
  const jumpBack = () => `<a class="link" href="${jump('home')}">${ico('layers')} 项目总览</a>`;
  const num = (n) => String(n).padStart(2, '0');
  const pct = (n) => (100 * n).toFixed(1).replace(/\.0$/, '') + '%';
  const prefer = map.steps.at(-1).ref;
  let graph = null,
    paths = [],
    which = 0,
    quiz = null,
    chosenEdge = 0,
    selectedPath = [],
    rawReport;
  const url = '/' + data.id;
  const titles = { path: '调用链', branches: '分支推演', search: '源码检索', assessment: '定位评测' };
  root.innerHTML = `<div class="spread title"><div><h1>源码追踪</h1><div class="meta"><span>${ico('git')}${esc(data.repo)} · <code>${esc(data.sha.slice(0, 7))}</code></span><span>${ico('layers')}静态分析 · 无需模型</span></div></div>${jumpBack()}</div>
 <div class="lensTabs">${Object.entries(titles)
   .map(
     ([key, title]) =>
       `<a href="${uri(base, key)}" class="${mode === key ? 'selected' : ''}">${ico({ path: 'flow', branches: 'git', search: 'search', assessment: 'trace' }[key])}${title}</a>`,
   )
   .join('')}</div>
 <div id="lensBody"><p class="row"><i class="spin"></i>正在读取快照…</p></div>`;
  const body = elements('lensBody');
  function pathTo(target) {
    // Shortest visible path. Never infer reachability from the model's overview.
    const queue = [base],
      previous = new Map([[base, null]]);
    for (const ref of queue) {
      for (const edge of graph.edges.filter((e) => e.source === ref)) {
        if (previous.has(edge.target)) continue;
        previous.set(edge.target, edge);
        queue.push(edge.target);
      }
    }
    if (!previous.has(target)) return [];
    const chain = [];
    for (let edge = previous.get(target); edge; edge = previous.get(edge.source)) chain.unshift(edge);
    return chain;
  }
  function chooser(keys, current, key, title) {
    return `<label><small>${title}</small><select data-picker="${key}" aria-label="${title}">${keys.map((k) => `<option value="${k}" ${k === current ? 'selected' : ''}>${esc(symbol(k))}${chunks[k].fn ? ' · ' + esc(filename(k).replace(/\.[^.]+$/, '')) : ''}</option>`).join('')}</select></label>`;
  }
  const qualify = (e) => (e.confidence === 'inferred' ? '根据源码推断' : '直接定位');
  function point(e) {
    return `<div class="spread wrap"><h3>${esc(e.label)}</h3><span class="pill ${e.confidence === 'inferred' ? 'warn' : ''}">${qualify(e)}</span></div>
      <div class="tracePlace">${ico('code')} ${esc(filename(e.source))}</div>${anchor(e.source, e.line, e.snippet)}
      ${e.evidence?.length ? `<div class="traceProof"><b>匹配依据</b>${e.evidence.map((v) => `<div class="tracePlace">${esc(filename(v.ref))}</div>${anchor(v.ref, v.line, v.snippet)}`).join('')}</div>` : ''}
      <div class="destination"><small>目标位置</small><div class="spread wrap"><div class="grow"><h3>${esc(symbol(e.target))}</h3><small>${esc(filename(e.target))} · L${chunks[e.target].start}</small></div>${entry(e.target, '从这里追踪 ' + ico('arrow'))}</div></div>
      <div class="formrow">${btn('source', '看目标源码', 'file', e.target, 'btn')}${btn('pin', '问这处调用', 'chat', e.source, 'btn')}</div>`;
  }
  function edgeRow(e) {
    return `<div class="edgeRow"><div class="grow"><small>${esc(symbol(e.source))}　→　${esc(symbol(e.target))} · ${esc(e.label)} · ${qualify(e)}</small>${anchor(e.source, e.line, e.snippet)}
     ${e.evidence?.length ? `<details><summary>查看 ${e.evidence.length} 处匹配依据</summary>${e.evidence.map((x) => anchor(x.ref, x.line, x.snippet)).join('')}</details>` : ''}</div>
     ${entry(e.source === base ? e.target : e.source, '追踪 ' + ico('arrow'))}</div>`;
  }
  function pathView() {
    const ends = [...new Set(graph.edges.map((e) => e.target))].filter((k) => k !== base);
    const requested = params[4];
    const dest = ends.includes(requested) ? requested : ends.includes(prefer) ? prefer : ends.at(-1);
    selectedPath = pathTo(dest);
    const sources = [
      ...new Set([
        map.steps[0].ref,
        base,
        ...map.steps.map((s) => s.ref),
        ...graph.callers.map((e) => e.source),
        ...ends,
      ]),
    ];
    const branchRef = graph.choices[0]?.ref;
    const indirect = selectedPath.filter((e) => e.confidence === 'inferred').length;
    const nearby = graph.edges.filter((e) => e.source === base);
    chosenEdge = Math.max(
      0,
      selectedPath.findIndex((e) => e.kind === 'event'),
    );
    const nodeRow = (key, number, e) =>
      `<span class="num">${num(number)}</span><span class="grow"><b>${esc(symbol(key))}</b><small>${esc(filename(key))} · L${e ? e.line : chunks[key].start}</small></span>${e ? `<span class="relation ${e.confidence === 'inferred' ? 'indirect' : ''}">${esc(e.label)}</span>` : '<small>终点</small>'}`;
    body.innerHTML = `<section class="panel routeHeader"><div class="pickers">${chooser(sources, base, 'source', '从这里开始')}${ends.length ? ico('arrow') + chooser(ends, dest, 'target', '追踪到') : ''}</div>
       ${branchRef ? entry(branchRef, ico('git') + ' 推演分支', 'btn primary', 'branches') : btn('files', '查找其他方法', 'search', '', 'btn')}</section>
     ${
       selectedPath.length
         ? `<div class="traceGrid">
      <section class="panel tracePath">
       <div class="paneltop"><h2>${ico('flow')}最短调用路径</h2><small>${selectedPath.length} 步 · ${indirect} 处推断</small></div>
       <div class="pathSteps">${selectedPath.map((e, i) => action('edge', i, nodeRow(e.source, i + 1, e), 'pathStep')).join('')}${action('edge', selectedPath.length, nodeRow(dest, selectedPath.length + 1, null), 'pathStep finalStep')}</div>
      </section>
      <section class="panel detailPane" id="activeEdge"></section></div>`
         : `<div class="panel pad stack"><h2>${esc(symbol(base))}</h2><p>没有找到可继续追踪的下游定义。外部依赖、框架调用和未收录源码可能导致路径中断。</p>${inspect(base)}</div>`
     }
     <section class="panel pad traceNearby"><div class="spread wrap"><h2>${esc(symbol(base))}</h2>${inspect(base)}</div>
      ${[
        [graph.callers, '谁调用了它'],
        [nearby, '它调用了谁'],
      ]
        .map(
          ([arr, title]) =>
            `<details ${selectedPath.length ? '' : 'open'}><summary>${title}　${arr.length} 处</summary>${arr.map(edgeRow).join('') || '<p class="tip">快照内没有可确认的位置。</p>'}</details>`,
        )
        .join('')}
     </section>
     <div class="traceNotes">${graph.notes.map((n) => `<p>${esc(n)}</p>`).join('')}</div>`;
    if (selectedPath.length) selectEdge(chosenEdge, false);
  }
  function selectEdge(i, scroll = true) {
    chosenEdge = i;
    root
      .querySelectorAll('.pathStep')
      .forEach((node, n) => node.setAttribute('aria-pressed', String(n === i)));
    const e = selectedPath[i],
      key = e?.source || selectedPath.at(-1).target;
    const choices = graph.choices.find((c) => c.ref === key);
    const title = e ? '第 ' + num(i + 1) + ' 步' : '路径终点';
    const detail = elements('activeEdge');
    detail.innerHTML = `<div class="detailHead"><div><small>${title} · ${esc(filename(key))}</small><h2>${esc(symbol(key))}</h2></div>${choices ? entry(key, '推演 ' + choices.count + ' 条路径', 'btn', 'branches') : btn('source', '看源码', 'code', key, 'btn')}</div>
   <div class="pad stack">${e ? point(e) : `<p>已定位到目标方法所在片段。可打开源码检查写入条件和提前返回分支。</p>${inspect(key)}`}
    <div class="spread pageStep">${action('edge', i - 1, '上一步', 'link', i === 0 ? 'disabled' : '')}${action('edge', i + 1, '下一步 ' + ico('arrow'), 'link', e ? '' : 'disabled')}</div></div>`;
    if (scroll && window.matchMedia('(max-width:900px)').matches)
      detail.scrollIntoView({ block: 'start', behavior: 'smooth' });
    lock();
  }

  const callsOf = (p) => p.steps.flatMap((s) => s.calls).filter((c) => c.target);
  function questionsFor(paths) {
    const targets = [...new Set(paths.flatMap(callsOf).map((c) => c.target))];
    const questions = [];
    for (const id of targets) {
      const rows = paths.map((p, i) => ({ index: i, key: id, hit: callsOf(p).some((c) => c.target === id) }));
      if (rows.some((r) => r.hit) && rows.some((r) => !r.hit)) questions.push(rows);
    }
    // Prefer a call with several competing branches. Mix positive and negative cases.
    questions.sort((a, b) => b.filter((r) => r.hit).length - a.filter((r) => r.hit).length);
    if (!questions.length) return [];
    return [...questions[0]]
      .sort(
        (a, b) =>
          paths[b.index].checks.length - paths[a.index].checks.length || Number(a.hit) - Number(b.hit),
      )
      .slice(0, 5);
  }
  function branchView() {
    paths = graph.branches.paths;
    const keys = graph.choices.map((x) => x.ref);
    if (!paths.length) {
      body.innerHTML = `<section class="panel pad stack"><h2>${esc(symbol(base))}</h2><p>${esc(graph.branches.reason)}</p>${inspect(base)}
       ${keys.length ? `<h3>切换到可推演的方法</h3>${graph.choices.map((c) => entry(c.ref, esc(symbol(c.ref)) + ' · ' + c.count + ' 条路径 ' + ico('arrow'), 'question', 'branches')).join('')}` : ''}
      </section>`;
      return;
    }
    which =
      params[4] && Number.isInteger(+params[4]) && paths[+params[4]]
        ? +params[4]
        : paths.reduce((best, p, i) => (p.checks.length >= paths[best].checks.length ? i : best), 0);
    const questions = questionsFor(paths);
    const uncertain = paths.some((p) => p.steps.some((s) => s.calls.some((c) => !c.target)));
    body.innerHTML = `<div class="panel routeHeader"><div class="pickers">${chooser(keys, base, 'branch', '选择 Java 方法')}</div><div class="actions">${entry(base, '看调用链', 'btn')}${btn('source', '看源码', 'code', base, 'btn')}${questions.length ? action('quiz', '', '开始自测 ' + ico('arrow'), 'btn primary') : ''}</div></div><div id="caseView"></div>
     <div class="traceNotes"><p>按 if / else 和提前返回列出语法路径。整条条件视为一个选择，各条件能否同时成立仍需结合真实输入判断。默认调用正常返回，不模拟运行时异常或消息投递。</p>
       ${uncertain ? '<p>部分调用无法唯一确认目标或出现在条件中。保留原语句，这些方法不参与自测。</p>' : ''}</div>`;
    paintCase();
  }
  function pathMarker(p) {
    const meaningful = callsOf(p);
    const last = meaningful.at(-1);
    const ending = p.steps.at(-1);
    return last ? last.name + '() · L' + last.line : ending ? ending.text.slice(0, 36) : '方法结束';
  }
  function stageResult(p) {
    const activeCalls = callsOf(p);
    const across = [...new Set(paths.flatMap(callsOf).map((c) => c.target))];
    const omitted = across.filter((k) => !activeCalls.some((c) => c.target === k));
    return `<div class="paneltop"><h2>${ico('trace')}该路径经过的语句</h2><small>路径 ${num(which + 1)} / ${num(paths.length)}</small></div>
     <div class="outcomes">${
       p.steps
         .map(
           (s) => `<div class="caseStmt">${anchor(base, s.line, s.text)}
        <div class="actions">${s.calls
          .filter((c) => c.target)
          .map((c) => entry(c.target, ico('arrow') + esc(c.name) + '()', 'link'))
          .join('')}</div>
       </div>`,
         )
         .join('') || '<p class="tip">本路径没有额外语句。</p>'
     }
       ${p.steps.at(-1)?.kind === 'statement' || !p.steps.length ? '<small class="endMark">到达方法末尾</small>' : ''}
       ${omitted.length ? `<div class="missed"><b>此路径未经过</b><div class="refs">${omitted.map((k) => entry(k, esc(symbol(k)), 'ref')).join('')}</div></div>` : ''}
       <div class="actions">${btn('pin', '问这段代码', 'chat', base)}${btn('start', '让 AI 追问', 'talk', base)}</div>
     </div>`;
  }
  function paintCase() {
    const q = quiz?.questions[quiz.pos];
    if (q) which = q.index;
    const p = paths[which],
      answered = quiz && quiz.answer !== null;
    const checks = p.checks
      .map(
        (c, i) => `<div class="guard">
      <div class="spread"><button data-do="line" data-v="${base}:${c.line}" class="link">L${c.line} ${ico('diag')}</button>
      ${quiz ? `<span class="pill ${c.value ? '' : 'neutral'}">${c.value ? '成立' : '不成立'}</span>` : `<div class="switcher">${[true, false].map((v) => action('guard', i + '-' + Number(v), v ? '成立' : '不成立', v === c.value ? 'sel' : '', `aria-pressed="${c.value === v}"`)).join('')}</div>`}</div>
      <code>${esc(c.text)}</code></div>`,
      )
      .join('');
    const choice = `<div class="paneltop"><h2>${ico('git')}${quiz ? '给定条件' : '切换分支条件'}</h2><small>${p.checks.length} 处判断</small></div><div class="guardList">${checks}</div>`;
    elements('caseView').innerHTML = `${
      quiz
        ? `<div class="quizHead"><div class="spread"><small>路径自测 · 第 ${quiz.pos + 1} / ${quiz.questions.length} 题</small>${action('exit-quiz', '', '退出自测', 'link')}</div><h2>按下列条件，方法体内会直接调用 <code>${esc(symbol(q.key))}</code> 吗？</h2>
     ${answered ? `<div class="spread wrap"><p>${q.hit === quiz.answer ? '判断正确' : '再看一下执行路径'} · ${q.hit ? '会调用' : '不会调用'} · 已答对 ${quiz.correct} / ${quiz.pos + 1} 题</p>${action(quiz.pos + 1 < quiz.questions.length ? 'next' : 'exit-quiz', '', quiz.pos + 1 < quiz.questions.length ? '下一题 ' + ico('arrow') : '完成复盘', 'btn primary')}</div>` : `<div class="actions">${action('answer', '1', '会调用', 'btn')}${action('answer', '0', '不会调用', 'btn')}</div>`}</div>`
        : `<div class="caseTabs" aria-label="选择预设路径">${paths.map((v, i) => action('case', i, `<span>${num(i + 1)}</span><code>${esc(pathMarker(v))}</code>`, i === which ? 'active' : '', `aria-pressed="${i === which}"`)).join('')}</div>`
    }
     <div class="traceGrid branchGrid ${quiz && !answered ? 'single' : ''}"><section class="panel">${choice}</section>${quiz && !answered ? '' : `<section class="panel">${stageResult(p)}</section>`}</div>`;
    const current = elements('caseView').querySelector('.caseTabs .active');
    if (current)
      current.parentElement.scrollLeft =
        current.offsetLeft -
        current.parentElement.offsetLeft -
        (current.parentElement.clientWidth - current.clientWidth) / 2;
    lock();
  }
  function changeCase(i) {
    which = i;
    history.replaceState({}, '', uri(base, 'branches', which));
    paintCase();
  }
  function flip(value) {
    const [index, bit] = value.split('-').map(Number);
    const prior = paths[which];
    const candidates = paths
      .map((p, i) => ({ p, i }))
      .filter(
        ({ p }) =>
          p.checks.length > index &&
          p.checks
            .slice(0, index + 1)
            .every(
              (c, j) =>
                c.line === prior.checks[j].line && c.value === (j === index ? !!bit : prior.checks[j].value),
            ),
      );
    const score = ({ p }) =>
      p.checks.reduce(
        (n, c, j) => n + (prior.checks[j]?.value === c.value && prior.checks[j]?.line === c.line ? 1 : 0),
        0,
      );
    candidates.sort((a, b) => score(b) - score(a));
    if (candidates.length) changeCase(candidates[0].i);
  }
  const snippets = (hits) =>
    hits
      .map(
        (
          h,
          i,
        ) => `<section class="panel searchHit"><div class="spread wrap"><h3>${num(i + 1)}　${esc(symbol(h.ref))}</h3>${entry(h.ref, '看调用链 ' + ico('arrow'))}</div>
   <div class="tracePlace">${esc(file(h.ref).path)}</div>${anchor(h.ref, h.line, h.snippet)}
   <div class="formrow"> <div class="actions">${h.matched.length ? `<small>命中　${esc(h.matched.join(' / '))}</small>` : ''}${h.expanded.length ? `<small>关联 API　${esc(h.expanded.join(' / '))}</small>` : ''}</div>
   ${btn('pin', '带着这段提问', 'chat', h.ref)}</div></section>`,
      )
      .join('');
  async function search(text) {
    const region = elements('results');
    region.innerHTML = '<p class="row"><i class="spin"></i>正在定位方法…</p>';
    const out = await api(url + '/locate', { text });
    if (region !== elements('results') || text !== elements('codeQuery').value.trim()) return;
    region.innerHTML = out.hits.length
      ? `<small>以下 ${out.hits.length} 个片段按相关性排序，点击行号检查原文。</small>${snippets(out.hits)}`
      : '<div class="panel pad">没有找到可匹配的源码，换一个方法名或业务关键词试试。</div>';
  }
  function searchView() {
    body.innerHTML = `<section class="panel pad stack"><form id="lookup" class="row">
    <input id="codeQuery" aria-label="输入业务问题、方法或 API" placeholder="输入业务问题、方法名或 API" required maxlength="500" autocomplete="off"/>
    <button class="btn primary" type="submit">${ico('search')}查源码</button></form>
    <div class="actions examples">${map.questions.map((q, i) => action('example', i, esc(q), 'pill neutral')).join('')}</div>
    <small>在快照内匹配原词、方法定义与关联 API，不调用模型，不保存查询。</small></section>
    <div class="stack searchResults" id="results"></div>`;
    elements('lookup').onsubmit = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const q = elements('codeQuery').value.trim();
      if (q) search(q).catch(fail);
    };
  }

  function tableRows(onlyMisses) {
    const data = rawReport;
    const subset = data.results.filter((x) => !onlyMisses || x.enhanced.matched < x.targets.length);
    const positions = (row, name) =>
      row[name].ids
        .map(
          (key, i) =>
            `<button type="button" class="rankRef ${row[name].ranks.includes(i + 1) ? 'match' : ''}" data-do="source" data-v="${key}" title="${esc(filename(key))}">${i + 1}. ${esc(symbol(key))}</button>`,
        )
        .join('');
    return (
      subset
        .map(
          (x) => `<details class="probe"><summary><span class="grow">${esc(x.question)}</span>
    <span class="pair">${x.baseline.matched}/${x.targets.length} ${ico('arrow')} <b class="pill ${x.enhanced.matched === x.targets.length ? '' : 'warn'}">${x.enhanced.matched}/${x.targets.length}</b></span></summary>
    <div class="refs">${x.targets.map((t, i) => `<button type="button" class="ref" data-do="source" data-v="${t.ref}"><span>${esc(t.symbol || t.file)}</span>${x.enhanced.ranks[i] ? '第 ' + x.enhanced.ranks[i] + ' 位' : '漏检'}</button>`).join('')}</div>
    <div class="rankGrid"><div><h3>原始 BM25</h3>${positions(x, 'baseline')}</div><div><h3>增强检索</h3>${positions(x, 'enhanced')}</div></div>
    </details>`,
        )
        .join('') || '<p class="tip">本轮没有漏检。</p>'
    );
  }
  async function assessment() {
    body.innerHTML = '<p class="row"><i class="spin"></i>正在同一份快照上运行两组检索…</p>';
    const r = await api(url + '/assessment');
    if (!root.isConnected) return;
    if (!r.results.length) {
      body.innerHTML = `<section class="panel pad stack"><h2>当前提交暂无标注题库</h2><p>评测需要与仓库和提交完全匹配的问题及预期源码位置。可以先在源码检索中验证具体问题。</p>${entry(base, '打开源码检索', 'btn', 'search')}</section>`;
      return;
    }
    rawReport = r;
    const cards = [
      ['目标召回率 @' + r.k, 'recall', pct],
      ['完整命中题数', 'complete', (n) => n + ' / ' + r.count],
      ['平均倒数排名', 'mrr', (n) => n.toFixed(3)],
    ];
    body.innerHTML = `<section class="panel pad stack"><div class="spread wrap"><h2>${ico('trace')}　源码定位对照</h2>${action('again', '', '重新运行 ' + ico('refresh'), 'btn')}</div>
     <p class="small">${esc(r.repo)} · ${r.sha.slice(0, 7)}　使用 ${r.count} 个固定问题、${r.target_count} 个标注位置，每题最多取 ${r.k} 个片段。这里只衡量能否找到源码，不评价模型回答。</p>
     <div class="evalCards">${cards.map(([title, field, format]) => `<div><small>${title}</small><div class="row"><span>${format(r.baseline[field])}</span>${ico('arrow')}<b>${format(r.enhanced[field])}</b></div></div>`).join('')}</div>
     <small>左侧为原始 BM25，右侧为增强检索。命中位置数从 ${r.baseline.matched} 个变为 ${r.enhanced.matched} 个。展开每道题对照排名，绿色表示命中。</small>
    </section><section class="panel pad probeList"><div class="spread wrap"><h2>逐题明细</h2><label class="row"><input id="onlyMisses" type="checkbox"/>只看增强检索漏掉的题</label></div><div id="probeBody">${tableRows(false)}</div></section>`;
    elements('onlyMisses').onchange = (e) => {
      elements('probeBody').innerHTML = tableRows(e.target.checked);
    };
  }
  root.onchange = (e) => {
    const kind = e.target.dataset.picker,
      key = e.target.value;
    if (!kind || !Object.hasOwn(chunks, key)) return;
    location.hash =
      kind === 'target' ? uri(base, 'path', key) : uri(key, kind === 'branch' ? 'branches' : 'path');
  };
  root.onclick = (e) => {
    const b = e.target.closest('[data-trace]');
    if (!b) return;
    const arg = b.dataset.arg;
    switch (b.dataset.trace) {
      case 'edge':
        selectEdge(Number(arg));
        break;
      case 'case':
        changeCase(+arg);
        break;
      case 'guard':
        flip(arg);
        break;
      case 'quiz':
        quiz = { questions: questionsFor(paths), pos: 0, correct: 0, answer: null };
        paintCase();
        break;
      case 'exit-quiz':
        quiz = null;
        changeCase(which);
        break;
      case 'answer':
        if (quiz.answer !== null) break;
        quiz.answer = arg === '1';
        if (quiz.answer === quiz.questions[quiz.pos].hit) quiz.correct++;
        paintCase();
        break;
      case 'next':
        quiz.pos++;
        quiz.answer = null;
        paintCase();
        break;
      case 'again':
        assessment().catch(fail);
        break;
      case 'example':
        elements('codeQuery').value = map.questions[+arg].slice(0, 500);
        elements('lookup').requestSubmit();
        break;
    }
  };
  if (mode === 'assessment') return assessment();
  if (mode === 'search') return searchView();
  graph = await api(url + '/trace/' + base);
  if (!root.isConnected) return;
  if (mode === 'branches' && !graph.branches.paths.length && graph.choices.length) {
    const selected = graph.choices[0].ref;
    history.replaceState({}, '', uri(selected, 'branches'));
    return renderExplorer(root, {
      data,
      api,
      esc,
      ico,
      btn,
      fail,
      lock,
      active: selected,
      map,
      chunks,
      file,
      short,
      jump,
    });
  }
  if (mode === 'branches') branchView();
  else pathView();
  lock();
}
