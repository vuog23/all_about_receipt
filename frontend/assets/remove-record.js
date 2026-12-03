import { el, feedback } from './ui.js?v=workspace-modules';

const dialog = el('remove-record-dialog');
const cancel = el('remove-record-cancel');
const submit = el('remove-record-submit');
const status = el('remove-record-status');
let removal;

export function confirmRemoval({ title, message, url, onRemoved }) {
  removal = { url, onRemoved };
  el('remove-record-title').textContent = title;
  el('remove-record-message').textContent = message;
  feedback(status);
  dialog.showModal();
}

cancel.addEventListener('click', () => dialog.close());
dialog.addEventListener('cancel', (event) => {
  if (submit.disabled) event.preventDefault();
});
el('remove-record-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  const { url, onRemoved } = removal;
  if (!url) {
    dialog.close();
    onRemoved();
    return;
  }
  submit.disabled = cancel.disabled = true;
  feedback(status, 'Đang xóa…');
  try {
    const response = await fetch(url, { method: 'DELETE' });
    if (!response.ok && response.status !== 404) throw new Error('delete');
    dialog.close();
    onRemoved();
  } catch {
    feedback(status, 'Chưa xóa được. Hãy thử lại.', 'error');
  } finally {
    submit.disabled = cancel.disabled = false;
  }
});
