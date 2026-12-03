"""Exercise both image sources and the receipt states in Chrome."""

import json
import re
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, socket
from threading import Thread
from time import sleep
from unittest.mock import patch
from uuid import UUID

import uvicorn
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect, sync_playwright
from psycopg import OperationalError

from ai.ocr.tag_assignment.spending_tags import SPENDING_TAGS
from backend.main import create_app
from backend.receipts import ReceiptRejected, ReceiptScan
from test.test_spending import receipt
from test.test_spending_persona import generated_profile

ARTIFACTS = Path(".artifacts/browser")
SPENDING_ARTIFACTS = ARTIFACTS / "spending"
RECEIPT_ID = UUID(int=1)
PROFILE = {
    "title": "Bộ trưởng Bộ Ăn Uống",
    "description": "Ăn uống giữ ghế chủ tọa, mua sắm và di chuyển ngồi hai bên làm cố vấn.",
}
ALL_TIME_PROFILE = {
    "title": "Giám đốc Điều hành Cái Bụng",
    "description": "Ăn uống cầm micro, còn thực phẩm lo luôn phần hậu cần.",
}
MARKET = "Cửa hàng thực phẩm với tên dài " * 3


def analyze(image: bytes, key: str, *, share: bool = False, **kwargs) -> ReceiptScan:
    sleep(0.4)
    if image.endswith(b"reject"):
        raise ReceiptRejected("severe_blur", "Retake the photo.")
    foreign = image.endswith(b"foreign")
    total = 12.5 if foreign else 45000
    item_price = 11.5 if foreign else total
    rows = [{"id": "r1", "text": "Cà phê sữa USD 11.50" if foreign else "Cà phê sữa 45.000 ₫"}]
    if image.endswith(b"partial"):
        return ReceiptScan.model_validate({"rows": rows, "warnings": ["extraction_unavailable"]})
    return ReceiptScan.model_validate({
        "rows": rows,
        "transaction": {
            "merchant_name": MARKET,
            "transaction_date": "2026-12-02",
            "transaction_time": "09:10",
            "items": [{"name": "Cà phê sữa", "price": item_price}],
            "subtotal_amount": item_price if foreign else None,
            "tax_amount": 1 if foreign else None,
            "total_amount": total,
            "currency": "USD" if foreign else "VND",
            "total_amount_vnd": 314044 if foreign else total,
            "vnd_rate_date": "2026-12-02" if foreign else None,
        },
        "validation": {
            "status": "balanced", "items_sum": item_price, "discount_amount": 0,
            "tax_amount": 1 if foreign else 0, "calculated_total": total, "difference": 0,
        },
        "tag": "Food & Drinks",
        "warnings": ["cropped_rows_ignored"] if foreign else [],
    })


