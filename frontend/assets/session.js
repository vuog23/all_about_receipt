const channel = new BroadcastChannel('receipt-account');
const goToAccount = () => location.replace('/account');
channel.addEventListener('message', (event) => {
  if (event.data === 'signed-out') goToAccount();
});
window.addEventListener('pageshow', (event) => { if (event.persisted) location.reload(); });

export async function signOut() {
  const response = await fetch('/api/v1/auth/logout', { method: 'POST' });
  if (!response.ok) throw new Error('Chưa thể đăng xuất. Hãy thử lại.');
  channel.postMessage('signed-out');
  goToAccount();
}

