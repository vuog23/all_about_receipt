import { categoryTag } from './category-tags.js';
import { el, element, feedback } from './ui.js?v=workspace-modules';

const button = el('persona-retry');
const status = el('persona-status');
const title = el('persona-title');
const description = el('persona-description');
const shares = el('persona-shares');
const basis = el('persona-basis');
const percent = new Intl.NumberFormat('vi-VN', { style: 'percent', maximumFractionDigits: 1 });

function drawPattern(pattern) {
  shares.replaceChildren(...pattern.map(({ tag, share_tenths }) => {
    const row = element('li', '');
    const ratio = share_tenths / 1000;
    const text = share_tenths ? percent.format(ratio) : '<0,1%';
    const value = element('span', text, 'persona-percent');
    const level = element('meter', '', 'persona-meter');
    level.min = 0;
    level.max = 1;
    level.value = ratio;
    level.setAttribute('aria-hidden', 'true');
    row.append(categoryTag(tag ?? 'Other', true), value, level);
    return row;
  }));
  shares.hidden = basis.hidden = !pattern.length;
  const hasTags = pattern.some(({ tag }) => tag !== null);
  feedback(status, !pattern.length ? 'Kỳ này chưa có khoản chi ròng dương để tạo chân dung.' :
    hasTags ? '' : 'Cần có hóa đơn đã phân loại để tạo chân dung chi tiêu.');
  return hasTags;
}

export function renderPersona(pattern, query, signal, token) {
  title.hidden = description.hidden = true;
  title.textContent = description.textContent = '';
  button.hidden = true;
  button.disabled = false;
  button.onclick = null;
  if (!drawPattern(pattern)) return;

  async function generate() {
    button.disabled = true;
    feedback(status, 'Đang nghĩ biệt danh cho chiếc ví…');
    try {
      const options = { method: 'POST', signal };
      if (token) {
        options.headers = { 'Content-Type': 'application/json' };
        options.body = JSON.stringify({ persona_token: token });
      }
      const response = await fetch(`/api/v1/spending/persona${query}`, options);
      const { data, error } = await response.json();
      if (signal.aborted) return;
      if (!response.ok) throw error;
      button.hidden = true;
      drawPattern(data.pattern);
      if (data.profile) {
        title.textContent = data.profile.title;
        description.textContent = data.profile.description;
        title.hidden = description.hidden = false;
      }
    } catch (error) {
      if (signal.aborted) return;
      const notConfigured = error?.code === 'persona_not_configured';
      const message = notConfigured ? 'Tính năng tạo chân dung AI chưa được thiết lập.' :
        error?.code === 'persona_refreshing' ? 'Chân dung đang được làm mới. Hãy thử lại sau giây lát.' :
        'Chưa tạo được chân dung. Hãy thử lại.';
      feedback(status, message, 'warning');
      button.hidden = notConfigured;
      button.disabled = false;
    }
  }

  button.onclick = generate;
  void generate();
}
