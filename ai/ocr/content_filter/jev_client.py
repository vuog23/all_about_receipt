"""Send TypeSafe Jev requests for receipt analysis."""

import json
import os
import shlex
from collections.abc import Collection
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

JEV_MODEL = "jev-latest"
_ENDPOINT = "https://api.typesafe.ai/v1/systemone"


class JevError(RuntimeError):
    """The Jev request failed or returned invalid decisions."""


def read_choice(
    answer: object,
    options: Collection[str],
    *,
    question: str,
    abstain: str,
    minimum_probability: float,
) -> str:
    """Validate a Jev Choice answer and abstain on weak evidence."""
    if not isinstance(answer, dict) or answer.get("type") != "choice":
        raise JevError(f"Missing or invalid Jev Choice answer for {question}.")
    choice = answer.get("choice")
    if not isinstance(choice, str) or choice not in options:
        raise JevError(f"Jev selected an unknown candidate for {question}.")
    if choice == abstain:
        return abstain
    probabilities = answer.get("probabilities")
    probability = probabilities.get(choice) if isinstance(probabilities, dict) else None
    if (
        isinstance(probability, bool)
        or not isinstance(probability, (int, float))
        or not 0 <= probability <= 1
    ):
        raise JevError(f"Missing or invalid Jev Choice probability for {question}.")
    return choice if probability >= minimum_probability else abstain


def load_jev_key(env_file: Path | None = None) -> str | None:
    """Read the TypeSafe key from the environment or the specified .env file."""
    if key := os.environ.get("TYPESAFE_API_KEY", "").strip():
        return key
    if env_file is None:
        return None
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return None
    for line in reversed(lines):
        name, _, value = line.partition("=")
        if name.strip().removeprefix("export ").strip() != "TYPESAFE_API_KEY":
            continue
        try:
            fields = shlex.split(value, comments=True)
        except ValueError:
            raise JevError("Invalid quoting for TYPESAFE_API_KEY in .env.") from None
        if len(fields) > 1:
            raise JevError("Expected one value for TYPESAFE_API_KEY in .env.")
        return (fields[0].strip() or None) if fields else None
    return None


def call_jev(payload: dict[str, object], api_key: str) -> dict[str, object]:
    """Submit a request and validate the returned answers envelope."""
    request = Request(
        _ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    if "assets" in payload:
        request.add_unredirected_header("TypeSafe-Danger-Zone-Images", "true")
    try:
        with urlopen(request, timeout=30) as response:
            result = json.load(response)
    except HTTPError as exc:
        raise JevError(f"TypeSafe Jev returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError) as exc:
        raise JevError("Could not reach TypeSafe Jev.") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise JevError("TypeSafe Jev returned invalid JSON.") from exc
    if not isinstance(result, dict) or not isinstance(result.get("answers"), dict):
        raise JevError("TypeSafe Jev returned no answers object.")
    return result["answers"]
