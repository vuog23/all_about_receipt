import { el, feedback } from './ui.js?v=workspace-modules';

const maxBytes = 20 * 1024 * 1024;
const uploadLimit = Number(document.querySelector('meta[name="receipt-upload-limit"]')?.content) || maxBytes;
const zoomSteps = [1, 1.5, 2, 3, 4];
const mimeTypes = new Set(['image/jpeg', 'image/png', 'image/webp', 'image/avif']);
const extensions = new Map([
  ['jpg', 'image/jpeg'], ['jpeg', 'image/jpeg'], ['png', 'image/png'],
  ['webp', 'image/webp'], ['avif', 'image/avif'],
]);

export async function prepareReceiptUpload({ file, mime }) {
  if (file.size <= uploadLimit) return { file, mime };
  const image = await createImageBitmap(file);
  try {
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d');
    if (!context) return null;
    const initialScale = Math.min(1, Math.sqrt(32_000_000 / (image.width * image.height)));
    for (const [scale, quality] of [[1, 0.9], [1, 0.76], [0.8, 0.85], [0.65, 0.82]]) {
      canvas.width = Math.max(1, Math.round(image.width * initialScale * scale));
      canvas.height = Math.max(1, Math.round(image.height * initialScale * scale));
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const compact = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality));
      if (compact?.size && compact.size <= uploadLimit) return { file: compact, mime: 'image/jpeg' };
    }
    return null;
  } finally {
    image.close();
  }
}

