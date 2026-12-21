"""Create a separate deployment environment. Never copy development credentials."""

import os
import secrets
from pathlib import Path

path = Path(".env.production")
try:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
except FileExistsError:
    raise SystemExit("Keeping existing .env.production unchanged.") from None
with os.fdopen(fd, "w", encoding="utf-8") as f:
    f.write("SECRET_KEY=" + secrets.token_urlsafe(48) + "\n")
    f.write("""# Raw values only, no surrounding quotes. Optional integrations
GROQ_API_KEY=
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=
TELEGRAM_TOKEN=
TELEGRAM_USERNAME=
""")
print("Created .env.production. Keep a private backup of this file.")
