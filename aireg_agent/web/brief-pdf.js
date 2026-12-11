import './pdfmake-0.3.16.min.js';

const purple = '#54249b';
const ink = '#251b36';
const muted = '#514467';

function panel(stack, fill, margin = [0, 0, 0, 10], accent = purple) {
  return {
    margin,
    table: { widths: ['*'], dontBreakRows: true, body: [[{ stack, fillColor: fill }]] },
    layout: {
      hLineWidth: () => 0,
      vLineWidth: index => index === 0 ? 3 : 0,
      vLineColor: () => accent,
      paddingLeft: () => 15, paddingRight: () => 15,
      paddingTop: () => 9, paddingBottom: () => 9,
    },
  };
}
const scriptFonts = [
  ['CjkCommon', 'research-cjk-common.woff2', /[\u2e80-\u30ff\u31c0-\u31ff\u4e00-\u71ff\uff00-\uffef]+/u],
  ['CjkHanA', 'research-cjk-han-a.woff2', /[\u7200-\u88ff]+/u],
  ['CjkHanB', 'research-cjk-han-b.woff2', /[\u8900-\u9fff\uf900-\ufaff]+/u],
  ['CjkExtended', 'research-cjk-extended.woff2', /[\u3400-\u4dbf\u{20000}-\u{2fa1f}]+/u],
  ['Arabic', 'research-arabic.ttf', /\p{Script=Arabic}+(?: \p{Script=Arabic}+)*/u],
];
const asset = filename => new URL(filename, import.meta.url).href;
const latin = asset('research-latin.ttf');
const localResources = new Set([latin, ...scriptFonts.map(([, filename]) => asset(filename))]);

function documentContent(brief, fonts) {
  const content = [];
  const pattern = new RegExp(scriptFonts.map(([, , script]) => '(' + script.source + ')').join('|'), 'gu');
  function formatted(value, options = {}) {
    const text = value?.trim();
    if (!text) return;
    const spans = [];
    let end = 0;
    for (const match of text.matchAll(pattern)) {
      if (match.index > end) spans.push(text.slice(end, match.index));
      const [font, file] = scriptFonts[match.findIndex((value, index) => index > 0 && value) - 1];
      fonts[font] = { normal: asset(file) };
      spans.push({ text: match[0], font });
      end = match.index + match[0].length;
    }
    if (end < text.length) spans.push(text.slice(end));
    return { text: spans, ...options };
  }

  function paragraph(value, options = {}) {
    const item = formatted(value, options.style ? options : { margin: [0, 0, 0, 4], ...options });
    if (item) content.push(item);
  }

  const takeaway = formatted(brief.querySelector('.brief-tldr p')?.textContent, { style: 'takeaway' });
  if (takeaway) content.push(panel([
    { text: 'TL;DR', style: 'panelLabel' },
    takeaway,
  ], '#efe8fc'));

  for (const item of brief.querySelectorAll('.brief-product :is(h3, p, li)')) {
    if (item.matches('.source')) addSource(item);
    else paragraph(item.textContent, item.matches('h3') ? { style: 'heading' } : {});
  }

  const understanding = brief.querySelector('.brief-understanding');
  if (understanding) {
    paragraph('What I understood', { style: 'heading' });
    paragraph(understanding.textContent);
  }
  for (const item of brief.querySelectorAll('.brief-leads :is(h3, p, .source), .brief-narrative :is(h3, h4, p, .summary-sources .source)')) {
    if (item.matches('.reported-question, .brief-date')) continue;
    if (item.matches('.source')) {
      addSource(item);
      continue;
    }
    paragraph(item.textContent, item.matches('h3, h4') ? { style: 'heading' } : {});
  }

  if (brief.querySelector('.brief-evidence')) {
    paragraph('Relevant sources and sections', { style: 'heading' });
    const groups = brief.querySelectorAll('.brief-evidence > .brief-point');
    for (const group of groups) {
      paragraph(group.querySelector('h4')?.textContent, { style: 'heading' });
      for (const source of group.querySelectorAll('.brief-citations .source')) addSource(source);
    }
  }

  const checks = brief.querySelectorAll('.brief-checks > li');
  if (checks.length) {
    paragraph('What to check next', { style: 'heading' });
    for (const item of checks) {
      for (const node of item.childNodes) {
        if (node.nodeType === Node.TEXT_NODE) paragraph(node.textContent);
        else if (node.matches('.source')) addSource(node);
        else if (!node.matches('.reported-question')) paragraph(node.textContent);
      }
    }
  }
  const assumptions = brief.querySelectorAll('.brief-assumptions li');
  if (assumptions.length) {
    paragraph('Facts and assumptions', { style: 'heading' });
    for (const assumption of assumptions) paragraph(assumption.textContent);
  }
  return content;

  function addSource(source) {
    const link = source.querySelector('a');
    if (!link || link.protocol !== 'https:') return;
    paragraph(link.textContent, { link: link.href, color: purple, decoration: 'underline', margin: [0, 3, 0, 4] });
    for (const detail of source.querySelectorAll('small')) paragraph(detail.textContent, { fontSize: 9 });
  }
}

