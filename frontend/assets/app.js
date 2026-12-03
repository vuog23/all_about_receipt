import { el, element, feedback, formatAmount, formatReceiptDate } from './ui.js?v=workspace-modules';
import { closeBill, openBill } from './bill-share.js?v=receipt-copy';
import { setupReceiptEditor } from './receipt-editor.js?v=receipt-copy';
import { categoryTag } from './category-tags.js';
import { prepareReceiptUpload, setupReceiptSource } from './receipt-source.js?v=upload-limit';
import { confirmRemoval } from './remove-record.js?v=local-discard';

const api = '/api/v1/receipts';
const scanButton = el('scan-button');
const resultPanel = el('result');
const resultActions = el('result-actions');
const archiveButton = el('archive-receipt');
const shareButton = el('share-receipt');
const actionStatus = el('result-action-status');
const removeButton = el('remove-receipt');
const editButton = el('edit-receipt');
let selected = null;
let scanning = false;
let preview;
let archivedReceipt;
let displayedReceiptId;
let archiving = false;
let historyAttempt = 0;
let detailRequest;

const messages = {
  session_expired: 'Phiên đã hết hạn. Mở Tài khoản để đăng nhập lại.',
  sign_in_required: 'Mở Tài khoản để đăng nhập trước khi chia hóa đơn.',
  unsupported_image: 'Chọn ảnh JPEG, PNG, WebP hoặc AVIF.',
  invalid_image: 'Không thể đọc ảnh này. Hãy chọn một ảnh hợp lệ.',
  empty_image: 'Tệp ảnh trống. Hãy chọn ảnh khác.',
  image_too_large: 'Ảnh vượt quá 20 MB. Hãy chọn ảnh nhỏ hơn.',
  low_resolution: 'Ảnh có độ phân giải thấp. Hãy chụp gần hơn để thấy rõ tên món, giá và tổng tiền.',
  severe_glare: 'Ảnh bị lóa. Hãy đổi góc chụp hoặc tránh ánh sáng trực tiếp.',
  severe_blur: 'Ảnh bị mờ. Hãy giữ máy ổn định và lấy nét vào hóa đơn.',
  cropped_receipt: 'Hãy chụp lại để thấy rõ tên món, giá và tổng tiền.',
  cropped_rows_ignored: 'Ảnh có thể bị cắt ở mép. Hãy kiểm tra các món và tổng tiền.',
  unreadable_text: 'Chữ trên hóa đơn chưa đủ rõ. Hãy chụp lại trong điều kiện đủ sáng.',
  scan_busy: 'Máy quét đang bận. Hãy thử lại sau ít giây.',
  ocr_unavailable: 'Máy quét tạm thời không hoạt động. Hãy thử lại sau.',
  upload_timeout: 'Tải ảnh lên quá lâu. Hãy kiểm tra kết nối rồi thử lại.',
  extraction_unavailable: 'Chưa đủ thông tin hóa đơn. Hãy thử ảnh rõ hơn.',
  invalid_extraction: 'Chưa đủ thông tin hóa đơn. Hãy thử ảnh rõ hơn.',
  invalid_evidence: 'Hãy kiểm tra lại chi tiết hóa đơn.',
  ambiguous_field: 'Một số thông tin chưa rõ. Hãy kiểm tra bản xem trước.',
  ambiguous_currency: 'Loại tiền chưa có bằng chứng rõ ràng trên hóa đơn.',
  truncated_receipt: 'Ảnh có thể thiếu một phần hóa đơn.',
  ocr_image_disagreement: 'Hãy kiểm tra lại chi tiết hóa đơn.',
  missing_total: 'Chưa xác định được tổng tiền phải trả.',
  incomplete_items: 'Có thể còn thiếu món hoặc giá.',
  multiple_receipts: 'Ảnh có thể chứa nhiều hóa đơn.',
  multiple_currencies: 'Hóa đơn hiển thị nhiều loại tiền.',
  unreadable_field: 'Một số thông tin trên ảnh khó đọc.',
  ambiguous_adjustments: 'Hãy kiểm tra thuế, giảm giá và phụ phí trên hóa đơn.',
  item_amount_mismatch: 'Thành tiền của một số món chưa khớp với số lượng và đơn giá.',
  currency_unavailable: 'Chưa xác định được loại tiền từ ảnh hóa đơn.',
  currency_total_unavailable: 'Chưa xác định được tổng tiền theo loại tiền trên ảnh.',
  conversion_unavailable: 'Chưa thể quy đổi tổng tiền sang đồng Việt Nam.',
  storage_unavailable: 'Chưa lưu được hóa đơn vào lịch sử.',
  draft_unavailable: 'Bản xem trước đã hết hạn. Hãy quét lại hóa đơn.',
};

