const numberFormat = new Intl.NumberFormat('vi-VN');

export function formatAmount(amount, currency) {
  if (amount == null) return 'Chưa xác định';
  if (!/^[A-Z]{3}$/.test(currency ?? '')) return numberFormat.format(amount);
  return new Intl.NumberFormat('vi-VN', { style: 'currency', currency }).format(amount);
}

export function element(tag, value, className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  node.className = className;
  return node;
}

export function feedback(element, message = '', tone = '') {
  element.textContent = message;
  element.dataset.tone = tone;
}

export const el = (id) => document.getElementById(id);

export function formatReceiptDate(date) {
  return date?.split('-').reverse().join('/');
}
