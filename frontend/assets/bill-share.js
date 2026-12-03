import { el, element, feedback, formatAmount } from './ui.js?v=workspace-modules';
import { confirmRemoval } from './remove-record.js?v=local-discard';

const panel = el('bill-panel');
const form = el('bill-form');
const fields = el('bill-fields');
const description = el('bill-description');
const prompt = el('bill-prompt');
const status = el('bill-status');
const review = el('bill-review');
const sendButton = el('bill-send');
const saveButton = el('bill-save');
const backButton = el('bill-back');
const membersStatus = el('bill-members-status');
const retry = el('bill-retry-members');
const accountLink = el('bill-account');
const recordDialog = el('bill-record-dialog');
const recordStatus = el('bill-record-status');
const recordRemove = el('bill-record-remove');
const historyStatus = el('bill-history-status');
const historyList = el('bill-history-list');
const historyRetry = el('bill-history-retry');
const historyAccount = el('bill-history-account');
const recordsPath = '/bill-shares/records';
let historyAttempt = 0;
let recordAttempt = 0;
let openRecordId;
let draft;

const errors = {
  sign_in_required: 'Đăng nhập để chọn bạn bè và chia hóa đơn.',
  session_expired: 'Phiên đã hết hạn. Hãy đăng nhập lại.',
  auth_unavailable: 'Tính năng tài khoản chưa được cấu hình.',
  draft_unavailable: 'Bản xem trước đã hết hạn. Hãy quét lại hóa đơn.',
  bill_member_unavailable: 'Danh sách bạn bè đã thay đổi. Hãy quay lại và chọn lại.',
  bill_delivery_unavailable: 'Kiểm tra thông tin ngân hàng trong Tài khoản và danh sách bạn bè rồi thử lại.',
  bill_already_sent: 'Yêu cầu cho hóa đơn này đã được gửi.',
  storage_unavailable: 'Chưa thể truy cập dữ liệu tài khoản. Hãy thử lại.',
};

async function request(path, body) {
  const response = await fetch('/api/v1' + path, body ? {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  } : undefined);
  if (response.status === 204) return;
  const payload = await response.json();
  if (!response.ok) {
    const code = payload.error?.code;
    const error = new Error(errors[code] || payload.error?.message || 'Không thể hoàn tất. Hãy thử lại.');
    error.code = code;
    throw error;
  }
  return payload.data;
}

function invalidateReview() {
  draft.approval = undefined;
  draft.savedRecordId = undefined;
  review.hidden = true;
  feedback(status);
}

function memberChoice(person, label) {
  const checkbox = document.createElement('input');
  checkbox.type = 'checkbox';
  checkbox.value = person.user_id;
  const wrapper = element('label', '');
  wrapper.append(checkbox, document.createTextNode(label));
  return wrapper;
}

async function loadPeople() {
  const current = draft;
  retry.hidden = true;
  accountLink.hidden = true;
  feedback(membersStatus, 'Đang tải bạn bè…');
  try {
    const [friends, account] = await Promise.all([request('/friends'), request('/account')]);
    if (current !== draft) return;
    const accepted = friends.filter((friend) => friend.status === 'friend');
    const own = account.profile;
    if (!accepted.length) {
      feedback(membersStatus, 'Hãy kết bạn trong Tài khoản trước khi chia hóa đơn.');
      accountLink.hidden = false;
      return;
    }
    current.ownId = own?.user_id;
    const choices = accepted.map((friend, index) => {
      const count = accepted.filter((other) => other.display_name.toLowerCase() === friend.display_name.toLowerCase());
      return memberChoice(friend, count.length > 1 ? `${friend.display_name} (${index + 1})` : friend.display_name);
    });
    if (own) choices.unshift(memberChoice(own, 'Tôi (người trả)'));
    el('bill-members').replaceChildren(...choices);
    feedback(membersStatus);
  } catch (error) {
    if (current !== draft) return;
    feedback(membersStatus, error.message, 'error');
    const signedOut = ['sign_in_required', 'session_expired', 'auth_unavailable'].includes(error.code);
    accountLink.hidden = !signedOut;
    retry.hidden = signedOut;
  }
}

function selectedMembers() {
  return Array.from(el('bill-members').querySelectorAll('input:checked'), (box) => box.value);
}