const disableReceiptSource = setupReceiptSource({
  isScanning: () => scanning,
  onSelected: (selection) => {
    cancelReceiptDetail();
    selected = selection;
    scanButton.disabled = false;
    resultPanel.hidden = true;
    clearPreview();
  },
  messages,
});

const setEditableReceipt = setupReceiptEditor(api, (result) => {
  showResult(result);
  if (result.draft_token) {
    feedback(el('result-edit-status'), 'Đã cập nhật bản xem trước. Chọn Lưu hóa đơn để ghi vào lịch sử.', 'success');
    showScanWarnings(result);
  } else {
    feedback(el('result-edit-status'), 'Đã lưu thay đổi.', 'success');
    void loadHistory();
  }
});

function showScanWarnings(result) {
  const warnings = [...new Set(result.warnings.map((warning) => messages[warning]).filter(Boolean))];
  feedback(el('scan-status'), warnings.join(' '), warnings.length ? 'warning' : '');
}

function showResult(result) {
  clearPreview();
  preview = result.draft_token ? result : undefined;
  archivedReceipt = !preview && result.id && result.transaction ? result : undefined;
  resultActions.hidden = !preview && !archivedReceipt;
  archiveButton.hidden = Boolean(archivedReceipt);
  archiveButton.disabled = archiving;
  archiveButton.textContent = 'Lưu hóa đơn';
  displayedReceiptId = result.id;
  updateRemoveButton();
  setEditableReceipt(result);
  const transaction = result.transaction;
  const fields = el('result-fields');
  const items = el('result-items');
  const validation = el('result-validation');
  const lines = el('result-ocr');
  const state = transaction ? (result.id ? 'Đã lưu vào lịch sử' : 'Chưa lưu') : 'Thiếu chi tiết hóa đơn';
  el('result-summary').textContent = state;
  feedback(el('result-edit-status'));
  el('result-note').hidden = !transaction?.notes;
  el('result-note-text').textContent = transaction?.notes ?? '';
  el('result-amounts').hidden = !transaction;
  const converted = el('result-total-vnd');
  converted.hidden = transaction?.total_amount_vnd == null || transaction.currency === 'VND';
  if (!converted.hidden) {
    converted.textContent = `≈ ${formatAmount(transaction.total_amount_vnd, 'VND')}`;
  }
  fields.replaceChildren();
  items.replaceChildren();
  fields.hidden = !transaction;
  items.hidden = !transaction?.items.length;
  if (transaction) {
    el('result-subtotal').textContent = formatAmount(transaction.subtotal_amount, transaction.currency);
    el('result-tax').textContent = formatAmount(transaction.tax_amount, transaction.currency);
    el('result-total').textContent = formatAmount(transaction.total_amount, transaction.currency);
    const values = [
      ['Cửa hàng', transaction.merchant_name],
      ['Thời gian', [formatReceiptDate(transaction.transaction_date), transaction.transaction_time].filter(Boolean).join(' · ')],
      ['Phân loại', categoryTag(result.tag)],
    ];
    for (const [label, value] of values) {
      const field = element('div', '');
      const detail = element('dd', '');
      detail.append(value || 'Chưa xác định');
      field.append(element('dt', label), detail);
      fields.append(field);
    }
    for (const item of transaction.items) {
      const row = element('li', '');
      row.append(element('span', item.name || 'Mục chưa xác định'),
        element('strong', formatAmount(item.price, transaction.currency)));
      items.append(row);
    }
  }
  const check = result.validation;
  validation.hidden = check?.status !== 'mismatch';
  feedback(validation, validation.hidden ? '' : 'Các số tiền chưa khớp. Hãy kiểm tra lại hóa đơn.', 'warning');
  lines.hidden = !result.rows?.length;
  lines.open = !transaction || Boolean(preview);
  el('result-rows').textContent = result.rows?.map((row) => row.text).join('\n') ?? '';
  resultPanel.hidden = false;
  resultPanel.focus({ preventScroll: true });
  resultPanel.scrollIntoView({ block: 'nearest' });
}

