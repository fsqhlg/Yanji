import { showBench } from './bench.js';
import { mountReview } from './review.js';
// The server owns run state, budgets and approvals. Reloading a view only reads it.
export async function renderInvestigation(
  root,
  { data, api, esc, ico, btn, fail, lock, active, map, chunks, file, short, jump, when, nick, cite },
) {
  if (active === 'bench') return showBench(root, { api, data, esc, btn, when, jump, fail });
  const path = '/' + data.id + '/investigations';
  const link = (id = '') => esc(jump('investigate', id));
  const hasRef = (ref) => Object.hasOwn(chunks, ref);
  const pin = hasRef(active) ? active : '';
  const retry = active?.startsWith('retry-');
  const id = pin ? '' : retry ? active.slice(6) : active;
  const pending = (status) => ['running', 'pausing'].includes(status);
  const statuses = {
    running: ['调查中', ''],
    pausing: ['暂停中', 'warn'],
    paused: ['已暂停', 'neutral'],
    preview: ['待确认', 'warn'],
    failed: ['已中断', 'bad'],
    done: ['已完成', ''],
  };
  const tools = {
    search_code: '搜索代码',
    read_function: '阅读源码',
    trace_calls: '追踪调用',
    analyze_branches: '检查分支',
    find_references: '查找引用',
  };
  const status = (key) => {
    const [title, style] = statuses[key] || [key, 'neutral'];
    return `<span class="pill ${style}">${pending(key) ? '<i class="spin"></i>' : ''}${esc(title)}</span>`;
  };
  const name = (ref) => {
    const c = chunks[ref];
    return `${c.fn ? c.name + '() · ' : ''}${short(file(ref).path)} · L${c.start} · ${ref}`;
  };
  const modelName = (value) => (value === 'local' ? '本地模型' : value);
  const action = (key, label, icon, cls = 'btn', disabled = false) =>
    `<button type="button" class="${cls}" data-run="${key}" ${disabled ? 'disabled' : ''}>${ico(icon)}${label}</button>`;
  const advice = '请在服务端配置 DEEPSEEK_API_KEY，重启后再打开这条记录。';
  const valid = !id || /^[a-zA-Z0-9_-]{1,80}$/.test(id);
  root.innerHTML = `<div class="spread title"><div><h1>深度调查</h1>
    <div class="meta"><span>${ico('git')}${esc(data.repo)} · <code>${esc(data.sha.slice(0, 7))}</code></span><span>${ico('book')}只读快照</span></div></div>
    <div class="actions">
      <a class="btn" href="${link('bench')}">调查评测</a>
      ${id ? `<a class="btn" href="${link()}">${ico('plus')}新建调查</a>` : `<a class="btn" href="${jump('trace', pin)}">${ico('flow')}源码追踪</a>`}
    </div></div>
    <div class="columns"><div class="stack invBody"><p class="row"><i class="spin"></i>正在读取本地记录…</p></div><aside class="side"></aside></div>`;
  const body = root.querySelector('.invBody');
  const aside = root.querySelector('aside');
  const list = await api(path);
  if (!root.isConnected) return;
  let run,
    timer,
    working = false;

  function showHistory() {
    aside.innerHTML = `<section class="panel pad invHistory"><div class="spread">
      <h3>调查记录</h3><small>${list.runs.length} 条</small></div>
      ${
        list.runs
          .map(
            (x) => `<a class="question ${x.id === id ? 'on' : ''}" href="${link(x.id)}">
      <span>${esc(x.question)}</span><small>${status(x.status)} ${esc(when(x.created))}</small>
      <small>${esc(modelName(x.model))}</small></a>`,
          )
          .join('') || '<p class="tip">还没有记录。每一步都保存在本机，可以稍后回来继续查看。</p>'
      }</section>`;
  }

  function create(previous = null) {
    const examples = map.questions.slice(0, 2).map((question) => ({ question, ref: '' }));
    const relay = data.chunks.find(
      (c) => c.name === 'processRecord' && short(file(c.id).path).includes('SeckillOutboxRelay'),
    );
    if (relay)
      examples.unshift({
        ref: relay.id,
        question: '只有收到 RocketMQ 成功回执才会执行 ack 吗？检查失败和提前返回分支。',
      });
    if (pin)
      examples.unshift({
        ref: pin,
        question: '这段代码在什么条件下会提前返回？请检查失败分支，并说明哪些操作会被跳过。',
      });
    body.innerHTML = `<form class="panel pad compose invForm">
      ${previous ? `<div class="spread wrap"><small>已带入原问题、起点和调用上限。提交后会新建记录。</small><a class="link" href="${link(previous.id)}">查看原记录</a></div>` : ''}
      <label class="field"><h2>想核实哪个判断？</h2>
      <textarea name="question" maxlength="500" required rows="3" placeholder="输入一个可以用源码验证的问题，或选择下方示例。"></textarea></label>
      <label class="field">调查起点
      <select name="ref"><option value="">根据问题搜索源码</option>
        ${data.chunks.map((c) => `<option value="${esc(c.id)}" ${pin === c.id ? 'selected' : ''}>${esc(name(c.id))}</option>`).join('')}
      </select></label>
      <div class="invChoices">
        <label class="field">模型<select name="model">
          <option value="local">本机 · ${esc(nick(list.local_model) || '未配置')}</option>
          ${list.cloud_models.map((m) => `<option value="${esc(m)}">云端 · ${esc(m)}</option>`).join('')}
        </select></label>
        <label class="field">最多调用模型<select name="max_calls">
          ${[2, 3, 4, 5, 6, 7].map((n) => `<option value="${n}" ${n === 4 ? 'selected' : ''}>${n} 次</option>`).join('')}
        </select></label>
      </div>
      <label class="field">调查方式<select name="strategy">
        <option value="adaptive">自适应 · 中文检索、核对实现与证据</option>
        <option value="classic">原版 · 多步调查</option>
      </select></label>
      <small>纯中文问题会先转换检索词，再从候选方法中核对实现。指定源码起点时沿用定点调查。云端每次调用仍需确认。</small>
      <small class="invNotice"></small>
      <div class="formrow"><small>问题和记录保存在本机</small><button type="submit" class="btn primary"></button></div>
    </form>
    <section class="panel pad invExamples"><h3>选择示例，填入问题</h3>
      ${examples
        .slice(0, 3)
        .map(
          (x, i) =>
            `<button type="button" class="question" data-example="${i}"><span>${esc(x.question)}</span>${ico('arrow')}</button>`,
        )
        .join('')}
    </section>`;
    const form = body.querySelector('form');
    const { question, model, ref, max_calls } = form.elements;
    if (previous) {
      question.value = previous.question;
      ref.value = hasRef(previous.ref) ? previous.ref : '';
      max_calls.value = String(previous.max_calls);
      form.elements.strategy.value = previous.strategy || 'classic';
      model.value = 'local';
    }
    const notice = form.querySelector('.invNotice');
    const submit = form.querySelector('[type=submit]');
    function describe() {
      const local = model.value === 'local';
      notice.textContent = local
        ? list.local_model
          ? '本机模型会根据每一步的发现选择工具，检查引用、调用链和条件分支。'
          : '请先配置本机模型。也可以切换到云端预览请求。'
        : '先在本机生成请求预览。每次发送前均需单独确认，问题和相关源码会发给 DeepSeek，可能产生费用。' +
          (list.cloud_ready ? '' : '当前仅可预览。' + advice);
      notice.classList.toggle('cloud', !local);
      submit.innerHTML = (local ? '开始调查' : '生成本地预览') + ico('arrow');
      lock();
      if (local && !list.local_model) submit.disabled = true;
    }
    model.onchange = describe;
    describe();
    body.querySelectorAll('[data-example]').forEach(
      (b) =>
        (b.onclick = () => {
          const x = examples[b.dataset.example];
          question.value = x.question;
          question.setCustomValidity('');
          ref.value = x.ref;
          question.focus();
        }),
    );
    question.oninput = () => question.setCustomValidity('');
    form.onsubmit = async (e) => {
      e.stopPropagation();
      e.preventDefault();
      if (working || submit.disabled || (model.value === 'local' && !list.local_model)) return;
      if (!question.value.trim()) {
        question.setCustomValidity('请输入问题');
        question.reportValidity();
        return;
      }
      working = submit.disabled = true;
      try {
        const created = await api(path, {
          question: question.value.trim(),
          model: model.value,
          strategy: form.elements.strategy.value,
          ref: ref.value,
          max_calls: Number(max_calls.value),
        });
        if (root.isConnected) location.hash = jump('investigate', created.id);
      } catch (error) {
        if (root.isConnected) fail(error);
      } finally {
        working = false;
        if (root.isConnected) describe();
      }
    };
  }

  function anchors(items) {
    return items
      .filter((a) => hasRef(a.ref))
      .map(
        (a) => `<div class="anchors">
      <div class="spread wrap"><small title="${esc(file(a.ref).path)}">${esc(short(file(a.ref).path))}</small>
      ${btn('trace', '追踪此处', 'flow', a.ref)}</div>
      <button type="button" class="lineJump" data-do="line" data-v="${esc(a.ref + ':' + a.line)}">
        <i>L${esc(a.line)}</i><code>${esc(a.quote)}</code>${ico('diag')}
      </button></div>`,
      )
      .join('');
  }
  function branchCheck({ ref, name, rows }) {
    if (!hasRef(ref) || !rows.length) return '';
    const direct = rows.filter((r) => r.sites.length).length;
    const line = (n) => btn('line', 'L' + n, 'code', ref + ':' + n, 'ref');
    const condition = (
      c,
    ) => `<span class="pill ${c.value ? '' : 'neutral'}">${c.value ? '成立' : '不成立'}</span>
      <code class="grow">${esc(c.text)}</code>${line(c.line)}`;
    const paths = rows.map(
      ({ conditions, sites }, i) => `<div class="invPath">
      <div class="spread wrap"><small>路径 ${i + 1} · ${conditions.length > 1 ? '最后一项判断' : conditions.length ? '判断条件' : '无条件'}</small>
        <div class="actions">${sites.length ? `<b>调用 ${esc(name)}()</b>${sites.map(line).join('')}` : `<small>无直接调用</small>`}</div>
      </div>
      ${conditions.length ? `<div class="row">${condition(conditions.at(-1))}</div>` : ''}
      ${
        conditions.length > 1
          ? `<details data-pos="path-${i}"><summary>查看全部 ${conditions.length} 项判断 · 调用之后的判断不属于调用前提</summary>
        ${conditions.map((c) => `<div class="row">${condition(c)}</div>`).join('')}</details>`
          : ''
      }
    </div>`,
    );
    return `<section class="panel pad invBranches">
      <div class="spread wrap"><h2>按源码核对分支</h2>
        <a class="link" href="${jump('trace', ref + '/branches')}">分支推演 ${ico('arrow')}</a>
      </div>
      <p><code>${esc(chunks[ref].name)}()</code> 的 ${rows.length} 条静态路径中，${direct} 条直接调用 <code>${esc(name)}()</code>，${rows.length - direct} 条没有直接调用。</p>
      ${paths.slice(0, 6).join('')}
      ${paths.length > 6 ? `<details data-pos="more"><summary>查看其余 ${paths.length - 6} 条路径</summary>${paths.slice(6).join('')}</details>` : ''}
      <small>静态推演假设被调用的方法正常返回，无法证明路径实际可达或调用成功。点击行号核对源码。</small>
    </section>`;
  }
  function timeline(steps) {
    return `<section class="panel pad"><div class="spread"><h2>工具记录</h2><small>${steps.length} 步</small></div>
    <ol class="invSteps">${steps
      .map(
        (s, i) => `<li>
      <div class="spread wrap"><b>${esc(tools[s.tool] || s.tool)}${s.skipped ? ' · 已跳过' : ''}</b><small class="mono">${esc(s.tool)}</small></div>
      ${s.purpose ? `<p>${esc(s.purpose)}</p>` : ''}
      <p class="invSummary">${esc(s.summary)}</p>
      <details data-pos="${i}"><summary>查看输入和源码 · ${s.anchors.length} 处原文</summary>
        <p class="small">输入　<code>${esc(s.arg)}</code></p>
        ${cite(s.refs)}${anchors(s.anchors)}</details>
    </li>`,
      )
      .join('')}</ol></section>`;
  }
  function preview(x) {
    const ready = x.cloud_ready;
    return `<section class="panel entry invPreview">
      <h2>发送前核对 · 第 ${x.calls + 1} 次调用</h2>
      <p>确认后将以下内容发给 DeepSeek，可能产生费用。本次授权仅对这一条请求有效。</p>
      <small>POST https://api.deepseek.com/chat/completions</small>
      ${ready ? '' : `<p class="invNotice cloud">当前仅可预览。${advice}</p>`}
      <details open><summary>完整请求正文 · JSON</summary>
        <pre tabindex="0">${esc(JSON.stringify(x.preview, null, 2))}</pre>
        <div class="formrow"><small>${esc(x.model)} · 本次最多输出 ${esc(x.preview.max_tokens)} tokens</small>
          ${action('confirm', '确认发送本次请求', 'arrow', 'btn primary', !ready)}</div>
      </details></section>`;
  }

  function display(x) {
    if (!root.isConnected || (run && x.revision < run.revision)) return;
    const expanded = Array.from(body.querySelectorAll('details[data-pos][open]'), (d) => d.dataset.pos);
    run = x;
    const item = list.runs.find((r) => r.id === id);
    if (item) item.status = x.status;
    showHistory();
    const local = x.model === 'local';
    const binding = !local ? '' : x.local_model
      ? ' · ' + nick(x.local_model) + (x.local_model_from > 1 ? '（从第 ' + x.local_model_from + ' 次起，早期别名未知）' : '')
      : ' · 历史别名未知';
    const control =
      x.status === 'running'
        ? action('pause', '暂停调查', 'pause')
        : ['paused', 'failed'].includes(x.status) && x.can_resume
          ? action('resume', local ? '继续调查' : '恢复到请求预览', 'play', 'btn primary')
          : '';
    body.innerHTML = `<section class="panel entry">
      <div class="spread"><div class="row">${status(x.status)}<small>${esc(modelName(x.model) + binding)} · ${esc(when(x.created))}</small></div>
      ${pending(x.status) ? '' : action('delete', '删除记录', 'trash', 'small danger')}</div>
      <h2>${esc(x.question)}</h2>
      <div class="invStats">
        <div><small>模型调用</small><b>${x.calls} / ${x.max_calls} 次</b></div>
        <div><small>累计用量</small><b>${x.tokens.toLocaleString()} tokens</b></div>
        <div><small>累计提示词</small><b>${x.prompt_bytes.toLocaleString()} 字节</b></div>
      </div>
      ${x.route === 'direct' ? '<p class="small">自适应 · 根据首轮证据直接生成报告</p>' : x.route === 'investigate' ? '<p class="small">自适应 · 保留首轮证据并追加工具调查</p>' : ''}
      ${x.phase === 'rewrite' ? '<p class="small">准备根据符号目录改写查询，关键词只用于本地检索。</p>' : x.phase === 'select' ? '<p class="small">准备判断哪些候选包含实现。无匹配时将停止作答。</p>' : ''}
      ${x.report?.support ? '<p class="small">证据判断 · ' + esc(({grounded:'已提供支持引文，仍需核对',partial:'仅能确认部分结论',insufficient:'证据不足，已停止推断'})[x.report.support] || '') + '</p>' : ''}
      ${(x.recoveries || []).map(r => '<p class="small">第 ' + esc(r.call) + ' 次调用 · ' + esc(r.reason) + esc(r.action) + '</p>').join('')}
      ${x.message ? `<p class="${x.status === 'failed' ? 'danger' : 'small'}">${esc(x.message)}</p>` : ''}
      <div class="formrow">${hasRef(x.ref) ? btn('source', '起点 · ' + name(x.ref), 'code', x.ref, 'ref') : '<small>从问题搜索开始</small>'}
      ${x.resume_issue && x.resume_issue !== x.message ? `<p class="danger">${esc(x.resume_issue)}</p>` : ''}
      ${local && x.can_resume && !x.local_model ? '<p class="small">旧记录没有保存别名。继续后将从下一次请求开始记录当前本机模型。</p>' : ''}
      ${control}</div>

      ${x.report ? `<div class="rvHeadline"></div>` : ''}
      ${
        !pending(x.status)
          ? `<div class="actions rvActions">
        <a class="link" href="${link('retry-' + x.id)}">${ico('refresh')}用同一问题重跑</a>
        ${x.report ? `<a class="link" download href="/api/projects${esc(path + '/' + id)}/report.md">${ico('file')}下载 Markdown 报告</a>` : ''}
      </div>`
          : ''
      }
      </section>
      ${x.status === 'preview' && x.preview ? preview(x) : ''}
      ${x.check ? branchCheck(x.check) : ''}
      ${x.report ? '<section class="panel entry rvReport"></section>' : ''}${x.steps.length ? timeline(x.steps) : ''}`;
    if (x.report)
      mountReview(body, x.report, {
        url: path + '/' + id + '/review',
        api,
        esc,
        ico,
        btn,
        when,
        hasRef,
        anchors,
      });
    body.querySelectorAll('details[data-pos]').forEach((d) => (d.open = expanded.includes(d.dataset.pos)));
  }

  function schedule() {
    clearTimeout(timer);
    if (root.isConnected && pending(run?.status)) timer = setTimeout(load, 1200);
  }
  async function load() {
    if (!root.isConnected || working) return;
    try {
      const fresh = await api(path + '/' + id);
      if (working || !root.isConnected) return;
      if (!run || fresh.revision !== run.revision || fresh.status !== run.status) display(fresh);
      schedule();
    } catch (error) {
      if (working || !root.isConnected) return;
      body.querySelector('.invRetry')?.remove();
      body.insertAdjacentHTML(
        'afterbegin',
        `<div class="panel pad invRetry spread wrap"><span>${esc(error.message)}</span>${action('refresh', '重新读取', 'refresh')}</div>`,
      );
      if (!run) body.querySelector('.spin')?.parentElement.remove();
    }
  }
  body.onclick = async (e) => {
    const b = e.target.closest('[data-run]');
    if (!b || working || b.disabled) return;
    const key = b.dataset.run;
    if (key === 'refresh') {
      body.querySelector('.invRetry')?.remove();
      run = null;
      await load();
      return;
    }
    if (!run || (key === 'delete' && !confirm('删除本机保存的这条调查及其工具记录？'))) return;
    clearTimeout(timer);
    working = true;
    b.disabled = true;
    try {
      if (key === 'delete') {
        await api(path + '/' + id, null, 'DELETE');
        if (root.isConnected) location.hash = jump('investigate');
      } else {
        const next = await api(path + '/' + id + '/control', { action: key, revision: run.revision });
        display(next);
      }
    } catch (error) {
      if (root.isConnected) fail(error);
      b.disabled = false;
      working = false;
      await load();
      return;
    } finally {
      working = false;
    }
    schedule();
  };
  showHistory();
  if (!id) create();
  else if (!valid || !list.runs.some((x) => x.id === id))
    body.innerHTML = '<p>本快照中没有这条调查记录。</p>';
  else if (retry) {
    const previous = await api(path + '/' + id);
    if (root.isConnected) create(previous);
  } else await load();
}
