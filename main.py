"""Start the application: python -m uvicorn main:app --reload (then open http://127.0.0.1:8000/)"""
import os
from pathlib import Path

from movematch.api import create_app

# The SQLite database file is created and filled from movematch/seed.json on the first start.
# MOVEMATCH_SECURE_COOKIES=1 marks the session cookie as HTTPS-only (for a deployment behind HTTPS).
app = create_app(Path(os.environ.get("MOVEMATCH_DATABASE", Path(__file__).with_name("movematch.db"))),
                 secure_cookies=os.environ.get("MOVEMATCH_SECURE_COOKIES") == "1")
