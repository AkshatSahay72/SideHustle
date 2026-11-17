import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env file from project root
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(ROOT_DIR / ".env")

# Core Directories (strictly relative / local)
TEMP_DIR = ROOT_DIR / os.getenv("TEMP_DIR", "temp")
OUTPUT_DIR = ROOT_DIR / os.getenv("OUTPUT_DIR", "output")
CHROME_PROFILE_DIR = ROOT_DIR / os.getenv("CHROME_PROFILE_DIR", "chrome_profile")
LOGS_DIR = ROOT_DIR / "logs"

# Ensure runtime directories exist
for directory in (TEMP_DIR, OUTPUT_DIR, CHROME_PROFILE_DIR, LOGS_DIR):
    directory.mkdir(parents=True, exist_ok=True)

# API Keys & Target Config
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
TARGET_SEARCH_QUERY = os.getenv("TARGET_SEARCH_QUERY", "GTA 6 stream")
MAX_UPLOADS_PER_DAY = int(os.getenv("MAX_UPLOADS_PER_DAY", "3"))

# Hardware / Model Config
WHISPER_MODEL_SIZE = os.getenv("WHISPER_MODEL_SIZE", "small")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cuda")
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "float16")
CHUNK_DURATION_SECONDS = int(os.getenv("CHUNK_DURATION_SECONDS", "600"))  # 10 minutes
