"""Test-wide setup.

Never load the developer's repo-root .env during tests (app/core/env.py). It may hold a
real DATABASE_URL (e.g. Neon); some live tests downgrade or wipe the database they are
given. Tests use only variables set explicitly (CI sets them in the workflow).
"""

import os

os.environ["AQARAI_LOAD_DOTENV"] = "0"
