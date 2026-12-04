from pathlib import Path
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / '.env', extra='ignore')
    database_url: str = 'sqlite+aiosqlite:///./workshop.db'
    render: bool = False
    cookie_secure: bool = False
    llm_mode: Literal['demo', 'api', 'session'] = 'session'
    llm_api_key: str = ''
    llm_base_url: str = 'https://api.openai.com/v1'
    llm_model: str = 'gpt-4o-mini'
    business_file: Path = ROOT / 'business.json'

    llm_allowed_hosts: str = 'api.openai.com,api.deepseek.com,openrouter.ai,api.groq.com,api.mistral.ai'
    # Public, user-requested MVP demo accounts; disable before real use.
    demo_mode: bool = True
    password_reset_mode: Literal['demo', 'random'] = 'demo'
    # Emergency login only when no persisted user has the admin role.
    admin_login: str = 'admin'
    admin_password: str = 'admin12345'
    user_login: str = 'user0'
    user_password: str = 'user0123'
