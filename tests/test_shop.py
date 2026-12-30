import unittest
import time
import json
from unittest.mock import MagicMock, patch

import httpx
import requests
from httpx import ConnectError
from supabase import ClientOptions, create_client

from app import create_app


PRODUCT_ID = "00000000-0000-4000-8000-000000000001"
CART_ID = "00000000-0000-4000-8000-000000000021"
OPTION_ID = "00000000-0000-4000-8000-000000000011"
ORDER_ID = "00000000-0000-4000-8000-000000000031"
PRODUCT = {
    "id": PRODUCT_ID,
    "name": "베이직 크롭 티셔츠",
    "price": 29900,
    "sale_price": 19900,
    "thumbnail_url": "https://example.com/tee.jpg",
}


def cart_row(*, quantity=2, stock=5, price=29900, sale_price=19900, additional_price=2000):
    return {
        "id": CART_ID,
        "product_id": PRODUCT_ID,
        "option_id": OPTION_ID,
        "quantity": quantity,
        "product": {"id": PRODUCT_ID, "name": PRODUCT["name"], "price": price,
                    "sale_price": sale_price, "is_active": True},
        "option": {"id": OPTION_ID, "product_id": PRODUCT_ID, "color": "검정", "size": "M",
                   "stock": stock, "additional_price": additional_price},
    }


class ShopTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict("os.environ", {
            "SUPABASE_URL": "https://example.supabase.co",
            "SUPABASE_PUBLISHABLE_KEY": "test-key",
            "SUPABASE_SECRET_KEY": "test-secret-key",
            "APP_ENV": "test",
            "TOSS_PAYMENT_TEST": "0",
            "TOSSPAYMENTS_REAL_CLIENT_KEY": "test_ck_example",
            "TOSSPAYMENTS_REAL_SECRET_KEY": "test_sk_example",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.create_client = patch("app.routes.shop.create_client").start()
        self.auth_create_client = patch("app.routes.auth.create_client").start()
        self.addCleanup(patch.stopall)
        self.query = MagicMock()
        self.options_query = MagicMock()
        self.product_table = MagicMock()
        self.options_table = MagicMock()
        self.product_table.select.return_value = self.query
        self.options_table.select.return_value = self.options_query
        self.create_client.return_value.table.side_effect = lambda table: {
            "products": self.product_table,
            "product_options": self.options_table,
        }[table]
        self.query.eq.return_value = self.query
        self.query.limit.return_value = self.query
        self.query.in_.return_value = self.query
        self.query.execute.return_value.data = [PRODUCT.copy()]
        self.options_query.eq.return_value = self.options_query
        self.options_query.order.return_value = self.options_query
        self.options_query.execute.return_value.data = []
        self.user_supabase = self.auth_create_client.return_value
        self.user_options_table = MagicMock()
        self.user_carts_table = MagicMock()
        self.orders_table = MagicMock()
        self.order_items_table = MagicMock()
        self.refunds_table = MagicMock()
        self.user_option_query = self.user_options_table.select.return_value
        self.user_cart_query = self.user_carts_table.select.return_value
        self.user_supabase.table.side_effect = lambda table: {
            "product_options": self.user_options_table,
            "carts": self.user_carts_table,
            "orders": self.orders_table,
            "order_items": self.order_items_table,
            "refunds": self.refunds_table,
        }[table]
        self.orders_table.insert.return_value.select.return_value.execute.return_value.data = [
            {"id": ORDER_ID},
        ]
        self.user_option_query.eq.return_value = self.user_option_query
        self.user_option_query.limit.return_value = self.user_option_query
        self.user_cart_query.eq.return_value = self.user_cart_query
        self.user_cart_query.limit.return_value = self.user_cart_query
        self.user_option_query.execute.return_value.data = [{
            "product_id": PRODUCT_ID, "stock": 5,
        }]
        self.user_cart_query.execute.return_value.data = []
        app = create_app()
        app.config.update(TESTING=True, SECRET_KEY="test-key")
        self.client = app.test_client()

    def login_test_user(self):
        with self.client.session_transaction() as session:
            session.update(
                user_id="user-1",
                access_token="user-access-token",
                refresh_token="user-refresh-token",
                expires_at=time.time() + 3600,
            )

    def prepare_refund(self):
        self.login_test_user()
        with self.client.session_transaction() as session:
            session["refund_csrf"] = "csrf"
        order_query = self.orders_table.select.return_value
        order_query.eq.return_value = order_query
        order_query.execute.return_value.data = [{"id": ORDER_ID, "status": "delivered"}]
        refund_query = self.refunds_table.select.return_value
        refund_query.eq.return_value = refund_query
        refund_query.execute.return_value.data = []
        self.user_supabase.rpc.return_value.execute.return_value.data = {
            "ok": True, "refunded_amount": 23000, "error_code": None,
        }
        return order_query, refund_query

    def post_refund(self, **overrides):
        data = {"csrf_token": "csrf", "category": "상품불량", "reason": "손상됨"}
        data.update(overrides)
        return self.client.post(f"/order/{ORDER_ID}/refund", data=data)

    def test_refund_creates_only_allowed_fields_and_uses_user_rpc(self):
        order_query, _ = self.prepare_refund()
        response = self.post_refund()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/order/refund/complete")
        complete = self.client.get(response.location)
        self.assertIn("환불이 신청되었습니다. 영업일 기준 3~5일 내 처리됩니다", complete.get_data(as_text=True))
        self.assertIn('href="/mypage"', complete.get_data(as_text=True))
        self.assertEqual(self.client.get(response.location).location, "/mypage")
        order_query.eq.assert_any_call("profile_id", "user-1")
        self.refunds_table.insert.assert_called_once_with({
            "profile_id": "user-1", "order_id": ORDER_ID,
            "category": "상품불량", "reason": "손상됨",
        })
        self.user_supabase.rpc.assert_called_once_with("refund_order_atomic", {"p_order_id": ORDER_ID})
        options = self.auth_create_client.call_args.kwargs["options"]
        self.assertEqual(options.headers["Authorization"], "Bearer user-access-token")
        self.create_client.assert_not_called()

    def test_refund_retries_existing_request_instead_of_inserting(self):
        _, refund_query = self.prepare_refund()
        refund_query.execute.return_value.data = [{"id": "existing"}]
        self.assertEqual(self.post_refund().status_code, 303)
        self.refunds_table.insert.assert_not_called()
        self.user_supabase.rpc.assert_called_once()

    def test_refund_recovers_from_concurrent_duplicate_insert(self):
        from postgrest.exceptions import APIError

        _, refund_query = self.prepare_refund()
        refund_query.execute.side_effect = [
            MagicMock(data=[]), MagicMock(data=[{"id": "existing"}]),
        ]
        self.refunds_table.insert.return_value.execute.side_effect = APIError({
            "message": "duplicate", "code": "23505", "details": None, "hint": None,
        })
        self.assertEqual(self.post_refund().status_code, 303)
        self.user_supabase.rpc.assert_called_once()

    def test_refund_rejects_bad_inputs_unowned_and_ineligible_orders(self):
        order_query, _ = self.prepare_refund()
        for values in (
            {"csrf_token": "wrong"}, {"category": "잘못됨"}, {"reason": "  "},
            {"reason": "x" * 1001},
        ):
            with self.subTest(values=values):
                self.assertIn(self.post_refund(**values).status_code, (400, 403))
        order_query.execute.return_value.data = []
        self.assertEqual(self.post_refund().status_code, 404)
        order_query.execute.return_value.data = [{"id": ORDER_ID, "status": "paid"}]
        self.assertEqual(self.post_refund().status_code, 409)
        self.refunds_table.insert.assert_not_called()
        self.user_supabase.rpc.assert_not_called()

    def test_refund_requires_login_and_rejects_invalid_rpc_response(self):
        self.assertEqual(self.post_refund().status_code, 303)
        self.prepare_refund()
        self.assertEqual(self.client.get("/order/refund/complete").location, "/mypage")
        self.user_supabase.rpc.return_value.execute.return_value.data = {
            "ok": True, "refunded_amount": None, "error_code": None,
        }
        self.assertEqual(self.post_refund().status_code, 503)
        self.assertEqual(self.client.get("/order/refund/complete").location, "/mypage")

    def test_refund_rpc_failure_does_not_report_success_and_retry_reuses_request(self):
        _, refund_query = self.prepare_refund()
        self.user_supabase.rpc.return_value.execute.side_effect = [
            ConnectError("connection failed"),
            MagicMock(data={"ok": False, "refunded_amount": None, "error_code": "missing_order_items"}),
            MagicMock(data={"ok": True, "refunded_amount": 23000, "error_code": None}),
        ]
        self.assertEqual(self.post_refund().status_code, 503)
        refund_query.execute.return_value.data = [{"id": "existing"}]
        self.assertEqual(self.post_refund().status_code, 409)
        self.assertEqual(self.post_refund().status_code, 303)
        self.refunds_table.insert.assert_called_once()

    def test_refund_api_error_logs_stage_and_code_without_sensitive_details(self):
        from postgrest.exceptions import APIError

        self.prepare_refund()
        self.user_supabase.rpc.return_value.execute.side_effect = APIError({
            "message": "secret access token", "code": "PGRST202", "details": None, "hint": None,
        })
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.post_refund()
        self.assertEqual(response.status_code, 503)
        self.assertIn("환불 처리 RPC", logs.output[0])
        self.assertIn("PGRST202", logs.output[0])
        self.assertNotIn("secret access token", logs.output[0])

    def test_home_displays_featured_products_with_sale_and_regular_prices(self):
        regular = {
            "id": "00000000-0000-4000-8000-000000000002",
            "name": "와이드 데님 팬츠",
            "price": 39900,
            "sale_price": None,
            "thumbnail_url": "https://example.com/pants.jpg",
        }
        self.query.execute.return_value.data = [PRODUCT.copy(), regular]
        response = self.client.get("/")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        for expected in ("베이직 크롭 티셔츠", "19,900원", "https://example.com/tee.jpg",
                         "와이드 데님 팬츠", "39,900원", "https://example.com/pants.jpg"):
            self.assertIn(expected, html)
        self.create_client.assert_called_with("https://example.supabase.co", "test-key")
        self.query.eq.assert_any_call("is_active", True)
        self.query.eq.assert_any_call("is_featured", True)
        self.query.limit.assert_called_once_with(4)

    def test_product_detail_displays_prices_and_distinct_colors(self):
        self.options_query.execute.return_value.data = [
            {"color": "검정"}, {"color": "검정"}, {"color": "아이보리"},
        ]
        response = self.client.get("/products/" + PRODUCT_ID)
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        for expected in ("베이직 크롭 티셔츠", "https://example.com/tee.jpg",
                         "29,900원", "19,900원", "검정", "아이보리"):
            self.assertIn(expected, html)
        self.assertEqual(html.count('<option value="검정">'), 1)
        self.assertIn("quantityInput.max = stock;", html)
        self.assertNotIn('max="10"', html)
        self.options_table.select.assert_called_once_with("color")
        self.options_query.eq.assert_any_call("product_id", PRODUCT_ID)

    def test_product_detail_uses_zero_sale_price_and_returns_sizes_by_color(self):
        zero_sale = PRODUCT.copy()
        zero_sale["sale_price"] = 0
        self.query.execute.return_value.data = [zero_sale]
        response = self.client.get("/products/" + PRODUCT_ID)
        self.assertIn("0원", response.get_data(as_text=True))

        self.options_query.execute.return_value.data = [
            {"id": "00000000-0000-4000-8000-000000000011",
             "size": "S", "stock": 0, "additional_price": 0},
            {"id": "00000000-0000-4000-8000-000000000012",
             "size": "M", "stock": 3, "additional_price": 2500},
        ]
        response = self.client.get("/api/products/{}/sizes?color=검정".format(PRODUCT_ID))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, [
            {"id": "00000000-0000-4000-8000-000000000011",
             "size": "S", "stock": 0, "additional_price": 0},
            {"id": "00000000-0000-4000-8000-000000000012",
             "size": "M", "stock": 3, "additional_price": 2500},
        ])
        self.options_table.select.assert_called_with("id,size,stock,additional_price")
        self.query.in_.assert_any_call("id", [PRODUCT_ID])
        self.options_query.eq.assert_any_call("product_id", PRODUCT_ID)
        self.options_query.eq.assert_any_call("color", "검정")

    def test_cart_add_redirects_guest_to_login(self):
        response = self.client.post("/cart/add", json={
            "option_id": "00000000-0000-4000-8000-000000000011",
            "quantity": 1,
        })
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/auth/login")
        self.auth_create_client.assert_not_called()

    def test_cart_add_rejects_quantity_above_stock_without_writing(self):
        self.login_test_user()
        self.user_option_query.execute.return_value.data = [{
            "product_id": PRODUCT_ID, "stock": 2,
        }]
        response = self.client.post("/cart/add", json={
            "option_id": "00000000-0000-4000-8000-000000000011",
            "quantity": 3,
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["message"], "재고가 부족합니다(현재 2개)")
        self.user_carts_table.select.assert_not_called()
        self.user_carts_table.upsert.assert_not_called()

    def test_cart_add_allows_more_than_ten_when_stock_allows(self):
        self.login_test_user()
        self.user_option_query.execute.return_value.data = [{
            "product_id": PRODUCT_ID, "stock": 20,
        }]
        response = self.client.post("/cart/add", json={
            "option_id": "00000000-0000-4000-8000-000000000011",
            "quantity": 11,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.user_carts_table.upsert.call_args.args[0]["quantity"], 11)

    def test_cart_add_rejects_accumulated_quantity_above_stock(self):
        self.login_test_user()
        self.user_option_query.execute.return_value.data = [{
            "product_id": PRODUCT_ID, "stock": 5,
        }]
        self.user_cart_query.execute.return_value.data = [{"quantity": 4}]
        response = self.client.post("/cart/add", json={
            "option_id": "00000000-0000-4000-8000-000000000011",
            "quantity": 2,
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["message"], "재고가 부족합니다(현재 5개)")
        self.user_carts_table.upsert.assert_not_called()

    def test_cart_add_upserts_accumulated_quantity_with_user_jwt(self):
        self.login_test_user()
        self.user_option_query.execute.return_value.data = [{
            "product_id": PRODUCT_ID, "stock": 5,
        }]
        self.user_cart_query.execute.return_value.data = [{"quantity": 2}]
        response = self.client.post("/cart/add", json={
            "option_id": "00000000-0000-4000-8000-000000000011",
            "quantity": 2,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {
            "success": True, "message": "장바구니에 담겼습니다",
        })
        self.user_option_query.eq.assert_called_once_with(
            "id", "00000000-0000-4000-8000-000000000011"
        )
        self.user_cart_query.eq.assert_any_call("profile_id", "user-1")
        self.user_cart_query.eq.assert_any_call(
            "option_id", "00000000-0000-4000-8000-000000000011"
        )
        self.user_carts_table.upsert.assert_called_once_with({
            "profile_id": "user-1",
            "product_id": PRODUCT_ID,
            "option_id": "00000000-0000-4000-8000-000000000011",
            "quantity": 4,
        }, on_conflict="profile_id,option_id")
        client_options = self.auth_create_client.call_args.kwargs["options"]
        self.assertEqual(
            client_options.headers["Authorization"], "Bearer user-access-token"
        )

    def test_authenticated_cart_displays_saved_options_and_price(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]
        response = self.client.get("/cart")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("검정 · M", html)
        self.assertIn("43,800원", html)
        self.assertIn('data-delete-url="/cart/{}"'.format(CART_ID), html)
        self.assertIn("이 상품을 장바구니에서 삭제하시겠습니까?", html)
        self.assertIn('data-bs-toggle="modal"', html)
        self.assertIn("장바구니가 비어 있습니다", html)
        self.assertIn("쇼핑 계속하기", html)
        self.assertIn('action="/cart/{}"'.format(CART_ID), html)
        self.assertIn('name="quantity" type="number" min="1"', html)
        self.assertIn('action="/order/checkout"', html)
        self.assertIn("46,800원", html)
        self.assertIn("3,000원", html)
        self.assertIn('data-quantity-change="-1"', html)
        self.assertIn('data-quantity-change="1"', html)
        self.user_cart_query.eq.assert_any_call("profile_id", "user-1")
        selected = self.user_carts_table.select.call_args.args[0]
        self.assertIn("products!carts_product_id_fkey", selected)
        self.assertIn("product_options!cart_option_product_fk", selected)

    def test_cart_shipping_boundary_and_zero_sale_price(self):
        self.login_test_user()
        for price, expected_shipping, expected_total in (
            (49999, "3,000원", "52,999원"),
            (50000, "무료", "50,000원"),
            (0, "3,000원", "3,000원"),
        ):
            with self.subTest(price=price):
                self.user_cart_query.execute.return_value.data = [
                    cart_row(quantity=1, price=99999, sale_price=price, additional_price=0),
                ]
                html = self.client.get("/cart").get_data(as_text=True)
                self.assertIn('id="cart-shipping">{}</span>'.format(expected_shipping), html)
                self.assertIn('class="cart-total">{}</strong>'.format(expected_total), html)

    def test_sold_out_item_disables_order_and_quantity_changes(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row(stock=0)]
        html = self.client.get("/cart").get_data(as_text=True)
        self.assertIn("품절됨", html)
        self.assertIn("품절된 상품이 있어 주문할 수 없습니다", html)
        self.assertIn('data-stock="0"', html)
        self.assertRegex(html, r'data-quantity-change="-1"[^>]*disabled')
        self.assertRegex(html, r'data-quantity-change="1"[^>]*disabled')
        self.assertRegex(html, r'id="checkout-button"[^>]*disabled')
        response = self.client.get("/order/checkout")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/cart")
        self.assertEqual(self.client.post("/checkout").status_code, 303)
        self.user_carts_table.delete.assert_not_called()

    def test_cart_blocks_checkout_for_insufficient_or_inaccessible_items(self):
        self.login_test_user()
        for item, notice in (
            (cart_row(quantity=2, stock=1), "재고가 부족한 상품의 수량을 변경해 주세요."),
            ({**cart_row(), "option": None}, "판매 중지된 상품을 삭제해 주세요."),
        ):
            with self.subTest(notice=notice):
                self.user_cart_query.execute.return_value.data = [item]
                html = self.client.get("/cart").get_data(as_text=True)
                self.assertIn(notice, html)
                self.assertRegex(html, r'id="checkout-button"[^>]*disabled')
                self.assertEqual(self.client.post("/checkout").status_code, 400)
        self.user_carts_table.delete.assert_not_called()

    def test_checkout_review_uses_delivery_charge_without_deleting_cart(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]
        response = self.client.get("/order/checkout")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        for expected in (
            "주문서", "배송지 정보", "수령인 이름", "휴대폰 번호", "배송 주소", "배송 메모",
            "43,800원", "3,000원", "46,800원", "결제하기",
            "토스페이먼츠 결제창",
        ):
            self.assertIn(expected, html)
        self.assertIn('name="address" rows="3" minlength="5"', html)
        self.assertIn('name="recipient_name"', html)
        self.assertIn('name="phone"', html)
        self.assertIn('name="phone_prefix"', html)
        self.assertIn('<option value="010" selected>', html)
        self.assertIn('<option value="011" ', html)
        self.assertIn('<option value="other" ', html)
        self.assertIn('pattern="[0-9]{3}" maxlength="3"', html)
        self.assertIn('pattern="[0-9]{8}" maxlength="8"', html)
        self.assertIn('name="memo"', html)
        self.assertIn('action="/order/create"', html)
        self.assertIn('button.disabled = true', html)
        self.user_carts_table.delete.assert_not_called()

    def test_checkout_requires_login_and_redirects_empty_cart(self):
        response = self.client.get("/order/checkout")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/auth/login?error=login_required")

        self.login_test_user()
        self.user_cart_query.execute.return_value.data = []
        response = self.client.get("/order/checkout")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/cart")

    def test_checkout_rejects_invalid_delivery_details_without_deleting_cart(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]
        response = self.client.post("/checkout", data={
            "recipient_name": "받는 사람",
            "phone": "010-12345678",
            "address": "서울",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("휴대폰 번호 앞자리 3자리와 뒷자리 8자리", response.get_data(as_text=True))
        self.assertIn('value="받는 사람"', response.get_data(as_text=True))
        self.user_carts_table.delete.assert_not_called()

        response = self.client.post("/checkout", data={
            "recipient_name": "받는 사람",
            "phone": "010-1234-5678",
            "address": "서울",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("주소를 5자 이상", response.get_data(as_text=True))
        self.user_carts_table.delete.assert_not_called()

        response = self.client.post("/checkout", data={
            "recipient_name": "받는 사람",
            "phone_prefix": "other",
            "phone_other_prefix": "019",
            "phone": "12345678",
            "address": "서울",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("주소를 5자 이상", response.get_data(as_text=True))
        self.assertIn('<option value="other" selected>', response.get_data(as_text=True))
        self.user_carts_table.delete.assert_not_called()

    def test_order_accepts_selected_and_custom_phone_prefixes(self):
        self.prepare_payment_order()
        update = self.create_client.return_value.table.return_value.update.return_value
        update.eq.return_value = update
        update.is_.return_value = update
        update.execute.return_value.data = [{"id": ORDER_ID}]
        for prefix, other, expected in (
            ("010", "", "010-1234-5678"),
            ("011", "", "011-1234-5678"),
            ("other", "019", "019-1234-5678"),
        ):
            with self.subTest(prefix=prefix):
                self.orders_table.insert.reset_mock()
                response = self.client.post("/order/create", data={
                    "recipient_name": "받는 사람", "phone_prefix": prefix,
                    "phone_other_prefix": other, "phone": "12345678", "address": "서울시 강남구",
                })
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.location, "/payment/checkout/" + ORDER_ID)
                self.assertEqual(
                    self.orders_table.insert.call_args.args[0]["recipient_phone"], expected,
                )

    def test_order_rejects_invalid_split_phone_and_preserves_input(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]
        for prefix, other, phone in (
            ("010", "", "1234567"),
            ("011", "", "123456789"),
            ("other", "01", "912345678"),
            ("other", "abc", "12345678"),
            ("019", "", "12345678"),
        ):
            with self.subTest(prefix=prefix, other=other, phone=phone):
                response = self.client.post("/order/create", data={
                    "recipient_name": "받는 사람", "phone_prefix": prefix,
                    "phone_other_prefix": other, "phone": phone, "address": "서울시 강남구",
                })
                self.assertEqual(response.status_code, 400)
                self.assertIn("휴대폰 번호 앞자리 3자리와 뒷자리 8자리", response.get_data(as_text=True))
        self.orders_table.insert.assert_not_called()

        response = self.client.post("/order/create", data={
            "recipient_name": "받는 사람", "phone_prefix": "other",
            "phone_other_prefix": "019", "phone": "12345678", "address": "서울",
        })
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn('<option value="other" selected>', html)
        self.assertIn('value="019"', html)
        self.assertIn('value="12345678"', html)
        self.assertIn("주소를 5자 이상", html)

    def test_legacy_full_phone_supports_other_prefixes_and_rejects_bad_formats(self):
        from app.routes.shop import normalize_phone

        for value, expected in (
            ("01112345678", "011-1234-5678"),
            ("019-1234-5678", "019-1234-5678"),
            ("019-12345678", None),
            ("0191234567", None),
            ("019123456789", None),
            ("０１９12345678", None),
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_phone(value), expected)

    def test_payment_fail_displays_message_safely_and_handles_missing_message(self):
        response = self.client.get("/payment/fail", query_string={
            "message": "결제 취소 <script>alert(1)</script>",
        })
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("결제 취소 &lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("주문번호", html)
        response = self.client.get("/payment/fail")
        self.assertIn("결제가 취소되었거나 인증에 실패했습니다.", response.get_data(as_text=True))

    def test_order_create_inserts_owned_order_and_price_snapshot_with_user_jwt(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]

        self.create_client.return_value.table.side_effect = None
        admin_update = self.create_client.return_value.table.return_value.update.return_value
        admin_update.eq.return_value = admin_update
        admin_update.is_.return_value = admin_update
        admin_update.execute.return_value.data = [{"id": ORDER_ID}]
        with patch.dict("os.environ", {"APP_ENV": "production"}), \
                patch("app.routes.shop.verify_pending_order", return_value=([], 3000, 46800)):
            response = self.client.post("/order/create", json={
                "recipient_name": "받는 사람",
                "recipient_phone": "01012345678",
                "shipping_address": "서울시 강남구",
                "memo": "문 앞에 놓아 주세요",
            })
            self.assertEqual(self.client.post("/checkout").status_code, 403)

        self.assertEqual(response.status_code, 201)
        self.create_client.assert_called_once()
        self.assertTrue(response.json["success"])
        self.assertRegex(response.json["order_number"], r"^VF-[0-9A-F]{32}$")
        self.orders_table.insert.assert_called_once_with({
            "profile_id": "user-1",
            "order_number": response.json["order_number"],
            "shipping_address": "서울시 강남구",
            "recipient_name": "받는 사람",
            "recipient_phone": "010-1234-5678",
            "shipping_memo": "문 앞에 놓아 주세요",
        })
        self.order_items_table.insert.assert_called_once_with([{
            "order_id": ORDER_ID,
            "product_id": PRODUCT_ID,
            "option_id": OPTION_ID,
            "product_name": PRODUCT["name"],
            "color": "검정",
            "size": "M",
            "quantity": 2,
            "price": 21900,
        }])
        self.assertEqual(response.json["payment_url"], "/payment/checkout/" + ORDER_ID)
        self.create_client.return_value.table.assert_called_once_with("orders")
        self.create_client.return_value.table.return_value.update.assert_called_once_with(
            {"shipping_fee": 3000, "total_amount": 46800},
        )
        admin_update.eq.assert_any_call("profile_id", "user-1")
        self.user_carts_table.delete.assert_not_called()
        self.assertEqual(
            self.auth_create_client.call_args.kwargs["options"].headers["Authorization"],
            "Bearer user-access-token",
        )

    def prepare_payment_order(self, *, status="pending", total=46800, key=None):
        self.login_test_user()
        self.create_client.return_value.table.side_effect = None
        number = "VF-" + "A" * 32
        order = {
            "id": ORDER_ID, "profile_id": "user-1", "order_number": number,
            "status": status, "total_amount": total, "shipping_fee": 3000, "payment_key": key,
        }
        order_query = self.orders_table.select.return_value
        order_query.eq.return_value = order_query
        order_query.execute.return_value.data = [order]
        item_query = self.order_items_table.select.return_value
        item_query.eq.return_value = item_query
        item_query.execute.return_value.data = [{
            "product_id": PRODUCT_ID, "option_id": OPTION_ID, "quantity": 2, "price": 21900,
        }]
        self.user_cart_query.execute.return_value.data = [cart_row()]
        return order

    def test_order_calculates_prices_and_preserves_cart_before_payment(self):
        self.prepare_payment_order()
        update = self.create_client.return_value.table.return_value.update.return_value
        update.eq.return_value = update
        update.is_.return_value = update
        update.execute.return_value.data = [{"id": ORDER_ID}]
        response = self.client.post("/order/create", data={
            "recipient_name": "받는 사람", "phone": "01012345678", "address": "서울시 강남구",
        })
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/payment/checkout/" + ORDER_ID)
        self.create_client.return_value.table.assert_called_once_with("orders")
        self.create_client.return_value.table.return_value.update.assert_called_once_with(
            {"shipping_fee": 3000, "total_amount": 46800},
        )
        self.user_carts_table.delete.assert_not_called()
        update.eq.assert_any_call("profile_id", "user-1")

    def test_order_rejects_price_changes_before_secret_write(self):
        self.prepare_payment_order()
        self.order_items_table.select.return_value.execute.return_value.data[0]["price"] = 1
        with self.assertLogs("app", level="ERROR"):
            response = self.client.post("/order/create", data={
                "recipient_name": "받는 사람", "phone": "01012345678", "address": "서울시 강남구",
            })
        self.assertEqual(response.status_code, 409)
        self.create_client.assert_not_called()
        self.user_carts_table.delete.assert_not_called()

    def test_checkout_validates_ownership_price_and_free_amount(self):
        self.assertEqual(self.client.get("/payment/checkout/" + ORDER_ID).status_code, 303)
        order = self.prepare_payment_order()
        response = self.client.get("/payment/checkout/" + ORDER_ID)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn(".payment({", html)
        self.assertIn('"CARD"', html)
        self.assertIn("test_ck_example", html)
        self.assertNotIn("test_sk_example", html)
        with patch.dict("os.environ", {
            "TOSSPAYMENTS_REAL_CLIENT_KEY": "live_ck_example",
            "TOSSPAYMENTS_REAL_SECRET_KEY": "live_sk_example",
        }):
            live_html = self.client.get("/payment/checkout/" + ORDER_ID).get_data(as_text=True)
        self.assertIn("실제 결제가 진행됩니다", live_html)
        self.assertNotIn("테스트 결제이며", live_html)
        self.orders_table.select.return_value.eq.assert_any_call("profile_id", "user-1")
        order["shipping_fee"] = 0
        self.assertEqual(self.client.get("/payment/checkout/" + ORDER_ID).status_code, 409)
        order["shipping_fee"] = 3000
        self.user_cart_query.execute.return_value.data = [cart_row(additional_price=3000)]
        self.assertEqual(self.client.get("/payment/checkout/" + ORDER_ID).status_code, 409)
        self.orders_table.select.return_value.execute.return_value.data = []
        self.assertEqual(self.client.get("/payment/checkout/" + ORDER_ID).status_code, 404)
        self.orders_table.select.return_value.execute.return_value.data = [order]
        order["profile_id"] = "other-user"
        self.assertEqual(self.client.get("/payment/checkout/" + ORDER_ID).status_code, 404)
        order["profile_id"] = "user-1"
        order["status"] = "paid"
        self.assertEqual(self.client.get("/payment/checkout/" + ORDER_ID).status_code, 409)
        order.update(status="pending", total_amount=0, shipping_fee=0)
        with patch("app.routes.shop.verify_pending_order", return_value=(
            [{"product": {"name": "무료 상품"}}], 0, 0,
        )):
            html = self.client.get("/payment/checkout/" + ORDER_ID).get_data(as_text=True)
        self.assertIn("무료 주문은 지원하지 않습니다", html)
        self.assertNotIn("js.tosspayments.com", html)

    def test_success_confirms_and_applies_rpc_once(self):
        order = self.prepare_payment_order()
        query = {"paymentKey": "test-key", "orderId": order["order_number"], "amount": "46800"}
        confirmation = MagicMock(status_code=200)
        confirmation.json.return_value = {
            "status": "DONE", "paymentKey": "test-key", "orderId": order["order_number"],
            "totalAmount": 46800,
        }
        admin = self.create_client.return_value
        admin.rpc.return_value.execute.return_value.data = "applied"
        with patch("app.routes.shop.requests.post", return_value=confirmation) as post:
            response = self.client.get("/payment/success", query_string=query)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/order/complete/" + ORDER_ID)
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        post.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/confirm",
            json={"paymentKey": "test-key", "orderId": order["order_number"], "amount": 46800},
            auth=("test_sk_example", ""), headers={"Idempotency-Key": "test-key"}, timeout=10,
        )
        admin.rpc.assert_called_once_with("complete_payment", {
            "p_order_id": ORDER_ID, "p_profile_id": "user-1",
            "p_payment_key": "test-key", "p_amount": 46800,
        })
        order.update(status="paid", payment_key="test-key")
        with patch("app.routes.shop.requests.post") as post:
            self.assertEqual(self.client.get("/payment/success", query_string=query).status_code, 303)
            post.assert_not_called()

    def test_success_rejects_tampered_amount_and_recovers_ambiguous_result(self):
        order = self.prepare_payment_order()
        query = {"paymentKey": "test-key", "orderId": order["order_number"], "amount": "46800"}
        with patch("app.routes.shop.requests.post") as post:
            for bad in ("46800.0", "0", "-1", "46801", "abc", "9007199254740992"):
                with self.subTest(amount=bad):
                    self.assertEqual(self.client.get(
                        "/payment/success", query_string={**query, "amount": bad},
                    ).status_code, 400)
            post.assert_not_called()
        order["profile_id"] = "other-user"
        with patch("app.routes.shop.requests.post") as post:
            self.assertEqual(self.client.get("/payment/success", query_string=query).status_code, 404)
            post.assert_not_called()
        order["profile_id"] = "user-1"
        with patch("app.routes.shop.requests.post") as post:
            response = self.client.get("/payment/success", query_string={
                **query, "orderId": "VF-" + "B" * 32,
            })
            self.assertEqual(response.status_code, 404)
            order["status"] = "cancelled"
            self.assertEqual(self.client.get("/payment/success", query_string=query).status_code, 409)
            order["status"] = "pending"
            order["total_amount"] = "46800.5"
            self.assertEqual(self.client.get("/payment/success", query_string=query).status_code, 400)
            post.assert_not_called()
        order["total_amount"] = 46800
        with patch("app.routes.shop.requests.post", side_effect=requests.Timeout), \
                patch("app.routes.shop.lookup_approval", return_value=None), \
                self.assertLogs("app", level="CRITICAL"):
            response = self.client.get("/payment/success", query_string=query)
        self.assertEqual(response.status_code, 503)
        self.assertIn("다시 결제하지 말고", response.get_data(as_text=True))
        self.create_client.return_value.rpc.assert_not_called()
        self.create_client.return_value.rpc.return_value.execute.return_value.data = "already_applied"
        lookup = MagicMock(status_code=200)
        lookup.json.return_value = {
            "status": "DONE", "paymentKey": "test-key",
            "orderId": order["order_number"], "totalAmount": 46800,
        }
        with patch("app.routes.shop.requests.post", side_effect=requests.Timeout), \
                patch("app.routes.shop.requests.get", return_value=lookup) as get:
            self.assertEqual(self.client.get("/payment/success", query_string=query).status_code, 303)
        get.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/test-key",
            auth=("test_sk_example", ""), timeout=10,
        )

    def test_success_does_not_finalize_when_rpc_rejects(self):
        order = self.prepare_payment_order()
        query = {"paymentKey": "test-key", "orderId": order["order_number"], "amount": "46800"}
        confirmation = MagicMock(status_code=200)
        confirmation.json.return_value = {
            "status": "DONE", "paymentKey": "test-key",
            "orderId": order["order_number"], "totalAmount": 46800,
        }
        self.create_client.return_value.rpc.return_value.execute.return_value.data = {"status": "failed"}
        lookup = MagicMock(status_code=200)
        lookup.json.return_value = confirmation.json.return_value
        with patch("app.routes.shop.requests.post", return_value=confirmation), \
                patch("app.routes.shop.requests.get", return_value=lookup) as get, \
                self.assertLogs("app", level="CRITICAL") as logs:
            response = self.client.get("/payment/success", query_string=query)
        self.assertEqual(response.status_code, 503)
        self.assertIn("다시 결제하지 말고", response.get_data(as_text=True))
        get.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/test-key",
            auth=("test_sk_example", ""), timeout=10,
        )
        self.assertIn("승인 확인", logs.output[0])
        self.assertNotIn("test-key", logs.output[0])

    def test_success_recovers_when_rpc_raises_and_lookup_is_unavailable(self):
        order = self.prepare_payment_order()
        query = {"paymentKey": "test-key", "orderId": order["order_number"], "amount": "46800"}
        confirmation = MagicMock(status_code=200)
        confirmation.json.return_value = {
            "status": "DONE", "paymentKey": "test-key",
            "orderId": order["order_number"], "totalAmount": 46800,
        }
        self.create_client.return_value.rpc.return_value.execute.side_effect = ConnectError("오류")
        with patch("app.routes.shop.requests.post", return_value=confirmation), \
                patch("app.routes.shop.requests.get", side_effect=requests.Timeout) as get, \
                self.assertLogs("app", level="CRITICAL") as logs:
            response = self.client.get("/payment/success", query_string=query)
        self.assertEqual(response.status_code, 503)
        self.assertIn("다시 결제하지 말고", response.get_data(as_text=True))
        self.assertIn("확인 불가", logs.output[0])
        get.assert_called_once()

    def test_order_complete_shows_badge_for_each_status(self):
        self.login_test_user()
        query = self.orders_table.select.return_value
        query.eq.return_value = query
        for status, label, color in (
            ("pending", "결제대기", "secondary"), ("paid", "결제완료", "primary"),
            ("preparing", "상품준비중", "primary"), ("shipped", "배송중", "info"),
            ("delivered", "배송완료", "success"), ("refund_requested", "환불신청됨", "warning"),
            ("refunded", "환불완료", "warning"), ("cancelled", "주문취소", "secondary"),
        ):
            with self.subTest(status=status):
                query.execute.return_value.data = [{
                    "status": status, "order_number": "VF-TEST",
                    "total_amount": 0, "shipping_fee": 0, "items": [],
                }]
                html = self.client.get("/order/complete/" + ORDER_ID).get_data(as_text=True)
                self.assertIn(f'text-bg-{color} fs-6">{label}</span>', html)
                self.assertEqual("상품 준비가 시작되면" in html, status == "paid")
                self.assertEqual("주문이 완료되었습니다" in html, status == "paid")

    def test_order_complete_hides_orders_not_owned_by_user(self):
        self.login_test_user()
        query = self.orders_table.select.return_value
        query.eq.return_value = query
        query.execute.return_value.data = []

        response = self.client.get("/order/complete/" + ORDER_ID)

        self.assertEqual(response.status_code, 404)
        query.eq.assert_any_call("profile_id", "user-1")

    def test_order_create_requires_login_and_rejects_invalid_phone_or_stock(self):
        response = self.client.post("/order/create", json={})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/auth/login?error=login_required")

        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]
        response = self.client.post("/order/create", json={
            "recipient_name": "받는 사람",
            "recipient_phone": "0101234567",
            "shipping_address": "서울시 강남구",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["success"], False)
        self.orders_table.insert.assert_not_called()

        self.user_cart_query.execute.return_value.data = [cart_row(quantity=6, stock=5)]
        response = self.client.post("/order/create", json={
            "recipient_name": "받는 사람",
            "recipient_phone": "010-1234-5678",
            "shipping_address": "서울시 강남구",
        })
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/cart")
        self.orders_table.insert.assert_not_called()

    def test_order_create_cleans_up_header_if_items_insert_fails(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [cart_row()]
        self.order_items_table.insert.return_value.execute.side_effect = ConnectError(
            "connection failed"
        )
        order_delete = self.orders_table.delete.return_value
        order_delete.eq.return_value = order_delete
        order_delete.select.return_value = order_delete
        order_delete.execute.return_value.data = [{"id": ORDER_ID}]

        with self.assertLogs("app", level="ERROR"):
            response = self.client.post("/order/create", json={
                "recipient_name": "받는 사람",
                "recipient_phone": "010-1234-5678",
                "shipping_address": "서울시 강남구",
            })

        self.assertEqual(response.status_code, 503)
        self.orders_table.delete.assert_called_once()
        self.orders_table.delete.return_value.eq.assert_any_call("id", ORDER_ID)
        self.orders_table.delete.return_value.eq.assert_any_call("profile_id", "user-1")

    def test_authenticated_cart_remove_filters_profile_and_cart_id(self):
        self.login_test_user()
        delete = self.user_carts_table.delete.return_value
        delete.eq.return_value = delete
        delete.execute.return_value.data = [{"id": "00000000-0000-4000-8000-000000000021"}]
        response = self.client.post("/cart/remove", data={
            "cart_id": "00000000-0000-4000-8000-000000000021",
        })
        self.assertEqual(response.status_code, 303)
        delete.eq.assert_any_call("profile_id", "user-1")
        delete.eq.assert_any_call("id", "00000000-0000-4000-8000-000000000021")

    def test_cart_delete_requires_login_and_scopes_deletion_to_owner(self):
        response = self.client.delete("/cart/" + CART_ID)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/auth/login")
        self.login_test_user()
        delete = self.user_carts_table.delete.return_value
        delete.eq.return_value = delete
        delete.execute.return_value.data = [{"id": CART_ID}]
        response = self.client.delete("/cart/" + CART_ID)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["success"])
        delete.eq.assert_any_call("id", CART_ID)
        delete.eq.assert_any_call("profile_id", "user-1")
        self.assertEqual(
            self.auth_create_client.call_args.kwargs["options"].headers["Authorization"],
            "Bearer user-access-token",
        )

    def test_cart_delete_rejects_missing_or_inaccessible_items(self):
        self.login_test_user()
        delete = self.user_carts_table.delete.return_value
        delete.eq.return_value = delete
        delete.execute.return_value.data = []
        response = self.client.delete("/cart/" + CART_ID)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json["success"])
        delete.eq.assert_any_call("profile_id", "user-1")
        delete.reset_mock()
        response = self.client.delete("/cart/not-a-uuid")
        self.assertEqual(response.status_code, 404)
        delete.execute.assert_not_called()

    def test_cart_delete_reports_database_failure(self):
        self.login_test_user()
        delete = self.user_carts_table.delete.return_value
        delete.eq.return_value = delete
        delete.execute.side_effect = ConnectError("connection failed")
        with self.assertLogs("app", level="ERROR"):
            response = self.client.delete("/cart/" + CART_ID)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json["success"])

    def test_cart_delete_sends_user_jwt_and_owner_filter_to_supabase(self):
        self.login_test_user()

        def respond(request):
            self.assertEqual(request.method, "DELETE")
            self.assertTrue(request.url.path.endswith("/carts"))
            self.assertEqual(request.headers["authorization"], "Bearer user-access-token")
            self.assertEqual(request.url.params["id"], "eq." + CART_ID)
            self.assertEqual(request.url.params["profile_id"], "eq.user-1")
            return httpx.Response(200, json=[{"id": CART_ID}])

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.delete("/cart/" + CART_ID)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"success": True})

    def test_authenticated_checkout_deletes_only_displayed_cart_rows(self):
        self.login_test_user()
        cart_id = "00000000-0000-4000-8000-000000000021"
        self.user_cart_query.execute.return_value.data = [cart_row()]
        delete = self.user_carts_table.delete.return_value
        delete.eq.return_value = delete
        delete.in_.return_value = delete
        delete.execute.return_value.data = [{"id": cart_id}]
        response = self.client.post("/checkout", data={
            "recipient_name": "받는 사람",
            "phone": "010-1234-5678",
            "address": "서울시 강남구",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("46,800원", response.get_data(as_text=True))
        delete.eq.assert_any_call("profile_id", "user-1")
        delete.in_.assert_called_once_with("id", [cart_id])

    def test_cart_add_and_view_with_real_supabase_request_builder(self):
        self.login_test_user()
        option_id = "00000000-0000-4000-8000-000000000011"
        cart_id = "00000000-0000-4000-8000-000000000021"
        saved = []

        def respond(request):
            self.assertEqual(request.headers["authorization"], "Bearer user-access-token")
            self.assertEqual(request.headers["apikey"], "test-key")
            if request.url.path.endswith("/product_options"):
                if request.url.params.get("id") == "eq." + option_id:
                    return httpx.Response(200, json=[{"product_id": PRODUCT_ID, "stock": 5}])
                return httpx.Response(200, json=[{
                    "id": option_id, "product_id": PRODUCT_ID, "color": "검정",
                    "size": "M", "additional_price": 2000,
                }])
            self.assertTrue(request.url.path.endswith("/carts"))
            if request.method == "GET":
                self.assertEqual(request.url.params.get("profile_id"), "eq.user-1")
                if "product:products!" in request.url.params.get("select", ""):
                    return httpx.Response(200, json=[
                        {**row, "product": cart_row()["product"], "option": cart_row()["option"]}
                        for row in saved
                    ])
                return httpx.Response(200, json=saved)
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.params.get("on_conflict"), "profile_id,option_id")
            body = json.loads(request.content)
            self.assertEqual(body["profile_id"], "user-1")
            self.assertEqual(body["option_id"], option_id)
            saved[:] = [{"id": cart_id, **body}]
            return httpx.Response(201, json=saved)

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.post("/cart/add", json={"option_id": option_id, "quantity": 2})
            self.assertEqual(response.status_code, 200)
            response = self.client.get("/cart")
        self.assertEqual(response.status_code, 200)
        self.assertIn("43,800원", response.get_data(as_text=True))
        self.assertIn("검정 · M", response.get_data(as_text=True))

    def test_cart_add_reports_database_error_without_success(self):
        self.login_test_user()
        self.user_cart_query.execute.side_effect = ConnectError("connection failed")
        with self.assertLogs("app", level="ERROR"):
            response = self.client.post("/cart/add", json={
                "option_id": "00000000-0000-4000-8000-000000000011",
                "quantity": 1,
            })
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json["success"])
        self.user_carts_table.upsert.assert_not_called()

    def test_cart_quantity_requires_login_and_valid_quantity(self):
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 1})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/auth/login")
        self.login_test_user()
        for quantity in (0, -1, True, 1.5, "2", None):
            with self.subTest(quantity=quantity):
                response = self.client.patch("/cart/" + CART_ID, json={"quantity": quantity})
                self.assertEqual(response.status_code, 400)
        self.user_carts_table.update.assert_not_called()

    def test_cart_quantity_denies_unknown_or_other_users_cart(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = []
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 1})
        self.assertEqual(response.status_code, 404)
        self.user_cart_query.eq.assert_any_call("id", CART_ID)
        self.user_cart_query.eq.assert_any_call("profile_id", "user-1")
        self.user_carts_table.update.assert_not_called()
        self.user_options_table.select.assert_not_called()

    def test_cart_quantity_rejects_insufficient_stock_without_writing(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [{
            "id": CART_ID, "product_id": PRODUCT_ID, "option_id": OPTION_ID,
        }]
        self.user_option_query.execute.return_value.data = [{
            "stock": 2, "additional_price": 2000,
        }]
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 3})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["message"], "재고가 부족합니다(현재 2개)")
        self.user_carts_table.update.assert_not_called()

    def test_cart_quantity_updates_owned_row_and_returns_current_subtotal(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [{
            "id": CART_ID, "product_id": PRODUCT_ID, "option_id": OPTION_ID,
        }]
        self.user_option_query.execute.return_value.data = [{
            "stock": 5, "additional_price": 2000,
        }]
        update = self.user_carts_table.update.return_value
        update.eq.return_value = update
        update.execute.return_value.data = [{"quantity": 3}]
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 3})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["subtotal"], 65700)
        self.user_option_query.eq.assert_any_call("id", OPTION_ID)
        self.user_option_query.eq.assert_any_call("product_id", PRODUCT_ID)
        self.user_carts_table.update.assert_called_once_with({"quantity": 3})
        update.eq.assert_any_call("id", CART_ID)
        update.eq.assert_any_call("profile_id", "user-1")
        self.assertEqual(
            self.auth_create_client.call_args.kwargs["options"].headers["Authorization"],
            "Bearer user-access-token",
        )

    def test_cart_quantity_uses_zero_sale_price_and_reports_missing_update(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [{
            "id": CART_ID, "product_id": PRODUCT_ID, "option_id": OPTION_ID,
        }]
        self.user_option_query.execute.return_value.data = [{
            "stock": 2, "additional_price": 500,
        }]
        self.query.execute.return_value.data = [{**PRODUCT, "sale_price": 0}]
        update = self.user_carts_table.update.return_value
        update.eq.return_value = update
        update.execute.return_value.data = [{"quantity": 2}]
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 2})
        self.assertEqual(response.json["subtotal"], 1000)
        update.execute.return_value.data = []
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 2})
        self.assertEqual(response.status_code, 409)

    def test_cart_quantity_handles_missing_option_and_database_failure(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [{
            "id": CART_ID, "product_id": PRODUCT_ID, "option_id": OPTION_ID,
        }]
        self.user_option_query.execute.return_value.data = []
        response = self.client.patch("/cart/" + CART_ID, json={"quantity": 1})
        self.assertEqual(response.status_code, 404)
        self.user_carts_table.update.assert_not_called()
        self.user_option_query.execute.side_effect = ConnectError("connection failed")
        with self.assertLogs("app", level="ERROR"):
            response = self.client.patch("/cart/" + CART_ID, json={"quantity": 1})
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json["success"])
        self.user_carts_table.update.assert_not_called()

    def test_cart_quantity_uses_owned_filters_with_real_supabase_client(self):
        self.login_test_user()
        self.query.execute.return_value.data = [{**PRODUCT, "sale_price": None}]
        requests = []

        def respond(request):
            self.assertEqual(request.headers["authorization"], "Bearer user-access-token")
            requests.append((request.method, request.url.path))
            if request.url.path.endswith("/carts"):
                self.assertEqual(request.url.params["id"], "eq." + CART_ID)
                self.assertEqual(request.url.params["profile_id"], "eq.user-1")
                if request.method == "GET":
                    return httpx.Response(200, json=[{
                        "id": CART_ID, "product_id": PRODUCT_ID, "option_id": OPTION_ID,
                    }])
                self.assertEqual(request.method, "PATCH")
                self.assertEqual(request.url.params["product_id"], "eq." + PRODUCT_ID)
                self.assertEqual(request.url.params["option_id"], "eq." + OPTION_ID)
                self.assertEqual(json.loads(request.content), {"quantity": 2})
                return httpx.Response(200, json=[{"quantity": 2}])
            self.assertTrue(request.url.path.endswith("/product_options"))
            self.assertEqual(request.url.params["id"], "eq." + OPTION_ID)
            self.assertEqual(request.url.params["product_id"], "eq." + PRODUCT_ID)
            return httpx.Response(200, json=[{"stock": 2, "additional_price": 500}])

        def real_client(url, key, options=None):
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return create_client(url, key, options=options)

        with patch("app.routes.auth.create_client", side_effect=real_client):
            response = self.client.patch("/cart/" + CART_ID, json={"quantity": 2})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["subtotal"], 60800)
        self.assertEqual([method for method, _ in requests], ["GET", "GET", "PATCH"])

    def test_product_detail_not_found_and_invalid_product_id(self):
        self.assertEqual(self.client.get("/products/not-a-uuid").status_code, 404)
        self.query.execute.return_value.data = []
        self.assertEqual(self.client.get("/products/" + PRODUCT_ID).status_code, 404)

    def test_home_connection_error_logs_and_displays_empty_list(self):
        self.query.execute.side_effect = ConnectError("connection failed")
        with self.assertLogs("app", level="ERROR") as logs:
            response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("베이직 크롭 티셔츠", response.get_data(as_text=True))
        self.assertIn("Supabase 상품 조회에 실패했습니다", "\n".join(logs.output))

    def test_home_missing_configuration_logs_and_displays_empty_list(self):
        with patch.dict("os.environ", {"SUPABASE_URL": ""}):
            with self.assertLogs("app", level="ERROR"):
                response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("베이직 크롭 티셔츠", response.get_data(as_text=True))
        self.create_client.assert_not_called()

    def test_cart_and_demo_checkout_use_current_sale_price(self):
        self.login_test_user()
        self.user_cart_query.execute.return_value.data = [
            cart_row(quantity=2, additional_price=0),
        ]
        response = self.client.get("/cart")
        self.assertIn("39,800원", response.get_data(as_text=True))
        delete = self.user_carts_table.delete.return_value
        delete.eq.return_value = delete
        delete.in_.return_value = delete
        delete.execute.return_value.data = [{"id": CART_ID}]
        response = self.client.post("/checkout", data={
            "recipient_name": "받는 사람",
            "phone": "010-1234-5678",
            "address": "서울시 강남구",
        })
        self.assertIn("42,800원", response.get_data(as_text=True))
        self.assertIn("실제 결제는 진행되지 않았습니다", response.get_data(as_text=True))
        self.user_carts_table.delete.assert_called_once()

    def test_invalid_product_and_empty_checkout(self):
        self.login_test_user()
        self.assertEqual(self.client.post("/cart/add", json={
            "option_id": "missing", "quantity": 1,
        }).status_code, 400)
        self.user_option_query.execute.return_value.data = []
        self.assertEqual(self.client.post("/cart/add", json={
            "option_id": "00000000-0000-4000-8000-000000000011", "quantity": 1,
        }).status_code, 404)
        self.assertEqual(self.client.post("/checkout").status_code, 303)

    def test_unavailable_product_can_be_removed_but_not_ordered(self):
        with self.client.session_transaction() as session:
            session["cart"] = {PRODUCT_ID: 1}
        self.query.execute.return_value.data = []
        html = self.client.get("/cart").get_data(as_text=True)
        self.assertIn("판매 중지된 상품", html)
        self.assertIn('data-legacy-id="{}"'.format(PRODUCT_ID), html)
        self.assertIn("이 상품을 장바구니에서 삭제하시겠습니까?", html)
        self.assertEqual(self.client.post("/checkout").status_code, 303)
        response = self.client.post("/cart/remove", data={"product_id": PRODUCT_ID})
        self.assertEqual(response.status_code, 303)
        self.assertIn("장바구니가 비어 있습니다", self.client.get("/cart").get_data(as_text=True))

    def test_checkout_connection_failure_preserves_cart(self):
        self.login_test_user()
        self.user_cart_query.execute.side_effect = ConnectError("connection failed")
        with self.assertLogs("app", level="ERROR"):
            self.assertEqual(self.client.post("/checkout").status_code, 503)
        self.user_carts_table.delete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
