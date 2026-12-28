"""Flask 애플리케이션을 생성합니다."""

import os
import secrets
from pathlib import Path

from cachelib import FileSystemCache
from dotenv import load_dotenv
from flask import Flask
from flask_session import Session


def create_app():
    # 프로젝트 폴더의 .env를 읽습니다. 이미 설정된 환경 변수는 덮어쓰지 않습니다.
    load_dotenv()
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
        MAX_CONTENT_LENGTH=4096,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )

    session_file_dir = Path(
        os.getenv(
            "SESSION_FILE_DIR",
            str(Path.home() / ".vibe_fashion" / "sessions"),
        )
    ).expanduser().resolve()
    project_root = Path(__file__).resolve().parent.parent
    if session_file_dir == project_root or project_root in session_file_dir.parents:
        raise ValueError("SESSION_FILE_DIR은 프로젝트 폴더 밖에 설정해야 합니다.")
    session_file_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(session_file_dir, 0o700)
    app.config.update(
        SESSION_TYPE="cachelib",
        SESSION_CACHELIB=FileSystemCache(
            str(session_file_dir),
            threshold=500,
            mode=0o600,
        ),
        SESSION_COOKIE_SECURE=os.getenv(
            "SITE_URL", "http://localhost:5000"
        ).startswith("https://"),
    )
    Session(app)

    from .routes.shop import shop
    from .routes.auth import auth

    app.register_blueprint(shop)
    app.register_blueprint(auth)
    return app
