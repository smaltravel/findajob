from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
    )

    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    openrouter_model: str = Field(
        default="google/gemma-4-26b-a4b-it:free", alias="OPENROUTER_MODEL"
    )
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1", alias="OPENROUTER_BASE_URL"
    )
    google_api_key: str = Field(default="", alias="GOOGLE_API_KEY")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    google_model: str = Field(default="gemini-3.5-flash-lite", alias="GOOGLE_MODEL")
    google_base_url: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta",
        alias="GOOGLE_BASE_URL",
    )
    llm_provider: str = Field(default="", alias="LLM_PROVIDER")
    data_dir: Path = Field(default=REPO_ROOT / "data", alias="FINDAJOB_DATA_DIR")
    host: str = Field(default="127.0.0.1", alias="FINDAJOB_HOST")
    port: int = Field(default=8000, alias="FINDAJOB_PORT")
    ba_fetch_mode: str = Field(default="fixture", alias="BA_FETCH_MODE")

    @field_validator("data_dir", mode="before")
    @classmethod
    def resolve_data_dir(cls, value: str | Path) -> Path:
        path = Path(value)
        if not path.is_absolute():
            path = REPO_ROOT / path
        return path

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "findajob.db"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def profile_json_path(self) -> Path:
        return self.data_dir / "profile.json"

    @property
    def cv_schema_path(self) -> Path:
        return REPO_ROOT / "schemas" / "cv-schema.json"

    @property
    def google_key(self) -> str:
        return (self.google_api_key or self.gemini_api_key).strip()

    @property
    def resolved_llm_provider(self) -> str:
        explicit = self.llm_provider.strip().lower()
        if explicit in {"google", "openrouter"}:
            return explicit
        if self.google_key:
            return "google"
        return "openrouter"

    @property
    def llm_enabled(self) -> bool:
        if self.resolved_llm_provider == "google":
            return bool(self.google_key)
        return bool(self.openrouter_api_key.strip())

    @property
    def llm_model(self) -> str:
        if self.resolved_llm_provider == "google":
            return self.google_model
        return self.openrouter_model

    @property
    def llm_provider_label(self) -> str:
        if self.resolved_llm_provider == "google":
            return "Google AI Studio"
        return "OpenRouter"


settings = Settings()
