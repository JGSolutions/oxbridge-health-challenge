"""Settings that come from the environment when the API is hosted.

Local runs keep the defaults, so nothing here changes how the app behaves
under ``uvicorn --reload`` against a local database.
"""

import os


def _setting(name: str, default: str) -> str:
    return os.getenv(name, default).strip()


# "development" on a laptop, "production" in a deployed task.
APP_ENV = _setting("APP_ENV", "development").lower()
IS_PRODUCTION = APP_ENV == "production"

# The local identity stub accepts unsigned '<subject>|<role>' tokens. There is
# no other mode yet; app.auth refuses to serve production with this one.
AUTH_MODE = _setting("AUTH_MODE", "dev-stub").lower()
