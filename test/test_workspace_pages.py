import re
from unittest import TestCase
from unittest.mock import patch

from test.workspace_fixture import USER, workspace_client


class WorkspacePageTests(TestCase):
    def setUp(self):
        self.client = workspace_client()
        self.enterContext(patch("backend.account_db.session_user", return_value=USER))

    def test_notifications_have_a_direct_page(self):
        response = self.client.get('/notifications')
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['cache-control'])
        self.assertIn('id="notification-inbox"', response.text)

    def test_every_page_uses_the_same_order_and_marks_the_current_page(self):
        paths = ['/', '/notifications', '/scan', '/spending', '/account']
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                nav = re.search(r'<nav class="workspace-nav"[^>]*>(.*?)</nav>', response.text, re.DOTALL)
                self.assertIsNotNone(nav)
                self.assertEqual(re.findall(r'<a [^>]*href="([^"]+)"', nav[1]), paths)
                self.assertEqual(re.findall(r'<a [^>]*href="([^"]+)"[^>]*aria-current="page"', nav[1]), [path])

    def test_home_and_scanner_have_separate_entry_points(self):
        home = self.client.get('/')
        scan = self.client.get('/scan')
        self.assertIn('<h1 id="home-title">Trang chủ</h1>', home.text)
        self.assertNotIn('id="file-input"', home.text)
        self.assertEqual(scan.status_code, 200)
        self.assertIn('id="file-input"', scan.text)
        self.assertIn('no-store', scan.headers['cache-control'])

    def test_legacy_receipt_link_opens_the_scanner(self):
        receipt_id = '12345678-1234-1234-1234-123456789abc'
        response = self.client.get('/', params={'receipt': receipt_id}, follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers['location'], f'/scan?receipt={receipt_id}')
