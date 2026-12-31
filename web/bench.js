// Metrics always describe the selected model's latest completed report per question.
export async function showBench(root, { api, data, esc, btn, when, jump, fail }) {
  const path = '/' + data.id;
  const home = jump('investigate');
  let model = 'local',
    timer;
  const names = { local: '本机模型' };
  const label = (x) => esc(names[x] || x);
  const percent = (v, n) => (n ? Math.round((v / n) * 100) + '%' : '—');
  const active = new Set(['running', 'pausing']);
  root.innerHTML = `<div class="spread title wrap"><div><h1>调查评测</h1><div class="meta">${esc(data.repo)} · ${esc(data.sha.slice(0, 7))}</div></div>
 <a class="btn" href="${home}">返回深度调查</a></div>
 <div class="stack bench"><p>正在核对已保存的报告…</p></div>`;
  const box = root.querySelector('.bench');
  async function load() {
    clearTimeout(timer);
    const { cases } = await api(path + '/investigation-assessment');
    if (!root.isConnected) return;
    if (!cases.length) {
      box.innerHTML =
        '<section class="panel pad">当前提交没有配套评测题。仍可在已完成的调查中逐条核对证据。</section>';
      return;
    }
    const models = [...new Set(['local', ...cases.flatMap((c) => c.runs.map((r) => r.model))])];
    const open = new Set([...box.querySelectorAll('details[open]')].map((d) => d.dataset.case));
    const rows = cases.map((c) => {
      const runs = c.runs.filter((r) => r.model === model);
      const completed = runs.filter((r) => r.status === 'done');
      return { c, r: completed[0], runs, pending: runs.find((r) => active.has(r.status)) };
    });
    const scored = rows.map((x) => x.r).filter(Boolean);
    const sum = (k) => scored.reduce((n, r) => n + r[k], 0);
    const count = sum('total');
    function metric(title, value, detail) {
      return `<div><small>${title}</small><strong>${value}</strong><small>${detail}</small></div>`;
    }
    function card({ c, r, runs, pending }, i) {
      const link = (x) => jump('investigate', x.id);
      const targets = r?.targets || c.targets;
      return `<details class="panel" data-case="${esc(c.id)}" ${open.has(c.id) ? 'open' : ''}>
   <summary><b>${i + 1}　${esc(c.title)}</b>
    <span>${pending ? '调查中' : r ? '读到 ' + r.read + ' / ' + r.total : runs.length ? '尚未完成' : '未运行'}</span>
    <span class="pill ${!r ? 'neutral' : r.cited === r.total ? '' : 'warn'}">${r ? '引用 ' + r.cited + ' / ' + r.total : '暂无得分'}</span></summary>
   <div class="pad stack">
    <p>${esc(c.question)}</p>
    ${targets
      .map(
        (t) => `<div class="bmTarget">
    ${btn('line', t.ref + ' · L' + t.line, 'code', t.ref + ':' + t.line, 'ref')}
    <span>${esc(t.label)}</span><small>${!r ? '待评测' : t.cited ? '已引用' : t.read ? '读到但未引用' : '未读到'}</small></div>`,
      )
      .join('')}
    <div class="actions">
    ${r ? `<a href="${link(r)}" class="btn">查看报告与复核</a>` : ''}
    ${pending ? `<a href="${link(pending)}" class="btn">查看进度</a>` : model === 'local' ? `<button type="button" class="btn primary" data-bm="${i}">本机${r ? '重跑' : '运行'} · 最多 4 次调用</button>` : ''}
    </div>
    ${runs.map((x) => `<a class="question" href="${link(x)}"><span>${esc(when(x.created))} · ${x.calls} 次 · ${x.tokens} tokens</span><b>${x.status === 'done' ? '引用 ' + x.cited + '/' + x.total + ' · ' + x.conflicts + ' 项冲突' : esc(x.status)}</b></a>`).join('')}
   </div></details>`;
    }
    box.innerHTML = `<section class="panel pad stack">
   <div class="spread wrap"><h2>证据覆盖</h2><label>查看模型　<select aria-label="查看模型">${models.map((m) => `<option value="${esc(m)}" ${m === model ? 'selected' : ''}>${label(m)}</option>`).join('')}</select></label></div>
   <div class="bmStats">${metric('完成题目', scored.length + ' / ' + cases.length, '每题取最新完成记录')}
   ${metric('工具读到', percent(sum('read'), count), sum('read') + ' / ' + count + ' 处必要证据')}
   ${metric('报告引用', percent(sum('cited'), count), sum('cited') + ' / ' + count + ' 处必要证据')}
   ${metric('全部引齐', scored.filter((r) => r.cited === r.total).length + ' / ' + scored.length, '用量 ' + sum('tokens').toLocaleString() + ' tokens')}</div>
   <small>只统计已完成的题。必须逐字匹配该提交的源码、工具记录和报告引文。覆盖率不能代表回答准确率。切换模型只读取本机记录。</small>
   </section>
   ${rows.map(card).join('')}`;
    box.querySelector('select').onchange = (e) => {
      model = e.target.value;
      load().catch(fail);
    };
    box.querySelectorAll('[data-bm]').forEach(
      (b) =>
        (b.onclick = async () => {
          b.disabled = true;
          const { question, ref } = rows[Number(b.dataset.bm)].c;
          try {
            const r = await api(path + '/investigations', { question, ref, max_calls: 4, model: 'local' });
            if (root.isConnected) location.hash = jump('investigate', r.id);
          } catch (e) {
            b.disabled = false;
            fail(e);
          }
        }),
    );
    if (rows.some((x) => x.pending))
      timer = setTimeout(() => {
        if (root.isConnected) load().catch(fail);
      }, 3500);
  }
  await load();
}
