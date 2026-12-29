// Local stroke icons; no font or analytics requests.
const glyphs = {
  plus: 'M12 5v14M5 12h14',
  right: 'm9 6 6 6-6 6',
  down: 'm6 9 6 6 6-6',
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  x: 'M6 6l12 12M6 18 18 6',
  bookmark: 'M6 4q0-1 1-1h10q1 0 1 1v17l-6-4-6 4Z',
  search: 'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0Zm-2 6 5 5',
  settings:
    'm10 2-.7 2.5-2 .9L5 4.5 2.5 9l2 1.7v2.6L2.5 15 5 19.5l2.3-.9 2 .9L10 22h4l.7-2.5 2-.9 2.3.9 2.5-4.5-2-1.7v-2.6l2-1.7L19 4.5l-2.3.9-2-.9L14 2Zm5.5 10a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0Z',
  sidebar: 'M3 4h18v16H3zM9 4v16',
  help: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM9 9a3 3 0 1 1 4.4 2.6Q12 12.4 12 14m0 3v.1',
  sliders:
    'M4 7h9m4 0h3M4 17h3m4 0h9M17 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0ZM11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0Z',
  book: 'M12 6C9 4 6 4 2 5v14c4-1 7-1 10 1 3-2 6-2 10-1V5c-4-1-7-1-10 1v14',
  layers: 'm12 3-10 5 10 5 10-5-10-5ZM2 12l10 5 10-5M2 16l10 5 10-5',
  refresh: 'M20 4v6h-6m6 0a8.3 8.3 0 0 0-15-3M4 20v-6h6m-6 0a8.3 8.3 0 0 0 15 3',
  step: 'm5 5 10 7-10 7ZM19 5v14',
  play: 'm6 4 13 8-13 8Z',
  pause: 'M8 5v14m8-14v14',
  paperclip: 'M20 11 11 20a6 6 0 0 1-8-8L13 2a4.2 4.2 0 0 1 6 6l-9 9a2.1 2.1 0 0 1-3-3l8-8',
  history: 'M4 6v5h5m-5 0a8.5 8.5 0 1 1 1 6m7-10v6l4 2',
  shield: 'm12 2 8 3v7c0 5-5 8-8 10-3-2-8-5-8-10V5ZM8.5 12l2.3 2.5 5-5',
  file: 'M6 3h8l5 5v13H5V3zm7 0v6h6m-10 4h6m-6 4h4',
  diag: 'M6 18 18 6H8m10 0v10',
  check: 'm5 12 5 5 10-11',
  save: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v6l4 2',
  trace: 'M2 13h5l3-9 4 16 3-9h5',
  trash: 'M4 6h16M6 6l1 15h10l1-15M10 6V3h4v3m-4 4v7m4-7v7',
  bulb: 'M9 17h6c0-4 4-4 4-9a7 7 0 1 0-14 0c0 5 4 5 4 9ZM10 21h4',
  info: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5m0-9v.5',
};
export function icon(key) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('glyph');
  const p = document.createElementNS(svg.namespaceURI, 'path');
  p.setAttribute('d', glyphs[key] || glyphs.file);
  svg.append(p);
  return svg;
}

export function landscape(root) {
  const draw = (tag, attrs) => {
    const n = document.createElementNS(root.namespaceURI, tag);
    for (const key in attrs) n.setAttribute(key, attrs[key]);
    root.append(n);
  };
  const gauss = (x, center, width) => Math.exp(-(((x - center) / width) ** 2));
  draw('circle', { cx: 337, cy: 51, r: 26, fill: '#e7b67f' });
  for (let i = 0; i < 33; i++) {
    let d = '';
    for (let x = 0; x <= 462; x += 2) {
      const y =
        131 +
        i * 1.6 -
        (60 - i * 1.6) * gauss(x, 198 + i * 1.1, 57) -
        (87 - i * 0.6) * gauss(x, 392 - i * 2.5, 84) -
        27 * gauss(x, 75 + i * 1.6, 59) +
        Math.sin(x * 0.045 + i * 0.1) * 4 +
        Math.sin(x * 0.13 - i * 0.1) * 1.4;
      d += (x ? 'L' : 'M') + x + ' ' + y.toFixed(1);
    }
    draw('path', {
      d,
      fill: 'none',
      stroke: '#398377',
      'stroke-width': 0.85,
      opacity: 0.58 - i * 0.007,
    });
  }
  draw('path', {
    d: 'M100 116Q151 23 228 90T370 51',
    fill: 'none',
    stroke: '#266f59',
    'stroke-width': 1.2,
    'stroke-dasharray': '3 4',
  });
  for (const [cx, cy] of [
    [100, 116],
    [228, 90],
    [370, 51],
  ]) {
    draw('circle', { cx, cy, r: 6, fill: '#fff', stroke: '#28735e', 'stroke-width': 1.1 });
    draw('circle', { cx, cy, r: 3, fill: '#28735e' });
  }
}