def exercise(url: str):
    image = BytesIO()
    photo = Image.new("RGB", (400, 600), "#eee3db")
    draw = ImageDraw.Draw(photo)
    draw.rectangle((34, 29, 366, 570), fill="#fffdf6")
    draw.text((200, 100), "TIEM CA PHE", anchor="mm", fill="#282121", font=ImageFont.load_default(size=31))
    draw.line((68, 145, 332, 145), fill="#b8aaa2", width=2)
    draw.text((68, 184), "Ca phe sua     45.000", fill="#282121", font=ImageFont.load_default(size=22))
    draw.line((68, 240, 332, 240), fill="#b8aaa2", width=2)
    draw.text((68, 277), "TONG           45.000", fill="#282121", font=ImageFont.load_default(size=22))
    photo.save(image, format="PNG")
    image_bytes = image.getvalue()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", args=["--use-fake-device-for-media-stream"]
        )
        desktop = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
        desktop.add_cookies([{"name": "account_session", "value": "a" * 43, "url": url}])
        page = desktop.new_page()
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.goto(url)
        expect(page.get_by_role("heading", name="Trang chủ")).to_be_visible()
        navigation = page.get_by_role("navigation", name="Điều hướng")
        home_link = navigation.get_by_role("link", name="Trang chủ")
        expect(home_link).to_have_css("background-color", "rgb(165, 0, 100)")
        expect(home_link).to_have_css("color", "rgb(255, 255, 255)")
        expect(navigation.get_by_role("link", name="Quét hóa đơn")).to_have_attribute("href", "/scan")
        centered = """el => {
            const { left, width } = el.getBoundingClientRect();
            return Math.abs(left + width / 2 - innerWidth / 2) <= 1;
        }"""
        assert navigation.evaluate(centered)
        page.screenshot(path=ARTIFACTS / "home-desktop.png")
        page.get_by_role("main").get_by_role("link", name="Lịch sử", exact=False).click()
        expect(page).to_have_url(url + "/scan#history")
        expect(page.get_by_role("heading", name="Hóa đơn gần đây")).to_be_in_viewport()
        page.get_by_role("link", name="Trang chủ").click()
        expect(page).to_have_url(url + "/")
        page.get_by_role("main").get_by_role("link", name="Quét hóa đơn").click()
        expect(page).to_have_url(url + "/scan")
        expect(navigation.get_by_role("link", name="Quét hóa đơn")).to_have_css("background-color", "rgb(165, 0, 100)")
        assert page.evaluate("""async () => {
          const meta = document.querySelector('meta[name="receipt-upload-limit"]');
          meta.content = '200000';
          const { prepareReceiptUpload } = await import('/assets/receipt-source.js?hosted-limit-test');
          const canvas = document.createElement('canvas');
          canvas.width = canvas.height = 640;
          const context = canvas.getContext('2d');
          const pixels = context.createImageData(640, 640);
          let state = 3571;
          for (let index = 0; index < pixels.data.length; index++) {
            state ^= state << 13;
            state ^= state >>> 17;
            state ^= state << 5;
            pixels.data[index] = index % 4 === 3 ? 255 : state & 255;
          }
          context.putImageData(pixels, 0, 0);
          const photo = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
          const result = await prepareReceiptUpload({ file: photo, mime: 'image/png' });
          return photo.size > 200000 && result?.file.size <= 200000 && result.mime === 'image/jpeg';
        }""")
        page.goto(url + "/#history")
        expect(page).to_have_url(url + "/scan#history")
        page.goto(url + "/scan")
        expect(page.get_by_role("heading", name="Quét hóa đơn")).to_be_visible()
        expect(page.get_by_text("Chưa có hóa đơn")).to_be_visible()
        for label in ("Trang chủ", "Thông báo", "Quét hóa đơn", "Chi tiêu", "Tài khoản"):
            page.keyboard.press("Tab")
            expect(navigation.get_by_role("link", name=label, exact=True)).to_be_focused()
        page.keyboard.press("Tab")
        camera_button = page.get_by_role("button", name="Chụp ảnh")
        expect(camera_button).to_be_focused()
        assert camera_button.evaluate("(el) => getComputedStyle(el).outlineStyle") == "solid"
        assert camera_button.evaluate("(el) => getComputedStyle(el).transitionDuration") == "0s"
        camera_bounds = camera_button.bounding_box()
        assert camera_bounds is not None and camera_bounds["height"] >= 44
        assert camera_button.evaluate(r"""(el) => {
            const luminance = (color) => color.match(/\d+/g).slice(0, 3)
                .map((channel) => Number(channel) / 255)
                .map((channel) => channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4)
                .reduce((sum, channel, index) => sum + channel * [0.2126, 0.7152, 0.0722][index], 0);
            const style = getComputedStyle(el);
            const values = [luminance(style.color), luminance(style.backgroundColor)].sort((a, b) => b - a);
            return (values[0] + 0.05) / (values[1] + 0.05);
        }""") >= 4.5
        page.mouse.click(5, 5)
        page.screenshot(path=ARTIFACTS / "desktop.png")

        desktop.grant_permissions(["camera"], origin=url)
        camera_button.click()
        dialog = page.get_by_role("dialog", name="Chụp hóa đơn")
        camera_snapshot = dialog.get_by_role("button", name="Chụp ảnh")
        expect(camera_snapshot).to_be_enabled()
        camera_snapshot.click()
        expect(dialog).to_be_hidden()
        expect(page.get_by_alt_text("Ảnh hóa đơn đã chọn")).to_be_visible()
        expect(page.locator("#selection")).to_have_text("Hoa-don.jpg")
        assert page.locator("video").evaluate("(video) => video.srcObject === null")

        def choose_receipt(data: bytes):
            with page.expect_file_chooser() as chooser:
                page.get_by_role("button", name="Chọn tệp").click()
            chooser.value.set_files({"name": "receipt.png", "mimeType": "image/png", "buffer": data})

        def upload(data: bytes):
            choose_receipt(data)
            page.get_by_role("button", name="Quét hóa đơn").click()

        choose_receipt(image_bytes + b"reject")
        expect(page.get_by_alt_text("Ảnh hóa đơn đã chọn")).to_be_visible()
        exercise_image_viewer(page)
        page.get_by_role("button", name="Quét hóa đơn").click()
        expect(page.locator("#scan-status")).to_contain_text("Ảnh bị mờ")
        upload(image_bytes + b"partial")
        expect(page.get_by_role("button", name="Đang quét…")).to_be_disabled()
        expect(page.get_by_text("Thiếu chi tiết hóa đơn")).to_be_visible()
        expect(page.locator("#result-amounts")).to_be_hidden()
        expect(page.locator("#result-rows")).to_contain_text("Cà phê sữa")
        page.get_by_role("button", name="Xóa bản xem trước").click()
        discard = page.get_by_role("dialog", name="Xóa bản xem trước?")
        discard.get_by_role("button", name="Hủy").click()
        expect(page.locator("#result-rows")).to_be_visible()
        page.get_by_role("button", name="Xóa bản xem trước").click()
        discard.get_by_role("button", name="Xóa", exact=True).click()
        expect(page.get_by_text("Đã xóa bản xem trước.")).to_be_visible()
        expect(page.locator("#result")).to_be_hidden()
        expect(page.get_by_text("Chưa có hóa đơn", exact=True)).to_be_visible()
        upload(image_bytes + b"foreign")
        expect(page.get_by_text("Chưa lưu", exact=True)).to_be_visible()
        expect(page.locator("#scan-status")).to_contain_text("Ảnh có thể bị cắt ở mép")
        page.get_by_role("button", name="Chỉnh sửa", exact=True).click()
        preview_edit = page.get_by_role("dialog", name="Chỉnh sửa hóa đơn")
        expect(preview_edit.get_by_label("Cửa hàng")).to_be_focused()
        preview_edit.get_by_label("Cửa hàng").fill("Quán cà phê đã sửa")
        preview_edit.get_by_label("Tên mục").fill("Cà phê đã sửa trước khi lưu")
        preview_edit.get_by_role("button", name="Áp dụng thay đổi").click()
        expect(page.get_by_text("Đã cập nhật bản xem trước.", exact=False)).to_be_visible()
        expect(page.get_by_text("Cà phê đã sửa trước khi lưu", exact=True)).to_be_visible()
        expect(page.locator("#result-rows")).to_have_text("Cà phê sữa USD 11.50")
        expect(page.get_by_role("button", name="Sửa văn bản")).to_have_count(0)
        expect(page.get_by_text("Chưa có hóa đơn", exact=True)).to_be_visible()
        page.get_by_role("button", name="Lưu hóa đơn", exact=True).click()
        expect(page.get_by_text("Đã lưu vào lịch sử")).to_be_visible()
        expect(page.get_by_role("button", name="Đã lưu hóa đơn", exact=True)).to_be_disabled()
        expect(page.get_by_role("button", name="Chia hóa đơn", exact=True)).to_be_enabled()
        expect(page.locator("#result-rows")).to_be_visible()
        expect(page.get_by_role("button", name="Chỉnh sửa", exact=True)).to_be_hidden()
        expect(page.get_by_text("Food & Drinks", exact=True)).to_be_visible()
        expect(page.locator("#result-fields .category-tag")).to_have_text("🍽️ Food & Drinks")
        expect(page.locator("#result-total")).to_contain_text("12,50")
        expect(page.locator("#result-total-vnd")).to_contain_text("314.044")
        expect(page.locator("#result-validation")).to_be_hidden()
        expect(page.locator("#result-amounts").get_by_text("Tạm tính", exact=True)).to_be_visible()
        expect(page.locator("#result-amounts").get_by_text("Thuế / VAT", exact=True)).to_be_visible()
        expect(page.locator("#result-subtotal")).to_contain_text("11,50")
        expect(page.locator("#result-tax")).to_contain_text("1,00")
        page.reload()
        expect(page.get_by_role("list", name="Hóa đơn đã lưu")).to_be_visible()
        page.get_by_role("list", name="Hóa đơn đã lưu").get_by_role("button").click()
        expect(page.locator("#result")).to_be_focused()
        expect(page.locator("#result-total-vnd")).to_contain_text("314.044")
        expect(page.locator("#result-amounts").get_by_text("Tạm tính", exact=True)).to_be_visible()
        expect(page.locator("#result-amounts").get_by_text("Thuế / VAT", exact=True)).to_be_visible()
        page.locator("#result").screenshot(path=ARTIFACTS / "desktop-result.png")
        page.get_by_text("Chữ trên hóa đơn", exact=True).click()
        expect(page.locator("#result-rows")).to_have_text("Cà phê sữa USD 11.50")
        expect(page.get_by_text("Cà phê đã sửa trước khi lưu", exact=True)).to_be_visible()
        page.get_by_role("button", name="Chỉnh sửa").click()
        edit = page.get_by_role("dialog", name="Chỉnh sửa hóa đơn")
        expect(edit.get_by_label("Cửa hàng")).to_have_value("Quán cà phê đã sửa")
        expect(edit.get_by_label("Cửa hàng")).to_be_focused()
        edit.get_by_label("Ghi chú").fill("Canceled note")
        edit.get_by_role("button", name="Hủy").click()
        expect(edit).to_be_hidden()
        page.get_by_role("button", name="Chỉnh sửa").click()
        expect(edit.get_by_label("Ghi chú")).to_have_value("")
        tag_options = edit.get_by_label("Phân loại").locator("option:not([value=''])")
        expect(tag_options).to_have_count(len(SPENDING_TAGS))
        icons = set()
        for tag, option in zip(SPENDING_TAGS, tag_options.all(), strict=True):
            expect(option).to_have_attribute("value", tag)
            prefix, label = option.text_content().split(" ", 1)
            assert label == tag
            icons.add(prefix)
        assert len(icons) == len(SPENDING_TAGS)
        edit.get_by_role("button", name="Xóa mục").click()
        edit.get_by_role("button", name="Thêm mục").click()
        edit.get_by_label("Tên mục").fill("Cà phê sữa đã chỉnh")
        edit.get_by_label("Số tiền").fill("11.50")
        edit.get_by_label("Ghi chú").fill("Chi cho cuộc họp\nGiữ để hoàn tiền")
        edit.get_by_role("button", name="Lưu thay đổi").click()
        expect(edit).to_be_hidden()
        expect(page.get_by_text("Đã lưu thay đổi.")).to_be_visible()
        expect(page.get_by_text("Cà phê sữa đã chỉnh", exact=True)).to_be_visible()
        page.reload()
        page.get_by_role("list", name="Hóa đơn đã lưu").get_by_role("button").click()
        expect(page.locator("#result-note-text")).to_contain_text("Giữ để hoàn tiền")
        assert not page_errors, page_errors

        mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        mobile.add_cookies([{"name": "account_session", "value": "b" * 43, "url": url}])
        mobile.add_init_script("""
            navigator.mediaDevices.getUserMedia = async () => {
                throw new DOMException('Camera permission denied', 'NotAllowedError');
            };
        """)
        mobile_page = mobile.new_page()
        mobile_page.goto(url)
        expect(mobile_page.get_by_role("heading", name="Trang chủ")).to_be_visible()
        mobile_page.screenshot(path=ARTIFACTS / "home-mobile.png", full_page=True)
        original_viewport = mobile_page.viewport_size
        mobile_page.set_viewport_size({"width": 320, "height": 700})
        assert mobile_page.evaluate("document.documentElement.scrollWidth === innerWidth")
        mobile_nav = mobile_page.get_by_role("navigation", name="Điều hướng")
        assert mobile_nav.evaluate(centered)
        for control in mobile_nav.get_by_role("link").all():
            bounds = control.bounding_box()
            assert bounds["width"] >= 44 and bounds["height"] >= 44
        mobile_page.set_viewport_size(original_viewport)
        mobile_page.get_by_role("main").get_by_role("link", name="Quét hóa đơn").tap()
        expect(mobile_page.get_by_text("Chưa có hóa đơn")).to_be_visible()
        mobile_page.screenshot(path=ARTIFACTS / "mobile.png")
        mobile_page.get_by_role("button", name="Chụp ảnh").click()
        expect(mobile_page.get_by_text("Camera chưa được cấp quyền.", exact=False)).to_be_visible()
        mobile_page.get_by_role("button", name="Đóng").click()
        mobile_page.locator("#file-input").set_input_files({
            "name": "receipt.png", "mimeType": "image/png", "buffer": image_bytes,
        })
        exercise_image_viewer(mobile_page)
        mobile_page.get_by_role("button", name="Quét hóa đơn").click()
        mobile_page.get_by_role("button", name="Lưu hóa đơn", exact=True).click()
        expect(mobile_page.get_by_text("Đã lưu vào lịch sử")).to_be_visible()
        expect(mobile_page.get_by_role("button", name="Chia hóa đơn", exact=True)).to_be_enabled()
        expect(mobile_page.locator("#result-rows")).to_be_visible()
        mobile_page.get_by_role("list", name="Hóa đơn đã lưu", exact=True).get_by_role("button").click()
        expect(mobile_page.get_by_role("button", name="Lưu hóa đơn", exact=True)).to_be_hidden()
        expect(mobile_page.get_by_role("button", name="Chia hóa đơn", exact=True)).to_be_enabled()
        mobile_page.get_by_role("button", name="Chỉnh sửa").click()
        mobile_edit = mobile_page.get_by_role("dialog", name="Chỉnh sửa hóa đơn")
        expect(mobile_edit.get_by_label("Ghi chú")).to_be_visible()
        assert mobile_edit.evaluate("(dialog) => dialog.scrollWidth === dialog.clientWidth")
        mobile_edit.get_by_role("button", name="Hủy").click()
        expect(mobile_page.locator("#result-subtotal")).to_have_text("Chưa xác định")
        expect(mobile_page.locator("#result-tax")).to_have_text("Chưa xác định")
        assert mobile_page.evaluate("document.documentElement.scrollWidth === innerWidth")
        amount_bounds = mobile_page.locator("#history-list strong").bounding_box()
        assert amount_bounds is not None and amount_bounds["height"] < 30
        mobile_page.screenshot(path=ARTIFACTS / "mobile-result.png", full_page=True)
        exercise_spending(page, mobile_page)
        page.get_by_role("button", name="Xóa hóa đơn").click()
        removal = page.get_by_role("dialog", name="Xóa hóa đơn?")
        expect(removal.get_by_role("button", name="Hủy")).to_be_focused()
        record_artifacts = ARTIFACTS / "records"
        record_artifacts.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=record_artifacts / "archive-desktop.png")
        removal.get_by_role("button", name="Hủy").click()
        expect(page.get_by_role("heading", name="Chi tiết hóa đơn")).to_be_visible()
        page.get_by_role("button", name="Xóa hóa đơn").click()
        removal.get_by_role("button", name="Xóa", exact=True).click()
        expect(page.get_by_text("Đã xóa hóa đơn.")).to_be_visible()
        expect(page.get_by_role("heading", name="Chi tiết hóa đơn")).to_be_hidden()
        page.reload()
        expect(page.get_by_text("Chưa có hóa đơn", exact=True)).to_be_visible()
        assert page.request.get(url + "/api/v1/spending").json()["data"]["receipt_count"] == 0
        assert len(mobile_page.request.get(url + "/api/v1/receipts").json()["data"]) == 1
        mobile_page.goto(url + "/scan")
        mobile_page.get_by_role("list", name="Hóa đơn đã lưu").get_by_role("button").click()
        mobile_page.get_by_role("button", name="Xóa hóa đơn").click()
        mobile_removal = mobile_page.get_by_role("dialog", name="Xóa hóa đơn?")
        mobile_page.screenshot(path=record_artifacts / "archive-mobile.png")
        mobile_removal.get_by_role("button", name="Xóa", exact=True).click()
        expect(mobile_page.get_by_text("Đã xóa hóa đơn.")).to_be_visible()
        browser.close()


