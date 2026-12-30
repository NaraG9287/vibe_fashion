"""이메일 기반 인증 라우트."""

import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from typing import Callable, Literal, TypeVar

from flask import Blueprint, current_app, g, redirect, render_template, request, session, url_for
from httpx import HTTPError, InvalidURL
from postgrest.exceptions import APIError
from supabase import ClientOptions, create_client
from supabase._sync.client import SupabaseException
from supabase_auth._sync.storage import SyncMemoryStorage
from supabase_auth.errors import AuthError

auth = Blueprint("auth", __name__)

_VIEW = TypeVar("_VIEW", bound=Callable)

# 주문 일시는 한국 표준시로 표시합니다.
KST = timezone(timedelta(hours=9))

MESSAGES = {
    "auth_unavailable": "인증 서비스에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "email_not_confirmed": "이메일 인증을 완료한 뒤 로그인해 주세요. 인증 메일을 확인해 주세요.",
    "invalid_credentials": "이메일 또는 비밀번호를 확인해 주세요.",
    "invalid_confirmation_link": "인증 링크가 올바르지 않거나 만료되었습니다.",
    "invalid_reset_link": "비밀번호 재설정 링크가 올바르지 않거나 만료되었습니다. 재설정 메일을 다시 요청해 주세요.",
    "login_required": "로그인이 필요합니다.",
    "session_expired": "로그인 세션이 만료되었습니다. 다시 로그인해 주세요.",
    "missing_fields": "이메일과 비밀번호를 모두 입력해 주세요.",
    "email_required": "이메일 주소를 입력해 주세요.",
    "password_required": "새 비밀번호를 입력해 주세요.",
    "email_confirmed": "이메일 인증이 완료되었습니다.",
    "login_success": "로그인되었습니다.",
    "email_login_success": "email로그인 성공",
    "kakao_login_success": "카카오 로그인 성공",
    "kakao_login_failed": "카카오 로그인에 실패했습니다. 다시 시도해 주세요.",
    "microsoft_login_success": "Microsoft 로그인 성공",
    "microsoft_login_failed": "Microsoft 로그인에 실패했습니다. 다시 시도해 주세요.",
    "callback_failed": "소셜 로그인에 실패했습니다. 다시 시도해 주세요.",
    "logout_success": "로그아웃되었습니다. 다시 이용하려면 로그인해 주세요.",
    "logout_failed": "서버 로그아웃을 완료하지 못했습니다. 다시 로그인해 주세요.",
    "reset_failed": "비밀번호를 변경하지 못했습니다. 재설정 링크를 다시 요청해 주세요.",
    "signup_failed": "회원가입 처리 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.",
    "signup_server_error": "Supabase 인증 서버에서 내부 오류(HTTP 500)가 발생했습니다. 프로젝트의 Auth/Postgres 로그를 확인해 주세요.",
    "signup_email_exists": "이 이메일로 회원가입을 진행할 수 없습니다. 로그인 또는 비밀번호 찾기를 이용해 주세요.",
    "signup_weak_password": "비밀번호가 안전하지 않습니다. 더 길고 추측하기 어려운 비밀번호를 입력해 주세요.",
    "signup_invalid_email": "이메일 주소를 확인해 주세요.",
    "signup_disabled": "현재 이메일 회원가입을 사용할 수 없습니다. 서비스 관리자에게 문의해 주세요.",
    "signup_email_rate_limited": "인증 메일 발송이 잠시 제한되었습니다. 잠시 후 다시 시도해 주세요.",
    "signup_email_not_authorized": "이 주소로 메일을 보낼 수 없습니다. 서비스 관리자에게 문의해 주세요.",
    "signup_validation_failed": "회원가입 요청이 거부되었습니다. 이메일·비밀번호와 Supabase의 허용 리디렉션 주소를 확인해 주세요.",
    "password_reset_email_sent": "비밀번호 재설정 안내 메일을 요청했습니다. 메일함을 확인해 주세요.",
    "password_reset_success": "비밀번호가 변경되었습니다. 새 비밀번호로 로그인해 주세요.",
    "password_change_success": "비밀번호가 변경되었습니다",
    "password_change_failed": "비밀번호를 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "password_change_forbidden": "이메일 인증 계정에서만 비밀번호를 변경할 수 있습니다.",
    "password_change_fields": "현재 비밀번호와 새 비밀번호를 모두 입력해 주세요.",
    "password_change_confirmation": "새 비밀번호 확인이 일치하지 않습니다.",
    "password_change_current": "현재 비밀번호가 일치하지 않습니다",
    "password_change_same": "새로운 비밀번호가 현재 비밀번호와 동일합니다",
    "password_change_csrf": "요청을 확인할 수 없습니다. 페이지를 새로고침한 뒤 다시 시도해 주세요.",
    "refund_success": "환불 신청이 완료되었습니다.",
    "signup_email_sent": "인증 메일을 보냈습니다. 메일함에서 인증을 완료해 주세요.",
}

