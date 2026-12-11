"""Process entry point: uvicorn anveshak.api.main:app"""

from anveshak.api.app import create_app
from anveshak.core.common.config import Settings

app = create_app(Settings())