def exercise_image_viewer(page):
    open_viewer = page.get_by_role("button", name="Xem ảnh hóa đơn", exact=True)
    open_viewer.press("Enter")
    viewer = page.get_by_role("dialog", name="Xem ảnh hóa đơn")
    photo = viewer.get_by_role("img")
    viewport = viewer.get_by_role("region", name="Ảnh hóa đơn có thể cuộn")
    expect(viewer).to_be_visible()
    expect(photo).to_have_attribute("src", page.locator("#preview").get_attribute("src"))
    expect(photo).to_have_js_property("complete", True)
    assert photo.evaluate("(img) => img.naturalWidth") > 0
    fitted_width = photo.bounding_box()["width"]
    zoom_in = viewer.get_by_role("button", name="Phóng to")
    for _ in range(4):
        zoom_in.click()
    expect(zoom_in).to_be_disabled()
    expect(viewer.get_by_text("400%")).to_be_visible()
    assert photo.bounding_box()["width"] > fitted_width
    assert viewport.evaluate("(el) => el.scrollHeight > el.clientHeight || el.scrollWidth > el.clientWidth")
    viewer.get_by_role("button", name="Thu nhỏ").click()
    expect(viewer.get_by_text("300%")).to_be_visible()
    viewer.get_by_role("button", name="Vừa khung").click()
    expect(viewer.get_by_text("100%")).to_be_visible()
    assert abs(photo.bounding_box()["width"] - fitted_width) < 3
    page.keyboard.press("Escape")
    expect(viewer).to_be_hidden()
    expect(open_viewer).to_be_focused()


