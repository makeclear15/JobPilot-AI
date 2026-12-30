"""One-time Gmail OAuth desktop authorization helper."""

import base64
import sys
from pathlib import Path
from typing import Optional

from google_auth_oauthlib.flow import InstalledAppFlow

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings, materialize_secret_files  # noqa: E402
from app.services.gmail_service import GMAIL_SCOPES  # noqa: E402


def _resolve_oauth_credentials_path(configured: str) -> Optional[Path]:
    """Locate gmail-oauth.json across configured path, CWD, backend dir, or repo root."""
    candidates = []
    if configured and configured.strip():
        candidates.append(Path(configured.strip()))
    candidates.extend(
        [
            Path("gmail-oauth.json"),
            BACKEND_DIR / "gmail-oauth.json",
            BACKEND_DIR.parent / "gmail-oauth.json",
        ]
    )
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            return candidate
    return None


def main() -> None:
    settings = get_settings()
    materialize_secret_files(settings)
    creds_path = _resolve_oauth_credentials_path(settings.gmail_credentials_path)
    if not creds_path:
        raise FileNotFoundError(
            "Missing Gmail OAuth client file (gmail-oauth.json). Set GMAIL_CREDENTIALS_PATH or GMAIL_OAUTH_B64."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), GMAIL_SCOPES)
    # access_type='offline' + prompt='consent' ensures Google issues a fresh refresh_token every time.
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    token_json = creds.to_json()
    token_path = creds_path.parent / "gmail-token.json"
    token_path.write_text(token_json, encoding="utf-8")

    b64_token = base64.b64encode(token_json.encode("utf-8")).decode("ascii")
    print(f"\nGmail OAuth token saved to: {token_path}")
    print("\nFor Render deployment, update environment variable GMAIL_TOKEN_B64 to:\n")
    print(b64_token)
    print(
        "\nTip: In Google Cloud Console -> Google Auth Platform -> Audience / OAuth consent screen, "
        "publish the app ('In production') so refresh tokens do not expire every 7 days."
    )


if __name__ == "__main__":
    main()
