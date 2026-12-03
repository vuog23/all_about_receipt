import { el, element, feedback, formatAmount } from './ui.js?v=workspace-modules';
import { signOut } from './session.js?v=required-auth';
import { markPaymentNotificationRead, updatePaymentNotifications } from './payment-notifications.js?v=required-auth';

const api = '/api/v1';
const authForm = el('auth-form');
const passwordToggle = el('password-toggle');
const profileForm = el('profile-form');
const qrDialog = el('friend-qr-dialog');
const sendPaymentDialog = el('send-payment-dialog');
const sendPaymentForm = el('send-payment-form');
const sendPaymentFields = sendPaymentForm.querySelector('fieldset');
let paymentRecipient;
let paymentAttempt;
let signingUp = false;
let profile;
let searched = [];
let connections = [];
let inboxAttempt = 0;

const messages = {
  invalid_origin: 'Mở lại trang Tài khoản từ thanh điều hướng rồi thử lại.',
  auth_unavailable: 'Đăng nhập tạm thời không khả dụng.',
  auth_rejected: 'Không thể tạo tài khoản. Kiểm tra email và mật khẩu.',
  auth_rate_limited: 'Bạn đã thử nhiều lần. Vui lòng thử lại sau vài phút.',
  invalid_credentials: 'Kiểm tra email, mật khẩu và xác nhận email.',
  email_unconfirmed: 'Xác nhận email trước khi đăng nhập.',
  weak_password: 'Dùng mật khẩu có ít nhất 12 ký tự.',
  password_too_long: 'Dùng mật khẩu ngắn hơn. Một số ký tự có dấu chiếm nhiều hơn một byte.',
  session_expired: 'Phiên đã hết hạn. Vui lòng đăng nhập lại.',
  invalid_request: 'Kiểm tra thông tin đã nhập rồi thử lại.',
  social_rate_limited: 'Bạn đã thực hiện nhiều thao tác. Hãy thử lại sau một phút.',
  friend_unavailable: 'Tài khoản không khả dụng hoặc lời mời đã tồn tại.',
  friend_request_missing: 'Lời mời không còn khả dụng.',
  payment_request_unavailable: 'Cần có thông tin ngân hàng của bạn và kết nối bạn bè còn hiệu lực.',
  payment_request_conflict: 'Yêu cầu này đã được gửi với thông tin khác. Hãy mở lại biểu mẫu.',
  storage_unavailable: 'Không thể truy cập dữ liệu lúc này. Hãy thử lại.',
};

async function request(path, method = 'GET', body) {
  const response = await fetch(api + path, {
    method,
    ...(body === undefined ? {} : {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  });
  if (response.status === 204) return null;
  const result = await response.json();
  if (!response.ok) {
    const code = result.error?.code;
    if (code === 'session_expired' && profile) location.replace('/account');
    throw new Error(messages[code] || 'Không thể hoàn tất thao tác. Hãy thử lại.', { cause: code });
  }
  return result.data;
}

function formValues(form) {
  return Object.fromEntries(new FormData(form));
}

function showPassword(visible) {
  authForm.elements.password.type = visible ? 'text' : 'password';
  const label = visible ? 'Ẩn mật khẩu' : 'Hiện mật khẩu';
  passwordToggle.setAttribute('aria-label', label);
  passwordToggle.title = label;
  passwordToggle.querySelector('use').setAttribute('href', `/assets/workspace-icons.svg?v=account-hub#${visible ? 'eye-off' : 'eye'}`);
}

passwordToggle.addEventListener('click', () => showPassword(authForm.elements.password.type === 'password'));

function updateAuthForm() {
  el('auth-title').textContent = el('auth-submit').textContent = signingUp ? 'Tạo tài khoản' : 'Đăng nhập';
  el('toggle-auth').textContent = signingUp ? 'Đã có tài khoản? Đăng nhập' : 'Tạo tài khoản';
  authForm.elements.password.autocomplete = signingUp ? 'new-password' : 'current-password';
  authForm.elements.password.minLength = signingUp ? 12 : 1;
  el('password-hint').hidden = !signingUp;
  if (signingUp) authForm.elements.password.setAttribute('aria-describedby', 'password-hint');
  else authForm.elements.password.removeAttribute('aria-describedby');
  showPassword(false);
  feedback(el('auth-status'));
}

el('toggle-auth').addEventListener('click', () => {
  signingUp = !signingUp;
  updateAuthForm();
});

authForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = formValues(authForm);
  const fields = authForm.querySelector('fieldset');
  const status = el('auth-status');
  fields.disabled = el('toggle-auth').disabled = el('google-login').disabled = true;
  feedback(status, 'Đang xử lý…');
  try {
    const result = await request(signingUp ? '/auth/signup' : '/auth/login', 'POST', values);
    authForm.reset();
    if (result.signed_in) return location.replace('/');
    signingUp = false;
    updateAuthForm();
    feedback(status, 'Kiểm tra hộp thư để xác nhận email, sau đó đăng nhập.', 'success');
  } catch (failure) {
    feedback(status, failure.message, 'error');
  } finally {
    fields.disabled = el('toggle-auth').disabled = el('google-login').disabled = false;
  }
});

