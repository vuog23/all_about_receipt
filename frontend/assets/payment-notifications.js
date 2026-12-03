import { el, element, feedback, formatAmount } from './ui.js?v=workspace-modules';

const storageKey = 'receipt-seen-payment-requests';
const trigger = el('payment-notifications');
const badge = el('payment-notification-count');
const list = el('notification-list');
const all = el('notification-all');
const unread = el('notification-unread');
const refresh = el('notification-refresh');
const state = el('notification-state');
const status = el('notification-status');
const dateFormat = new Intl.DateTimeFormat('vi-VN', { dateStyle: 'short', timeStyle: 'short' });

let seenIds = new Set(readSeen());
let recentPayments;
let notice = '';
let unreadOnly = false;
let polling = false;
let revision = 0;

function readSeen() {
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) ?? '[]');
    return Array.isArray(stored) ? stored.slice(-200) : [];
  } catch {
    return [];
  }
}

function paymentEntry(payment) {
  const row = element('li', '');
  const link = element('a', '', 'notification-entry');
  link.href = `/account?request=${encodeURIComponent(payment.id)}`;
  const initial = element('span', Array.from(payment.sender_name.trim())[0]?.toLocaleUpperCase('vi-VN') ?? '₫', 'notification-avatar');
  initial.setAttribute('aria-hidden', 'true');
  const details = element('div', '', 'notification-details');
  details.append(element('strong', payment.sender_name));
  if (payment.note) details.append(element('span', payment.note, 'notification-note'));
  const date = element('time', dateFormat.format(new Date(payment.created_at)));
  date.dateTime = payment.created_at;
  details.append(date);
  const value = element('div', '', 'notification-value');
  value.append(element('strong', formatAmount(payment.amount_vnd, 'VND')));
  if (!seenIds.has(payment.id)) {
    link.dataset.unread = '';
    value.append(element('span', 'Chưa đọc', 'notification-unread'));
  }
  link.append(initial, details, value);
  row.append(link);
  return row;
}

function renderNotifications() {
  const payments = recentPayments ?? [];
  const unseen = payments.filter((payment) => !seenIds.has(payment.id));
  const count = unseen.length;
  badge.hidden = count === 0;
  badge.textContent = String(count);
  trigger.setAttribute('aria-label', count ? `Thông báo, ${count} yêu cầu chuyển tiền mới` : 'Thông báo');
  if (!list) return;

  all.setAttribute('aria-pressed', String(!unreadOnly));
  unread.setAttribute('aria-pressed', String(unreadOnly));
  const visible = unreadOnly ? unseen : payments;
  const activeLink = list.contains(document.activeElement) ? document.activeElement.href : undefined;
  const entries = visible.map(paymentEntry);
  list.replaceChildren(...entries);
  if (activeLink) {
    const replacement = entries.find((entry) => entry.firstElementChild.href === activeLink);
    (replacement?.firstElementChild ?? (unreadOnly ? unread : all)).focus({ preventScroll: true });
  }
  const empty = recentPayments === undefined ? 'Đang tải thông báo…' :
    unreadOnly ? 'Bạn đã xem hết thông báo mới.' : 'Bạn chưa nhận được yêu cầu chuyển tiền nào.';
  state.hidden = !notice && visible.length > 0;
  feedback(status, notice || (visible.length ? '' : empty), notice ? 'error' : '');
}

export function updatePaymentNotifications(payments) {
  revision++;
  recentPayments = payments;
  notice = '';
  renderNotifications();
}

export function markPaymentNotificationRead(id) {
  if (seenIds.has(id)) return;
  const remembered = [...new Set([...seenIds, ...readSeen(), id])].slice(-200);
  seenIds = new Set(remembered);
  try {
    localStorage.setItem(storageKey, JSON.stringify(remembered));
  } catch {
    // The current page still tracks the notification when storage is unavailable.
  }
  renderNotifications();
}

async function refreshNotifications() {
  if (polling) return;
  const startedAt = revision;
  polling = true;
  refresh?.setAttribute('aria-disabled', 'true');
  try {
    const response = await fetch('/api/v1/payment-requests');
    if (response.ok) {
      const { data } = await response.json();
      if (startedAt === revision) updatePaymentNotifications(data);
    } else if (startedAt === revision) {
      if (response.status === 401) {
        if (location.pathname !== '/account') location.replace('/account');
        return;
      }
      notice = 'Chưa tải được thông báo. Hãy thử lại.';
      renderNotifications();
    }
  } catch {
    if (startedAt === revision) {
      notice = 'Chưa tải được thông báo. Hãy thử lại.';
      renderNotifications();
    }
  } finally {
    polling = false;
    refresh?.removeAttribute('aria-disabled');
  }
}

all?.addEventListener('click', () => {
  unreadOnly = false;
  renderNotifications();
});
unread?.addEventListener('click', () => {
  unreadOnly = true;
  renderNotifications();
});
refresh?.addEventListener('click', refreshNotifications);

function refreshWhenVisible() {
  if (!document.hidden) void refreshNotifications();
}

window.addEventListener('storage', (event) => {
  if (event.key === storageKey || event.key === null) {
    seenIds = new Set(readSeen());
    renderNotifications();
  }
});
window.addEventListener('focus', refreshWhenVisible);
document.addEventListener('visibilitychange', refreshWhenVisible);
window.setInterval(refreshWhenVisible, 30_000);
if (location.pathname !== '/account') void refreshNotifications();