export async function downloadBrief(brief, status, stillCurrent) {
  const fonts = { Research: { normal: latin } };
  const content = documentContent(brief, fonts);
  const date = brief.querySelector('.brief-date')?.textContent;
  const { pdfMake } = globalThis;
  pdfMake.setUrlAccessPolicy(url => localResources.has(url));
  pdfMake.setFonts(fonts);
  const document = pdfMake.createPdf({
    info: { title: 'WrangleAI Regulatory Research Brief', author: 'WrangleAI' },
    pageSize: 'A4',
    pageMargins: [42, 34, 42, 47],
    defaultStyle: { font: 'Research', fontSize: 10, color: ink, lineHeight: 1.13 },
    styles: {
      title: { fontSize: 25, color: ink, margin: [0, 6, 0, 3] },
      heading: { fontSize: 13, color: purple, margin: [0, 9, 0, 4] },
      panelLabel: { fontSize: 12, color: purple, margin: [0, 0, 0, 4] },
      takeaway: { fontSize: 11, lineHeight: 1.20 },
      meta: { fontSize: 9, color: muted },
    },
    footer: (page, total) => ({
      margin: [42, 8, 42, 0],
      stack: [
        { canvas: [{ type: 'line', x1: 0, y1: 0, x2: 511, y2: 0, lineWidth: .65, lineColor: '#ddd2ee' }] },
        { columns: [
          { stack: [
            { text: 'WrangleAI  ·  Regulatory research' },
            { text: 'Research support. Confirm applicability with legal counsel.', margin: [0, 2, 0, 0] },
          ], color: muted },
          { text: page + ' / ' + total, alignment: 'right', color: muted },
        ], fontSize: 8, margin: [0, 8, 0, 0] },
      ],
    }),
    content: [
      panel([
        { text: 'WrangleAI', color: purple, fontSize: 15 },
        { text: 'Regulatory Research Brief', style: 'title' },
        ...(date ? [{ text: date, style: 'meta' }] : []),
        ...(status === 'partial' ? [{
          text: 'Partial result · Some research questions remain open.', style: 'meta', margin: [0, 3, 0, 0],
        }] : []),
      ], '#f8f5fe'),
      ...content,
      panel([
        { text: 'About WrangleAI', style: 'panelLabel' },
        { text: 'AI Ops and Governance platform', fontSize: 11, margin: [0, 0, 0, 4] },
        { text: 'WrangleAI helps teams innovate with AI, govern how it is used, and gather the evidence they need to support compliance.' },
      ], '#f8f5fe', [0, 10, 0, 6], '#a88bd7'),
    ],
  });
  const pdf = await document.getBlob();
  if (!stillCurrent()) return;
  const url = URL.createObjectURL(pdf);
  const download = window.document.createElement('a');
  download.href = url;
  download.download = 'WrangleAI-Regulatory-Research-Brief.pdf';
  download.click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
