import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from core.db import init_db

if __name__ == "__main__":
    init_db()
    print("Database initialized successfully.")
