"""Application configuration."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "EM Situational Awareness System"
    api_version: str = "0.1.0"
    database_url: str = "sqlite:///./ems.db"
    redis_url: str = "redis://localhost:6379/0"
    data_dir: Path = Path(__file__).resolve().parents[2] / "data"
    static_dir: Path = Path(__file__).resolve().parents[2] / "frontend" / "static"
    enable_db_bootstrap: bool = True

    def model_post_init(self, __context):
        in_docker = Path("/.dockerenv").exists()
        project_root = Path(__file__).resolve().parents[2]
        if not in_docker and str(self.data_dir).replace("\\", "/") == "/data":
            self.data_dir = project_root / "data"
        if not in_docker and str(self.static_dir).replace("\\", "/") == "/static":
            self.static_dir = project_root / "frontend" / "static"
        if "@postgres:" in self.database_url and not in_docker:
            self.database_url = "sqlite:///./ems.db"
        if "redis://redis:" in self.redis_url and not in_docker:
            self.redis_url = "redis://localhost:6379/0"


settings = Settings()
