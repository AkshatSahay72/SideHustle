import os
import socket
from pathlib import Path
from dotenv import load_dotenv

# Prefer IPv4 for httplib2 / googleapiclient (avoids WinError 10060 IPv6 hangs on Windows)
_ORIG_GETADDRINFO = socket.getaddrinfo

def _ipv4_preferred_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if family in (0, socket.AF_UNSPEC):
        try:
            res = _ORIG_GETADDRINFO(host, port, socket.AF_INET, type, proto, flags)
            if res:
                return res
        except socket.gaierror:
            pass
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

socket.getaddrinfo = _ipv4_preferred_getaddrinfo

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
GROQ_API_KEY = os.getenv("GROQ_API") or os.getenv("GROQ_API_KEY", "")
TARGET_SEARCH_QUERY = os.getenv("TARGET_SEARCH_QUERY", "Lex Fridman podcast deep insights full episode")
MAX_UPLOADS_PER_DAY = int(os.getenv("MAX_UPLOADS_PER_DAY", "3"))

# Hardware / Model Config
WHISPER_MODEL_SIZE = os.getenv("WHISPER_MODEL_SIZE", "small")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cuda")
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "float16")
CHUNK_DURATION_SECONDS = int(os.getenv("CHUNK_DURATION_SECONDS", "600"))  # 10 minutes

# TTS & Adaptive Male Narration Config (Chatterbox approved as default)
TTS_ENGINE = os.getenv("TTS_ENGINE", "chatterbox")
CHATTERBOX_PYTHON = ROOT_DIR / os.getenv("CHATTERBOX_PYTHON", ".venv_chatterbox/Scripts/python.exe")
CHATTERBOX_CACHE_DIR = ROOT_DIR / os.getenv("CHATTERBOX_CACHE_DIR", "models/chatterbox_cache")
CHATTERBOX_MODEL_VARIANT = os.getenv("CHATTERBOX_MODEL_VARIANT", "multilingual_v3")
CHATTERBOX_DEVICE = os.getenv("CHATTERBOX_DEVICE", "auto")
CHATTERBOX_MAX_VRAM_MB = float(os.getenv("CHATTERBOX_MAX_VRAM_MB", "4500"))
VOICE_REFERENCES_DIR = ROOT_DIR / "assets" / "voice_references"
MALE_ENGLISH_REF_WAV = Path(os.getenv("MALE_ENGLISH_REF_WAV", str(VOICE_REFERENCES_DIR / "male_english_reference.wav")))
MALE_HINDI_REF_WAV = Path(os.getenv("MALE_HINDI_REF_WAV", str(VOICE_REFERENCES_DIR / "male_hindi_reference.wav")))