el('bill-members').addEventListener('change', (event) => {
  invalidateReview();
  if (selectedMembers().length > 12) {
    event.target.checked = false;
    feedback(membersStatus, 'Chọn tối đa 12 người.', 'error');
  } else {
    feedback(membersStatus);
  }
  description.hidden = !selectedMembers().some((member) => member !== draft.ownId);
});
prompt.addEventListener('input', invalidateReview);
retry.addEventListener('click', loadPeople);

function renderShares(list, adjustment, result) {
  const rows = result.shares.map((share) => {
    const row = element('li', '');
    const details = element('div', '', 'bill-share-details');
    details.append(
      element('b', share.name),
      element('small', share.items.join(' · ')),
      element('small', share.receives_request ? `Nội dung chuyển khoản — ${share.note}` : 'Không gửi yêu cầu'),
    );
    row.append(details, element('strong', formatAmount(share.amount_vnd, 'VND')));
    return row;
  });
  list.replaceChildren(...rows);
  adjustment.hidden = result.adjustment_vnd === 0;
  adjustment.textContent = 'Các phần tiền đã bao gồm chênh lệch so với tổng giá các món.';
}

function showReview(result) {
  renderShares(el('bill-shares'), el('bill-adjustment'), result);
  review.hidden = false;
  sendButton.hidden = false;
  saveButton.hidden = false;
  saveButton.disabled = false;
  saveButton.textContent = 'Lưu bản chia';
  el('bill-review-title').focus();
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!draft || fields.disabled || description.hidden || !prompt.value.trim()) return;
  const current = draft;
  const members = selectedMembers();
  invalidateReview();
  fields.disabled = true;
  feedback(status, 'Đang chuẩn bị bản chia…');
  try {
    const result = await request('/bill-shares/assign', {
      ...current.source,
      members,
      prompt: prompt.value.trim(),
    });
    if (current !== draft) return;
    current.approval = result.approval_token;
    feedback(status);
    showReview(result);
  } catch (error) {
    if (current !== draft) return;
    feedback(status, error.message, 'error');
    fields.disabled = false;
    if (error.code === 'bill_prompt_mismatch') prompt.focus();
  } finally {
    if (current === draft) fields.disabled = false;
  }
});

saveButton.addEventListener('click', async () => {
  if (!draft?.approval || saveButton.disabled) return;
  const current = draft;
  fields.disabled = backButton.disabled = saveButton.disabled = sendButton.disabled = true;
  feedback(status, 'Đang lưu bản chia…');
  try {
    const record = await request(recordsPath, { draft_token: current.approval });
    void loadBillHistory();
    if (current !== draft) return;
    current.savedRecordId = record.id;
    saveButton.textContent = 'Đã lưu bản chia';
    feedback(status, 'Đã lưu vào lịch sử bản chia.', 'success');
  } catch (error) {
    if (current === draft) feedback(status, error.message, 'error');
  } finally {
    if (current === draft) {
      fields.disabled = backButton.disabled = sendButton.disabled = Boolean(current.sent);
      saveButton.disabled = Boolean(current.savedRecordId);
    }
  }
});

sendButton.addEventListener('click', async () => {
  if (!draft?.approval || draft.sent || sendButton.disabled) return;
  const current = draft;
  fields.disabled = true;
  backButton.disabled = true;
  sendButton.disabled = saveButton.disabled = true;
  feedback(status, 'Đang gửi yêu cầu chuyển tiền…');
  try {
    await request('/bill-shares/send', { draft_token: current.approval });
    void loadBillHistory();
    if (current !== draft) return;
    current.sent = true;
    form.hidden = true;
    backButton.hidden = true;
    sendButton.hidden = true;
    saveButton.hidden = true;
    feedback(status, 'Đã gửi mã QR và lưu bản chia.', 'success');
    status.focus();
  } catch (error) {
    if (current !== draft) return;
    fields.disabled = false;
    backButton.disabled = false;
    feedback(status, error.message, 'error');
  } finally {
    if (current === draft) {
      sendButton.disabled = Boolean(current.sent);
      saveButton.disabled = Boolean(current.savedRecordId);
    }
  }
});

backButton.addEventListener('click', () => {
  const onBack = draft?.onBack;
  closeBill();
  onBack?.();
});

export function closeBill() {
  draft = undefined;
  panel.hidden = true;
}

