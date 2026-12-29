import { $, modal, p } from './ui.js';
import { icon } from './icons.js';
import { replay } from './replay.js';

const data = $('#packets');
const packets = JSON.parse(data.textContent);
let archiveUrl;

function show() {
  $('#modal').close();
  const name = location.hash.match(/^#replay\/([\w-]+)$/)?.[1];
  const key = Object.hasOwn(packets, name) ? name : 'absent-before';
  const packet = packets[key];
  if (archiveUrl) URL.revokeObjectURL(archiveUrl);
  const blob = new Blob([JSON.stringify(packet, null, 2)], { type: 'application/json' });
  archiveUrl = URL.createObjectURL(blob);
  replay(key, packet, {
    max_steps: Number(data.dataset.steps),
    reservation_base: Number(data.dataset.reserve),
    archiveUrl,
  });
  $('main').scrollTop = 0;
}

$('#close').append(icon('x'));
$('#close').onclick = () => $('#modal').close();
$('#guide').onclick = () =>
  modal(
    '如何看这份回放',
    p(
      '这五份运行记录来自本地 Qwen3-1.7B，使用示例笔记或虚构的测试材料。文件可离线使用，所有操作都只读。',
    ),
    p(
      '先看「数字错配」里的 30 天对应什么，再切换到拦截后的独立运行。点「上一步」可以看到程序拦截了哪条结论。',
    ),
    p('点引用可核对原文。展开模型事件可检查工具参数和送入请求的证据窗口。这里不展示模型的内部推理。'),
    p(
      '下载的 JSON 包含该次运行的完整记录。可用项目中的 python -m scripts.audit 命令检查事件与引用是否一致。',
    ),
  );
window.addEventListener('hashchange', show);
show();
