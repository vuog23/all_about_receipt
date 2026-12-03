"""Share receipt text patterns between candidate generation and normalization."""

import re
import unicodedata

_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_YEAR = r"(?:19|20)\d{2}"
_MONTH_NAME = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
DATE_PATTERN = re.compile(
    rf"(?<![\w./-])(?:"
    rf"{_YEAR}\s*(?P<ymd>[-/.])\s*{_MONTH}\s*(?P=ymd)\s*{_DAY}|"
    rf"(?:{_DAY}\s*(?P<dmy>[-/])\s*{_MONTH}\s*(?P=dmy)|"
    rf"{_MONTH}\s*(?P<mdy>[-/])\s*{_DAY}\s*(?P=mdy))\s*(?:{_YEAR}|\d{{2}})|"
    rf"{_DAY}\s*\.\s*{_MONTH}\s*\.\s*{_YEAR}|"
    rf"(?:ngay\s+)?{_DAY}\s+thang\s+{_MONTH}(?:\s+nam|,)?\s+{_YEAR}|"
    rf"{_DAY}\s+{_MONTH_NAME}\s+{_YEAR}|{_MONTH_NAME}\s+{_DAY},?\s+{_YEAR}|"
    rf"{_DAY}\s*{_MONTH_NAME}\s*['’]\s*\d{{2}}"
    rf")(?![\d]|[./-]\s*\d)"
)
COMBINED_VAT_TOTAL = re.compile(r"\bvat\s+ttl\b")
DISCOUNT_LABEL = re.compile(
    r"^[−-]?\s*(?:(?:total|order|transaction|line)\s+)?"
    r"(?:discount|(?:e[ -]?code\s+)?coupon|giam gia|chiet khau|tong giam gia)\b"
)
SUBTOTAL_LABEL = re.compile(
    r"^(?:sub[ -]?total|net (?:amount|total|ttl)|pre[- ]tax total|total (?:before|excl\.?|excluding) (?:tax|vat)|"
    r"tam tinh|tong tam tinh|(?:tong |cong )?tien hang|(?:tong |cong )?tien truoc (?:thue|vat)|"
    r"tong chua (?:co )?(?:thue|vat))\b"
)
TAX_LABEL = re.compile(
    r"^(?:(?:(?:total|sales|state|local|city|incl\.?|included|tong)\s+)?"
    r"(?:tax|(?:tien )?vat|tva|gst|hst|pst|qst|(?:tien )?thue)(?:\s+gtgt)?)(?!\s+(?:id|no|number|code|"
    r"invoice|registration|reg\.?|rate|suat|base|taxable|exclusive|exempt|before)\b)\b"
    r"|^(?:incl\.?|including|includes|of which|trong do|da bao gom)\s+(?:vat|tva|tax|thue)\b"
)
TAX_RATE = re.compile(r"\b\d+(?:[.,]\d+)?\s*%")
INCLUDED_TAX = re.compile(
    r"\b(?:inc(?:l|luded|lusive)?\.?|included|includes|including|inclusive of|"
    r"of which|trong do|da bao gom|da gom)\b"
)
TIME_PATTERN = re.compile(
    r"(?<![\d:])(?:(?:[01]?\d|2[0-3])\s*(?::\s*[0-5]\d(?:\s*:\s*[0-5]\d)?|h\s*[0-5]\d)"
    r"(?:\s*(?:am|pm)\b)?|(?:0?[1-9]|1[0-2])\.[0-5]\d\s*(?:am|pm)\b)"
    r"(?!\d|\s*:|[.,]\d)"
)


def fold_receipt_text(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold()).replace("đ", "d")
    return " ".join(
        "".join(char for char in folded if not unicodedata.combining(char)).split()
    )
