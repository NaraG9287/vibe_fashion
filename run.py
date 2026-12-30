"""개발용 서버 실행 파일."""

import os
from functools import wraps
from threading import Timer
from typing import Callable, TypeVar
import webbrowser

from flask import g, redirect, session, url_for
from httpx import HTTPError, InvalidURL
from postgrest.exceptions import APIError
from supabase._sync.client import SupabaseException

from app import create_app
from app.routes.auth import _log_auth_error, login_required

app = create_app()
_VIEW = TypeVar("_VIEW", bound=Callable)


def admin_required(view: _VIEW) -> _VIEW:
    """관리자 프로필을 가진 사용자만 접근할 수 있습니다."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return redirect(url_for("auth.login", error="login_required"))
        try:
            profiles = (
                g.supabase.table("profiles")
                .select("role")
                .eq("id", user_id)
                .limit(1)
                .execute()
                .data
            )
        except (APIError, HTTPError, InvalidURL, SupabaseException) as exc:
            _log_auth_error(exc, "관리자 권한 조회")
            return "관리자 권한을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.", 503
        if not profiles or profiles[0].get("role") != "admin":
            return "관리자 권한이 필요합니다.", 403
        return view(*args, **kwargs)

    return wrapped


@app.get("/admin")
@login_required
@admin_required
def admin():
    return "관리자 대시보드 (준비 중)"


if __name__ == "__main__":
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        browser_timer = Timer(1, webbrowser.open, args=("http://localhost:8080",))
        browser_timer.daemon = True
        browser_timer.start()
    app.run(host="127.0.0.1", port=8080)