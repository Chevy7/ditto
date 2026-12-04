// The graph owns the fixed day. Hovering only reads the existing curves and series.
window.enhanceResearchInspect = function ({ chartBox, dates, runs, getFixedIndex }) {
  const readout = document.createElement('p');
  readout.className = 'rs-hint';
  readout.dataset.rsReadout = '';
  chartBox.before(readout);

  function showFixedDay() {
    chartBox.querySelector('[data-rs-preview]')?.remove();
    const fixed = getFixedIndex();
    setReadout(fixed, false);
  }

  function setReadout(index, preview) {
    const values = runs.map(run => run.name + '　' + run.nav[index].toFixed(2)).join('　/　');
    const shortDate = i => dates[i].slice(5).replace('-', '.');
    readout.textContent = (preview ? '预览 ' : '固定 ') + shortDate(index) + '　净值　' + values
      + (preview ? '　·　成交固定于 ' + shortDate(getFixedIndex()) : '');
  }

  function svgNode(name, attributes) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', name);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  }

  chartBox.addEventListener('pointerover', event => {
    if (event.pointerType === 'touch') return;
    const hit = event.target.closest('[data-rs-index]');
    if (!hit || Number(hit.dataset.rsIndex) === getFixedIndex()) {
      showFixedDay();
      return;
    }

    const index = Number(hit.dataset.rsIndex);
    const svg = hit.ownerSVGElement;
    const previous = svg.querySelector('[data-rs-preview]');
    if (previous?.dataset.rsPreview === String(index)) return;
    previous?.remove();

    const group = svgNode('g', {'data-rs-preview': index, 'pointer-events': 'none', 'aria-hidden': 'true'});
    const points = [...svg.querySelectorAll('.rs-curve')].map(line => line.points.getItem(index));
    const { y, height } = svg.querySelector('.rs-pin').getBBox();
    group.append(svgNode('line', {
      x1: points[0].x, x2: points[0].x, y1: y, y2: y + height,
      stroke: 'var(--chart-axis-text)', 'stroke-width': 1, 'vector-effect': 'non-scaling-stroke',
    }));
    points.forEach((point, i) => group.append(svgNode('circle', {
      cx: point.x, cy: point.y, r: 3, fill: 'var(--chart-bg)', stroke: runs[i].color, 'stroke-width': 1.5,
    })));
    svg.append(group);
    setReadout(index, true);
  });
  chartBox.addEventListener('pointerleave', showFixedDay);
  // Click, keyboard, select, and bookmark restore all replace the root SVG.
  new MutationObserver(showFixedDay).observe(chartBox, {childList: true});
  showFixedDay();
};