function updateRemoveButton() {
  const label = displayedReceiptId ? 'Xóa hóa đơn' : 'Xóa bản xem trước';
  removeButton.setAttribute('aria-label', label);
  removeButton.title = label;
  removeButton.hidden = false;
  removeButton.disabled = archiving;
}

removeButton.addEventListener('click', () => {
  const id = displayedReceiptId;
  if (archiving) return;
  if (!id) {
    confirmRemoval({
      title: 'Xóa bản xem trước?',
      message: 'Chi tiết hóa đơn và các chỉnh sửa chưa lưu sẽ bị xóa.',
      onRemoved: () => {
        clearPreview();
        el('result-rows').textContent = '';
        resultPanel.hidden = true;
        feedback(el('scan-status'), 'Đã xóa bản xem trước.', 'success');
        (scanButton.disabled ? el('file-button') : scanButton).focus();
      },
    });
    return;
  }
  confirmRemoval({
    title: 'Xóa hóa đơn?',
    message: 'Hóa đơn sẽ biến mất khỏi lịch sử và thống kê chi tiêu.',
    url: `${api}/${id}`,
    onRemoved: async () => {
      if (displayedReceiptId === id) {
        displayedReceiptId = undefined;
        clearPreview();
        resultPanel.hidden = true;
      }
      el('history-title').focus();
      await loadHistory('Đã xóa hóa đơn.');
    },
  });
});

function clearPreview() {
  preview = undefined;
  archivedReceipt = undefined;
  resultActions.hidden = true;
  feedback(actionStatus);
  closeBill();
}

archiveButton.addEventListener('click', async () => {
  if (!preview || preview.id || archiving) return;
  const current = preview;
  archiving = true;
  archiveButton.disabled = shareButton.disabled = removeButton.disabled = editButton.disabled = true;
  feedback(actionStatus, 'Đang lưu hóa đơn…');
  try {
    const response = await fetch(`${api}/archive`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ draft_token: current.draft_token }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(messages[payload.error?.code] || messages.storage_unavailable);
    if (preview === current) {
      current.id = payload.data.id;
      displayedReceiptId = current.id;
      updateRemoveButton();
      editButton.hidden = true;
      const rows = payload.data.rows ?? [];
      el('result-ocr').hidden = !rows.length;
      el('result-rows').textContent = rows.map((row) => row.text).join('\n');
      el('result-summary').textContent = 'Đã lưu vào lịch sử';
      archiveButton.textContent = 'Đã lưu hóa đơn';
      feedback(actionStatus);
    }
    void loadHistory();
  } catch (error) {
    if (preview === current) feedback(actionStatus, error.message || messages.storage_unavailable, 'error');
  } finally {
    archiving = false;
    archiveButton.disabled = Boolean(preview?.id);
    shareButton.disabled = removeButton.disabled = editButton.disabled = false;
  }
});

shareButton.addEventListener('click', () => {
  const current = preview ?? archivedReceipt;
  if (!current || archiving) return;
  resultActions.hidden = true;
  feedback(actionStatus);
  openBill(current, () => {
    if ((preview ?? archivedReceipt) !== current) return;
    resultActions.hidden = false;
    shareButton.focus();
  });
});

function cancelReceiptDetail() {
  if (!detailRequest) return;
  detailRequest.abort();
  detailRequest = undefined;
  feedback(el('history-status'));
}

