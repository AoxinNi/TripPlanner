# Default credentials from README (override via env vars or CLI flags)
import os


DEFAULT_API_KEY = os.environ.get("KUAIPAO_API_KEY", "sk-A6SvyRak1vCzVDdFGTDE9nFRwbNlHPfKFMhogzp9NylbTX5o")
DEFAULT_BASE_URL = os.environ.get("KUAIPAO_BASE_URL", "https://kuaipao.ai/v1")
DEFAULT_MODEL = os.environ.get("KUAIPAO_MODEL", "gpt-5.4")