el('google-login').addEventListener('click', async () => {
  const fields = authForm.querySelector('fieldset');
  fields.disabled = el('toggle-auth').disabled = el('google-login').disabled = true;
  feedback(el('auth-status'), 'Đang mở trang đăng nhập Google…');
  try {
    location.assign(await request('/auth/google', 'POST'));
  } catch (failure) {
    feedback(el('auth-status'), failure.message, 'error');
    fields.disabled = el('toggle-auth').disabled = el('google-login').disabled = false;
  }
});

el('logout').addEventListener('click', async () => {
  el('logout').disabled = true;
  try {
    await signOut();
  } catch {
    feedback(el('logout-status'), 'Chưa thể đăng xuất. Hãy thử lại.', 'error');
    el('logout').disabled = false;
  }
});

function qrUrl(user) {
  return `${api}/payments/${encodeURIComponent(user)}/qr`;
}

function initial(name) {
  return Array.from(name.trim())[0]?.toLocaleUpperCase('vi-VN') ?? '?';
}

function showProfile(data) {
  profile = data;
  el('account-greeting').textContent = `Chào ${data.display_name}`;
  el('account-avatar').textContent = initial(data.display_name);
  for (const name of ['display_name', 'phone', 'bank_bin', 'bank_account']) {
    profileForm.elements[name].value = data[name] ?? '';
  }
  const ready = Boolean(data.bank_account);
  el('receive-qr').hidden = !ready;
  el('qr-empty').hidden = ready;
  feedback(el('qr-status'));
  if (ready) {
    el('my-qr').src = `${qrUrl(data.user_id)}?v=${Date.now()}`;
    el('download-qr').href = qrUrl(data.user_id);
  } else {
    el('my-qr').removeAttribute('src');
    el('download-qr').removeAttribute('href');
  }
}

el('my-qr').addEventListener('error', () => {
  el('receive-qr').hidden = true;
  feedback(el('qr-status'), 'Không thể tải mã QR. Hãy thử tải lại trang.', 'error');
});

profileForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = formValues(profileForm);
  for (const name of ['phone', 'bank_bin', 'bank_account']) values[name] = values[name].trim() || null;
  const status = el('profile-status');
  if (Boolean(values.bank_bin) !== Boolean(values.bank_account)) {
    feedback(status, 'Nhập cả mã BIN và số tài khoản để tạo VietQR.', 'error');
    return;
  }
  const fields = profileForm.querySelector('fieldset');
  fields.disabled = true;
  feedback(status, 'Đang lưu…');
  try {
    showProfile(await request('/account', 'PUT', values));
    feedback(status, 'Đã lưu hồ sơ.', 'success');
  } catch (failure) {
    feedback(status, failure.message, 'error');
  } finally {
    fields.disabled = false;
  }
});

function button(label, action) {
  const control = element('button', label, 'button button-secondary');
  control.type = 'button';
  control.addEventListener('click', action);
  return control;
}

function showPaymentQr(name, url, details = '') {
  el('friend-qr-title').textContent = `QR nhận tiền · ${name}`;
  el('friend-qr-details').textContent = details;
  el('friend-qr-details').hidden = !details;
  el('friend-qr').hidden = true;
  el('download-friend-qr').hidden = true;
  feedback(el('friend-qr-status'), 'Đang tải mã QR…');
  qrDialog.showModal();
  el('friend-qr').src = url;
}

el('friend-qr').addEventListener('load', () => {
  el('friend-qr').hidden = false;
  const download = el('download-friend-qr');
  download.href = el('friend-qr').src;
  download.hidden = false;
  feedback(el('friend-qr-status'));
});
el('friend-qr').addEventListener('error', () => {
  feedback(el('friend-qr-status'), 'Không thể tải mã QR. Hãy đóng và thử lại.', 'error');
});
qrDialog.addEventListener('close', () => el('friend-qr').removeAttribute('src'));