def exercise_spending(desktop, mobile):
    SPENDING_ARTIFACTS.mkdir(parents=True, exist_ok=True)
    for page, screenshot in ((desktop, "desktop.png"), (mobile, "mobile.png")):
        errors = []
        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
        page.get_by_role("link", name="Chi tiêu").click()
        expect(page.get_by_role("heading", name="Tổng quan chi tiêu")).to_be_visible()
        expect(page.get_by_role("button", name="Tất cả")).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("heading", name="Chi tiêu theo tháng")).to_be_visible()
        expect(page.locator("#receipt-count")).to_have_text("6")
        expect(page.locator("#spending-period")).to_have_text("Toàn bộ thời gian")
        persona = page.get_by_role("region", name="Chân dung chi tiêu")
        expect(persona.get_by_role("heading", name=ALL_TIME_PROFILE["title"])).to_be_visible()
        month = page.get_by_label("Tháng", exact=True)
        dashboard = page.locator("#spending-data")
        previous_top = dashboard.bounding_box()["y"]
        month.fill("2026-09")
        expect(dashboard).to_have_attribute("aria-busy", "true")
        expect(page.locator("#total-spent")).to_be_visible()
        assert abs(dashboard.bounding_box()["y"] - previous_top) < 1
        expect(page.get_by_role("heading", name="Chưa có hóa đơn trong tháng này")).to_be_visible()
        month.fill("2026-10")
        expect(page.get_by_text("Đang tải dữ liệu chi tiêu…")).to_be_visible()
        expect(page.get_by_text("Không tải được dữ liệu chi tiêu.")).to_be_visible()
        page.get_by_role("button", name="Thử tải lại").click()
        expect(page.get_by_text("Không tải được dữ liệu chi tiêu.")).to_be_visible()
        page.route("**/api/v1/spending/persona?month=2026-11",
                   lambda route: route.fulfill(status=503, json={"error": {"code": "persona_unavailable"}}),
                   times=1)
        month.fill("2026-11")
        expect(page.locator("#total-spent")).to_contain_text("634.044" if page is desktop else "365.000")
        expect(page.locator("#spending-period")).to_have_text("Tháng 11/2026")
        expect(persona.get_by_role("listitem").first).to_be_visible()
        persona.get_by_role("button", name="Thử lại").click()
        expect(persona.get_by_role("heading", name=ALL_TIME_PROFILE["title"])).to_be_visible()
        expect(page.get_by_text("1 hóa đơn có số tiền chưa xác định.")).to_be_visible()
        expect(page.locator("#category-pie")).to_have_css("background-image", re.compile("conic-gradient"))
        expect(page.locator("#weekly-spending li")).to_have_count(5)
        expect(page.get_by_role("heading", name="Chi nhiều nhất ở đâu?")).to_have_count(0)
        expect(page.get_by_role("heading", name="Giao dịch gần đây")).to_be_visible()
        expect(page.locator("#recent-transactions li")).to_have_count(5)
        expect(page.locator("#recent-transactions .category-tag-icon")).to_have_count(5)
        expect(page.locator("#category-legend .category-tag").filter(has_text="Ăn uống")).to_have_text("🍽️ Ăn uống")
        expect(page.get_by_text("≈ 110.000", exact=False)).to_be_visible()
        trend = page.locator("#weekly-spending button").nth(2)
        if page is desktop:
            pie = page.locator("#category-pie")
            pie.scroll_into_view_if_needed()
            bounds = pie.bounding_box()
            center_x = bounds["x"] + bounds["width"] / 2
            center_y = bounds["y"] + bounds["height"] / 2
            page.mouse.move(center_x + bounds["width"] * 0.4, center_y)
            expect(page.locator("#category-detail")).to_contain_text("Ăn uống")
            expect(page.locator("#category-detail .category-tag")).to_have_text("🍽️ Ăn uống")
            page.mouse.down()
            page.mouse.move(center_x, center_y - bounds["height"] * 0.4)
            page.mouse.move(center_x - bounds["width"] * 0.4, center_y - bounds["height"] * 0.12)
            expect(page.locator("#category-detail")).to_contain_text("Thực phẩm")
            page.mouse.up()
            trend.hover()
            expect(page.locator("#trend-detail")).to_contain_text("155.000")
            trend.focus()
            trend.press("Enter")
            assert trend.evaluate("(el) => getComputedStyle(el).outlineStyle") == "solid"
            expect(trend).to_have_attribute("aria-pressed", "true")
        else:
            page.locator("#category-legend button").last.tap()
            expect(page.locator("#category-detail")).to_contain_text("Thực phẩm")
            trend.tap()
            expect(page.locator("#trend-detail")).to_contain_text("155.000")
        month.fill("2026-08")
        expect(persona.get_by_role("listitem")).to_have_count(4)
        expect(persona.get_by_role("listitem").last).to_contain_text("Khác")
        expect(persona.get_by_role("heading", name=PROFILE["title"])).to_be_visible()
        expect(persona.get_by_text(PROFILE["description"])).to_be_visible()
        scroll_area = page.locator("#recent-scroll")
        expect(page.locator("#recent-count")).to_have_text("30 giao dịch")
        expect(page.locator("#recent-transactions li")).to_have_count(30)
        assert scroll_area.evaluate("(el) => el.clientHeight < el.scrollHeight && el.scrollTop === 0")
        if page is desktop:
            scroll_area.hover()
            page.mouse.wheel(0, 4000)
            page.wait_for_function("""() => {
                const list = document.getElementById('recent-scroll');
                return list.scrollTop > 0 && list.scrollHeight - list.clientHeight - list.scrollTop < 2;
            }""")
        else:
            page.locator("#recent-transactions a").last.focus()
            assert scroll_area.evaluate("(el) => el.scrollTop > 0")
        expect(page.locator("#recent-transactions li").last).to_contain_text("Giao dịch 07")
        assert scroll_area.evaluate("(el) => el.clientWidth === el.scrollWidth")
        scroll_area.evaluate("(el) => el.scrollTop = 0")
        if page is desktop:
            page.locator("#weekly-spending button").nth(1).hover()
        else:
            page.locator("#category-legend button").first.tap()
        page.screenshot(path=SPENDING_ARTIFACTS / screenshot, full_page=True)
        assert not errors, errors
        month.focus()
        expect(month).to_be_focused()
        assert month.evaluate("(el) => getComputedStyle(el).outlineStyle") == "solid"
        assert month.bounding_box()["height"] >= 44
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        month.blur()
        all_months = page.get_by_role("button", name="Tất cả")
        all_months.click()
        expect(all_months).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("heading", name="Chi tiêu theo tháng")).to_be_visible()
        expect(persona.get_by_role("heading", name=PROFILE["title"])).to_have_count(0)
        expect(persona.get_by_role("heading", name=ALL_TIME_PROFILE["title"])).to_be_visible()
        expect(page.locator("#weekly-spending li")).to_have_count(2)
        expect(page.locator("#recent-transactions li")).to_have_count(6)

    mobile.set_viewport_size({"width": 320, "height": 700})
    assert mobile.evaluate("document.documentElement.scrollWidth === innerWidth")
    mobile.get_by_role("button", name="Tháng này").click()
    current_month = mobile.evaluate("""() => new Intl.DateTimeFormat('sv-SE', {
        timeZone: 'Asia/Ho_Chi_Minh', year: 'numeric', month: '2-digit',
    }).format(new Date())""")
    expect(mobile.get_by_label("Tháng", exact=True)).to_have_value(current_month)

    mobile.get_by_label("Tháng", exact=True).fill("2026-07")
    expect(mobile.locator("#spending-period")).to_have_text("Tháng 07/2026")
    positive, negative = mobile.locator(".week-track").all()[:2]
    positive_bar = positive.locator("span").bounding_box()
    negative_bar = negative.locator("span").bounding_box()
    assert abs(positive_bar["y"] + positive_bar["height"] - negative_bar["y"]) < 1
    assert negative_bar["height"] > 0

    transaction = desktop.locator("#recent-transactions a").first
    transaction.focus()
    expect(transaction).to_be_focused()
    transaction.press("Enter")
    expect(desktop.get_by_role("heading", name="Chi tiết hóa đơn")).to_be_visible()
    assert desktop.locator("#result-total-vnd").inner_text().startswith("≈ 314.044")


