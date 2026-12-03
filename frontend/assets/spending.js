import { el, element, feedback, formatAmount, formatReceiptDate } from './ui.js?v=workspace-modules';
import { renderCategories, renderTrend } from './spending-charts.js?v=spending-overview';
import { categoryTag } from './category-tags.js';
import { renderPersona } from './spending-persona.js?v=daily-portrait';

const monthInput = el('spending-month');
const allButton = el('spending-all');
const currentButton = el('spending-current');
const dashboard = el('spending-data');
const status = el('spending-status');
const retry = el('spending-retry');
const money = (value) => formatAmount(value, 'VND');
const monthInVietnam = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Ho_Chi_Minh', year: 'numeric', month: '2-digit',
});
let request;

function renderRecent(transactions) {
  const entries = transactions.map((transaction) => {
    const entry = document.createElement('li');
    const link = element('a', '', 'transaction-link');
    link.href = `/scan?receipt=${encodeURIComponent(transaction.id)}`;
    const info = element('span', '', 'transaction-info');
    const details = element('small', '');
    const date = formatReceiptDate(transaction.date);
    if (date) details.append(`${date} · `);
    details.append(categoryTag(transaction.tag, true));
    info.append(element('strong', transaction.merchant_name || 'Hóa đơn'), details);
    const value = element('span', '', 'transaction-value');
    value.append(element('strong', formatAmount(transaction.total_amount, transaction.currency)));
    if (transaction.currency !== 'VND' && transaction.total_vnd != null) {
      value.append(element('small', `≈ ${money(transaction.total_vnd)}`));
    } else if (transaction.total_vnd == null) {
      value.append(element('small', transaction.currency ? 'Chưa quy đổi' : 'Chưa xác định loại tiền'));
    }
    link.append(info, value);
    entry.append(link);
    return entry;
  });
  el('recent-transactions').replaceChildren(...entries);
  el('recent-scroll').hidden = !entries.length;
  const count = el('recent-count');
  count.hidden = !entries.length;
  count.textContent = `${entries.length} giao dịch`;
}

function renderSpending(data, monthly) {
  const partial = el('spending-partial');
  const known = data.receipt_count - data.excluded_count;
  const hasAmounts = known > data.pending_conversion_count;
  el('total-spent').textContent = hasAmounts ? money(data.total_vnd) : '—';
  el('receipt-count').textContent = known;
  const warnings = [];
  if (data.excluded_count) warnings.push(`${data.excluded_count} hóa đơn có số tiền chưa xác định.`);
  if (data.pending_conversion_count) warnings.push(`${data.pending_conversion_count} hóa đơn đang thiếu loại tiền hoặc tỷ giá quy đổi.`);
  partial.hidden = !warnings.length;
  partial.textContent = warnings.join(' ');
  el('weekly-spending').hidden = !hasAmounts;
  el('weekly-empty').hidden = hasAmounts;
  renderCategories(data.categories);
  renderTrend(hasAmounts ? (monthly ? data.months : data.weeks) : [], monthly);
  el('recent-empty').hidden = Boolean(data.recent.length);
  renderRecent(data.recent);
}

async function loadSpending() {
  request?.abort();
  retry.hidden = true;
  el('spending-empty').hidden = true;
  const month = monthInput.value;
  allButton.setAttribute('aria-pressed', String(!month));
  currentButton.setAttribute('aria-pressed', String(month === monthInVietnam.format(new Date())));
  if (!monthInput.checkValidity()) {
    dashboard.hidden = true;
    setLoading(false);
    feedback(status, 'Hãy chọn một tháng hợp lệ.', 'error');
    return;
  }
  const controller = new AbortController();
  request = controller;
  setLoading(true);
  feedback(status, 'Đang tải dữ liệu chi tiêu…');
  try {
    const query = month ? `?month=${encodeURIComponent(month)}` : '';
    const response = await fetch(`/api/v1/spending${query}`, { signal: controller.signal });
    if (!response.ok) throw new Error('spending unavailable');
    const { data } = await response.json();
    if (controller.signal.aborted) return;
    if (data.receipt_count) {
      renderSpending(data, !month);
      el('spending-period').textContent = month ? `Tháng ${month.split('-').reverse().join('/')}` : 'Toàn bộ thời gian';
      renderPersona(data.persona, query, controller.signal, data.persona_token);
    }
    el('empty-title').textContent = month ? 'Chưa có hóa đơn trong tháng này' : 'Chưa có hóa đơn';
    el('spending-empty').hidden = Boolean(data.receipt_count);
    dashboard.hidden = !data.receipt_count;
    el('recent-scroll').scrollTop = 0;
    status.textContent = data.receipt_count ? `Đã tải ${data.receipt_count} hóa đơn.` : el('empty-title').textContent;
    status.classList.add('spend-sr-only');
  } catch {
    if (controller.signal.aborted) return;
    dashboard.hidden = true;
    feedback(status, 'Không tải được dữ liệu chi tiêu. Hãy thử lại.', 'error');
    retry.hidden = false;
  } finally {
    if (!controller.signal.aborted) setLoading(false);
  }
}

function setLoading(loading) {
  dashboard.inert = loading;
  dashboard.setAttribute('aria-busy', String(loading));
}

function refresh() {
  status.classList.remove('spend-sr-only');
  void loadSpending();
}

allButton.addEventListener('click', () => {
  monthInput.value = '';
  refresh();
});
currentButton.addEventListener('click', () => {
  monthInput.value = monthInVietnam.format(new Date());
  refresh();
});
monthInput.addEventListener('change', refresh);
retry.addEventListener('click', refresh);
refresh();
