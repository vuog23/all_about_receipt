import { el, element, formatAmount } from './ui.js?v=workspace-modules';
import { categoryDetails, categoryTag } from './category-tags.js';

const money = (value) => formatAmount(value, 'VND');
const thousands = new Intl.NumberFormat('vi-VN', { maximumFractionDigits: 1 });
const percent = new Intl.NumberFormat('vi-VN', { style: 'percent', maximumFractionDigits: 1 });

function chartButton(className, ...children) {
  const button = element('button', '', `chart-point ${className}`);
  button.type = 'button';
  button.append(...children);
  return button;
}

function mountChart(list, readout, entries, onActive) {
  let active;
  let focused = null;
  let selected = null;
  const preview = (index) => {
    if (index === active) return;
    if (active != null) entries[active].button.removeAttribute('data-active');
    active = index;
    const entry = entries[index];
    readout.replaceChildren();
    if (entry) readout.append(entry.readoutLabel ?? element('span', entry.label), element('strong', entry.amount));
    if (entry) entry.button.dataset.active = '';
    onActive?.(index);
  };
  const restore = () => preview(focused ?? selected);
  const select = (index) => {
    const previous = selected;
    selected = previous === index ? null : index;
    if (previous != null) entries[previous].button.setAttribute('aria-pressed', 'false');
    if (selected != null) entries[selected].button.setAttribute('aria-pressed', 'true');
    preview(index);
  };
  list.replaceChildren(...entries.map(({ button, label, amount }, index) => {
    const row = document.createElement('li');
    button.setAttribute('aria-label', `${label} · ${amount}`);
    button.setAttribute('aria-pressed', 'false');
    button.addEventListener('pointerenter', () => preview(index));
    button.addEventListener('pointerleave', restore);
    button.addEventListener('focus', () => {
      focused = index;
      preview(index);
    });
    button.addEventListener('blur', () => {
      focused = null;
      restore();
    });
    button.addEventListener('click', () => select(index));
    row.append(button);
    return row;
  }));
  readout.hidden = !entries.length;
  preview(null);
  return { preview, restore, select };
}

export function renderCategories(totals) {
  const total = totals.reduce((sum, entry) => sum + Math.max(0, entry.total_vnd), 0);
  el('category-chart').hidden = !totals.length;
  el('category-empty').hidden = Boolean(totals.length);
  el('category-credit-note').hidden = !totals.some((entry) => entry.total_vnd < 0);
  let running = 0;
  const slices = [];
  const legend = totals.map(({ name, total_vnd }, index) => {
    const { label, color } = categoryDetails(name, true);
    let amount = money(total_vnd);
    if (total_vnd > 0) {
      const share = total_vnd / total;
      const start = running / total * 100;
      running += total_vnd;
      const end = running / total * 100;
      slices.push({ start, end, color, index });
      amount += ` · ${share < 0.001 ? '<0,1%' : percent.format(share)}`;
    }
    const legendTag = categoryTag(name, true);
    legendTag.style.setProperty('--category-color', color);
    return {
      button: chartButton('category-entry', legendTag, element('strong', amount)),
      label, amount, readoutLabel: categoryTag(name, true),
    };
  });
  const pie = el('category-pie');
  const chart = mountChart(el('category-legend'), el('category-detail'), legend, (active) => {
    const highlight = slices.some((slice) => slice.index === active);
    const stops = slices.map(({ color, start, end, index }) => {
      const fill = highlight && index !== active ? `color-mix(in srgb, ${color} 40%, white)` : color;
      return `${fill} ${start}% ${end}%`;
    });
    pie.style.backgroundImage = stops.length ? `conic-gradient(${stops.join(', ')})` : '';
  });
  const sliceAt = (event) => {
    const bounds = pie.getBoundingClientRect();
    const radius = bounds.width / 2;
    const x = event.clientX - bounds.left - radius;
    const y = event.clientY - bounds.top - radius;
    const distance = Math.hypot(x, y);
    if (distance < radius * 0.58 || distance > radius) return undefined;
    const turn = (Math.atan2(x, -y) / (2 * Math.PI) + 1) % 1 * 100;
    return slices.find(({ start, end }) => turn >= start && turn < end)?.index;
  };
  pie.onpointermove = (event) => {
    const index = sliceAt(event);
    if (index == null) chart.restore();
    else chart.preview(index);
  };
  pie.onpointerleave = chart.restore;
  pie.onclick = (event) => {
    const index = sliceAt(event);
    if (index != null) chart.select(index);
  };
  el('category-chart').classList.toggle('category-credits-only', !slices.length);
  el('category-count').textContent = slices.length;
  pie.hidden = !slices.length;
}

function weekTrack(total, range, zero) {
  const track = element('span', '', 'week-track');
  const bar = element('span', '', total < 0 ? 'credit' : '');
  track.setAttribute('aria-hidden', 'true');
  bar.style.setProperty('--bar-size', `${Math.abs(total) / range * 100}%`);
  track.style.setProperty('--zero', `${zero}%`);
  track.append(bar);
  return track;
}

export function renderTrend(periods, monthly) {
  el('weekly-title').textContent = monthly ? 'Chi tiêu theo tháng' : 'Chi tiêu theo tuần';
  el('weekly-description').textContent = monthly ? 'Tối đa 6 tháng có giao dịch gần nhất (nghìn đồng)' :
    'Các nhóm 7 ngày tính từ đầu tháng (nghìn đồng)';
  el('weekly-spending').setAttribute('aria-label', monthly ? 'Tổng chi theo tháng' : 'Tổng chi theo nhóm ngày');
  const values = periods.map(({ total_vnd }) => total_vnd);
  const debit = Math.max(0, ...values);
  const credit = Math.max(0, ...values.map((value) => -value));
  const range = debit + credit || 1;
  const zero = debit || credit ? debit / range * 100 : 100;
  el('trend-credit-note').hidden = credit === 0;
  const entries = periods.map(({ name, total_vnd }) => {
    const amount = element('strong', total_vnd > 0 && total_vnd < 100 ? '<0,1' : thousands.format(total_vnd / 1000));
    const track = weekTrack(total_vnd, range, zero);
    return {
      button: chartButton('trend-point', amount, track, element('span', name)),
      label: `${monthly ? 'Tháng' : 'Ngày'} ${name}`,
      amount: money(total_vnd),
    };
  });
  mountChart(el('weekly-spending'), el('trend-detail'), entries);
}