export function openBill(receipt, onBack) {
  const archived = !receipt.draft_token && Boolean(receipt.id);
  const source = archived ? { receipt_id: receipt.id } : { draft_token: receipt.draft_token };
  draft = { source, onBack };
  panel.hidden = false;
  form.hidden = false;
  fields.disabled = false;
  sendButton.disabled = false;
  backButton.disabled = false;
  backButton.hidden = false;
  description.hidden = true;
  prompt.value = '';
  el('bill-members').replaceChildren();
  invalidateReview();
  el('bill-title').focus();
  const items = receipt.transaction?.items;
  const prices = receipt.bill_item_amounts_vnd;
  const incomplete = !items?.length || items.some((item) => !item.name);
  const missingAmounts = archived
    ? !receipt.transaction?.currency || !(receipt.transaction.total_amount > 0)
      || items?.some((item) => item.price == null || item.price < 0)
    : items?.length !== prices?.length || prices?.some((price) => price == null)
      || !receipt.transaction?.total_amount_vnd;
  if (incomplete || missingAmounts) {
    form.hidden = true;
    feedback(status, archived
      ? 'Hãy bổ sung tên mục, giá, tổng tiền và loại tiền trong hóa đơn trước khi chia.'
      : 'Hãy quét lại hóa đơn có đủ tên mục, giá và tổng tiền bằng VND hoặc có thể quy đổi.', 'error');
    return;
  }
  void loadPeople();
}

async function openBillRecord(id) {
  const attempt = ++recordAttempt;
  openRecordId = undefined;
  el('bill-record-details').hidden = true;
  recordRemove.hidden = true;
  feedback(recordStatus, 'Đang tải bản chia…');
  recordDialog.showModal();
  try {
    const record = await request(`${recordsPath}/${id}`);
    if (attempt !== recordAttempt || !recordDialog.open) return;
    openRecordId = record.id;
    el('bill-record-merchant').textContent = record.merchant_name || 'Hóa đơn';
    el('bill-record-total').textContent = formatAmount(record.total_vnd, 'VND');
    renderShares(el('bill-record-shares'), el('bill-record-adjustment'), record);
    el('bill-record-details').hidden = false;
    recordRemove.hidden = false;
    feedback(recordStatus);
  } catch (error) {
    if (attempt === recordAttempt && recordDialog.open) feedback(recordStatus, error.message, 'error');
  }
}

async function loadBillHistory(successMessage = '') {
  const attempt = ++historyAttempt;
  historyRetry.hidden = historyAccount.hidden = true;
  feedback(historyStatus, 'Đang tải bản chia…');
  try {
    const records = await request(recordsPath);
    if (attempt !== historyAttempt) return;
    historyList.replaceChildren(...records.map((record) => {
      const row = element('li', '');
      const button = element('button', '', 'receipt-link');
      button.type = 'button';
      const label = element('span', record.merchant_name || 'Hóa đơn');
      label.append(element('small', new Date(record.created_at).toLocaleDateString('vi-VN')));
      button.append(
        label,
        element('strong', formatAmount(record.total_vnd, 'VND')),
      );
      button.addEventListener('click', () => openBillRecord(record.id));
      row.append(button);
      return row;
    }));
    feedback(historyStatus, successMessage || (records.length ? '' : 'Chưa có bản chia đã lưu.'),
      successMessage ? 'success' : '');
  } catch (error) {
    if (attempt !== historyAttempt) return;
    historyList.replaceChildren();
    const signedOut = ['sign_in_required', 'session_expired'].includes(error.code);
    const disabled = error.code === 'auth_unavailable';
    historyAccount.hidden = !signedOut;
    historyRetry.hidden = signedOut || disabled;
    feedback(historyStatus, signedOut ? 'Đăng nhập để xem bản chia đã lưu.' : error.message, signedOut ? '' : 'error');
  }
}

el('bill-record-close').addEventListener('click', () => recordDialog.close());
historyRetry.addEventListener('click', () => loadBillHistory());
recordRemove.addEventListener('click', () => {
  const id = openRecordId;
  if (!id) return;
  confirmRemoval({
    title: 'Xóa bản chia?',
    message: 'Bản chia sẽ biến mất khỏi lịch sử. Yêu cầu chuyển tiền đã gửi vẫn còn hiệu lực.',
    url: `/api/v1${recordsPath}/${id}`,
    onRemoved: () => {
      recordDialog.close();
      if (draft?.savedRecordId === id) {
        draft.savedRecordId = undefined;
        saveButton.disabled = false;
        saveButton.textContent = 'Lưu bản chia';
      }
      el('bill-history-title').focus();
      void loadBillHistory('Đã xóa bản chia.');
    },
  });
});
void loadBillHistory();
