import { el, element, feedback } from './ui.js?v=workspace-modules';
import { categoryDetails } from './category-tags.js';

export function setupReceiptEditor(api, onSaved) {
  const editor = el('receipt-editor');
  const editForm = el('receipt-edit-form');
  const editItems = el('receipt-edit-items');
  const editButton = el('edit-receipt');
  const submitButton = el('receipt-edit-submit');
  let displayedReceipt;
  let editingReceipt;
  let savingEdit = false;
  let editableCategories;

  function addEditItem(item = {}) {
    const row = element('div', '', 'editor-item');
    const name = document.createElement('input');
    name.name = 'item_name';
    name.maxLength = 240;
    name.value = item.name ?? '';
    const price = document.createElement('input');
    price.name = 'item_price';
    price.type = 'number';
    price.step = 'any';
    price.value = item.price ?? '';
    const nameLabel = element('label', 'Tên mục');
    nameLabel.append(name);
    const priceLabel = element('label', 'Số tiền');
    priceLabel.append(price);
    const remove = element('button', 'Xóa', 'button button-secondary');
    remove.type = 'button';
    remove.setAttribute('aria-label', 'Xóa mục');
    remove.addEventListener('click', () => {
      const next = row.nextElementSibling?.querySelector('input') ?? el('receipt-add-item');
      row.remove();
      next.focus();
    });
    row.append(nameLabel, priceLabel, remove);
    editItems.append(row);
    return name;
  }

  function populateEditCategories(selectedTag, categories) {
    const select = editForm.elements.namedItem('tag');
    const options = [...new Set([...categories, selectedTag].filter(Boolean))];
    select.replaceChildren(...['', ...options].map((tag) => {
      const { label, icon } = categoryDetails(tag || null);
      const option = new Option(`${icon} ${label}`, tag);
      option.setAttribute('aria-label', label);
      return option;
    }));
    select.value = selectedTag ?? '';
  }

  editButton.addEventListener('click', async () => {
    editingReceipt = displayedReceipt;
    const transaction = displayedReceipt.transaction;
    for (const control of editForm.querySelectorAll('.editor-grid input, textarea')) {
      control.value = transaction[control.name] ?? '';
    }
    populateEditCategories(displayedReceipt.tag, editableCategories ?? []);
    editItems.replaceChildren();
    transaction.items.forEach(addEditItem);
    submitButton.textContent = displayedReceipt.id ? 'Lưu thay đổi' : 'Áp dụng thay đổi';
    feedback(el('receipt-edit-feedback'));
    editor.showModal();
    if (!editableCategories) {
      try {
        const response = await fetch('/api/v1/receipt-categories');
        if (!response.ok) return;
        const { data } = await response.json();
        editableCategories = data;
        populateEditCategories(editForm.elements.namedItem('tag').value, data);
      } catch {
        // The current category remains available while editing the other fields.
      }
    }
  });

  el('receipt-add-item').addEventListener('click', () => {
    if (editItems.childElementCount < 300) addEditItem().focus();
  });
  el('receipt-edit-cancel').addEventListener('click', () => editor.close());
  editor.addEventListener('cancel', (event) => {
    if (savingEdit) event.preventDefault();
  });

  editForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (savingEdit) return;
    const text = (name) => editForm.elements.namedItem(name).value.trim() || null;
    const number = (input) => input.value === '' ? null : input.valueAsNumber;
    const amount = (name) => number(editForm.elements.namedItem(name));
    const payload = {
      merchant_name: text('merchant_name'),
      transaction_date: text('transaction_date'),
      transaction_time: text('transaction_time'),
      currency: text('currency')?.toUpperCase() ?? null,
      tag: text('tag'),
      subtotal_amount: amount('subtotal_amount'),
      tax_amount: amount('tax_amount'),
      total_amount: amount('total_amount'),
      notes: text('notes'),
      edit_revision: editingReceipt.edit_revision ?? null,
      items: Array.from(editItems.children, (row) => ({
        name: row.querySelector('[name="item_name"]').value.trim() || null,
        price: number(row.querySelector('[name="item_price"]')),
      })).filter((item) => item.name !== null || item.price !== null),
    };
    const status = el('receipt-edit-feedback');
    const fields = el('receipt-edit-fields');
    const isPreview = !editingReceipt.id;
    savingEdit = fields.disabled = true;
    feedback(status, isPreview ? 'Đang cập nhật…' : 'Đang lưu…');
    try {
      const response = await fetch(isPreview ? `${api}/preview/edit` : `${api}/${editingReceipt.id}`, {
        method: isPreview ? 'POST' : 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(isPreview ? { draft_token: editingReceipt.draft_token, edit: payload } : payload),
      });
      if (!response.ok) {
        const errors = {
          404: 'Không tìm thấy hóa đơn đã lưu.',
          409: isPreview ? 'Bản xem trước đã hết hạn. Hãy quét lại hóa đơn.' :
            'Hóa đơn vừa thay đổi. Hãy mở lại hóa đơn trước khi lưu.',
          422: 'Kiểm tra các trường đã nhập và mã tiền tệ.',
        };
        feedback(status, errors[response.status] ?? 'Chưa lưu được thay đổi. Hãy thử lại.', 'error');
        return;
      }
      const { data } = await response.json();
      editor.close();
      onSaved(data);
    } catch {
      feedback(status, 'Chưa lưu được thay đổi. Hãy thử lại.', 'error');
    } finally {
      savingEdit = fields.disabled = false;
    }
  });

  return (receipt) => {
    displayedReceipt = receipt;
    editButton.hidden = !(receipt.id || receipt.draft_token) || !receipt.transaction;
  };
}
