import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from supabase import create_client
from supabase_auth.errors import AuthApiError

from app import create_app


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.session_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.session_dir.cleanup)
        self.env = patch.dict("os.environ", {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_PUBLISHABLE_KEY": "test-key",
            "SITE_URL": "https://fashion.example",
            "SESSION_FILE_DIR": self.session_dir.name,
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.create_client = patch("app.routes.auth.create_client").start()
        self.addCleanup(patch.stopall)
        self.supabase = self.create_client.return_value
        app = create_app()
        app.config.update(TESTING=True, SECRET_KEY="test-key")
        self.client = app.test_client()

    @staticmethod
    def auth_response():
        return SimpleNamespace(
            user=SimpleNamespace(id="user-1", email="member@example.com"),
            session=SimpleNamespace(
                access_token="access-token",
                refresh_token="refresh-token",
            ),
        )

    def test_auth_forms_use_bootstrap_and_show_korean_query_messages(self):
        for path in ("/auth/login", "/auth/signup", "/auth/forgot-password", "/auth/reset-password"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn("form-control", response.get_data(as_text=True))
        response = self.client.get("/auth/login?error=email_not_confirmed")
        html = response.get_data(as_text=True)
        self.assertIn("이메일 인증을 완료한 뒤 로그인해 주세요", html)
        self.assertIn('class="alert alert-danger"', html)
        self.assertIn('href="/auth/signup"', html)

    def test_signup_sends_confirmation_redirect_and_shows_completion(self):
        response = self.client.post(
            "/auth/signup",
            data={"email": "member@example.com", "password": "test-password"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("/auth/signup-complete?success=signup_email_sent", response.location)
        self.supabase.auth.sign_up.assert_called_once_with({
            "email": "member@example.com",
            "password": "test-password",
            "options": {"email_redirect_to": "https://fashion.example/auth/confirm"},
        })
        completion = self.client.get(response.location)
        self.assertIn("인증 메일을 보냈습니다", completion.get_data(as_text=True))
        self.assertIn('class="alert alert-success"', completion.get_data(as_text=True))

    def test_signup_uses_localhost_default_site_url(self):
        with patch.dict("os.environ", {}, clear=True):
            with patch("app.routes.auth._client", return_value=self.supabase):
                response = self.client.post(
                    "/auth/signup",
                    data={"email": "member@example.com", "password": "test-password"},
                )
        self.assertEqual(response.status_code, 303)
        self.supabase.auth.sign_up.assert_called_once_with({
            "email": "member@example.com",
            "password": "test-password",
            "options": {
                "email_redirect_to": "http://localhost:5000/auth/confirm",
            },
        })

    def test_signup_weak_password_gets_specific_korean_message(self):
        self.supabase.auth.sign_up.side_effect = AuthApiError(
            "Password is too weak", 422, "weak_password"
        )
        response = self.client.post(
            "/auth/signup",
            data={"email": "member@example.com", "password": "short"},
        )
        self.assertIn("error=signup_weak_password", response.location)
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("비밀번호가 안전하지 않습니다", page)

    def test_signup_service_failure_logs_safe_supabase_code(self):
        self.supabase.auth.sign_up.side_effect = AuthApiError(
            "SMTP delivery failed", 500, "unexpected_failure"
        )
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.post(
                "/auth/signup",
                data={"email": "member@example.com", "password": "test-password"},
            )
        self.assertIn("error=signup_server_error", response.location)
        self.assertIn("error_code=unexpected_failure", response.location)
        self.assertIn("status=500", response.location)
        log_output = "\n".join(logs.output)
        self.assertIn("상태 코드: 500", log_output)
        self.assertIn("오류 코드: unexpected_failure", log_output)
        self.assertNotIn("member@example.com", log_output)
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("Supabase 인증 서버에서 내부 오류(HTTP 500)", page)
        self.assertIn("코드: unexpected_failure, HTTP 500", page)

    def test_login_rejects_unconfirmed_email_with_requested_error_code(self):
        self.supabase.auth.sign_in_with_password.side_effect = AuthApiError(
            "Email not confirmed", 400, "email_not_confirmed"
        )
        response = self.client.post(
            "/auth/login",
            data={"email": "member@example.com", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("error=email_not_confirmed", response.location)

    def test_login_stores_tokens_server_side_and_opens_mypage(self):
        self.supabase.auth.sign_in_with_password.return_value = self.auth_response()
        response = self.client.post(
            "/auth/login",
            data={"email": "member@example.com", "password": "test-password"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/mypage?success=email_login_success")
        cookie = response.headers["Set-Cookie"]
        self.assertNotIn("access-token", cookie)
        self.assertNotIn("refresh-token", cookie)
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["user_id"], "user-1")
            self.assertEqual(flask_session["login_method"], "email")
            self.assertEqual(flask_session["access_token"], "access-token")
            self.assertEqual(flask_session["refresh_token"], "refresh-token")
        nav = self.client.get("/mypage").get_data(as_text=True)
        self.assertLess(nav.index("이메일 로그인"), nav.index("로그아웃"))
        response = self.client.get(response.location)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("email로그인 성공", html)
        self.assertNotIn("카카오 로그인 성공", html)
        self.assertIn("마이페이지", html)
        self.assertIn('class="btn btn-dark mt-3" href="/"', html)
        self.assertIn("홈으로 이동", html)

    def test_kakao_pkce_login_uses_server_side_verifier_and_session(self):
        page = self.client.get("/auth/login").get_data(as_text=True)
        self.assertIn('action="/auth/kakao"', page)
        self.assertIn("카카오 로그인", page)

        with patch("app.routes.auth.create_client", wraps=create_client):
            start = self.client.post("/auth/kakao")
        self.assertEqual(start.status_code, 303)
        query = parse_qs(urlsplit(start.location).query)
        self.assertEqual(query["provider"], ["kakao"])
        self.assertEqual(query["redirect_to"], ["https://fashion.example/auth/callback"])
        self.assertEqual(query["code_challenge_method"], ["s256"])
        with self.client.session_transaction() as flask_session:
            verifier = flask_session["social_code_verifier"]
        self.assertNotIn(verifier, start.headers["Set-Cookie"])

        self.supabase.auth.exchange_code_for_session.return_value = self.auth_response()
        response = self.client.get("/auth/callback?code=auth-code")
        self.assertEqual(response.location, "/mypage")
        self.supabase.auth.exchange_code_for_session.assert_called_once_with({
            "auth_code": "auth-code",
            "code_verifier": verifier,
        })
        self.assertNotIn("access-token", response.headers["Set-Cookie"])
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["user_id"], "user-1")
            self.assertEqual(flask_session["email"], "member@example.com")
            self.assertEqual(flask_session["login_method"], "kakao")
            self.assertEqual(flask_session["access_token"], "access-token")
            self.assertNotIn("social_code_verifier", flask_session)
        html = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("카카오 로그인 성공", html)
        self.assertLess(html.index("카카오 로그인"), html.index("로그아웃"))
        self.assertNotIn("email로그인 성공", html)
        replay = self.client.get("/auth/callback?code=auth-code")
        self.assertIn("error=callback_failed", replay.location)
        self.supabase.auth.exchange_code_for_session.assert_called_once()

    def test_kakao_callback_rejects_unsolicited_and_failed_requests(self):
        response = self.client.get("/auth/callback?code=unsolicited")
        self.assertIn("error=callback_failed", response.location)
        self.supabase.auth.exchange_code_for_session.assert_not_called()
        with self.client.session_transaction() as flask_session:
            flask_session["social_code_verifier"] = "verifier"
            flask_session["social_login_method"] = "kakao"
        response = self.client.get("/auth/callback?error=access_denied")
        self.assertIn("error=callback_failed", response.location)
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("social_code_verifier", flask_session)
        self.assertIn("소셜 로그인에 실패했습니다", self.client.get(response.location).get_data(as_text=True))

    def test_kakao_callback_reports_exchange_errors(self):
        with self.client.session_transaction() as flask_session:
            flask_session["social_code_verifier"] = "verifier"
            flask_session["social_login_method"] = "kakao"
        self.supabase.auth.exchange_code_for_session.side_effect = AuthApiError(
            "failed", 400, "bad_code_verifier"
        )
        with self.assertLogs("app", level="ERROR"):
            response = self.client.get("/auth/callback?code=bad-code")
        self.assertIn("error=callback_failed", response.location)
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("social_code_verifier", flask_session)

    def test_microsoft_login_uses_pkce_shared_callback_and_email(self):
        page = self.client.get("/auth/login").get_data(as_text=True)
        self.assertIn('href="/auth/microsoft"', page)
        with patch("app.routes.auth.create_client", wraps=create_client):
            start = self.client.get("/auth/microsoft")
        self.assertEqual(start.status_code, 303)
        query = parse_qs(urlsplit(start.location).query)
        self.assertEqual(query["provider"], ["azure"])
        self.assertEqual(query["scopes"], ["email"])
        self.assertEqual(query["redirect_to"], ["https://fashion.example/auth/callback"])
        self.assertEqual(query["code_challenge_method"], ["s256"])
        with self.client.session_transaction() as flask_session:
            verifier = flask_session["social_code_verifier"]
            self.assertEqual(flask_session["social_login_method"], "microsoft")
        self.assertNotIn(verifier, start.headers["Set-Cookie"])
        self.supabase.auth.exchange_code_for_session.return_value = self.auth_response()
        response = self.client.get("/auth/callback?code=auth-code")
        self.assertEqual(response.location, "/mypage")
        self.supabase.auth.exchange_code_for_session.assert_called_once_with({
            "auth_code": "auth-code", "code_verifier": verifier,
        })
        self.assertNotIn("access-token", response.headers["Set-Cookie"])
        self.assertNotIn("refresh-token", response.headers["Set-Cookie"])
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["user_id"], "user-1")
            self.assertEqual(flask_session["email"], "member@example.com")
            self.assertEqual(flask_session["login_method"], "microsoft")
        page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("Microsoft 로그인 성공", page)
        self.assertLess(page.index('aria-label="로그인 수단">Microsoft 로그인'), page.index("로그아웃"))
        self.assertNotIn("Microsoft 로그인 성공", self.client.get("/mypage").get_data(as_text=True))

    def test_get_logout_revokes_supabase_session_and_redirects_home(self):
        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = "user-1"
            flask_session["email"] = "member@example.com"
            flask_session["access_token"] = "access-token"
            flask_session["refresh_token"] = "refresh-token"
        response = self.client.get("/auth/logout")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/")
        self.supabase.auth.set_session.assert_called_once_with("access-token", "refresh-token")
        self.supabase.auth.sign_out.assert_called_once_with()
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("user_id", flask_session)
            self.assertNotIn("email", flask_session)
            self.assertNotIn("access_token", flask_session)

    def test_get_logout_surfaces_failure_and_clears_session(self):
        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = "user-1"
            flask_session["access_token"] = "access-token"
            flask_session["refresh_token"] = "refresh-token"
        self.supabase.auth.sign_out.side_effect = AuthApiError("failed", 500, "unexpected_failure")
        with self.assertLogs("app", level="ERROR"):
            response = self.client.get("/auth/logout")
        self.assertEqual(response.location, "/auth/login?error=auth_unavailable")
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("user_id", flask_session)

    def test_head_logout_does_not_change_session(self):
        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = "user-1"
            flask_session["access_token"] = "access-token"
            flask_session["refresh_token"] = "refresh-token"
        response = self.client.head("/auth/logout")
        self.assertEqual(response.status_code, 405)
        self.supabase.auth.sign_out.assert_not_called()
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["user_id"], "user-1")

    def test_logout_revokes_local_supabase_session_and_clears_flask_session(self):
        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = "user-1"
            flask_session["access_token"] = "access-token"
            flask_session["refresh_token"] = "refresh-token"

        mypage = self.client.get("/mypage")
        self.assertIn('action="/auth/logout"', mypage.get_data(as_text=True))
        self.assertIn("로그아웃", mypage.get_data(as_text=True))

        response = self.client.post("/auth/logout")

        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            response.location,
            "/auth/login?success=logout_success",
        )
        self.supabase.auth.set_session.assert_called_once_with(
            "access-token", "refresh-token"
        )
        self.supabase.auth.sign_out.assert_called_once_with({"scope": "local"})
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("user_id", flask_session)
            self.assertNotIn("login_method", flask_session)
            self.assertNotIn("access_token", flask_session)
            self.assertNotIn("refresh_token", flask_session)
        self.assertEqual(self.client.get("/mypage").status_code, 302)
        login_page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("로그아웃되었습니다", login_page)

    def test_email_confirmation_verifies_otp_and_logs_user_in(self):
        self.supabase.auth.verify_otp.return_value = self.auth_response()
        response = self.client.get(
            "/auth/confirm?token_hash=hashed-token&type=email"
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/mypage?success=email_confirmed")
        self.supabase.auth.verify_otp.assert_called_once_with({
            "token_hash": "hashed-token",
            "type": "email",
        })
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["user_id"], "user-1")

    def test_forgot_password_sends_reset_redirect(self):
        response = self.client.post(
            "/auth/forgot-password",
            data={"email": "member@example.com"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("success=password_reset_email_sent", response.location)
        self.supabase.auth.reset_password_for_email.assert_called_once_with(
            "member@example.com",
            options={"redirect_to": "https://fashion.example/auth/reset-password"},
        )

    def test_reset_password_uses_recovery_session_and_updates_user(self):
        response = self.client.post(
            "/auth/reset-password",
            data={
                "password": "new-password",
                "access_token": "recovery-access",
                "refresh_token": "recovery-refresh",
            },
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("success=password_reset_success", response.location)
        self.supabase.auth.set_session.assert_called_once_with(
            "recovery-access", "recovery-refresh"
        )
        self.supabase.auth.update_user.assert_called_once_with(
            {"password": "new-password"}
        )

    def test_protected_mypage_redirects_without_user_id(self):
        response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/auth/login?error=login_required", response.location)


if __name__ == "__main__":
    unittest.main()
