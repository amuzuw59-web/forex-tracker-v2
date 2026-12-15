import os


def get_database_url():
    url = (
        os.environ.get("DATABASE_URL", "").strip()
        or os.environ.get("EXTERNAL_DATABASE_URL", "").strip()
    )

    if not url:
        raise RuntimeError(
            "Neither DATABASE_URL nor EXTERNAL_DATABASE_URL is configured."
        )

    return url


def database_is_configured():
    return bool(
        os.environ.get("DATABASE_URL", "").strip()
        or os.environ.get("EXTERNAL_DATABASE_URL", "").strip()
    )
