import { element } from './ui.js?v=workspace-modules';

const categories = new Map([
  ['Food & Drinks', ['Ăn uống', '#ac1c65', '🍽️']],
  ['Groceries', ['Thực phẩm', '#7a4eb1', '🛒']],
  ['Transportation', ['Di chuyển', '#247b83', '🚌']],
  ['Housing', ['Nhà ở', '#a45237', '🏠']],
  ['Utilities', ['Điện nước & tiện ích', '#4266a6', '💡']],
  ['Shopping', ['Mua sắm', '#ce638c', '🛍️']],
  ['Healthcare', ['Sức khỏe', '#407959', '🩺']],
  ['Education', ['Giáo dục', '#956fc4', '🎓']],
  ['Entertainment', ['Giải trí', '#b97626', '🎬']],
  ['Travel', ['Du lịch', '#478ba7', '✈️']],
  ['Personal Care', ['Chăm sóc cá nhân', '#b85f66', '🧴']],
  ['Fitness & Sports', ['Thể thao', '#628334', '🏋️']],
  ['Family & Children', ['Gia đình & trẻ em', '#8c4075', '🧸']],
  ['Pets', ['Thú cưng', '#a96745', '🐾']],
  ['Gifts & Donations', ['Quà tặng & quyên góp', '#b04795', '🎁']],
  ['Insurance', ['Bảo hiểm', '#4e6482', '🛡️']],
  ['Financial Obligations', ['Nghĩa vụ tài chính', '#74632f', '💳']],
  ['Subscriptions', ['Dịch vụ định kỳ', '#696bac', '🔁']],
  ['Work & Business', ['Công việc & kinh doanh', '#3c7e6a', '💼']],
  ['Taxes & Fees', ['Thuế & phí', '#87604f', '🧾']],
  ['Other', ['Khác', '#777286', '📦']],
]);

export function categoryDetails(tag, localized = false) {
  const [translation, color, icon] = categories.get(tag) ?? [null, '#8c817f', '🏷️'];
  const label = (localized ? translation : tag) ?? tag ?? (localized ? 'Chưa phân loại' : 'Chưa xác định');
  return { label, icon, color };
}

export function categoryTag(tag, localized = false) {
  const { label, icon } = categoryDetails(tag, localized);
  const badge = element('span', '', 'category-tag');
  const mark = element('span', icon, 'category-tag-icon');
  mark.setAttribute('aria-hidden', 'true');
  badge.append(mark, ' ', element('span', label));
  return badge;
}
