"""Exercise share-bill setup, clarification, review, and send in Chrome."""

from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, socket
from threading import Thread
from time import sleep
from unittest.mock import patch
from uuid import UUID

import uvicorn
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from psycopg import OperationalError

from backend.main import create_app
from backend.receipts import ReceiptScan
from test.test_accounts import ACCOUNT_COOKIE, USER
from test.test_bill_shares import FRIENDS, ITEMS, openai_response

ARTIFACTS = Path(".artifacts/browser/bill-share")
RECORD_ARTIFACTS = Path(".artifacts/browser/records")
CHRISTOPHER = UUID(int=39)


def main():
    receipt = ReceiptScan.model_validate({
        "rows": [{"id": "r1", "text": "Beef Pho 2.60 USD"}],
        "bill_item_amounts_vnd": [item["amount_vnd"] for item in ITEMS],
        "transaction": {
            "merchant_name": "Pho", "transaction_date": None, "transaction_time": None, "currency": "USD",
            "total_amount": 9.8, "total_amount_vnd": 245000,
            "items": [{"name": item["name"], "price": item["amount_vnd"] / 25000} for item in ITEMS],
        },
        "validation": {
            "status": "balanced", "items_sum": 9.8, "discount_amount": 0, "tax_amount": 0,
            "calculated_total": 9.8, "difference": 0,
        },
    })
    image = BytesIO()
    Image.new("RGB", (300, 400), "white").save(image, "PNG")
    upload = {"name": "receipt.png", "mimeType": "image/png", "buffer": image.getvalue()}

    def assess(url, *, headers, json, timeout):
        sleep(0.3)
        if "pizza" in json["input"]:
            return openai_response([], "Không tìm thấy pizza trên hóa đơn.")
        return openai_response()

    records = {}
    fail_next_save = True

    def save_record(db, owner, record_id, snapshot):
        nonlocal fail_next_save
        sleep(0.25)
        if fail_next_save:
            fail_next_save = False
            raise OperationalError
        record = {"id": record_id, "created_at": "2026-12-03T03:00:00Z"}
        records[owner, record_id] = {**record, "snapshot": snapshot}
        return record

    def list_records(db, owner, limit):
        return [
            {"id": record["id"], "created_at": record["created_at"],
             "merchant_name": record["snapshot"]["merchant_name"], "total_vnd": record["snapshot"]["total_vnd"]}
            for (user, _), record in records.items() if user == owner
        ][:limit]

    with ExitStack() as stack:
        archived_receipt = {
            "id": UUID(int=40), "created_at": "2026-12-03T03:00:00Z",
            "transaction": receipt.transaction, "validation": receipt.validation, "tag": None,
            "rows": receipt.rows,
        }
        mocks = {
            "backend.account_db.session_user": lambda db, digest: USER,
            "backend.account_db.profile": lambda db, user: {
                "user_id": USER, "display_name": "Payer", "bank_bin": "970403", "bank_account": "1234",
            },
            "backend.account_db.friends": lambda db, user: [*FRIENDS, {
                "user_id": CHRISTOPHER, "display_name": "Christopher Vuong Nguyen", "status": "friend", "has_qr": False,
            }],
            "backend.account_db.allow_social_action": lambda db, user: True,
            "backend.account_db.received_payment_requests": lambda db, user: [],
            "backend.db.list_receipts": lambda db, owner, limit: [archived_receipt],
            "backend.db.get_receipt": lambda db, owner, receipt_id: (
                archived_receipt if receipt_id == archived_receipt["id"] else None
            ),
            "backend.bill_share_db.save_bill_record": save_record,
            "backend.bill_share_db.list_bill_records": list_records,
            "backend.bill_share_db.get_bill_record": lambda db, owner, record_id: records.get((owner, record_id)),
            "backend.bill_share_db.delete_bill_record": lambda db, owner, record_id: (
                records.pop((owner, record_id), None) is not None
            ),
            "backend.receipt_routes.analyze_receipt": lambda image, key, **kwargs: receipt.model_copy(),
            "ai.openai_responses.httpx.post": assess,
        }
        for target, fn in mocks.items():
            stack.enter_context(patch(target, fn))
        send = stack.enter_context(patch(
            "backend.bill_shares.send_bill",
            side_effect=lambda db, owner, record_id, payments, snapshot: save_record(db, owner, record_id, snapshot),
        ))
        archive = stack.enter_context(patch("backend.db.save_receipt", return_value={
            "id": UUID(int=40), "created_at": "2026-12-03T03:00:00Z",
            "transaction": receipt.transaction, "validation": receipt.validation, "tag": None,
        }))
        listener = stack.enter_context(socket(AF_INET, SOCK_STREAM))
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        app = create_app(database_url="fixture", jev_key="fixture", supabase_url="https://example.supabase.co",
                         supabase_key="fixture", app_origin=origin, openai_key="fixture")
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                sleep(0.05)
            assert server.started
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            RECORD_ARTIFACTS.mkdir(parents=True, exist_ok=True)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chrome")
                errors = []
                for width, height, filename in ((1440, 900, "desktop.png"), (390, 844, "mobile.png")):
                    context = browser.new_context(viewport={"width": width, "height": height},
                                                  has_touch=width == 390, reduced_motion="reduce")
                    page = context.new_page()
                    page.on("pageerror", lambda failure: errors.append(str(failure)))
                    if width == 1440:
                        page.goto(f"{origin}/scan")
                        expect(page).to_have_url(f"{origin}/account")
                        expect(page.get_by_role("heading", name="Đăng nhập")).to_be_visible()
                    context.add_cookies([{"name": ACCOUNT_COOKIE, "value": "a" * 43, "url": origin}])
                    page.goto(f"{origin}/scan")
                    page.locator("#file-input").set_input_files(upload)
                    scan = page.get_by_role("button", name="Quét hóa đơn")
                    expect(scan).to_be_enabled()
                    share = page.get_by_role("button", name="Chia hóa đơn")
                    expect(share).to_be_hidden()
                    scan.click()
                    expect(page.get_by_text("Chưa lưu", exact=True)).to_be_visible()
                    expect(page.get_by_role("button", name="Lưu hóa đơn", exact=True)).to_be_visible()
                    expect(page.locator("#result-total-vnd")).to_contain_text("245.000")
                    expect(page.locator("#result-rows")).to_be_visible()
                    expect(page.locator("#result-rows")).to_contain_text("Beef Pho 2.60 USD")
                    if width == 390:
                        page.get_by_role("button", name="Lưu hóa đơn", exact=True).click()
                        expect(page.get_by_text("Đã lưu vào lịch sử")).to_be_visible()
                        expect(page.locator("#result-rows")).to_be_visible()
                    share.click()
                    expect(page.get_by_role("heading", name="Chia hóa đơn", exact=True)).to_be_focused()
                    panel = page.get_by_role("region", name="Chia hóa đơn")
                    description = panel.get_by_label("Ai đã gọi")
                    expect(description).to_be_hidden()
                    if width == 1440:
                        panel.get_by_label("Minh", exact=True).check()
                        panel.get_by_label("Nam", exact=True).check()
                    else:
                        panel.get_by_label("Tôi (người trả)").check()
                        expect(description).to_be_hidden()
                        panel.get_by_label("Christopher Vuong Nguyen").check()
                    suggest = panel.get_by_role("button", name="Xem cách chia")
                    if width == 1440:
                        description.fill("Minh ate pizza, Nam had pho.")
                        suggest.click()
                        expect(panel.get_by_text("Không tìm thấy pizza trên hóa đơn.")).to_be_visible()
                        expect(description).to_be_focused()
                        expect(panel.get_by_role("button", name="Gửi yêu cầu chuyển tiền")).to_be_hidden()
                    prompt = (
                        "Minh had beef pho and coffee, Nam had chicken pho and juice. We shared rolls."
                        if width == 1440 else
                        "Tôi ăn phở bò và cà phê, Christopher ăn phở gà và nước cam. Hai người chia nem cuốn."
                    )
                    description.fill(prompt)
                    expect(panel).not_to_contain_text("OpenAI")
                    expect(panel).not_to_contain_text("Jev")
                    suggest.click()
                    expect(panel.get_by_role("heading", name="Kiểm tra trước khi gửi")).to_be_focused()
                    expect(panel.get_by_text("125.000", exact=False)).to_be_visible()
                    expect(panel.get_by_text("120.000", exact=False)).to_be_visible()
                    expect(panel.get_by_text("Beef Pho · Iced Coffee · Spring Rolls (1/2)")).to_be_visible()
                    expect(panel.get_by_text("Nội dung chuyển khoản — Chia Chicken Pho")).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                    assert suggest.bounding_box()["height"] >= 44
                    if width == 1440:
                        description.fill(prompt + " Thanks.")
                        expect(panel.get_by_role("button", name="Gửi yêu cầu chuyển tiền")).to_be_hidden()
                        suggest.click()
                    expect(panel.get_by_role("button", name="Gửi yêu cầu chuyển tiền")).to_be_visible()
                    panel.get_by_role("button", name="Gửi yêu cầu chuyển tiền").scroll_into_view_if_needed()
                    page.screenshot(path=ARTIFACTS / filename)
                    send.assert_not_called()
                    if width == 390:
                        panel.get_by_role("button", name="Gửi yêu cầu chuyển tiền").click()
                        expect(panel.get_by_text("Đã gửi mã QR và lưu bản chia.")).to_be_visible()
                        send.assert_called_once()
                        assert send.call_args.args[3] == {CHRISTOPHER: (120000, "Chia Chicken Pho")}
                        expect(panel.get_by_role("button", name="Lưu bản chia", exact=True)).to_be_hidden()
                        expect(page.get_by_role("list", name="Bản chia đã lưu", exact=True)
                               .get_by_role("button", name="Pho", exact=False)).to_be_visible()
                    else:
                        save_button = panel.get_by_role("button", name="Lưu bản chia", exact=True)
                        save_button.click()
                        expect(panel.get_by_text("Đang lưu bản chia…")).to_be_visible()
                        expect(save_button).to_be_disabled()
                        expect(panel.get_by_text("Chưa thể truy cập dữ liệu tài khoản.")).to_be_visible()
                        save_button.click()
                        expect(panel.get_by_text("Đã lưu vào lịch sử bản chia.")).to_be_visible()
                    assert send.call_count == int(width == 390)
                    page.reload()
                    saved = page.get_by_role("list", name="Bản chia đã lưu", exact=True)
                    saved.get_by_role("button", name="Pho", exact=False).click()
                    record = page.get_by_role("dialog", name="Chi tiết bản chia")
                    expect(record.get_by_text("245.000", exact=False)).to_be_visible()
                    expect(record.get_by_text("Nội dung chuyển khoản — Chia Chicken Pho")).to_be_visible()
                    expect(record.get_by_role("button", name="Đóng")).to_be_focused()
                    assert record.evaluate("(dialog) => dialog.scrollWidth === dialog.clientWidth")
                    page.screenshot(path=RECORD_ARTIFACTS / filename)
                    record.get_by_role("button", name="Xóa bản chia").click()
                    removal = page.get_by_role("dialog", name="Xóa bản chia?")
                    expect(removal.get_by_role("button", name="Hủy")).to_be_focused()
                    page.keyboard.press("Escape")
                    expect(removal).to_be_hidden()
                    expect(record).to_be_visible()
                    record.get_by_role("button", name="Xóa bản chia").click()
                    removal.get_by_role("button", name="Xóa", exact=True).click()
                    expect(record).to_be_hidden()
                    expect(page.get_by_role("heading", name="Bản chia đã lưu")).to_be_focused()
                    expect(page.get_by_text("Đã xóa bản chia.")).to_be_visible()
                    page.reload()
                    expect(page.get_by_text("Chưa có bản chia đã lưu.")).to_be_visible()
                    assert send.call_count == int(width == 390)
                    assert archive.call_count == int(width == 390)
                    page.locator("#history-list button").first.click()
                    expect(page.get_by_text("Đã lưu vào lịch sử")).to_be_visible()
                    expect(page.get_by_role("button", name="Lưu hóa đơn", exact=True)).to_be_hidden()
                    share.click()
                    panel.get_by_label("Minh", exact=True).check()
                    panel.get_by_label("Nam", exact=True).check()
                    description.fill("Minh had beef pho and coffee, Nam had chicken pho and juice. We shared rolls.")
                    suggest.click()
                    expect(panel.get_by_role("heading", name="Kiểm tra trước khi gửi")).to_be_focused()
                    expect(panel.get_by_text("125.000", exact=False)).to_be_visible()
                    assert archive.call_count == int(width == 390)
                    context.close()
                assert not errors, errors
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    print("Chrome verified manual and send-time saving, persistent history, and removal on desktop and mobile.")


if __name__ == "__main__":
    main()
