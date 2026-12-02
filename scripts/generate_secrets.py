from __future__ import annotations

import secrets


def main() -> None:
    print(f"SECRET_KEY={secrets.token_urlsafe(48)}")
    print(f"POSTGRES_PASSWORD={secrets.token_urlsafe(36)}")
    print(f"POSTGRES_ADMIN_PASSWORD={secrets.token_urlsafe(36)}")
    print(f"TELEGRAM_WEBHOOK_SECRET={secrets.token_urlsafe(36)}")


if __name__ == "__main__":
    main()