function startPaymentRequest(friend) {
  if (!profile.bank_account) {
    feedback(el('friends-status'), 'Thêm tài khoản ngân hàng trong hồ sơ trước khi gửi yêu cầu.', 'error');
    profileForm.elements.bank_bin.focus();
    return;
  }
  paymentRecipient = friend;
  paymentAttempt = undefined;
  sendPaymentForm.reset();
  el('payment-recipient').textContent = friend.display_name;
  feedback(el('send-payment-status'));
  sendPaymentDialog.showModal();
}

el('cancel-payment').addEventListener('click', () => sendPaymentDialog.close());
sendPaymentDialog.addEventListener('cancel', (event) => {
  if (sendPaymentFields.disabled) event.preventDefault();
});

sendPaymentForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const { amount_vnd, note } = formValues(sendPaymentForm);
  const amount = Number(amount_vnd);
  const status = el('send-payment-status');
  if (!Number.isSafeInteger(amount) || amount <= 0) {
    feedback(status, 'Nhập số tiền lớn hơn 0 đồng.', 'error');
    return;
  }
  const memo = note.trim();
  if (paymentAttempt?.amount !== amount || paymentAttempt?.note !== memo) {
    paymentAttempt = { id: crypto.randomUUID(), amount, note: memo };
  }
  sendPaymentFields.disabled = true;
  feedback(status, 'Đang gửi…');
  try {
    await request(
      `/friends/${encodeURIComponent(paymentRecipient.user_id)}/payment-requests/${paymentAttempt.id}`,
      'PUT', { amount_vnd: amount, note: memo },
    );
    sendPaymentDialog.close();
    feedback(el('friends-status'), `Đã gửi yêu cầu chuyển tiền cho ${paymentRecipient.display_name}.`, 'success');
  } catch (failure) {
    feedback(status, failure.message, 'error');
  } finally {
    sendPaymentFields.disabled = false;
  }
});

async function loadPaymentRequests(followLink = false) {
  const attempt = ++inboxAttempt;
  const refresh = el('refresh-payment-requests');
  const status = el('payment-requests-status');
  const list = el('payment-requests');
  refresh.disabled = true;
  feedback(status, 'Đang tải yêu cầu…');
  try {
    const payments = await request('/payment-requests');
    if (attempt !== inboxAttempt) return;
    const requestedId = new URLSearchParams(location.search).get('request');
    let targetRow;
    list.replaceChildren(...payments.map((payment) => {
      const row = element('li', '');
      if (payment.id === requestedId) {
        row.classList.add('payment-request-target');
        row.tabIndex = -1;
        targetRow = row;
      }
      const info = element('div', '', 'payment-details');
      const amount = formatAmount(payment.amount_vnd, 'VND');
      const date = new Date(payment.created_at).toLocaleString('vi-VN', { dateStyle: 'short', timeStyle: 'short' });
      info.append(element('strong', payment.sender_name));
      if (payment.note) info.append(element('span', payment.note, 'payment-note'));
      const received = element('time', date);
      received.dateTime = payment.created_at;
      info.append(received);
      const url = `${api}/payment-requests/${encodeURIComponent(payment.id)}/qr`;
      const paymentAction = element('div', '', 'payment-action');
      paymentAction.append(element('strong', amount), button('Mở mã QR', () => showPaymentQr(
        payment.sender_name, url, [amount, payment.note].filter(Boolean).join(' · '),
      )));
      row.append(info, paymentAction);
      return row;
    }));
    feedback(status, payments.length ? '' : 'Bạn chưa nhận được yêu cầu chuyển tiền nào.');
    updatePaymentNotifications(payments);
    if (followLink && (requestedId || location.hash === '#payment-requests-title')) {
      if (targetRow) markPaymentNotificationRead(requestedId);
      else if (requestedId) feedback(status, 'Yêu cầu chuyển tiền này không còn khả dụng.', 'warning');
      const target = targetRow ?? el('payment-requests-title');
      target.focus({ preventScroll: true });
      target.scrollIntoView({ block: targetRow ? 'center' : 'start' });
    }
  } catch (failure) {
    if (attempt === inboxAttempt) feedback(status, failure.message, 'error');
  } finally {
    if (attempt === inboxAttempt) refresh.disabled = false;
  }
}

el('refresh-payment-requests').addEventListener('click', () => loadPaymentRequests());

