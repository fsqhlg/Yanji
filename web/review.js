// Verification and local feedback are separate from the stored model response.
const states = {
  conflict: ['发现冲突', 'bad'],
  review: ['建议复核', 'warn'],
  located: ['原文已定位', ''],
  unverified: ['缺少直接证据', 'neutral'],
};
const verdicts = { confirmed: '确认', unsure: '存疑', corrected: '纠正' };

export function mountReview(body, report, { url, api, esc, ico, btn, when, hasRef, anchors }) {
  const root = body.querySelector('.rvReport');
  const headline = body.querySelector('.rvHeadline');
  const parts = [
    { key: 'answer', text: report.answer, title: '模型回答', anchors: [] },
    ...report.findings.map((f, i) => ({ ...f, key: 'f' + i, title: '依据 ' + (i + 1) })),
  ];
  let review,
    saving = false;

  root.innerHTML = `<div class="spread wrap"><h2>调查结论</h2><small>定位到原文仍需核实解释是否成立</small></div>
    ${parts
      .map(
        (part, i) => `<article class="rvClaim" tabindex="-1" data-claim="${part.key}">
      <div class="spread wrap"><b>${part.title}</b><span class="rvStatus"></span></div>
      <p class="${i ? '' : 'softbox'}">${esc(part.text)}</p>
      <div class="rvEvidence">${anchors(part.anchors)}</div><div class="rvFeedback"></div>
    </article>
    ${!i && report.source === 'branches' ? '<div><h3>逐条核对源码</h3><small>以下路径和调用行由语法树生成。每条路径的全部前提见上表。</small></div>' : ''}`,
      )
      .join('')}
    <div class="quote"><b>仍需核实</b><p>${esc(report.limitations)}</p></div>`;
  const claim = (key) => root.querySelector(`[data-claim="${key}"]`);

  function summary() {
    const { stats, items, notes } = review;
    const flagged = items.filter((i) => i.status === 'conflict' || i.status === 'review');
    const target = flagged.find((i) => !notes[i.key]) || flagged[0] || items[0];
    headline.innerHTML = `<div class="spread wrap"><b>${ico('shield')}证据复核</b>
      <button type="button" class="link">${flagged.length ? '查看提示' : '核对结论'} ${ico('down')}</button></div>
      <div class="actions"><span>已定位 ${esc(stats.unique_lines)} 行原文</span>
      <span class="${stats.conflicts ? 'danger' : ''}">${esc(stats.conflicts)} 项冲突</span>
      <span>${esc(stats.review)} 项建议复核</span><span>人工记录 ${Object.keys(notes).length} / ${esc(stats.total)}</span></div>`;
    headline.querySelector('button').onclick = () => {
      const article = parts.some((p) => p.key === target?.key) ? claim(target.key) : root;
      article.focus({ preventScroll: true });
      article.scrollIntoView({ block: 'start' });
    };
  }

  function doc(url) {
    if (!url) return '';
    try {
      const link = new URL(url);
      if (link.protocol !== 'https:' || link.username || link.password) return '';
      return ` <a class="link" href="${esc(link.href)}" target="_blank" rel="noopener noreferrer">${esc(link.hostname)} 文档 ${ico('diag')}</a>`;
    } catch {
      return '';
    }
  }

  function proof(part, item) {
    const article = claim(part.key);
    const [title, tone] = states[item.status] || states.unverified;
    const valid = item.anchors.filter((a) => hasRef(a.ref) && Number.isInteger(a.line) && a.line > 0);
    const unmatched = part.anchors.filter(
      (a) => !valid.some((v) => v.ref === a.ref && v.line === a.line && v.quote === a.quote),
    );
    const jumps = valid.map((a) => btn('line', a.ref + ' · L' + a.line, 'code', a.ref + ':' + a.line, 'ref'));
    article.querySelector('.rvStatus').innerHTML = `<span class="pill ${tone}">${title}</span>`;
    article.querySelector('.rvEvidence').innerHTML = `${
      item.issues.length
        ? `<div class="rvIssues ${tone}">
        ${item.issues.map((issue) => `<p>${esc(issue.message)}${doc(issue.url)}</p>`).join('')}
        ${jumps.length ? `<div class="actions">${jumps.join('')}</div>` : ''}
      </div>`
        : ''
    }
      ${anchors(valid)}
      ${
        unmatched.length
          ? `<details class="rvOriginal"><summary>查看未核实的原始引用</summary>
        ${unmatched.map((a) => `<code>${esc(a.ref)} · L${esc(a.line)}　${esc(a.quote)}</code>`).join('')}</details>`
          : ''
      }`;
  }

  function editor(part) {
    const { key, title } = part;
    const host = claim(key).querySelector('.rvFeedback');
    const saved = review.notes[key];
    host.innerHTML = `<div class="rvNote"></div>
      <details><summary>${saved ? '编辑复核' : '添加人工复核'}</summary>
      <form><fieldset>
        <label class="field">${title} · 我的判断
          <select name="verdict" required>
            <option value="">选择判断</option>
            ${Object.entries(verdicts)
              .map(([v, label]) => `<option value="${v}">${label}</option>`)
              .join('')}
          </select>
        </label>
        <label class="field"><span class="rvNoteLabel"></span>
          <textarea name="note" rows="2" maxlength="800" placeholder="写下核实依据，或指出需要重新调查的地方。"></textarea>
        </label>
        <small>记录保存在本机，随 Markdown 报告下载。原稿不变。</small>
        <div class="spread wrap"><button type="button" class="small danger" data-clear>清除记录</button>
          <button type="submit" class="btn primary">${ico('save')}保存复核</button></div>
      </fieldset></form></details>
      <small role="status"></small>`;
    const form = host.querySelector('form');
    const { verdict, note } = form.elements;
    const clear = host.querySelector('[data-clear]');
    clear.hidden = !saved;
    verdict.value = saved?.verdict || '';
    note.value = saved?.note || '';
    verdict.onchange = () => {
      note.required = verdict.value === 'corrected';
      note.setCustomValidity('');
      host.querySelector('.rvNoteLabel').textContent = note.required
        ? '纠正内容（必填）'
        : '补充说明（选填）';
    };
    verdict.onchange();
    note.oninput = () => note.setCustomValidity('');
    const message = host.querySelector('[role=status]');
    if (saved)
      host.querySelector('.rvNote').innerHTML = `<div class="spread wrap">
        <b>我的复核 · ${esc(verdicts[saved.verdict])}</b><small>${esc(when(saved.updated))}</small></div>
      ${saved.note ? `<p>${esc(saved.note)}</p>` : ''}`;

    async function save(remove) {
      if (saving) return;
      if (remove && !confirm('清除此项的人工复核记录？原始报告会保留。')) return;
      if (!remove && note.required && !note.value.trim()) {
        note.setCustomValidity('请填写纠正内容。');
        note.reportValidity();
        return;
      }
      saving = true;
      const inputs = root.querySelectorAll('fieldset');
      inputs.forEach((f) => (f.disabled = true));
      message.textContent = '正在保存…';
      try {
        const next = await api(url, {
          key,
          verdict: remove ? 'clear' : verdict.value,
          note: remove ? '' : note.value.trim(),
          revision: review.revision,
        });
        if (!root.isConnected) return;
        review = next;
        summary();
        editor(part);
        host.querySelector('[role=status]').textContent = remove ? '已清除' : '已保存';
        host.querySelector('summary').focus({ preventScroll: true });
      } catch (error) {
        message.className = 'danger';
        message.textContent = error.message + ' 当前草稿已保留，刷新前请复制需要保留的内容。';
      } finally {
        inputs.forEach((f) => (f.disabled = false));
        saving = false;
      }
    }
    clear.onclick = () => save(true);
    form.onsubmit = (event) => {
      event.stopPropagation();
      event.preventDefault();
      save(false);
    };
  }

  async function load() {
    headline.textContent = '正在核对源码引用…';
    try {
      review = await api(url);
      if (!root.isConnected) return;
      for (const part of parts) {
        const item = review.items.find((x) => x.key === part.key);
        if (item) {
          proof(part, item);
          editor(part);
        }
      }
      summary();
    } catch (error) {
      if (!root.isConnected) return;
      headline.innerHTML = `<span class="danger">未能读取复核结果。${esc(error.message)}</span>
        <button type="button" class="link">重新读取</button>`;
      headline.querySelector('button').onclick = load;
    }
  }
  load();
}