async function openReceipt(receiptId) {
  if (scanning) return;
  cancelReceiptDetail();
  const controller = new AbortController();
  detailRequest = controller;
  const status = el('history-status');
  feedback(status, 'Đang tải hóa đơn…');
  try {
    const response = await fetch(`${api}/${receiptId}`, { signal: controller.signal });
    if (!response.ok) throw new Error('receipt detail');
    const { data } = await response.json();
    if (controller.signal.aborted) return;
    feedback(status);
    showResult(data);
  } catch {
    if (!controller.signal.aborted) {
      feedback(status, 'Không tải được hóa đơn. Hãy chọn hóa đơn để thử lại.', 'error');
    }
  } finally {
    if (detailRequest === controller) detailRequest = undefined;
  }
}

async function loadHistory(successMessage = '') {
  cancelReceiptDetail();
  const attempt = ++historyAttempt;
  const status = el('history-status');
  const list = el('history-list');
  const empty = el('history-empty');
  el('history-retry').hidden = true;
  feedback(status, 'Đang tải lịch sử…');
  try {
    const response = await fetch(api);
    if (!response.ok) throw new Error('history');
    const { data } = await response.json();
    if (attempt !== historyAttempt) return;
    list.replaceChildren();
    for (const receipt of data) {
      const transaction = receipt.transaction;
      const row = element('li', '');
      const button = element('button', '', 'receipt-link');
      button.type = 'button';
      button.append(element('span', transaction.merchant_name || 'Hóa đơn'),
        element('strong', formatAmount(transaction.total_amount, transaction.currency)));
      button.addEventListener('click', () => openReceipt(receipt.id));
      row.append(button);
      list.append(row);
    }
    empty.hidden = data.length > 0;
    list.hidden = data.length === 0;
    feedback(status, successMessage, successMessage ? 'success' : '');
  } catch {
    if (attempt !== historyAttempt) return;
    empty.hidden = true;
    feedback(status, 'Không tải được lịch sử hóa đơn.', 'error');
    el('history-retry').hidden = false;
  }
}
el('history-retry').addEventListener('click', () => loadHistory());

scanButton.addEventListener('click', async () => {
  if (scanning || !selected) return;
  cancelReceiptDetail();
  const status = el('scan-status');
  scanning = true;
  disableReceiptSource(true);
  scanButton.disabled = true;
  scanButton.textContent = 'Đang quét…';
  feedback(status, 'Đang quét hóa đơn…');
  resultPanel.hidden = true;
  clearPreview();
  try {
    let upload;
    try {
      upload = await prepareReceiptUpload(selected);
    } catch {
      feedback(status, messages.invalid_image, 'error');
      return;
    }
    if (!upload) {
      feedback(status, 'Ảnh vẫn quá lớn để tải lên. Hãy chọn ảnh nhỏ hơn.', 'error');
      return;
    }
    const response = await fetch(`${api}?mode=preview`, {
      method: 'POST',
      headers: { 'Content-Type': upload.mime },
      body: upload.file,
    });
    if (response.status === 413) {
      feedback(status, 'Ảnh vượt quá giới hạn tải lên. Hãy chọn ảnh nhỏ hơn.', 'error');
      return;
    }
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      feedback(status, messages[payload.error?.code] || 'Không quét được hóa đơn. Hãy thử lại.', 'error');
      return;
    }
    if (!payload.data) throw new Error('Missing receipt result');
    const result = payload.data;
    showScanWarnings(result);
    showResult(result);
  } catch {
    feedback(status, 'Không thể kết nối. Hãy thử lại.', 'error');
  } finally {
    scanning = false;
    disableReceiptSource(false);
    scanButton.disabled = !selected;
    scanButton.textContent = 'Quét hóa đơn';
  }
});

const initialReceipt = new URLSearchParams(location.search).get('receipt');
void loadHistory().then(() => {
  if (/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(initialReceipt ?? '')) {
    return openReceipt(initialReceipt);
  }
});