function renderFriends() {
  const labels = { incoming: 'Đã gửi lời mời cho bạn', outgoing: 'Đang chờ phản hồi', friend: 'Bạn bè' };
  const connected = new Map(connections.map((friend) => [friend.user_id, friend]));
  const row = (person, fromSearch) => {
    const li = element('li', '');
    const info = element('div', '', 'friend-identity');
    const actions = element('div', '', 'friend-actions');
    const path = `/friends/${encodeURIComponent(person.user_id)}`;
    const status = el(fromSearch ? 'search-status' : 'friends-status');
    const change = (label, method, success) => button(label, async () => {
      const controls = [...actions.querySelectorAll('button')];
      controls.forEach((control) => { control.disabled = true; });
      feedback(status, 'Đang cập nhật…');
      try {
        await request(path, method);
        await loadFriends();
        feedback(status, success, 'success');
      } catch (failure) {
        feedback(status, failure.message, 'error');
        controls.forEach((control) => { control.disabled = false; });
      }
    });
    const avatar = element('span', initial(person.display_name), 'friend-avatar');
    avatar.setAttribute('aria-hidden', 'true');
    const details = element('div', '', 'friend-details');
    details.append(element('strong', person.display_name));
    if (person.status) details.append(element('small', labels[person.status]));
    info.append(avatar, details);
    if (fromSearch && !person.status) actions.append(change('Kết bạn', 'POST', 'Đã gửi lời mời kết bạn.'));
    if (!fromSearch && person.status === 'incoming') actions.append(change('Chấp nhận', 'PUT', 'Đã chấp nhận lời mời.'));
    if (!fromSearch && person.has_qr) {
      actions.append(button('Xem QR', () => showPaymentQr(person.display_name, qrUrl(person.user_id))));
    }
    if (!fromSearch && person.status === 'friend') {
      actions.append(button('Yêu cầu chuyển tiền', () => startPaymentRequest(person)));
    }
    if (!fromSearch) {
      const label = { incoming: 'Từ chối', outgoing: 'Hủy lời mời', friend: 'Hủy kết bạn' };
      actions.append(change(label[person.status], 'DELETE', 'Đã cập nhật kết nối.'));
    }
    li.append(info, actions);
    return li;
  };
  el('search-results').replaceChildren(...searched.map((person) => row(connected.get(person.user_id) ?? person, true)));
  el('friend-list').replaceChildren(...connections.map((person) => row(person, false)));
  if (!connections.length) el('friend-list').append(element('li', 'Bạn chưa có kết nối nào.', 'friends-empty'));
}

async function loadFriends() {
  connections = await request('/friends');
  renderFriends();
}

el('friend-search').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const fields = form.querySelector('fieldset');
  const status = el('search-status');
  const values = formValues(form);
  fields.disabled = true;
  el('search-results').replaceChildren();
  searched = [];
  feedback(status, 'Đang tìm…');
  try {
    searched = await request('/friends/search', 'POST', values);
    feedback(status, searched.length ? '' : 'Không tìm thấy tài khoản theo số này.');
    renderFriends();
  } catch (failure) {
    feedback(status, failure.message, 'error');
  } finally {
    fields.disabled = false;
  }
});

async function initialize() {
  const status = el('account-status');
  const retry = el('account-retry');
  retry.hidden = true;
  feedback(status, 'Đang tải tài khoản…');
  try {
    const state = await request('/account');
    if (!state.enabled) {
      feedback(status, 'Tính năng tài khoản chưa được cấu hình.', 'warning');
      return;
    }
    feedback(status);
    if (state.profile) {
      showProfile(state.profile);
      el('member-panel').hidden = false;
      el('account-header').hidden = false;
      void loadPaymentRequests(true);
      feedback(el('friends-status'), 'Đang tải kết nối…');
      await loadFriends();
      feedback(el('friends-status'));
    } else {
      el('auth-panel').hidden = false;
      if (new URLSearchParams(location.search).get('auth') === 'failed') {
        feedback(el('auth-status'), 'Phiên xác nhận hết hạn hoặc đăng nhập bị hủy. Hãy thử lại.', 'error');
      }
    }
  } catch (failure) {
    if (failure.cause === 'session_expired') {
      feedback(status);
      el('auth-panel').hidden = false;
      feedback(el('auth-status'), failure.message, 'error');
    } else {
      feedback(status, failure.message, 'error');
      retry.hidden = false;
    }
  }
}

el('account-retry').addEventListener('click', initialize);
void initialize();
