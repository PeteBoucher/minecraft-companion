import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    llm_base_url: str = os.getenv("LLM_BASE_URL", "http://localhost:12434/engines/v1")
    llm_model: str = os.getenv("LLM_MODEL", "ai/ministral3")
    bot_name: str = os.getenv("BOT_NAME", "Steve")  # the account's in-game username
    call_name: str = os.getenv("BOT_CALL_NAME") or bot_name  # what players say to get his attention
    body_host: str = os.getenv("BODY_HOST", "127.0.0.1")
    body_port: int = int(os.getenv("BODY_PORT", "7790"))
    rcon_host: str = os.getenv("RCON_HOST", "127.0.0.1")
    rcon_port: int = int(os.getenv("RCON_PORT", "25575"))
    rcon_password: str = os.getenv("RCON_PASSWORD", "")
