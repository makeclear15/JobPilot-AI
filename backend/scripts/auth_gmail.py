"""One-time Gmail OAuth desktop authorization helper."""

from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow

from app.core.config import get_settings
from app.services.gmail_service import GMAIL_SCOPES


def main() -> None:
    settings = get_settings()
    creds_path = Path(settings.gmail_credentials_path)
    if not creds_path.exists():
        raise FileNotFoundError(f"Missing Gmail OAuth file: {creds_path}")

    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), GMAIL_SCOPES)
    creds = flow.run_local_server(port=0)
    token_path = creds_path.parent / "gmail-token.json"
    token_path.write_text(creds.to_json(), encoding="utf-8")
    print(f"Gmail OAuth token saved to {token_path}")


if __name__ == "__main__":
    main()
