// Daily OHLC tuples are [date, open, high, low, close]. Keep every candle
// on an equal trading-session grid so weekends don't distort the shading.
export function candles(stock, period, large = false) {
  const bars = stock.bars.filter(bar => bar[0] <= period.to);
  const narrow = large && window.matchMedia('(max-width:545px)').matches;
  const width = large ? (narrow ? 420 : 730) : 300;
  const height = large ? (narrow ? 286 : 320) : 126;
  const right = width - (large ? 64 : 6);
  const bottom = height - (large ? 28 : 8);
  const step = (right - 8) / bars.length;
  const x = i => 8 + step * (i + 0.5);
  const low = Math.min(...bars.map(b => b[3]));
  const high = Math.max(...bars.map(b => b[2]));
  const y = p => bottom - (p - low) * (bottom - 12) / (high - low || 1);
  const start = bars.findIndex(b => b[0] === period.from);
  const edge = x(start) - step / 2;
  const lines = [];
  if (large) {
    for (let i = 0; i <= 4; i++) {
      const price = low + (high - low) * i / 4;
      const row = y(price);
      lines.push(`<path d="M8 ${row} H${right}" stroke="#ffffff1c"/>
        <text x="${right+6}" y="${row+4}">${price.toFixed(2)}</text>`);
    }
    for (let j = 0; j < 4; j++) {
      const i = Math.round(j * (bars.length - 1) / 3);
      const text = new Date(bars[i][0] + 'T12:00Z').toLocaleDateString('en-US', {month:'short',day:'numeric',timeZone:'UTC'});
      lines.push(`<text x="${x(i)}" y="${height-7}" text-anchor="${['start','middle','middle','end'][j]}">${text}</text>`);
    }
  }
  const body = bars.map(([,o,h,l,c],i) => {
    const color = c >= o ? '#52e8b1' : '#ff7993';
    const w = step * 0.66;
    return `<path stroke="${color}" d="M${x(i)} ${y(l)}V${y(h)}"/>
      <rect fill="${color}" x="${x(i)-w/2}" y="${Math.min(y(o), y(c))}" width="${w}" height="${Math.max(1,Math.abs(y(c)-y(o)))}"/>`;
  }).join('');
  return `<svg class="mv-candles" viewBox="0 0 ${width} ${height}" role="img"
    aria-label="${stock.symbol} daily candles. ${period.from} to ${period.to} shaded."
    ${large ? `tabindex="0" data-count="${bars.length}" data-step="${step}"` : ''}>
    <rect x="${edge}" y="3" width="${right-edge}" height="${bottom}" fill="#af99ff" opacity=".16"/>
    <g fill="#cbc3dc" font-size="12">${lines.join('')}</g>${body}
    ${large ? `<line y1="5" y2="${bottom}" stroke="#faf8ff" opacity=".55"/>` : ''}
  </svg>`;
}

export function inspectChart(svg, values, stock) {
  const step = +svg.dataset.step;
  const count = +svg.dataset.count;
  let index;
  function inspect(i) {
    index = Math.max(0, Math.min(count - 1, i));
    const [date,o,h,l,c] = stock.bars[index];
    const line = svg.querySelector('line');
    for (const attr of ['x1', 'x2']) line.setAttribute(attr, 8 + (index + 0.5) * step);
    values.textContent = `${date} · Open $${o.toFixed(2)} · High $${h.toFixed(2)} · Low $${l.toFixed(2)} · Close $${c.toFixed(2)}`;
  }
  svg.onpointermove = svg.onpointerdown = event => {
    const bounds = svg.getBoundingClientRect();
    const position = (event.clientX - bounds.left) * svg.viewBox.baseVal.width / bounds.width;
    inspect(Math.floor((position - 8) / step));
  };
  svg.onkeydown = event => {
    if (!['ArrowRight','ArrowLeft'].includes(event.key)) return;
    event.preventDefault();
    inspect(index + (event.key === 'ArrowRight' ? 1 : -1));
  };
  inspect(count - 1);
}
