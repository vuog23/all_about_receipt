"""Exercise the account page in Chrome with controlled provider and storage."""

import re
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from socket import AF_INET, SOCK_STREAM, socket
from threading import Thread
from time import sleep
from unittest.mock import patch
from uuid import UUID

import uvicorn
from playwright.sync_api import expect, sync_playwright

from backend.main import create_app
from test.test_accounts import FRIEND, PROVIDER_SESSION, USER

ARTIFACTS = Path(".artifacts/browser/account")


def main():
    sessions = {}
    profiles = {
        USER: {"user_id": USER, "display_name": "Thành viên", "phone": None, "bank_bin": None, "bank_account": None},
        FRIEND: {"user_id": FRIEND, "display_name": "Nguyễn Minh Anh · Tên hiển thị dài để kiểm tra trên điện thoại",
                 "phone": None, "bank_bin": None, "bank_account": None},
    }
    friends = []
    payments = []

    def update(db, user, **fields):
        profiles[user].update(fields)
        return profiles[user]

    def send(db, user, target):
        assert (user, target) == (USER, FRIEND)
        friends.append({**profiles[target], "status": "outgoing", "has_qr": False})
        return True

    def signup(self, endpoint, payload, params):
        sleep(0.25)
        return {"id": str(USER)} if endpoint == "signup" else PROVIDER_SESSION

    def start(db, user, digest, previous, age):
        sessions[digest] = user

    def save_payment(db, user, target, request_id, amount, note):
        assert (user, target, amount, note) == (USER, FRIEND, 150000, "Tiền cà phê")
        payments.append({
            "recipient": target, "id": request_id, "amount_vnd": amount, "note": note,
            "sender_name": profiles[user]["display_name"], "created_at": "2026-12-03T12:00:00Z",
            "bank_bin": profiles[user]["bank_bin"], "bank_account": profiles[user]["bank_account"],
        })
        return "sent"

    def inbox(db, user, request_id=None):
        return [row for row in payments if row["recipient"] == user and (request_id is None or row["id"] == request_id)]

    mocks = {
        "backend.auth.Auth.auth_request": signup,
        "backend.account_db.start_session": start,
        "backend.account_db.session_user": lambda db, digest: sessions.get(digest),
        "backend.account_db.end_session": lambda db, digest: sessions.pop(digest, None),
        "backend.account_db.profile": lambda db, user: profiles[user],
        "backend.account_db.update_profile": update,
        "backend.account_db.friends": lambda db, user: friends if user == USER else [],
        "backend.account_db.allow_social_action": lambda db, user: True,
        "backend.account_db.find_by_phone": lambda db, user, phone: [profiles[FRIEND]] if phone == "+84912345678" else [],
        "backend.account_db.request_friend": send,
        "backend.account_db.payment_details": lambda db, user, target: profiles[target] if user == target else None,
        "backend.account_db.create_payment_request": save_payment,
        "backend.account_db.received_payment_requests": inbox,
        "backend.bill_share_db.list_bill_records": lambda db, owner, limit: [],
        "backend.db.list_receipts": lambda db, owner, limit: [],
        "backend.db.spending_receipts": lambda db, owner, month: [],
    }

    with ExitStack() as stack:
        for target, function in mocks.items():
            stack.enter_context(patch(target, function))
        listener = stack.enter_context(socket(AF_INET, SOCK_STREAM))
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        app = create_app(
            database_url="fixture", jev_key="", supabase_url="https://example.supabase.co",
            supabase_key="fixture", app_origin=origin,
        )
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
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="chrome")
                desktop = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
                errors = []
                desktop.on("pageerror", lambda failure: errors.append(str(failure)))
                desktop.goto(f"{origin}/notifications")
                expect(desktop).to_have_url(f"{origin}/account")
                expect(desktop.get_by_role("heading", name="Đăng nhập")).to_be_visible()
                expect(desktop.locator("#account-header")).to_be_hidden()
                bounds = desktop.locator("#auth-panel").bounding_box()
                assert abs(bounds["y"] + bounds["height"] / 2 - 450) <= 1
                assert abs(bounds["x"] + bounds["width"] / 2 - 720) <= 1
                desktop.screenshot(path=ARTIFACTS / "sign-in.png")
                desktop.goto(f"{origin}/account?auth=failed")
                expect(desktop.get_by_text("Phiên xác nhận hết hạn", exact=False)).to_be_visible()
                desktop.get_by_role("button", name="Tạo tài khoản").click()
                expect(desktop.locator("#account-header")).to_be_hidden()
                desktop.get_by_label("Email").fill("friend@example.test")
                desktop.get_by_label("Mật khẩu", exact=True).fill("fixture password")
                desktop.get_by_role("button", name="Hiện mật khẩu").click()
                expect(desktop.get_by_label("Mật khẩu", exact=True)).to_have_attribute("type", "text")
                desktop.get_by_role("button", name="Ẩn mật khẩu").click()
                expect(desktop.get_by_label("Mật khẩu", exact=True)).to_have_attribute("type", "password")
                desktop.get_by_role("button", name="Tạo tài khoản", exact=True).click()
                expect(desktop.get_by_text("Đang xử lý…")).to_be_visible()
                expect(desktop.get_by_text("Kiểm tra hộp thư", exact=False)).to_be_visible()
                desktop.get_by_label("Email").fill("friend@example.test")
                desktop.get_by_label("Email").focus()
                assert desktop.get_by_label("Email").evaluate("(el) => getComputedStyle(el).outlineStyle") == "solid"
                desktop.get_by_label("Mật khẩu", exact=True).fill("fixture password")
                desktop.get_by_role("button", name="Đăng nhập", exact=True).click()
                expect(desktop).to_have_url(f"{origin}/")
                expect(desktop.get_by_role("heading", name="Trang chủ")).to_be_visible()
                desktop.get_by_role("link", name="Tài khoản", exact=True).click()
                expect(desktop.get_by_role("heading", name="Chào Thành viên")).to_be_visible()
                expect(desktop.get_by_role("navigation", name="Điều hướng").get_by_role("link")).to_have_count(5)
                desktop.route("**/api/v1/payment-requests", lambda route: route.fulfill(status=503), times=1)
                desktop.goto(f"{origin}/notifications")
                expect(desktop.get_by_role("heading", name="Thông báo")).to_be_visible()
                assert desktop.get_by_role("main").bounding_box()["width"] == desktop.locator(".topbar-inner").bounding_box()["width"]
                expect(desktop.get_by_role("status")).to_contain_text("Chưa tải được thông báo")
                desktop.get_by_role("button", name="Tải lại thông báo").click()
                expect(desktop.get_by_role("status")).to_have_text("Bạn chưa nhận được yêu cầu chuyển tiền nào.")
                desktop.get_by_role("link", name="Tài khoản").click()
                expect(desktop.get_by_role("heading", name="Hồ sơ cá nhân")).to_be_visible()
                expect(desktop.get_by_text("Bạn chưa có kết nối nào.")).to_be_visible()
                expect(desktop.get_by_text("Thêm tài khoản ngân hàng", exact=False)).to_be_visible()
                desktop.get_by_role("link", name="Thêm thông tin ngân hàng").click()
                expect(desktop.get_by_label("Mã BIN ngân hàng")).to_be_focused()
                desktop.get_by_label("Tên hiển thị").fill("Nguyễn Lan")
                desktop.get_by_label("Mã BIN ngân hàng").fill("970403")
                desktop.get_by_label("Số tài khoản").fill("0011012345678")
                desktop.get_by_role("button", name="Lưu hồ sơ").click()
                expect(desktop.get_by_text("Đã lưu hồ sơ.")).to_be_visible()
                expect(desktop.get_by_role("heading", name="Chào Nguyễn Lan")).to_be_visible()
                expect(desktop.get_by_role("link", name="Tải mã QR")).to_be_visible()
                expect(desktop.locator("#my-qr")).to_have_js_property("complete", True)
                assert desktop.locator("#my-qr").evaluate("(img) => img.naturalWidth") > 0
                desktop.get_by_label("Số điện thoại", exact=True).fill("0912345678")
                desktop.get_by_role("button", name="Tìm bạn").click()
                desktop.get_by_role("button", name="Kết bạn", exact=True).click()
                expect(desktop.get_by_text("Đã gửi lời mời kết bạn.")).to_be_visible()
                assert desktop.evaluate("document.documentElement.scrollWidth === innerWidth")
                desktop.screenshot(path=ARTIFACTS / "desktop.png", full_page=True)

                mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                cookie = "a" * 43
                sessions[sha256(cookie.encode()).digest()] = USER
                mobile.add_cookies([{"name": "account_session", "value": cookie, "url": origin}])
                page = mobile.new_page()
                page.on("pageerror", lambda failure: errors.append(str(failure)))
                page.goto(f"{origin}/account")
                shortcuts = page.get_by_role("navigation", name="Trong tài khoản")
                expect(shortcuts.get_by_role("link", name="QR nhận tiền")).to_have_attribute("href", "#qr-title")
                expect(page.get_by_role("list", name="Kết nối của bạn").get_by_text("Đang chờ phản hồi")).to_be_visible()
                expect(page.locator("#my-qr")).to_have_js_property("complete", True)
                assert page.locator("#my-qr").evaluate("(img) => img.naturalWidth") > 0
                assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                assert page.get_by_role("button", name="Tìm bạn").bounding_box()["height"] >= 44
                page.screenshot(path=ARTIFACTS / "mobile.png", full_page=True)
                page.set_viewport_size({"width": 320, "height": 720})
                assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                page.set_viewport_size({"width": 390, "height": 844})

                receipt_tab = mobile.new_page()
                receipt_tab.goto(origin)
                expect(receipt_tab.get_by_role("button", name="Đăng xuất")).to_have_count(0)
                spending_tab = mobile.new_page()
                spending_tab.goto(f"{origin}/spending")
                expect(spending_tab.get_by_role("button", name="Đăng xuất")).to_have_count(0)
                page.get_by_role("button", name="Đăng xuất").tap()
                expect(page.get_by_role("heading", name="Đăng nhập")).to_be_visible()
                expect(page.locator("#account-header")).to_be_hidden()
                page.set_viewport_size({"width": 320, "height": 480})
                assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                expect(page.get_by_role("button", name="Tạo tài khoản")).to_be_visible()
                assert page.locator("#auth-panel").bounding_box()["y"] >= 0
                page.set_viewport_size({"width": 390, "height": 844})
                expect(receipt_tab.get_by_role("heading", name="Đăng nhập")).to_be_visible()
                expect(spending_tab.get_by_role("heading", name="Đăng nhập")).to_be_visible()
                expect(page).to_have_url(f"{origin}/account")
                assert page.request.get(f"{origin}/api/v1/receipts").status == 401

                recipient_cookie = "b" * 43
                sessions[sha256(recipient_cookie.encode()).digest()] = FRIEND
                mobile.add_cookies([{"name": "account_session", "value": recipient_cookie, "url": origin}])
                with page.expect_response(lambda response: response.url.endswith("/api/v1/payment-requests")
                                          and response.ok):
                    page.goto(origin)
                expect(page.get_by_role("link", name="Thông báo", exact=True)).to_be_visible()

                friends[0]["status"] = "friend"
                desktop.reload()
                desktop.get_by_role("button", name="Yêu cầu chuyển tiền", exact=True).click()
                composer = desktop.get_by_role("dialog", name="Gửi yêu cầu chuyển tiền")
                expect(composer.get_by_label("Số tiền (VND)")).to_be_focused()
                composer.get_by_label("Số tiền (VND)").fill("150000")
                composer.get_by_label("Ghi chú chuyển khoản").fill("Tiền cà phê")
                composer.get_by_role("button", name="Gửi yêu cầu", exact=True).click()
                expect(desktop.get_by_text("Đã gửi yêu cầu chuyển tiền cho", exact=False)).to_be_visible()
                first_id = payments[0]["id"]
                payments.append({**payments[0], "id": UUID(int=103), "note": "Tiền ăn trưa", "amount_vnd": 60000})

                spending_tab.goto(f"{origin}/spending")
                two_new = "Thông báo, 2 yêu cầu chuyển tiền mới"
                expect(spending_tab.get_by_role("link", name=two_new, exact=True)).to_be_visible()
                receipt_tab.goto(f"{origin}/account")
                expect(receipt_tab.get_by_role("link", name=two_new, exact=True)).to_be_visible()
                page.bring_to_front()
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                notification = page.get_by_role("link", name=two_new, exact=True)
                expect(notification).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                notification.tap()
                expect(page).to_have_url(f"{origin}/notifications")
                notification_list = page.get_by_role("list", name="Yêu cầu chuyển tiền")
                expect(notification_list.get_by_role("link")).to_have_count(2)
                expect(page.locator("#payment-notifications")).to_have_attribute("aria-label", two_new)
                assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
                page.screenshot(path=ARTIFACTS / "notifications-mobile.png", full_page=True)
                notification_list.get_by_role("link", name=re.compile("Tiền cà phê")).tap()
                expect(page).to_have_url(f"{origin}/account?request={first_id}")
                request_row = page.get_by_role("listitem").filter(has_text="Tiền cà phê")
                expect(request_row).to_be_focused()
                expect(request_row.get_by_text("150.000", exact=False)).to_be_visible()
                one_new = "Thông báo, 1 yêu cầu chuyển tiền mới"
                expect(page.get_by_role("link", name=one_new, exact=True)).to_be_visible()
                expect(spending_tab.get_by_role("link", name=one_new, exact=True)).to_be_visible()
                expect(receipt_tab.get_by_role("link", name=one_new, exact=True)).to_be_visible()
                request_row.get_by_role("button", name="Mở mã QR").tap()
                received_qr = page.get_by_role("dialog", name="QR nhận tiền · Nguyễn Lan")
                expect(received_qr.get_by_text("150.000", exact=False)).to_be_visible()
                expect(received_qr.get_by_role("img")).to_be_visible()
                expect(received_qr.get_by_role("link", name="Tải mã QR")).to_be_visible()
                assert received_qr.get_by_role("img").evaluate("(img) => img.naturalWidth") > 0
                assert received_qr.evaluate("(dialog) => dialog.scrollWidth <= dialog.clientWidth")
                received_qr.get_by_role("button", name="Đóng").tap()
                page.get_by_role("link", name=one_new, exact=True).tap()
                expect(notification_list.get_by_role("link")).to_have_count(2)
                page.get_by_role("button", name="Chưa đọc").tap()
                expect(notification_list.get_by_role("link")).to_have_count(1)
                notification_list.get_by_role("link", name=re.compile("Tiền ăn trưa")).tap()
                expect(page.get_by_role("listitem").filter(has_text="Tiền ăn trưa")).to_be_focused()
                page.get_by_role("link", name="Thông báo", exact=True).tap()
                page.get_by_role("button", name="Chưa đọc").tap()
                expect(page.get_by_role("status")).to_have_text("Bạn đã xem hết thông báo mới.")
                desktop.get_by_role("button", name="Đăng xuất").click()
                expect(desktop.get_by_role("heading", name="Đăng nhập")).to_be_visible()
                assert not errors, errors
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    print("Chrome verified accounts, payment QR delivery, header notifications, and sign-out.")


if __name__ == "__main__":
    main()