_SIGNUP_ERROR_MAP = {
    "email_exists": "signup_email_exists",
    "user_already_exists": "signup_email_exists",
    "weak_password": "signup_weak_password",
    "email_address_invalid": "signup_invalid_email",
    "signup_disabled": "signup_disabled",
    "email_provider_disabled": "signup_disabled",
    "over_email_send_rate_limit": "signup_email_rate_limited",
    "email_address_not_authorized": "signup_email_not_authorized",
    "validation_failed": "signup_validation_failed",
    "unexpected_failure": "signup_server_error",
}


def login_required(view: _VIEW) -> _VIEW:
    """로그인하지 않은 사용자를 로그인 페이지로 안내합니다."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("auth.login", error="login_required"))
        return view(*args, **kwargs)

    return wrapped


def _site_url() -> str:
    return os.getenv("SITE_URL", "http://localhost:5000").rstrip("/")


def _client(options=None):
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
    if not url or not key:
        raise ValueError("Supabase 인증 설정이 없습니다.")
    if options is None:
        return create_client(url, key)
    return create_client(url, key, options=options)


def _render(template: str, **context):
    context["error_message"] = MESSAGES.get(request.args.get("error"))
    context["success_message"] = MESSAGES.get(request.args.get("success"))
    context["error_detail"] = None
    if (
        request.endpoint == "auth.signup"
        and request.args.get("error") in {"signup_failed", "signup_server_error"}
    ):
        details = []
        error_type = request.args.get("error_type", "")
        error_code = request.args.get("error_code", "")
        status = request.args.get("status", "")
        if error_type.isascii() and error_type.replace("_", "").isalnum():
            details.append(f"유형: {error_type}")
        if error_code.isascii() and error_code.replace("_", "").isalnum():
            details.append(f"코드: {error_code}")
        if status.isascii() and status.isdigit() and 400 <= int(status) <= 599:
            details.append(f"HTTP {status}")
        if details:
            context["error_detail"] = "진단 정보: " + ", ".join(details)
    return render_template(template, **context)


def _log_auth_error(exc: Exception, operation: str = "인증 요청") -> None:
    current_app.logger.error(
        "Supabase %s 실패 (오류 유형: %s, 상태 코드: %s, 오류 코드: %s)",
        operation,
        type(exc).__name__,
        getattr(exc, "status", "-"),
        getattr(exc, "code", "-"),
    )


def _discard_password_check_session(supabase) -> None:
    try:
        supabase.auth.sign_out({"scope": "local"})
    except (AuthError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        _log_auth_error(exc, "비밀번호 확인 세션 종료")


def _store_login(response, login_method: str, password_authenticated: bool = False) -> bool:
    user = getattr(response, "user", None)
    auth_session = getattr(response, "session", None)
    user_id = getattr(user, "id", None)
    access_token = getattr(auth_session, "access_token", None)
    refresh_token = getattr(auth_session, "refresh_token", None)
    expires_at = getattr(auth_session, "expires_at", None)
    if not user_id or not access_token or not refresh_token or not isinstance(expires_at, (int, float)):
        return False
    current_app.session_interface.regenerate(session)
    session.clear()
    session["user_id"] = str(user_id)
    session["email"] = getattr(user, "email", None)
    session["login_method"] = login_method
    identities = getattr(user, "identities", None) or []
    session["has_email_identity"] = password_authenticated or any(
        (identity.get("provider") if isinstance(identity, dict) else getattr(identity, "provider", None)) == "email"
        for identity in identities
    )
    session["access_token"] = access_token
    session["refresh_token"] = refresh_token
    session["expires_at"] = expires_at
    session["login_notice_pending"] = True
    return True


@auth.before_app_request
def prepare_user_client():
    if not session.get("user_id") or request.endpoint in {
        "auth.login", "auth.logout", "auth.callback", "auth.kakao_login",
        "auth.microsoft_login", "auth.signup", "auth.signup_complete",
        "auth.confirm_email", "auth.forgot_password", "auth.reset_password", "static",
    }:
        return None

    access_token = session.get("access_token")
    refresh_token = session.get("refresh_token")
    expires_at = session.get("expires_at")
    try:
        if not access_token or not refresh_token:
            raise ValueError("세션 토큰이 없습니다.")
        if not isinstance(expires_at, (int, float)) or expires_at <= time.time() + 30:
            response = _client().auth.refresh_session(refresh_token)
            refreshed = getattr(response, "session", None)
            user = getattr(response, "user", None)
            access_token = getattr(refreshed, "access_token", None)
            new_refresh_token = getattr(refreshed, "refresh_token", None)
            expires_at = getattr(refreshed, "expires_at", None)
            if (
                str(getattr(user, "id", "")) != session["user_id"]
                or not access_token
                or not new_refresh_token
                or not isinstance(expires_at, (int, float))
                or expires_at <= time.time()
            ):
                raise ValueError("갱신된 세션 정보가 올바르지 않습니다.")
            session["access_token"] = access_token
            session["refresh_token"] = new_refresh_token
            session["expires_at"] = expires_at
        g.supabase = _client(ClientOptions(
            headers={"Authorization": f"Bearer {access_token}"},
            auto_refresh_token=False,
            persist_session=False,
            storage=SyncMemoryStorage(),
        ))
    except (AuthError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        _log_auth_error(exc, "사용자 세션 확인")
        session.clear()
        return redirect(url_for("auth.login", error="session_expired"), code=303)
    return None


@auth.route("/auth/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return _render("auth/login.html")

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    if not email or not password:
        return redirect(url_for("auth.login", error="missing_fields"), code=303)

    try:
        response = _client().auth.sign_in_with_password(
            {"email": email, "password": password}
        )
    except AuthError as exc:
        error_code = getattr(exc, "code", None)
        if error_code == "email_not_confirmed" or "email not confirmed" in str(exc).lower():
            return redirect(
                url_for("auth.login", error="email_not_confirmed"), code=303
            )
        if error_code == "invalid_credentials":
            return redirect(
                url_for("auth.login", error="invalid_credentials"), code=303
            )
        _log_auth_error(exc)
        return redirect(url_for("auth.login", error="auth_unavailable"), code=303)
    except (HTTPError, InvalidURL, ValueError) as exc:
        _log_auth_error(exc)
        return redirect(url_for("auth.login", error="auth_unavailable"), code=303)

    if not _store_login(response, "email", password_authenticated=True):
        current_app.logger.error("Supabase 로그인 응답에 세션 정보가 없습니다.")
        return redirect(url_for("auth.login", error="auth_unavailable"), code=303)
    return redirect(
        url_for("auth.mypage", success="email_login_success"), code=303
    )


def _start_social_login(provider: Literal["kakao", "azure"], method: Literal["kakao", "microsoft"]):
    session.pop("social_code_verifier", None)
    session.pop("social_login_method", None)
    storage = SyncMemoryStorage()
    try:
        supabase = _client(ClientOptions(flow_type="pkce", storage=storage))
        if provider == "azure":
            response = supabase.auth.sign_in_with_oauth({
                "provider": "azure",
                "options": {"redirect_to": f"{_site_url()}/auth/callback", "scopes": "email"},
            })
        else:
            response = supabase.auth.sign_in_with_oauth({
                "provider": "kakao",
                "options": {"redirect_to": f"{_site_url()}/auth/callback"},
            })
        verifiers = [
            value for key, value in storage.storage.items()
            if key.endswith("-code-verifier")
        ]
        if len(verifiers) != 1 or not verifiers[0] or not response.url:
            current_app.logger.error("소셜 로그인 요청에 PKCE 정보가 없습니다.")
            return redirect(url_for("auth.login", error=f"{method}_login_failed"), code=303)
        session["social_code_verifier"] = verifiers[0]
        session["social_login_method"] = method
        return redirect(response.url, code=303)
    except (AuthError, HTTPError, InvalidURL, ValueError) as exc:
        _log_auth_error(exc, "소셜 로그인")
        return redirect(url_for("auth.login", error=f"{method}_login_failed"), code=303)


@auth.post("/auth/kakao")
def kakao_login():
    return _start_social_login("kakao", "kakao")


@auth.get("/auth/microsoft")
def microsoft_login():
    return _start_social_login("azure", "microsoft")


@auth.get("/auth/callback")
def callback():
    verifier = session.pop("social_code_verifier", None)
    method = session.pop("social_login_method", None)
    code = request.args.get("code", "").strip()
    if not verifier or method not in {"kakao", "microsoft"} or not code or request.args.get("error"):
        return redirect(url_for("auth.login", error="callback_failed"), code=303)

    try:
        response = _client().auth.exchange_code_for_session({
            "auth_code": code,
            "code_verifier": verifier,
        })
    except (AuthError, HTTPError, InvalidURL, ValueError) as exc:
        _log_auth_error(exc, "소셜 로그인")
        return redirect(url_for("auth.login", error="callback_failed"), code=303)
    if not _store_login(response, method):
        current_app.logger.error("소셜 로그인 응답에 세션 정보가 없습니다.")
        return redirect(url_for("auth.login", error="callback_failed"), code=303)
    session["social_login_success"] = method
    return redirect(url_for("auth.mypage"), code=303)


@auth.route("/auth/logout", methods=["GET", "POST"])
def logout():
    if request.method == "HEAD":
        return current_app.response_class(status=405, headers={"Allow": "GET, POST"})
    access_token = session.get("access_token")
    refresh_token = session.get("refresh_token")
    session.clear()

    if access_token and refresh_token:
        try:
            supabase = _client()
            supabase.auth.set_session(access_token, refresh_token)
            if request.method == "GET":
                supabase.auth.sign_out()
            else:
                supabase.auth.sign_out({"scope": "local"})
        except (AuthError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
            _log_auth_error(exc, "로그아웃")
            return redirect(url_for("auth.login", error="logout_failed"), code=303)

    return redirect(
        url_for("auth.login", success="logout_success"), code=303
    )


@auth.route("/auth/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        return _render("auth/signup.html")

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    if not email or not password:
        return redirect(url_for("auth.signup", error="missing_fields"), code=303)

    try:
        _client().auth.sign_up(
            {
                "email": email,
                "password": password,
                "options": {
                    "email_redirect_to": f"{_site_url()}/auth/confirm",
                },
            }
        )
    except (AuthError, HTTPError, InvalidURL, ValueError) as exc:
        _log_auth_error(exc, "회원가입")
        error_code = _SIGNUP_ERROR_MAP.get(
            getattr(exc, "code", None),
            "signup_failed",
        )
        error_params = {"error": error_code}
        if error_code in {"signup_failed", "signup_server_error"}:
            error_params["error_type"] = type(exc).__name__
            auth_error_code = getattr(exc, "code", None)
            if isinstance(auth_error_code, str):
                error_params["error_code"] = auth_error_code
            status = getattr(exc, "status", None)
            if isinstance(status, int) and not isinstance(status, bool):
                error_params["status"] = str(status)
        return redirect(url_for("auth.signup", **error_params), code=303)
    return redirect(
        url_for("auth.signup_complete", success="signup_email_sent"), code=303
    )


@auth.get("/auth/signup-complete")
def signup_complete():
    return _render("auth/signup_complete.html")


@auth.get("/auth/confirm")
def confirm_email():
    token_hash = request.args.get("token_hash", "").strip()
    token_type = request.args.get("type", "email")
    if not token_hash or token_type not in {"email", "signup"}:
        return redirect(
            url_for("auth.login", error="invalid_confirmation_link"), code=303
        )

    try:
        response = _client().auth.verify_otp(
            {"token_hash": token_hash, "type": token_type}
        )
    except (AuthError, HTTPError, InvalidURL, ValueError) as exc:
        _log_auth_error(exc)
        return redirect(
            url_for("auth.login", error="invalid_confirmation_link"), code=303
        )

    if not _store_login(response, "email"):
        current_app.logger.error("Supabase 인증 응답에 세션 정보가 없습니다.")
        return redirect(
            url_for("auth.login", error="invalid_confirmation_link"), code=303
        )
    return redirect(
        url_for("auth.mypage", success="email_confirmed"), code=303
    )


@auth.route("/auth/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "GET":
        return _render("auth/forgot_password.html")

    email = request.form.get("email", "").strip()
    if not email:
        return redirect(
            url_for("auth.forgot_password", error="email_required"), code=303
        )
    try:
        _client().auth.reset_password_for_email(
            email,
            options={"redirect_to": f"{_site_url()}/auth/reset-password"},
        )
    except (AuthError, HTTPError, InvalidURL, ValueError) as exc:
        _log_auth_error(exc)
        return redirect(
            url_for("auth.forgot_password", error="auth_unavailable"), code=303
        )
    return redirect(
        url_for(
            "auth.forgot_password",
            success="password_reset_email_sent",
        ),
        code=303,
    )


@auth.route("/auth/reset-password", methods=["GET", "POST"])
def reset_password():
    if request.method == "GET":
        return _render("auth/reset_password.html")

    password = request.form.get("password", "")
    access_token = request.form.get("access_token", "")
    refresh_token = request.form.get("refresh_token", "")
    if not password:
        return redirect(
            url_for("auth.reset_password", error="password_required"), code=303
        )
    if not access_token or not refresh_token:
        return redirect(
            url_for("auth.reset_password", error="invalid_reset_link"), code=303
        )

    session.clear()
    session["access_token"] = access_token
    session["refresh_token"] = refresh_token
    try:
        supabase = _client()
        supabase.auth.set_session(
            session["access_token"], session["refresh_token"]
        )
        supabase.auth.update_user({"password": password})
    except (AuthError, HTTPError, InvalidURL, ValueError) as exc:
        session.clear()
        _log_auth_error(exc)
        return redirect(
            url_for("auth.reset_password", error="reset_failed"), code=303
        )
    session.clear()
    return redirect(
        url_for("auth.login", success="password_reset_success"), code=303
    )


def _user_history(table, columns, action):
    """로그인 사용자의 내역을 최신순으로 조회합니다. 실패하면 None을 반환합니다."""
    try:
        rows = (
            g.supabase.table(table)
            .select(columns)
            .eq("profile_id", session["user_id"])
            .order("created_at", desc=True)
            .execute()
            .data
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        _log_auth_error(exc, action)
        return None
    for row in rows:
        row["created_at"] = datetime.fromisoformat(row["created_at"]).astimezone(KST)
    return rows


@auth.get("/mypage")
@login_required
def mypage():
    try:
        profiles = (
            g.supabase.table("profiles")
            .select("full_name,email,phone,role")
            .eq("id", session["user_id"])
            .limit(1)
            .execute()
            .data
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException) as exc:
        _log_auth_error(exc, "프로필 조회")
        return _render(
            "auth/mypage.html",
            profile=None,
            profile_error="프로필을 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ), 503
    if not profiles:
        return _render(
            "auth/mypage.html",
            profile=None,
            profile_error="프로필을 찾을 수 없거나 접근 권한이 없습니다.",
        ), 404

    show_admin_login_notice = (
        session.pop("login_notice_pending", False)
        and profiles[0].get("role") == "admin"
    )
    method = session.pop("social_login_success", None)
    has_email_identity = session.get("has_email_identity", False)
    if has_email_identity and not session.get("password_change_csrf"):
        session["password_change_csrf"] = secrets.token_urlsafe(32)
    if not session.get("refund_csrf"):
        session["refund_csrf"] = secrets.token_urlsafe(32)
    orders = _user_history(
        "orders",
        "id,order_number,created_at,total_amount,shipping_fee,status,"
        "items:order_items(product_name,color,size,quantity,price)",
        "주문 내역 조회",
    )
    refunds = _user_history(
        "refunds",
        "id,order_id,category,reason,created_at,amount,status,order:orders(order_number,status)",
        "환불 내역 조회",
    )
    for order in orders or []:
        if order["items"]:
            order["refund_subtotal"] = format(
                sum(Decimal(str(item["price"])) * item["quantity"] for item in order["items"]),
                "f",
            )
            order["refund_shipping"] = format(Decimal(str(order["shipping_fee"])), "f")
    pending_refunds = {
        str(refund["order_id"]): refund
        for refund in refunds or []
        if refund["status"] == "requested"
    }
    return _render(
        "auth/mypage.html",
        profile=profiles[0],
        show_admin_login_notice=show_admin_login_notice,
        orders=orders,
        refunds=refunds,
        pending_refunds=pending_refunds,
        social_success_message=MESSAGES.get(f"{method}_login_success"),
        has_email_identity=has_email_identity,
        password_change_csrf=session.get("password_change_csrf"),
        refund_csrf=session["refund_csrf"],
    )


@auth.post("/mypage/change-password")
@login_required
def change_password():
    if not session.get("has_email_identity", False):
        return redirect(url_for("auth.mypage", error="password_change_forbidden"), code=303)

    csrf_token = request.form.get("csrf_token", "")
    expected_token = session.get("password_change_csrf", "")
    if not expected_token or not secrets.compare_digest(csrf_token.encode(), expected_token.encode()):
        return redirect(url_for("auth.mypage", error="password_change_csrf"), code=303)

    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirmation = request.form.get("confirm_password", "")
    if not current_password or not new_password or not confirmation:
        return redirect(url_for("auth.mypage", error="password_change_fields"), code=303)
    if new_password != confirmation:
        return redirect(url_for("auth.mypage", error="password_change_confirmation"), code=303)
    if not session.get("email"):
        current_app.logger.error("비밀번호 변경에 필요한 사용자 이메일이 없습니다.")
        return redirect(url_for("auth.mypage", error="password_change_failed"), code=303)

    try:
        supabase = _client(ClientOptions(
            auto_refresh_token=False, persist_session=False, storage=SyncMemoryStorage()
        ))
        response = supabase.auth.sign_in_with_password({
            "email": session["email"],
            "password": current_password,
        })
    except AuthError as exc:
        if getattr(exc, "code", None) == "invalid_credentials":
            return redirect(url_for("auth.mypage", error="password_change_current"), code=303)
        _log_auth_error(exc, "비밀번호 확인")
        return redirect(url_for("auth.mypage", error="password_change_failed"), code=303)
    except (HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        _log_auth_error(exc, "비밀번호 확인")
        return redirect(url_for("auth.mypage", error="password_change_failed"), code=303)

    user = getattr(response, "user", None)
    auth_session = getattr(response, "session", None)
    access_token = getattr(auth_session, "access_token", None)
    refresh_token = getattr(auth_session, "refresh_token", None)
    expires_at = getattr(auth_session, "expires_at", None)
    if (
        str(getattr(user, "id", "")) != session["user_id"]
        or not access_token
        or not refresh_token
        or not isinstance(expires_at, (int, float))
        or expires_at <= time.time()
    ):
        current_app.logger.error("비밀번호 확인 응답의 사용자 또는 세션 정보가 올바르지 않습니다.")
        if access_token and refresh_token:
            _discard_password_check_session(supabase)
        return redirect(url_for("auth.mypage", error="password_change_failed"), code=303)

    if new_password == current_password:
        _discard_password_check_session(supabase)
        return redirect(url_for("auth.mypage", error="password_change_same"), code=303)

    _discard_password_check_session(supabase)
    try:
        user_client = _client(ClientOptions(
            auto_refresh_token=False, persist_session=False, storage=SyncMemoryStorage()
        ))
        restored = user_client.auth.set_session(session["access_token"], session["refresh_token"])
        restored_session = getattr(restored, "session", None)
        restored_user = getattr(restored, "user", None)
        access_token = getattr(restored_session, "access_token", None)
        refresh_token = getattr(restored_session, "refresh_token", None)
        expires_at = getattr(restored_session, "expires_at", None)
        if (
            str(getattr(restored_user, "id", "")) != session["user_id"]
            or not access_token
            or not refresh_token
            or not isinstance(expires_at, (int, float))
            or expires_at <= time.time()
        ):
            raise ValueError("복원된 사용자 세션 정보가 올바르지 않습니다.")
        session.update(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)
        user_client.auth.update_user({"password": new_password})
    except AuthError as exc:
        if getattr(exc, "code", None) == "weak_password":
            return redirect(url_for("auth.mypage", error="signup_weak_password"), code=303)
        if getattr(exc, "code", None) == "same_password":
            return redirect(url_for("auth.mypage", error="password_change_same"), code=303)
        _log_auth_error(exc, "비밀번호 변경")
        return redirect(url_for("auth.mypage", error="password_change_failed"), code=303)
    except (HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        _log_auth_error(exc, "비밀번호 변경")
        return redirect(url_for("auth.mypage", error="password_change_failed"), code=303)

    try:
        updated_session = user_client.auth.get_session()
        access_token = getattr(updated_session, "access_token", None)
        refresh_token = getattr(updated_session, "refresh_token", None)
        expires_at = getattr(updated_session, "expires_at", None)
        if not access_token or not refresh_token or not isinstance(expires_at, (int, float)) or expires_at <= time.time():
            raise ValueError("변경 후 세션 정보가 올바르지 않습니다.")
    except (AuthError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        _log_auth_error(exc, "비밀번호 변경 후 세션 확인")
        session.clear()
        return redirect(url_for("auth.login", success="password_reset_success"), code=303)

    session.update(access_token=access_token, refresh_token=refresh_token, expires_at=expires_at)
    session.pop("password_change_csrf", None)
    return redirect(url_for("auth.mypage", success="password_change_success"), code=303)
