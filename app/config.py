from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://seatlock:seatlock@localhost:5432/seatlock"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
