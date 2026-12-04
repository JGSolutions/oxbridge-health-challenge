"""Runtime configuration shared by the API surfaces."""

import os

from dotenv import load_dotenv

load_dotenv()

DATABASE_DSN = os.getenv("DATABASE_DSN", "dbname=health_approval")