def main():
    records = {}

    def save(database_url, owner, digest, result):
        record = {
            "id": RECEIPT_ID, "created_at": "2026-12-02T02:10:00Z",
            "transaction": result.transaction, "validation": result.validation, "tag": result.tag,
            "rows": result.rows,
        }
        records[owner] = record
        return record

    def history(database_url, owner, limit):
        return [records[owner]] if owner in records else []

    def detail(database_url, owner, receipt_id):
        record = records.get(owner)
        return record if record and record["id"] == receipt_id else None

    def update(database_url, owner, edited, previous):
        assert records[owner] == previous
        records[owner] = {
            **previous, "transaction": edited.transaction,
            "validation": edited.validation, "tag": edited.tag,
        }
        return records[owner]

    def spending(database_url, owner, month):
        sleep(0.35)
        if month == "2026-10":
            raise OperationalError
        if month == "2026-07" and owner in records:
            return [
                dict(receipt(1, 1, 100000), spend_date=date(2026, 7, 1)),
                dict(receipt(2, 8, -50000), spend_date=date(2026, 7, 8)),
            ]
        if month == "2026-08" and owner in records:
            tags = ("Food & Drinks", "Groceries", "Transportation", "Shopping")
            return [
                dict(receipt(number, 2, number * 5000, tag=tags[number % len(tags)],
                             merchant=f"Giao dịch {number:02}"),
                     spend_date=date(2026, 8, (number - 1) // 2 + 1))
                for number in range(36, 0, -1)
            ]
        if month not in (None, "2026-11") or owner not in records:
            return []
        saved = records[owner]
        rows = [
            dict(saved, spend_date=date(2026, 11, 29), transaction=saved["transaction"].model_dump()),
            receipt(21, 27, None, tag=None, merchant="Cửa hàng chưa xác định"),
            receipt(20, 22, 4.4, currency="USD", time="18:00", merchant="Bếp nhà"),
            receipt(19, 16, 155000, tag="Groceries", merchant="Siêu thị"),
            receipt(18, 7, 35000, time="12:30", merchant="Bếp nhà"),
            receipt(17, 2, 20000, item="Bánh quy", merchant="Tiệm bánh"),
        ]
        if month is None:
            rows.append(dict(receipt(16, 5, 15000, tag="Groceries"), spend_date=date(2026, 10, 5)))
        return rows

    sessions = {sha256(("a" * 43).encode()).digest(): UUID(int=11),
                sha256(("b" * 43).encode()).digest(): UUID(int=22)}
    with (
        patch("backend.account_db.session_user", side_effect=lambda db, digest: sessions.get(digest)),
        patch("backend.account_db.received_payment_requests", return_value=[]),
        patch("backend.bill_share_db.list_bill_records", return_value=[]),
        patch("backend.receipt_routes.analyze_receipt", analyze),
        patch("backend.db.save_receipt", save),
        patch("backend.db.list_receipts", history),
        patch("backend.db.get_receipt", detail),
        patch("backend.db.delete_receipt", lambda db, owner, receipt_id: records.pop(owner, None) is not None),
        patch("backend.db.update_receipt", update),
        patch("backend.db.spending_receipts", spending),
        patch("backend.main.daily_profile", side_effect=lambda url, owner, month, generate: generate()),
        patch("backend.spending.get_vnd_rate", return_value=(Decimal(25000), "2026-12-02")),
        patch("ai.openai_responses.httpx.post", side_effect=lambda url, **kwargs: generated_profile(
            PROFILE if len(json.loads(kwargs["json"]["input"])) == 3 else ALL_TIME_PROFILE,
        )),
        socket(AF_INET, SOCK_STREAM) as listener,
    ):
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(
            create_app(database_url="test", jev_key="test", supabase_url="https://example.supabase.co",
                       supabase_key="fixture", app_origin=url, openai_key="fixture"),
            log_level="error",
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                sleep(0.05)
            assert server.started, "FastAPI did not start"
            exercise(url)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    print("Chrome verified receipt scanning, private history, and the spending dashboard on desktop and mobile.")


if __name__ == "__main__":
    main()
