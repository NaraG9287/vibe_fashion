import base64
import json
import runpy
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from flask import g
from postgrest.exceptions import APIError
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
        self.profile_query = self.supabase.table.return_value.select.return_value.eq.return_value.limit.return_value
        self.profile_query.execute.return_value.data = [{
            "full_name": "홍길동", "email": "member@example.com", "phone": "010-1234-5678",
        }]
        self.orders_query = self.supabase.table.return_value.select.return_value.eq.return_value.order.return_value
        self.orders_query.execute.return_value.data = []
        self.refunds_table = MagicMock()
        self.refunds_query = self.refunds_table.select.return_value.eq.return_value.order.return_value
        self.refunds_query.execute.return_value.data = []
        self.supabase.table.side_effect = (
            lambda name: self.refunds_table if name == "refunds" else self.supabase.table.return_value
        )
        app = create_app()
        app.config.update(TESTING=True, SECRET_KEY="test-key")
        @app.get("/test-user-data")
        def test_user_data():
            return {"data": g.supabase.table("profiles").select("*").execute().data}

        self.client = app.test_client()
        self.app = app

    @staticmethod
    def auth_response():
        return SimpleNamespace(
            user=SimpleNamespace(id="user-1", email="member@example.com"),
            session=SimpleNamespace(
                access_token="access-token",
                refresh_token="refresh-token",
                expires_at=int(time.time()) + 3600,
            ),
        )

    def test_admin_login_shows_notice_once_for_email_and_social_login(self):
        self.profile_query.execute.return_value.data = [{
            "full_name": "관리자", "email": "admin@example.com", "phone": None, "role": "admin",
        }]
        self.supabase.auth.sign_in_with_password.return_value = self.auth_response()
        self.supabase.auth.exchange_code_for_session.return_value = self.auth_response()
        for method in ("email", "kakao", "microsoft"):
            with self.subTest(method=method):
                if method == "email":
                    response = self.client.post(
                        "/auth/login", data={"email": "admin@example.com", "password": "test-password"}
                    )
                else:
                    with self.client.session_transaction() as flask_session:
                        flask_session.update(social_code_verifier="verifier", social_login_method=method)
                    response = self.client.get("/auth/callback?code=auth-code")
                page = self.client.get(response.location).get_data(as_text=True)
                self.assertIn("admin계정입니다", page)
                self.assertIn('getElementById("admin-login-modal")', page)
                self.assertNotIn("admin계정입니다", self.client.get("/mypage").get_data(as_text=True))
        options = self.create_client.call_args.kwargs["options"]
        self.assertEqual(options.headers["Authorization"], "Bearer access-token")

    def test_customer_login_does_not_show_admin_notice(self):
        self.profile_query.execute.return_value.data = [{
            "full_name": "회원", "email": "member@example.com", "phone": None, "role": "customer",
        }]
        self.supabase.auth.sign_in_with_password.return_value = self.auth_response()
        response = self.client.post(
            "/auth/login", data={"email": "member@example.com", "password": "test-password"}
        )
        self.assertNotIn("admin계정입니다", self.client.get(response.location).get_data(as_text=True))
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("login_notice_pending", flask_session)

    def _register_admin_route(self):
        with patch("app.create_app", return_value=self.app):
            return runpy.run_path(str(Path(__file__).resolve().parent.parent / "run.py"))

    def test_admin_requires_login_even_when_decorator_is_used_alone(self):
        module = self._register_admin_route()

        @self.app.get("/test-admin-required")
        @module["admin_required"]
        def admin_only():
            return "관리자"

        for path in ("/admin", "/admin/products", "/test-admin-required"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.location, "/auth/login?error=login_required")
        self.supabase.table.assert_not_called()

    def test_admin_allows_only_current_admin_profile(self):
        module = self._register_admin_route()
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        data = {
            "today_orders": 0, "paid_sales": 0, "ordered_sales": 0, "pending_refunds": 0,
            "member_count": 0, "recent_orders": [],
        }
        with patch.dict(module["admin"].__wrapped__.__globals__, {"_admin_dashboard_data": lambda: data}):
            for profiles, status in (
                ([{"role": "admin"}], 200),
                ([{"role": "customer"}], 403),
                ([{"role": None}], 403),
                ([], 403),
            ):
                with self.subTest(profiles=profiles):
                    self.profile_query.execute.return_value.data = profiles
                    response = self.client.get("/admin")
                    self.assertEqual(response.status_code, status)
                    if status == 200:
                        self.assertIn("관리자 대시보드", response.get_data(as_text=True))
        self.supabase.table.assert_called_with("profiles")
        select = self.supabase.table.return_value.select
        select.assert_called_with("role")
        select.return_value.eq.assert_called_with("id", "user-1")
        select.return_value.eq.return_value.limit.assert_called_with(1)
        self.assertEqual(
            self.create_client.call_args.kwargs["options"].headers["Authorization"],
            "Bearer access-token",
        )
        self.assertEqual(self.client.post("/admin").status_code, 405)

    def test_admin_dashboard_aggregates_all_pages_and_shows_recent_orders(self):
        module = self._register_admin_route()
        kst = timezone(timedelta(hours=9))
        now = datetime(2026, 1, 1, 12, 0, tzinfo=kst)
        start = datetime(2026, 1, 1, tzinfo=kst)
        rows = [{
            "id": f"{index:04}", "order_number": f"VF-{index:04}",
            "profile_id": "member-1", "total_amount": 100, "status": "paid",
            "created_at": (start + timedelta(minutes=index)).isoformat(),
            "paid_at": (start + timedelta(minutes=index)).isoformat(),
        } for index in range(205)]
        rows.extend([
            {"id": "9001", "order_number": "VF-OLD", "profile_id": "member-1",
             "total_amount": 500, "status": "paid",
             "created_at": (start - timedelta(seconds=1)).isoformat(), "paid_at": start.isoformat()},
            {"id": "9002", "order_number": "VF-SHIPPED", "profile_id": "member-2",
             "total_amount": 700, "status": "shipped",
             "created_at": start.isoformat(), "paid_at": (start - timedelta(seconds=1)).isoformat()},
            {"id": "9003", "order_number": "VF-PENDING", "profile_id": "member-2",
             "total_amount": 0, "status": "pending", "created_at": start.isoformat(), "paid_at": None},
            {"id": "9004", "order_number": "VF-CANCELLED", "profile_id": "member-2",
             "total_amount": 9999, "status": "cancelled", "created_at": start.isoformat(), "paid_at": start.isoformat()},
            {"id": "9005", "order_number": "VF-TOMORROW", "profile_id": "member-2",
             "total_amount": 9000, "status": "paid",
             "created_at": (start + timedelta(days=1)).isoformat(),
             "paid_at": (start + timedelta(days=1)).isoformat()},
        ])
        calls = []

        def respond(request):
            table = request.url.path.rsplit("/", 1)[-1]
            params = request.url.params
            calls.append((table, request.method, str(params), request.headers["authorization"]))
            select = params.get("select")
            if table == "profiles" and select == "role":
                return httpx.Response(200, json=[{"role": "admin"}])
            if table == "profiles":
                if request.method == "HEAD":
                    return httpx.Response(200, headers={"content-range": "0-0/3"})
                return httpx.Response(200, json=[
                    {"id": "member-1", "email": "one@example.com"},
                    {"id": "member-2", "email": "two@example.com"},
                ])
            if table == "refunds":
                self.assertEqual(params.get("status"), "eq.requested")
                return httpx.Response(200, headers={"content-range": "0-0/2"})
            self.assertEqual(table, "orders")
            filtered = list(rows)
            for field in ("created_at", "paid_at"):
                for condition in params.get_list(field):
                    operator, value = condition.split(".", 1)
                    boundary = datetime.fromisoformat(value)
                    filtered = [
                        row for row in filtered if row[field] is not None
                        and (datetime.fromisoformat(row[field]) >= boundary if operator == "gte"
                             else datetime.fromisoformat(row[field]) < boundary)
                    ]
            status = params.get("status")
            if status == "neq.cancelled":
                filtered = [row for row in filtered if row["status"] != "cancelled"]
            elif status:
                self.assertEqual(status, "in.(paid,preparing,shipped,delivered)")
                filtered = [row for row in filtered if row["status"] in {
                    "paid", "preparing", "shipped", "delivered",
                }]
            count = len(filtered)
            if request.method == "HEAD":
                return httpx.Response(200, headers={"content-range": f"0-0/{count}"})
            if select == "total_amount":
                filtered.sort(key=lambda row: row["id"])
            else:
                filtered.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
            offset = int(params.get("offset", "0"))
            limit = int(params.get("limit", "100"))
            return httpx.Response(200, json=filtered[offset:offset + limit],
                                  headers={"content-range": f"0-0/{count}"})

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        with patch("app.routes.auth.create_client", side_effect=real_client), \
                patch.dict(module["admin"].__wrapped__.__globals__, {"datetime": MagicMock(wraps=datetime)}) as scope:
            scope["datetime"].now.return_value = now
            response = self.client.get("/admin")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for value in ("207건", "21,000원", "21,200원", "2건", "3명",
                      "결제일 기준", "주문일 기준", "one@example.com", "2026-01-02 00:00",
                      "대시보드", "상품관리", "주문관리", "환불관리"):
            self.assertIn(value, html)
        self.assertIn('href="/admin/products"', html)
        self.assertEqual(html.count("VF-"), 5)
        self.assertTrue(all(call[3] == "Bearer access-token" for call in calls))
        sales_calls = [call for call in calls if call[0] == "orders" and "select=total_amount" in call[2]]
        self.assertGreaterEqual(len(sales_calls), 6)

    def test_admin_products_lists_all_visible_products_and_option_stocks(self):
        self._register_admin_route()
        products = [{
            "id": f"product-{index:03}", "name": f"상품 {index}",
            "price": 12345, "is_active": index != 101,
            "category_id": 1, "sale_price": 0, "description": "상품 설명",
            "category": {"name": "상의"} if index != 101 else None,
        } for index in range(102)]
        options = [{
            "id": f"option-{index:03}", "product_id": "product-101",
            "color": "검정", "size": f"S{index}", "stock": index,
        } for index in range(102)]
        calls = []

        def respond(request):
            table = request.url.path.rsplit("/", 1)[-1]
            params = request.url.params
            calls.append((table, params, request.headers["authorization"]))
            if table == "profiles":
                return httpx.Response(200, json=[{"role": "admin"}])
            rows = {"products": products, "product_options": options,
                    "categories": [{"id": 1, "name": "상의"}],
                    "product_images": [{"id": 1, "product_id": "product-101",
                                        "image_url": "https://example.com/image.jpg",
                                        "is_representative": True}]}[table]
            self.assertEqual(params.get("order"), "id.asc")
            self.assertIsNone(params.get("is_active"))
            offset = int(params.get("offset", "0"))
            limit = int(params.get("limit", "100"))
            return httpx.Response(
                200, json=rows[offset:offset + limit],
                headers={"content-range": f"0-0/{len(rows)}"},
            )

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.get("/admin/products")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for value in ("상품 101", "상의", "미분류", "12,345원", "검정 / S101: 101개",
                      "활성", "비활성", "조회 가능한 옵션 없음", 'href="/admin"'):
            self.assertIn(value, html)
        self.assertIn("상품 등록", html)
        self.assertIn("상품 수정", html)
        self.assertIn("https://example.com/image.jpg", html)
        self.assertLess(html.index("</form>", html.index('id="product-create-form"')),
                        html.index('id="product-edit-modal"'))
        self.assertEqual(len([call for call in calls if call[0] == "products"]), 2)
        self.assertEqual(len([call for call in calls if call[0] == "product_options"]), 2)
        self.assertTrue(all(call[2] == "Bearer access-token" for call in calls))

    def test_admin_products_requires_admin_and_reports_query_errors(self):
        self._register_admin_route()
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.profile_query.execute.return_value.data = [{"role": "customer"}]
        self.assertEqual(self.client.get("/admin/products").status_code, 403)

        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        products_table = MagicMock()
        query = products_table.select.return_value.order.return_value.range.return_value
        self.supabase.table.side_effect = lambda name: (
            products_table if name == "products" else self.supabase.table.return_value
        )
        for error, count, data in (
            (APIError({"message": "access-token", "code": "42501", "hint": None, "details": None}), 0, []),
            (None, None, []),
            (None, 1, []),
        ):
            with self.subTest(error=error, count=count):
                query.execute.side_effect = error
                query.execute.return_value.count = count
                query.execute.return_value.data = data
                with self.assertLogs("app", level="ERROR") as logs:
                    response = self.client.get("/admin/products")
                self.assertEqual(response.status_code, 503)
                self.assertIn("상품 목록을 불러올 수 없습니다", response.get_data(as_text=True))
                self.assertNotIn("access-token", "\n".join(logs.output))

    def test_admin_products_empty_and_option_query_failure(self):
        self._register_admin_route()
        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        tables = {name: MagicMock() for name in ("products", "product_options", "categories", "product_images")}
        for table in tables.values():
            response = table.select.return_value.order.return_value.range.return_value.execute.return_value
            response.count = 0
            response.data = []
        self.supabase.table.side_effect = lambda name: (
            tables[name] if name in tables else self.supabase.table.return_value
        )
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        response = self.client.get("/admin/products")
        self.assertEqual(response.status_code, 200)
        self.assertIn("조회 가능한 상품이 없습니다", response.get_data(as_text=True))
        tables["product_options"].select.return_value.order.return_value.range.return_value.execute.side_effect = (
            APIError({"message": "access-token", "code": "42501", "hint": None, "details": None})
        )
        with self.assertLogs("app", level="ERROR"):
            response = self.client.get("/admin/products")
        self.assertEqual(response.status_code, 503)
        self.assertIn("상품 목록을 불러올 수 없습니다", response.get_data(as_text=True))

    def test_create_product_validates_admin_csrf_and_prices(self):
        self._register_admin_route()
        data = {
            "csrf_token": "csrf", "name": "새 상품", "category_id": "1",
            "price": "10000", "sale_price": "", "description": "상품 설명",
            "image_url": "https://example.com/image.jpg",
        }
        self.assertEqual(self.client.post("/admin/products", data=data).status_code, 302)
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600,
                                 admin_product_csrf="csrf")
        self.profile_query.execute.return_value.data = [{"role": "customer"}]
        self.assertEqual(self.client.post("/admin/products", data=data).status_code, 403)
        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        self.assertEqual(self.client.post("/admin/products", data={**data, "csrf_token": "bad"}).status_code, 403)
        for changes in (
            {"price": "0"}, {"price": "-1"}, {"price": "NaN"}, {"price": "Infinity"},
            {"sale_price": "-1"}, {"sale_price": "10001"}, {"sale_price": "NaN"},
            {"name": " "}, {"category_id": ""}, {"description": ""},
            {"image_url": "javascript:alert(1)"}, {"image_url": "http://[invalid"},
        ):
            with self.subTest(changes=changes):
                response = self.client.post("/admin/products", data={**data, **changes})
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json["error"])
        self.supabase.rpc.assert_not_called()
        for sale_price, expected in (("", None), ("0", "0"), ("10000", "10000")):
            with self.subTest(sale_price=sale_price):
                self.supabase.rpc.return_value.execute.return_value.data = "product-id"
                response = self.client.post("/admin/products", data={**data, "sale_price": sale_price})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json["id"], "product-id")
                self.assertEqual(self.supabase.rpc.call_args.args, ("create_product_atomic", {
                    "p_name": "새 상품", "p_category_id": 1, "p_price": "10000",
                    "p_sale_price": expected, "p_description": "상품 설명",
                    "p_image_url": "https://example.com/image.jpg",
                }))
        self.assertEqual(
            self.create_client.call_args.kwargs["options"].headers["Authorization"],
            "Bearer access-token",
        )

    def test_create_product_reports_uncertain_rpc_failure(self):
        self._register_admin_route()
        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600,
                                 admin_product_csrf="csrf")
        self.supabase.rpc.return_value.execute.side_effect = httpx.ReadTimeout("access-token")
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.post("/admin/products", data={
                "csrf_token": "csrf", "name": "상품", "category_id": "1", "price": "1",
                "description": "설명", "image_url": "https://example.com/image.jpg",
            })
        self.assertEqual(response.status_code, 503)
        self.assertIn("중복 등록 전에 목록을 확인", response.json["error"])
        self.assertNotIn("access-token", "\n".join(logs.output))

    def test_create_product_uses_authenticated_supabase_rpc(self):
        self._register_admin_route()
        calls = []

        def respond(request):
            calls.append(request)
            if request.url.path.endswith("/profiles"):
                return httpx.Response(200, json=[{"role": "admin"}])
            self.assertTrue(request.url.path.endswith("/rpc/create_product_atomic"))
            return httpx.Response(200, json="00000000-0000-0000-0000-000000000001")

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600,
                                 admin_product_csrf="csrf")
        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.post("/admin/products", data={
                "csrf_token": "csrf", "name": "상품", "category_id": "1", "price": "12.5",
                "sale_price": "0", "description": "설명",
                "image_url": "https://example.com/image.jpg",
            })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["id"], "00000000-0000-0000-0000-000000000001")
        self.assertEqual(json.loads(calls[-1].content)["p_price"], "12.5")
        self.assertEqual(json.loads(calls[-1].content)["p_sale_price"], "0")
        self.assertTrue(all(call.headers["authorization"] == "Bearer access-token" for call in calls))

    def test_update_product_auth_validation_and_authenticated_writes(self):
        self._register_admin_route()
        product_id = "00000000-0000-0000-0000-000000000001"
        path = f"/admin/products/{product_id}"
        data = {"csrf_token": "csrf", "name": "변경 상품", "category_id": "1",
                "price": "100", "sale_price": "0", "description": "설명",
                "image_url": "https://example.com/new.jpg"}
        self.assertEqual(self.client.patch(path, data=data).status_code, 302)
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600,
                                 admin_product_csrf="csrf")
        self.profile_query.execute.return_value.data = [{"role": "customer"}]
        self.assertEqual(self.client.patch(path, data=data).status_code, 403)
        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        self.assertEqual(self.client.patch(path, data={**data, "csrf_token": "bad"}).status_code, 403)
        for changes in ({"price": "0"}, {"sale_price": "-1"}, {"sale_price": "101"},
                        {"image_url": "javascript:alert(1)"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.patch(path, data={**data, **changes}).status_code, 400)

        calls = []
        images = [{"id": 9}]

        def respond(request):
            calls.append(request)
            table = request.url.path.rsplit("/", 1)[-1]
            if table == "profiles":
                return httpx.Response(200, json=[{"role": "admin"}])
            if request.method == "GET":
                return httpx.Response(200, json=[{"id": product_id}] if table == "products" else images)
            return httpx.Response(200, json=[{"id": product_id if table == "products" else 9}])

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.patch(path, data=data)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["sale_price"], "0")
            writes = [call for call in calls if call.method == "PATCH"]
            self.assertEqual(len(writes), 2)
            self.assertEqual(json.loads(writes[0].content)["thumbnail_url"], data["image_url"])
            self.assertEqual(json.loads(writes[1].content), {"image_url": data["image_url"]})
            self.assertEqual(writes[1].url.params["id"], "eq.9")
            self.assertTrue(all(call.headers["authorization"] == "Bearer access-token" for call in calls))
            calls.clear()
            images.clear()
            response = self.client.patch(path, data={**data, "sale_price": ""})
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.json["sale_price"])
            image_insert = next(call for call in calls if call.method == "POST")
            self.assertEqual(json.loads(image_insert.content)["is_representative"], True)
            self.assertEqual(self.client.patch(path, data={**data, "sale_price": "100"}).status_code, 200)

    def test_update_product_reports_partial_failure(self):
        self._register_admin_route()
        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600,
                                 admin_product_csrf="csrf")
        products, images = MagicMock(), MagicMock()
        products.select.return_value.eq.return_value.execute.return_value.data = [{"id": "id"}]
        products.update.return_value.eq.return_value.execute.return_value.data = [{"id": "id"}]
        images.select.return_value.eq.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = []
        images.insert.return_value.execute.side_effect = httpx.ReadTimeout("access-token")
        self.supabase.table.side_effect = lambda name: {
            "products": products, "product_images": images,
        }.get(name, self.supabase.table.return_value)
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.patch("/admin/products/00000000-0000-0000-0000-000000000001", data={
                "csrf_token": "csrf", "name": "상품", "category_id": "1", "price": "1",
                "description": "설명", "image_url": "https://example.com/image.jpg",
            })
        self.assertEqual(response.status_code, 503)
        self.assertIn("일부 정보가 저장되었을 수", response.json["error"])
        self.assertNotIn("access-token", "\n".join(logs.output))

    def test_admin_profile_query_failure_returns_service_error(self):
        self._register_admin_route()
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.profile_query.execute.side_effect = APIError({
            "message": "access-token", "code": "42501", "hint": None, "details": None,
        })
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.get("/admin")
        self.assertEqual(response.status_code, 503)
        self.assertIn("관리자 권한을 확인할 수 없습니다", response.get_data(as_text=True))
        self.assertNotIn("access-token", "\n".join(logs.output))

    def test_admin_dashboard_query_failures_do_not_show_partial_statistics(self):
        self._register_admin_route()
        self.profile_query.execute.return_value.data = [{"role": "admin"}]
        orders_table = MagicMock()
        query = orders_table.select.return_value.gte.return_value.lt.return_value.neq.return_value
        self.supabase.table.side_effect = lambda name: (
            orders_table if name == "orders" else self.supabase.table.return_value
        )
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        for error in (
            APIError({"message": "access-token", "code": "42501", "hint": None, "details": None}),
            None,
        ):
            with self.subTest(error=error):
                query.execute.side_effect = error
                query.execute.return_value.count = None
                with self.assertLogs("app", level="ERROR") as logs:
                    response = self.client.get("/admin")
                self.assertEqual(response.status_code, 503)
                self.assertIn("대시보드를 불러올 수 없습니다", response.get_data(as_text=True))
                self.assertNotIn("오늘 신규 주문 수", response.get_data(as_text=True))
                self.assertNotIn("access-token", "\n".join(logs.output))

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
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Secure", cookie)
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

    def test_get_logout_revokes_supabase_session_and_redirects_to_login(self):
        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = "user-1"
            flask_session["email"] = "member@example.com"
            flask_session["access_token"] = "access-token"
            flask_session["refresh_token"] = "refresh-token"
        response = self.client.get("/auth/logout")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/auth/login?success=logout_success")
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
        self.assertEqual(response.location, "/auth/login?error=logout_failed")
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
            flask_session["expires_at"] = time.time() + 3600
        old_cookie = self.client.get_cookie("session").value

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
        replay_client = self.app.test_client()
        replay_client.set_cookie("session", old_cookie)
        self.assertIn("error=login_required", replay_client.get("/mypage").location)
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
        self.supabase.table.assert_not_called()

    def prepare_password_change(self, method="email", identities=None):
        response = self.auth_response()
        response.user.identities = identities or []
        self.supabase.auth.sign_in_with_password.return_value = response
        self.supabase.auth.exchange_code_for_session.return_value = response
        self.supabase.auth.set_session.return_value = response
        if method == "email":
            self.client.post("/auth/login", data={
                "email": "member@example.com", "password": "old-password",
            })
        else:
            with self.client.session_transaction() as flask_session:
                flask_session.update(social_code_verifier="verifier", social_login_method=method)
            self.client.get("/auth/callback?code=auth-code")
        self.supabase.auth.sign_in_with_password.reset_mock()
        page = self.client.get("/mypage")
        with self.client.session_transaction() as flask_session:
            token = flask_session.get("password_change_csrf", "")
        return page, {
            "csrf_token": token,
            "current_password": "old-password",
            "new_password": "new-password",
            "confirm_password": "new-password",
        }

    def test_password_change_form_only_for_email_identity(self):
        for method, identities, visible in (
            ("email", [], True),
            ("kakao", [SimpleNamespace(provider="kakao")], False),
            ("microsoft", [SimpleNamespace(provider="azure")], False),
            ("kakao", [SimpleNamespace(provider="email")], True),
        ):
            with self.subTest(method=method, visible=visible):
                page, data = self.prepare_password_change(method, identities)
                html = page.get_data(as_text=True)
                self.assertEqual('action="/mypage/change-password"' in html, visible)
                if visible:
                    self.assertLess(html.index("정보 수정 기능은 준비 중입니다"), html.index("비밀번호 변경"))
                    self.assertIn('name="current_password"', html)
                    self.assertIn('name="new_password"', html)
                    self.assertIn('name="confirm_password"', html)
                    self.assertTrue(data["csrf_token"])
                else:
                    response = self.client.post("/mypage/change-password", data=data)
                    self.assertIn("error=password_change_forbidden", response.location)
                    self.supabase.auth.sign_in_with_password.assert_not_called()

    def test_password_change_reauthenticates_and_stores_updated_session(self):
        _, data = self.prepare_password_change()
        updated_session = self.auth_response().session
        updated_session.access_token = "new-access"
        updated_session.refresh_token = "new-refresh"
        self.supabase.auth.get_session.return_value = updated_session
        response = self.client.post("/mypage/change-password", data=data)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/mypage?success=password_change_success")
        self.supabase.auth.sign_in_with_password.assert_called_once_with({
            "email": "member@example.com", "password": "old-password",
        })
        self.supabase.auth.sign_out.assert_called_once_with({"scope": "local"})
        self.supabase.auth.set_session.assert_called_once_with("access-token", "refresh-token")
        self.supabase.auth.update_user.assert_called_once_with({"password": "new-password"})
        self.supabase.auth.admin.update_user_by_id.assert_not_called()
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["access_token"], "new-access")
            self.assertEqual(flask_session["refresh_token"], "new-refresh")
            self.assertNotIn("password_change_csrf", flask_session)
        html = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("비밀번호가 변경되었습니다", html)
        self.assertIn('class="alert alert-success"', html)

    def test_password_change_rejects_bad_csrf_and_mismatched_confirmation(self):
        _, data = self.prepare_password_change()
        for updates, error in (
            ({"csrf_token": "틀림"}, "password_change_csrf"),
            ({"confirm_password": "different"}, "password_change_confirmation"),
            ({"current_password": ""}, "password_change_fields"),
        ):
            with self.subTest(error=error):
                response = self.client.post("/mypage/change-password", data={**data, **updates})
                self.assertIn(f"error={error}", response.location)
                self.assertIn('class="alert alert-danger"', self.client.get(response.location).get_data(as_text=True))
        self.supabase.auth.sign_in_with_password.assert_not_called()
        self.supabase.auth.update_user.assert_not_called()

    def test_password_change_handles_incorrect_current_and_same_password(self):
        _, data = self.prepare_password_change()
        self.supabase.auth.sign_in_with_password.side_effect = AuthApiError(
            "Invalid login credentials", 400, "invalid_credentials"
        )
        response = self.client.post("/mypage/change-password", data=data)
        self.assertIn("현재 비밀번호가 일치하지 않습니다", self.client.get(response.location).get_data(as_text=True))
        self.supabase.auth.sign_in_with_password.side_effect = None
        response = self.client.post("/mypage/change-password", data={
            **data, "new_password": "old-password", "confirm_password": "old-password",
        })
        self.assertIn("새로운 비밀번호가 현재 비밀번호와 동일합니다", self.client.get(response.location).get_data(as_text=True))
        self.supabase.auth.sign_out.assert_called_once_with({"scope": "local"})
        self.supabase.auth.update_user.assert_not_called()

    def test_password_change_handles_weak_password_and_wrong_user(self):
        _, data = self.prepare_password_change()
        self.supabase.auth.update_user.side_effect = AuthApiError("weak", 422, "weak_password")
        response = self.client.post("/mypage/change-password", data=data)
        self.assertIn("비밀번호가 안전하지 않습니다", self.client.get(response.location).get_data(as_text=True))
        self.supabase.auth.sign_out.assert_called_once_with({"scope": "local"})
        self.supabase.auth.update_user.reset_mock(side_effect=True)
        other = self.auth_response()
        other.user.id = "other-user"
        self.supabase.auth.sign_in_with_password.return_value = other
        with self.assertLogs("app", level="ERROR"):
            response = self.client.post("/mypage/change-password", data=data)
        self.assertIn("error=password_change_failed", response.location)
        self.supabase.auth.update_user.assert_not_called()

    def test_password_change_requires_login(self):
        response = self.client.post("/mypage/change-password")
        self.assertIn("error=login_required", response.location)
        self.supabase.auth.sign_in_with_password.assert_not_called()

    def test_password_change_reports_service_failure_without_logging_passwords(self):
        _, data = self.prepare_password_change()
        self.supabase.auth.update_user.side_effect = AuthApiError(
            "old-password new-password", 500, "unexpected_failure"
        )
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.post("/mypage/change-password", data=data)
        self.assertIn("error=password_change_failed", response.location)
        self.assertNotIn("old-password", "\n".join(logs.output))
        self.assertNotIn("new-password", "\n".join(logs.output))

    def test_password_change_uses_original_user_jwt_with_real_supabase_client(self):
        def fake_jwt(subject):
            def part(value):
                return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

            return f'{part({"alg": "HS256"})}.{part({"sub": subject, "exp": int(time.time()) + 3600})}.c2ln'

        original_jwt = fake_jwt("user-1")
        reauth_jwt = fake_jwt("reauthenticated-user-1")
        user = {
            "id": "user-1", "aud": "authenticated", "email": "member@example.com",
            "app_metadata": {}, "user_metadata": {}, "created_at": "2025-01-01T00:00:00Z",
        }
        requests = []

        def respond(request):
            requests.append((request.method, request.url.path, request.headers.get("authorization")))
            if request.url.path == "/auth/v1/token":
                return httpx.Response(200, json={
                    "access_token": reauth_jwt, "token_type": "bearer", "expires_in": 3600,
                    "refresh_token": "reauth-refresh", "user": user,
                })
            if request.url.path == "/auth/v1/logout":
                return httpx.Response(204)
            if request.url.path == "/auth/v1/user":
                return httpx.Response(200, json=user)
            raise AssertionError(f"예상하지 못한 요청: {request.method} {request.url.path}")

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with self.client.session_transaction() as flask_session:
            flask_session.update(
                user_id="user-1", email="member@example.com", has_email_identity=True,
                access_token=original_jwt, refresh_token="original-refresh",
                expires_at=int(time.time()) + 3600, password_change_csrf="csrf",
            )
        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.post("/mypage/change-password", data={
                "csrf_token": "csrf", "current_password": "old-password",
                "new_password": "new-password", "confirm_password": "new-password",
            })
        self.assertEqual(response.location, "/mypage?success=password_change_success")
        self.assertIn(("POST", "/auth/v1/logout", f"Bearer {reauth_jwt}"), requests)
        self.assertIn(("PUT", "/auth/v1/user", f"Bearer {original_jwt}"), requests)
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["access_token"], original_jwt)

    def test_mypage_queries_current_profile_and_displays_tabs(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [call.args for call in self.supabase.table.call_args_list],
            [("profiles",), ("orders",), ("refunds",)],
        )
        self.refunds_table.select.assert_called_once_with(
            "id,order_id,category,reason,created_at,amount,status,order:orders(order_number,status)"
        )
        self.refunds_table.select.return_value.eq.assert_called_once_with("profile_id", "user-1")
        self.refunds_table.select.return_value.eq.return_value.order.assert_called_once_with(
            "created_at", desc=True
        )
        select = self.supabase.table.return_value.select
        select.assert_any_call("full_name,email,phone,role")
        select.return_value.eq.assert_any_call("id", "user-1")
        select.return_value.eq.return_value.limit.assert_called_once_with(1)
        select.return_value.eq.assert_any_call("profile_id", "user-1")
        select.return_value.eq.return_value.order.assert_called_once_with("created_at", desc=True)
        options = self.create_client.call_args.kwargs["options"]
        self.assertEqual(options.headers["Authorization"], "Bearer access-token")
        html = response.get_data(as_text=True)
        for expected in (
            "내 정보", "주문 내역", "환불 내역", "홍길동", "member@example.com",
            "010-1234-5678", "아직 주문 내역이 없습니다", "아직 환불 내역이 없습니다",
            'class="nav nav-tabs', 'data-bs-toggle="tab"', 'name="full_name"',
            'name="phone"', "정보 수정 기능은 준비 중입니다",
            "<fieldset disabled>",
        ):
            self.assertIn(expected, html)
        self.assertNotIn("이 페이지는 실습이 진행되며 내용이 채워집니다", html)

    def test_mypage_lists_orders_with_items_and_refund_button_for_delivered_only(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        statuses = {
            "pending": ("secondary", "결제대기"), "paid": ("primary", "결제완료"),
            "preparing": ("primary", "상품준비중"), "shipped": ("info", "배송중"),
            "delivered": ("success", "배송완료"), "refund_requested": ("warning", "환불신청됨"),
            "refunded": ("warning", "환불완료"), "cancelled": ("secondary", "주문취소"),
        }
        for status, (color, label) in statuses.items():
            with self.subTest(status=status):
                self.orders_query.execute.return_value.data = [{
                    "id": "order-id", "order_number": "VF-1", "status": status,
                    "created_at": "2026-01-01T20:30:00+00:00",
                    "total_amount": 0 if status == "pending" else 23000,
                    "shipping_fee": 3000,
                    "items": [{"product_name": "셔츠", "color": "검정", "size": "M",
                               "quantity": 2, "price": 10000}],
                }]
                html = self.client.get("/mypage").get_data(as_text=True)
                self.assertIn(f'text-bg-{color}">{label}</span>', html)
                for expected in ("VF-1", "2026-01-02 05:30", "셔츠", "색상 검정 · 사이즈 M",
                                 "수량 2개 · 가격 10,000원", 'data-bs-target="#order-order-id"'):
                    self.assertIn(expected, html)
                self.assertIn("총 금액 미확정" if status == "pending" else "총 금액 23,000원", html)
                self.assertEqual("환불 신청</button>" in html, status == "delivered")
                if status == "delivered":
                    for expected in (
                        'action="/order/order-id/refund"', 'name="csrf_token"',
                        'name="category"', 'name="reason"', "단순변심", "상품불량",
                        "배송오류", "사이즈불일치", "기타", 'data-bs-toggle="modal"',
                        'data-subtotal="20000"', 'data-shipping="3000"', "예상 환불 금액",
                    ):
                        self.assertIn(expected, html)
                self.assertNotIn("아직 주문 내역이 없습니다", html)

    def test_mypage_keeps_profile_when_order_query_fails(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.orders_query.execute.side_effect = APIError({
            "message": "access-token", "code": "42501", "hint": None, "details": None,
        })
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("홍길동", html)
        self.assertIn("주문 내역을 불러올 수 없습니다", html)
        self.assertNotIn("아직 주문 내역이 없습니다", html)
        self.assertNotIn("access-token", "\n".join(logs.output))

    def test_mypage_lists_refunds_with_status_badges(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.refunds_query.execute.return_value.data = [
            {"id": str(index), "order_id": f"order-{index}", "status": status, "amount": amount,
             "created_at": "2026-01-01T20:30:00+00:00", "order": {"order_number": f"VF-{index}"}}
            for index, (status, amount) in enumerate(
                (("requested", 0), ("approved", 23000), ("rejected", 0))
            )
        ]
        html = self.client.get("/mypage").get_data(as_text=True)
        for expected in (
            'badge-orange">검토중', 'text-bg-success">승인됨', 'text-bg-secondary">반려됨',
            "2026-01-02", "VF-0", "VF-1", "VF-2", "미확정", "23,000원", "0원",
        ):
            self.assertIn(expected, html)
        self.assertNotIn("아직 환불 내역이 없습니다", html)

    def test_mypage_retry_uses_saved_category_and_reason(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.orders_query.execute.return_value.data = [{
            "id": "order-id", "order_number": "VF-1", "status": "delivered",
            "created_at": "2026-01-01T20:30:00+00:00", "total_amount": 23000,
            "shipping_fee": 3000, "items": [{"product_name": "셔츠", "color": "검정",
                "size": "M", "quantity": 2, "price": 10000}],
        }]
        self.refunds_query.execute.return_value.data = [{
            "id": "refund-id", "order_id": "order-id", "category": "상품불량",
            "reason": "손상됨", "status": "requested", "amount": 0,
            "created_at": "2026-01-01T20:30:00+00:00", "order": {"order_number": "VF-1"},
        }]
        html = self.client.get("/mypage").get_data(as_text=True)
        for expected in (
            'name="category" value="상품불량"', 'value="상품불량" selected',
            'name="reason" maxlength="1000" required readonly>손상됨',
            "기존 사유로 다시 처리합니다.",
        ):
            self.assertIn(expected, html)

    def test_mypage_keeps_other_tabs_when_refund_query_fails(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.refunds_query.execute.side_effect = APIError({
            "message": "access-token", "code": "42501", "hint": None, "details": None,
        })
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("환불 내역을 불러올 수 없습니다", html)
        self.assertIn("아직 주문 내역이 없습니다", html)
        self.assertNotIn("아직 환불 내역이 없습니다", html)
        self.assertNotIn("access-token", "\n".join(logs.output))

    def test_mypage_reports_missing_or_inaccessible_profile(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.profile_query.execute.return_value.data = []
        response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 404)
        self.assertIn("프로필을 찾을 수 없거나 접근 권한이 없습니다", response.get_data(as_text=True))

    def test_mypage_reports_profile_query_failure_without_logging_token(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="access-token",
                                 refresh_token="refresh-token", expires_at=time.time() + 3600)
        self.profile_query.execute.side_effect = APIError({
            "message": "access-token", "code": "42501", "hint": None, "details": None,
        })
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 503)
        self.assertIn("프로필을 불러올 수 없습니다", response.get_data(as_text=True))
        self.assertNotIn("access-token", "\n".join(logs.output))

    def test_mypage_sends_each_users_token_and_profile_filter(self):
        requests = []

        def respond(request):
            table = request.url.path.rsplit("/", 1)[-1]
            column = "id" if table == "profiles" else "profile_id"
            requests.append((request.headers["authorization"], table, request.url.params[column]))
            if table != "profiles":
                return httpx.Response(200, json=[])
            return httpx.Response(200, json=[{
                "full_name": "이름", "email": None, "phone": None,
            }])

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        other_client = self.app.test_client()
        for client, user, token in (
            (self.client, "user-1", "jwt-1"), (other_client, "user-2", "jwt-2")
        ):
            with client.session_transaction() as flask_session:
                flask_session.update(user_id=user, access_token=token,
                                     refresh_token="refresh", expires_at=time.time() + 3600)
        with patch("app.routes.auth.create_client", side_effect=real_client):
            for client in (self.client, other_client):
                response = client.get("/mypage")
                self.assertEqual(response.status_code, 200)
                self.assertIn("미등록", response.get_data(as_text=True))
        self.assertEqual(requests, [
            (f"Bearer jwt-{user}", table, f"eq.user-{user}")
            for user in (1, 2) for table in ("profiles", "orders", "refunds")
        ])

    def test_expired_session_refreshes_and_updates_server_storage(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="old-access",
                                 refresh_token="old-refresh", expires_at=1)
        refreshed = self.auth_response()
        self.supabase.auth.refresh_session.return_value = refreshed
        response = self.client.get("/mypage")
        self.assertEqual(response.status_code, 200)
        self.supabase.auth.refresh_session.assert_called_once_with("old-refresh")
        with self.client.session_transaction() as flask_session:
            self.assertEqual(flask_session["access_token"], "access-token")
            self.assertEqual(flask_session["refresh_token"], "refresh-token")
            self.assertEqual(flask_session["expires_at"], refreshed.session.expires_at)
        options = self.create_client.call_args.kwargs["options"]
        self.assertEqual(options.headers["Authorization"], "Bearer access-token")

    def test_failed_or_wrong_user_refresh_clears_session(self):
        for result in (AuthApiError("secret-token", 400, "invalid_grant"), self.auth_response()):
            with self.subTest(result=type(result).__name__):
                with self.client.session_transaction() as flask_session:
                    flask_session.update(user_id="different-user", access_token="old-access",
                                         refresh_token="old-refresh", expires_at=1)
                self.supabase.auth.refresh_session.reset_mock(side_effect=True, return_value=True)
                if isinstance(result, Exception):
                    self.supabase.auth.refresh_session.side_effect = result
                else:
                    self.supabase.auth.refresh_session.return_value = result
                with self.assertLogs("app", level="ERROR") as logs:
                    response = self.client.get("/mypage")
                self.assertIn("error=session_expired", response.location)
                self.assertNotIn("secret-token", "\n".join(logs.output))
                with self.client.session_transaction() as flask_session:
                    self.assertNotIn("user_id", flask_session)
                    self.assertNotIn("refresh_token", flask_session)
                self.assertIn("다시 로그인해 주세요", self.client.get(response.location).get_data(as_text=True))

    def test_missing_refresh_token_clears_session_without_fallback(self):
        with self.client.session_transaction() as flask_session:
            flask_session.update(user_id="user-1", access_token="old-access", expires_at=1)
        with self.assertLogs("app", level="ERROR"):
            response = self.client.get("/mypage")
        self.assertIn("error=session_expired", response.location)
        self.create_client.assert_not_called()
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("access_token", flask_session)

    def test_user_clients_send_isolated_jwt_and_publishable_key(self):
        headers = []

        def respond(request):
            headers.append((request.headers["authorization"], request.headers["apikey"]))
            return httpx.Response(200, json=[])

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        other_client = self.app.test_client()
        for client, user, token in (
            (self.client, "user-1", "jwt-1"), (other_client, "user-2", "jwt-2")
        ):
            with client.session_transaction() as flask_session:
                flask_session.update(user_id=user, access_token=token,
                                     refresh_token="refresh", expires_at=time.time() + 3600)
        with patch("app.routes.auth.create_client", side_effect=real_client):
            for client in (self.client, other_client, self.client):
                self.assertEqual(client.get("/test-user-data").status_code, 200)
        self.assertEqual(headers, [
            ("Bearer jwt-1", "test-key"), ("Bearer jwt-2", "test-key"),
            ("Bearer jwt-1", "test-key"),
        ])

    def test_login_rotates_existing_session_identifier(self):
        with self.client.session_transaction() as flask_session:
            flask_session["cart"] = {"product": 1}
            old_sid = flask_session.sid
        self.supabase.auth.sign_in_with_password.return_value = self.auth_response()
        self.client.post("/auth/login", data={"email": "member@example.com", "password": "password"})
        with self.client.session_transaction() as flask_session:
            self.assertNotEqual(flask_session.sid, old_sid)


if __name__ == "__main__":
    unittest.main()
