import json
import unittest
from base64 import b64decode
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from ai.ocr.content_filter.jev_client import JevError
from ai.ocr.jev_image import receipt_photo_context
from ai.ocr.tag_assignment.spending_tags import request_receipt_tag


def tag_receipt_image(image: bytes, *, api_key: str) -> str:
    return request_receipt_tag(dict(receipt_photo_context(image)), api_key)


class ReceiptImageTaggingTests(unittest.TestCase):
    def test_sends_one_image_choice_and_returns_the_spending_tag(self) -> None:
        source = BytesIO()
        Image.new("RGB", (240, 1700), "white").save(source, format="WEBP")
        answer = b'{"answers":{"receipt_tag":{"type":"choice","choice":"Groceries","probabilities":{"Groceries":0.95}}}}'
        with patch("ai.ocr.content_filter.jev_client.urlopen", return_value=BytesIO(answer)) as send:
            self.assertEqual(tag_receipt_image(source.getvalue(), api_key="test-only"), "Groceries")
        send.assert_called_once()
        request = send.call_args.args[0]
        self.assertEqual(request.get_header("Typesafe-danger-zone-images"), "true")
        payload = json.loads(request.data)
        self.assertEqual(list(payload["state"]), ["photo"])
        asset = payload["assets"][payload["state"]["photo"]]
        with Image.open(BytesIO(b64decode(asset["data_base64"]))) as photo:
            self.assertEqual(photo.format, "JPEG")
            self.assertEqual(photo.size, (280, 1568))
        self.assertEqual(list(payload["questions"]), ["receipt_tag"])
        question = payload["questions"]["receipt_tag"]
        self.assertEqual(question["type"], "choice")
        self.assertIn("`photo`", question["instructions"])
        self.assertEqual(len(question["criteria"]), 21)

    def test_rejects_an_invalid_image_before_contacting_jev(self) -> None:
        with (
            patch("ai.ocr.content_filter.jev_client.urlopen") as send,
            self.assertRaisesRegex(JevError, "readable receipt image"),
        ):
            tag_receipt_image(b"invalid image", api_key="test-only")
        send.assert_not_called()