export function setupReceiptSource({ isScanning, onSelected, messages }) {
  const camera = el('camera-dialog');
  const video = el('camera-video');
  const snapshot = el('camera-snapshot');
  const zone = el('drop-zone');
  const preview = el('preview');
  const openViewer = el('preview-open');
  const viewer = el('image-viewer');
  const photo = el('image-viewer-photo');
  const frame = el('image-viewer-frame');
  const zoomOut = el('image-zoom-out');
  const zoomIn = el('image-zoom-in');
  const zoomReset = el('image-zoom-reset');
  const placeholder = el('upload-placeholder');
  const sourceInputs = [el('camera-input'), el('file-input')];
  const sourceButtons = [el('camera-button'), el('file-button')];
  let previewUrl;
  let cameraAttempt = 0;
  let zoomIndex = 0;

  function renderZoom() {
    const centerX = (frame.scrollLeft + frame.clientWidth / 2) / frame.scrollWidth;
    const centerY = (frame.scrollTop + frame.clientHeight / 2) / frame.scrollHeight;
    const fit = Math.min(frame.clientWidth / preview.naturalWidth, frame.offsetHeight / preview.naturalHeight, 1);
    const zoom = zoomSteps[zoomIndex];
    photo.width = Math.max(1, Math.floor(preview.naturalWidth * fit * zoom));
    photo.height = Math.max(1, Math.floor(preview.naturalHeight * fit * zoom));
    frame.scrollLeft = centerX * frame.scrollWidth - frame.clientWidth / 2;
    frame.scrollTop = centerY * frame.scrollHeight - frame.clientHeight / 2;
    el('image-zoom-level').textContent = `${zoom * 100}%`;
    zoomOut.disabled = zoomReset.disabled = zoomIndex === 0;
    zoomIn.disabled = zoomIndex === zoomSteps.length - 1;
  }

  openViewer.addEventListener('click', () => {
    if (!preview.naturalWidth) return;
    zoomIndex = 0;
    photo.src = previewUrl;
    viewer.showModal();
    renderZoom();
  });
  el('image-viewer-close').addEventListener('click', () => viewer.close());
  viewer.addEventListener('close', () => photo.removeAttribute('src'));
  zoomIn.addEventListener('click', () => {
    zoomIndex++;
    renderZoom();
  });
  zoomOut.addEventListener('click', () => {
    zoomIndex--;
    renderZoom();
  });
  zoomReset.addEventListener('click', () => {
    zoomIndex = 0;
    renderZoom();
  });
  window.addEventListener('resize', () => {
    if (viewer.open) renderZoom();
  });

  function selectImage(file) {
    if (!file || isScanning()) return;
    const extension = file.name.split('.').pop().toLowerCase();
    const mime = mimeTypes.has(file.type) ? file.type : extensions.get(extension);
    if (!mime || !file.size || file.size > maxBytes) {
      const code = !mime ? 'unsupported_image' : file.size ? 'image_too_large' : 'empty_image';
      feedback(el('scan-status'), messages[code], 'error');
      return;
    }
    if (viewer.open) viewer.close();
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(file);
    openViewer.hidden = true;
    preview.src = previewUrl;
    el('selection').textContent = file.name;
    el('selection').hidden = false;
    el('submit-area').hidden = false;
    onSelected({ file, mime });
    feedback(el('scan-status'));
  }

  preview.addEventListener('load', () => {
    openViewer.hidden = false;
    placeholder.hidden = true;
  });
  preview.addEventListener('error', () => {
    openViewer.hidden = true;
    placeholder.hidden = false;
  });

  for (const input of sourceInputs) {
    input.addEventListener('change', () => {
      selectImage(input.files[0]);
      input.value = '';
    });
  }
  el('file-button').addEventListener('click', () => el('file-input').click());

  zone.addEventListener('dragover', (event) => {
    event.preventDefault();
    if (!isScanning()) zone.classList.add('dragging');
  });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragging'));
  zone.addEventListener('drop', (event) => {
    event.preventDefault();
    zone.classList.remove('dragging');
    selectImage(event.dataTransfer.files[0]);
  });

  function stopCamera() {
    video.srcObject?.getTracks().forEach((track) => track.stop());
    video.srcObject = null;
    video.hidden = true;
    snapshot.disabled = true;
  }

  function closeCamera() {
    cameraAttempt++;
    stopCamera();
    camera.close();
  }

  camera.addEventListener('cancel', (event) => {
    event.preventDefault();
    closeCamera();
  });
  el('camera-cancel').addEventListener('click', closeCamera);
  el('camera-button').addEventListener('click', async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      el('camera-input').click();
      feedback(el('scan-status'), 'Nếu thiết bị không mở camera, hãy chọn ảnh có sẵn.');
      return;
    }
    const attempt = ++cameraAttempt;
    const status = el('camera-status');
    feedback(status, 'Đang mở camera…');
    camera.showModal();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1920 }, height: { ideal: 1440 } },
        audio: false,
      });
      if (!camera.open || attempt !== cameraAttempt) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      video.srcObject = stream;
      video.hidden = false;
      await video.play();
      if (!camera.open || attempt !== cameraAttempt) return;
      snapshot.disabled = false;
      feedback(status);
    } catch (error) {
      if (!camera.open || attempt !== cameraAttempt) return;
      stopCamera();
      const message = error.name === 'NotAllowedError'
        ? 'Camera chưa được cấp quyền. Hãy cho phép camera trong trình duyệt hoặc chọn tệp ảnh.'
        : 'Không thể mở camera. Hãy kiểm tra thiết bị hoặc chọn tệp ảnh.';
      feedback(status, message, 'error');
    }
  });

  snapshot.addEventListener('click', () => {
    if (!video.videoWidth) return;
    snapshot.disabled = true;
    const attempt = cameraAttempt;
    const canvas = document.createElement('canvas');
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext('2d').drawImage(video, 0, 0);
    canvas.toBlob((blob) => {
      if (!camera.open || attempt !== cameraAttempt) return;
      if (!blob) {
        snapshot.disabled = false;
        feedback(el('camera-status'), 'Không thể chụp ảnh. Hãy thử lại hoặc chọn tệp.', 'error');
        return;
      }
      closeCamera();
      selectImage(new File([blob], 'Hoa-don.jpg', { type: 'image/jpeg' }));
    }, 'image/jpeg', 0.92);
  });

  return (disabled) => {
    for (const button of sourceButtons) button.disabled = disabled;
  };
}
