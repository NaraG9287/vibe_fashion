"""상품 목록과 데모 장바구니 페이지."""

import math
import os
import re
import secrets
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

import httpx
import requests
from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from httpx import HTTPError, InvalidURL
from postgrest.exceptions import APIError
from supabase import create_client
from supabase._sync.client import SupabaseException
from werkzeug.exceptions import ServiceUnavailable

shop = Blueprint("shop", __name__)

REFUND_CATEGORIES = {"단순변심", "상품불량", "배송오류", "사이즈불일치", "기타"}
TOSS_PAYMENTS_URL = "https://api.tosspayments.com/v1/payments"


@shop.after_request
def protect_payment_response(response):
    if request.endpoint == "shop.payment_success":
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


class ProductLookupError(Exception):
    pass


def fetch_products(*, featured=False, product_ids=None):
    try:
        url = os.getenv("SUPABASE_URL")
        key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
        if not url or not key:
            raise ValueError("SUPABASE_URL과 SUPABASE_PUBLISHABLE_KEY를 설정하세요.")
        query = (
            create_client(url, key)
            .table("products")
            .select("id,name,price,sale_price,thumbnail_url")
            .eq("is_active", True)
        )
        if featured:
            query = query.eq("is_featured", True).limit(4)
        if product_ids is not None:
            query = query.in_("id", product_ids)
        return query.execute().data
    except (HTTPError, InvalidURL, APIError, SupabaseException, ValueError) as exc:
        current_app.logger.exception("Supabase 상품 조회에 실패했습니다.")
        raise ProductLookupError from exc


def selling_price(product):
    return product["sale_price"] if product["sale_price"] is not None else product["price"]


def fetch_product_colors(product_id):
    try:
        rows = (
            create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_PUBLISHABLE_KEY"))
            .table("product_options")
            .select("color")
            .eq("product_id", product_id)
            .execute()
            .data
        )
        return list(dict.fromkeys(row["color"] for row in rows if row.get("color")))
    except (HTTPError, InvalidURL, APIError, SupabaseException, ValueError) as exc:
        current_app.logger.exception("Supabase 상품 색상 조회에 실패했습니다.")
        raise ProductLookupError from exc


def fetch_color_sizes(product_id, color):
    try:
        return (
            create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_PUBLISHABLE_KEY"))
            .table("product_options")
            .select("id,size,stock,additional_price")
            .eq("product_id", product_id)
            .eq("color", color)
            .order("size")
            .execute()
            .data
        )
    except (HTTPError, InvalidURL, APIError, SupabaseException, ValueError) as exc:
        current_app.logger.exception("Supabase 상품 옵션 조회에 실패했습니다.")
        raise ProductLookupError from exc


def product_id_from(value, status=404):
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        abort(status, description="상품을 찾을 수 없습니다.")


def cart_product_id(cart_key):
    return cart_key.split("|", 1)[0]


def cart_item_quantity(value):
    return value.get("quantity", 0) if isinstance(value, dict) else value


def cart_contents():
    if session.get("user_id"):
        return user_cart_contents()

    cart_items = session.get("cart", {})
    valid_ids = []
    for cart_key in cart_items:
        product_id = cart_product_id(cart_key)
        try:
            product_id = str(UUID(product_id))
        except ValueError:
            continue
        if product_id not in valid_ids:
            valid_ids.append(product_id)
    try:
        products = fetch_products(product_ids=valid_ids) if valid_ids else []
    except ProductLookupError:
        abort(503, description="상품 정보를 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")
    products_by_id = {str(product["id"]): product for product in products}
    items = []
    for cart_key, value in cart_items.items():
        product_id = cart_product_id(cart_key)
        quantity = cart_item_quantity(value)
        product = products_by_id.get(product_id)
        if product is None:
            items.append({"id": cart_key, "quantity": quantity, "available": False})
        else:
            additional_price = 0
            if isinstance(value, dict):
                additional_price = value.get("additional_price") or 0
            item = {
                "id": cart_key,
                "quantity": quantity,
                "available": True,
                "product": {
                    "name": product["name"],
                    "price": selling_price(product) + additional_price,
                },
            }
            if isinstance(value, dict):
                item["color"] = value.get("color")
                item["size"] = value.get("size")
            items.append(item)
    return items


def user_cart_contents():
    try:
        rows = (
            g.supabase.table("carts")
            .select(
                "id,product_id,option_id,quantity,"
                "product:products!carts_product_id_fkey(id,name,price,sale_price,is_active),"
                "option:product_options!cart_option_product_fk(id,product_id,color,size,stock,additional_price)"
            )
            .eq("profile_id", session["user_id"])
            .execute()
            .data
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("장바구니 조회 실패 (오류 유형: %s)", type(exc).__name__)
        abort(503, description="장바구니를 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")

    items = []
    for row in rows:
        product = row["product"]
        option = row["option"]
        item = {
            "id": row["id"],
            "product_id": row["product_id"],
            "option_id": row["option_id"],
            "quantity": row["quantity"],
            "available": bool(
                product and product["is_active"] and option
                and str(option["product_id"]) == str(row["product_id"])
            ),
        }
        if item["available"]:
            item["product"] = {
                "name": product["name"],
                "price": selling_price(product) + option["additional_price"],
            }
            item["color"] = option["color"]
            item["size"] = option["size"]
            item["stock"] = option["stock"]
        items.append(item)
    return items


def cart_blocked(item):
    return not item["available"] or (
        item.get("stock") is not None and item["quantity"] > item["stock"]
    )


def cart_amounts(items):
    subtotal = sum(item["product"]["price"] * item["quantity"] for item in items if item["available"])
    shipping = 3000 if items and subtotal < 50000 else 0
    return subtotal, shipping, subtotal + shipping


def normalize_phone(value):
    """전화번호를 앞자리 3자리와 뒷자리 8자리 형식으로 정규화합니다."""
    match = re.fullmatch(r"([0-9]{3})(-?)([0-9]{4})\2([0-9]{4})", value)
    return f"{match[1]}-{match[3]}-{match[4]}" if match else None


def checkout_phone(payload):
    phone = payload.get("recipient_phone", payload.get("phone", ""))
    phone = phone.strip() if isinstance(phone, str) else ""
    if "phone_prefix" not in payload:
        digits = phone.replace("-", "")
        prefix = digits[:3]
        return phone, {
            "phone_prefix": prefix if prefix in {"010", "011"} else "other",
            "phone_other_prefix": "" if prefix in {"010", "011"} else prefix,
            "phone": digits[3:],
        }

    selected = payload.get("phone_prefix", "")
    other = payload.get("phone_other_prefix", "")
    selected = selected if isinstance(selected, str) else ""
    other = other.strip() if isinstance(other, str) else ""
    prefix = other if selected == "other" else selected
    number = ""
    if (
        selected in {"010", "011", "other"}
        and re.fullmatch(r"[0-9]{3}", prefix)
        and re.fullmatch(r"[0-9]{8}", phone)
    ):
        number = prefix + phone
    return number, {
        "phone_prefix": selected,
        "phone_other_prefix": other,
        "phone": phone,
    }


def dummy_payment_enabled():
    return os.getenv("APP_ENV") == "test"


def toss_keys():
    client_key = os.getenv("TOSSPAYMENTS_REAL_CLIENT_KEY", "")
    secret_key = os.getenv("TOSSPAYMENTS_REAL_SECRET_KEY", "")
    if not any(
        client_key.startswith(client_prefix) and secret_key.startswith(secret_prefix)
        for client_prefix, secret_prefix in (("test_ck_", "test_sk_"), ("live_ck_", "live_sk_"))
    ):
        abort(503, description="토스페이먼츠 API 개별 연동 키를 확인해 주세요.")
    return client_key, secret_key


class PaymentError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.message = message
        self.status = status


def json_number(value):
    amount = Decimal(str(value))
    return int(amount) if amount == amount.to_integral_value() else float(amount)


def verify_pending_order(order_id):
    """사용자 JWT로 주문을 다시 검증하고 결제 대상과 금액을 반환합니다."""
    orders = (
        g.supabase.table("orders")
        .select("id")
        .eq("id", order_id)
        .eq("profile_id", session["user_id"])
        .eq("status", "pending")
        .execute()
        .data
    )
    if len(orders) != 1:
        raise PaymentError("결제할 수 있는 주문을 찾을 수 없습니다.")

    details = (
        g.supabase.table("order_items")
        .select("product_id,option_id,quantity,price")
        .eq("order_id", order_id)
        .execute()
        .data
    )
    if not details or len({row["option_id"] for row in details}) != len(details):
        raise PaymentError("주문 상품 정보가 올바르지 않습니다.")

    cart_by_option = {item["option_id"]: item for item in user_cart_contents()}
    lines = []
    for detail in details:
        item = cart_by_option.get(detail["option_id"])
        quantity = detail["quantity"]
        if (
            item is None
            or item["product_id"] != detail["product_id"]
            or type(quantity) is not int
            or quantity < 1
            or item["quantity"] != quantity
        ):
            raise PaymentError("장바구니가 변경되었습니다. 장바구니에서 다시 주문해 주세요.")
        if not item["available"]:
            raise PaymentError("판매가 중지된 상품이 있어 결제할 수 없습니다.")
        if quantity > item["stock"]:
            raise PaymentError("재고가 부족한 상품이 있어 결제할 수 없습니다.")
        # 단가는 user_cart_contents에서 현재 판매가와 옵션 추가 금액으로 계산합니다.
        if payment_amount(item["product"]["price"]) != payment_amount(detail["price"]):
            raise PaymentError("상품 가격이 변경되었습니다. 장바구니에서 다시 주문해 주세요.")
        lines.append(item)

    _, shipping, total = cart_amounts(lines)
    return lines, json_number(shipping), json_number(total)


def require_one_row(rows, message):
    if len(rows) != 1:
        raise PaymentError(message)


def payment_admin():
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_SECRET_KEY")
    if not url or not key:
        raise PaymentError("결제 서버 설정이 올바르지 않습니다.", 503)
    return create_client(url, key)


def payment_amount(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise PaymentError("결제 금액이 올바르지 않습니다.", 400)
    if (
        not amount.is_finite() or amount < 0 or amount > 9007199254740991
        or amount != amount.to_integral_value()
    ):
        raise PaymentError("결제 금액이 올바르지 않습니다.", 400)
    return int(amount)


def payment_failure(order_id, order_number, stage, changed, message, status):
    current_app.logger.error(
        "결제 미완료 (주문 ID: %s, 단계: %s, 일부 반영 가능: %s)", order_id, stage, changed
    )
    if changed:
        message += " 일부 처리가 반영되었을 수 있으니 다시 결제하지 말고 주문번호로 문의해 주세요."
    if request.is_json:
        return jsonify({
            "success": False,
            "message": message,
            "order_id": order_id,
            "order_number": order_number,
        }), status
    return render_template(
        "checkout.html", payment_error=message, order_number=order_number
    ), status


@shop.app_context_processor
def cart_count():
    if session.get("user_id"):
        return {"cart_count": getattr(g, "cart_count", None)}
    return {"cart_count": sum(
        cart_item_quantity(value) for value in session.get("cart", {}).values()
    )}


@shop.route("/")
def index():
    try:
        products = fetch_products(featured=True)
    except ProductLookupError:
        products = []
    for product in products:
        product["formatted_price"] = "{:,}원".format(selling_price(product))
        product["formatted_regular_price"] = "{:,}원".format(product["price"])
        product["has_sale_price"] = product["sale_price"] is not None
    return render_template("index.html", products=products)


@shop.get("/products/<product_id>")
def product_detail(product_id):
    product_id = product_id_from(product_id)
    try:
        products = fetch_products(product_ids=[product_id])
    except ProductLookupError:
        abort(503, description="상품 정보를 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")
    if not products:
        abort(404, description="상품을 찾을 수 없습니다.")
    product = products[0]
    try:
        colors = fetch_product_colors(product_id)
    except ProductLookupError:
        abort(503, description="상품 옵션을 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")
    product["formatted_price"] = "{:,}원".format(selling_price(product))
    product["formatted_regular_price"] = "{:,}원".format(product["price"])
    product["has_sale_price"] = product["sale_price"] is not None
    return render_template("product_detail.html", product=product, colors=colors)


@shop.get("/api/products/<product_id>/sizes")
def product_sizes(product_id):
    product_id = product_id_from(product_id)
    color = request.args.get("color", "").strip()
    if not color:
        return jsonify({"error": "색상을 선택해 주세요."}), 400
    try:
        products = fetch_products(product_ids=[product_id])
        if not products:
            return jsonify({"error": "상품을 찾을 수 없습니다."}), 404
        sizes = fetch_color_sizes(product_id, color)
    except ProductLookupError:
        return jsonify({"error": "상품 옵션을 불러올 수 없습니다. 잠시 후 다시 시도해 주세요."}), 503
    for option in sizes:
        option["additional_price"] = option.get("additional_price") or 0
    return jsonify(sizes)


@shop.route("/cart")
def cart():
    items = cart_contents()
    if session.get("user_id"):
        g.cart_count = sum(item["quantity"] for item in items)
    subtotal, shipping, total = cart_amounts(items)
    return render_template(
        "cart.html", items=items, subtotal=subtotal, shipping=shipping, total=total,
        has_blocked=any(cart_blocked(item) for item in items),
        has_sold_out=any(item.get("stock") == 0 for item in items),
        has_unavailable=any(not item["available"] for item in items),
        has_insufficient=any(
            item.get("stock") is not None and 0 < item["stock"] < item["quantity"] for item in items
        ),
    )


@shop.post("/cart/add")
def add_to_cart():
    if not session.get("user_id"):
        return redirect(url_for("auth.login"), code=303)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"success": False, "message": "요청 형식이 올바르지 않습니다."}), 400
    option_id = payload.get("option_id")
    quantity = payload.get("quantity")
    if not isinstance(option_id, str) or type(quantity) is not int or quantity < 1:
        return jsonify({"success": False, "message": "옵션과 수량을 확인해 주세요."}), 400
    try:
        option_id = str(UUID(option_id))
    except ValueError:
        return jsonify({"success": False, "message": "옵션 ID가 올바르지 않습니다."}), 400

    try:
        options = (
            g.supabase.table("product_options")
            .select("product_id,stock")
            .eq("id", option_id)
            .limit(1)
            .execute()
            .data
        )
        if not options:
            return jsonify({"success": False, "message": "상품 옵션을 찾을 수 없습니다."}), 404

        option = options[0]
        stock = option["stock"]
        if quantity > stock:
            return jsonify({
                "success": False,
                "message": "재고가 부족합니다(현재 {}개)".format(stock),
            }), 409

        existing_rows = (
            g.supabase.table("carts")
            .select("quantity")
            .eq("profile_id", session["user_id"])
            .eq("option_id", option_id)
            .limit(1)
            .execute()
            .data
        )
        existing_quantity = existing_rows[0]["quantity"] if existing_rows else 0
        accumulated_quantity = existing_quantity + quantity
        if accumulated_quantity > stock:
            return jsonify({
                "success": False,
                "message": "재고가 부족합니다(현재 {}개)".format(stock),
            }), 409

        g.supabase.table("carts").upsert(
            {
                "profile_id": session["user_id"],
                "product_id": option["product_id"],
                "option_id": option_id,
                "quantity": accumulated_quantity,
            },
            on_conflict="profile_id,option_id",
        ).execute()
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        code = getattr(exc, "code", "")
        if not isinstance(code, str) or not code.isascii() or not code.isalnum() or len(code) > 10:
            code = "-"
        current_app.logger.error(
            "Supabase 장바구니 처리 실패 (오류 유형: %s, 상태 코드: %s, 오류 코드: %s)",
            type(exc).__name__,
            getattr(exc, "status", "-"),
            code,
        )
        return jsonify({
            "success": False,
            "message": "장바구니에 담지 못했습니다. 잠시 후 다시 시도해 주세요.",
        }), 503
    return jsonify({"success": True, "message": "장바구니에 담겼습니다"})


@shop.patch("/cart/<cart_id>")
def update_cart_quantity(cart_id):
    if not session.get("user_id"):
        return redirect(url_for("auth.login"), code=303)

    try:
        cart_id = str(UUID(cart_id))
    except ValueError:
        return jsonify({"success": False, "message": "장바구니 상품을 찾을 수 없습니다."}), 404

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or type(payload.get("quantity")) is not int or payload["quantity"] < 1:
        return jsonify({"success": False, "message": "수량은 1개 이상이어야 합니다."}), 400
    quantity = payload["quantity"]

    try:
        rows = (
            g.supabase.table("carts")
            .select("id,product_id,option_id")
            .eq("id", cart_id)
            .eq("profile_id", session["user_id"])
            .limit(1)
            .execute()
            .data
        )
        if not rows:
            return jsonify({"success": False, "message": "장바구니 상품을 찾을 수 없습니다."}), 404
        item = rows[0]
        options = (
            g.supabase.table("product_options")
            .select("stock,additional_price")
            .eq("id", item["option_id"])
            .eq("product_id", item["product_id"])
            .limit(1)
            .execute()
            .data
        )
        if not options:
            return jsonify({"success": False, "message": "상품 옵션을 찾을 수 없습니다."}), 404
        option = options[0]
        if quantity > option["stock"]:
            return jsonify({
                "success": False,
                "message": "재고가 부족합니다(현재 {}개)".format(option["stock"]),
            }), 409

        products = fetch_products(product_ids=[item["product_id"]])
        if not products:
            return jsonify({"success": False, "message": "판매 중인 상품을 찾을 수 없습니다."}), 404
        updated = (
            g.supabase.table("carts")
            .update({"quantity": quantity})
            .eq("id", cart_id)
            .eq("profile_id", session["user_id"])
            .eq("product_id", item["product_id"])
            .eq("option_id", item["option_id"])
            .execute()
            .data
        )
        if not updated:
            return jsonify({"success": False, "message": "장바구니가 변경되었습니다. 다시 확인해 주세요."}), 409
        subtotal = (selling_price(products[0]) + option["additional_price"]) * updated[0]["quantity"]
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, ProductLookupError) as exc:
        current_app.logger.error("장바구니 수량 변경 실패 (오류 유형: %s)", type(exc).__name__)
        return jsonify({
            "success": False,
            "message": "장바구니 수량을 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        }), 503
    return jsonify({"success": True, "subtotal": subtotal})


def delete_user_cart_item(cart_id):
    return (
        g.supabase.table("carts")
        .delete()
        .eq("profile_id", session["user_id"])
        .eq("id", cart_id)
        .execute()
        .data
    )


@shop.delete("/cart/<cart_id>")
def delete_cart_item(cart_id):
    if not session.get("user_id"):
        return redirect(url_for("auth.login"), code=303)
    try:
        cart_id = str(UUID(cart_id))
    except ValueError:
        return jsonify({"success": False, "message": "장바구니 상품을 찾을 수 없습니다."}), 404
    try:
        deleted = delete_user_cart_item(cart_id)
    except (APIError, HTTPError, InvalidURL, SupabaseException) as exc:
        current_app.logger.error("장바구니 삭제 실패 (오류 유형: %s)", type(exc).__name__)
        return jsonify({
            "success": False, "message": "장바구니에서 삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        }), 503
    if not deleted:
        return jsonify({"success": False, "message": "장바구니 상품을 찾을 수 없습니다."}), 404
    return jsonify({"success": True})


@shop.post("/cart/remove")
def remove_from_cart():
    if session.get("user_id"):
        cart_id = product_id_from(request.form.get("cart_id"), status=400)
        try:
            deleted = delete_user_cart_item(cart_id)
        except (APIError, HTTPError, InvalidURL, SupabaseException) as exc:
            current_app.logger.error("장바구니 삭제 실패 (오류 유형: %s)", type(exc).__name__)
            abort(503, description="장바구니에서 삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.")
        if not deleted:
            abort(404, description="장바구니 상품을 찾을 수 없습니다.")
        return redirect(url_for("shop.cart"), code=303)

    cart_items = session.get("cart", {})
    cart_items.pop(request.form.get("product_id"), None)
    session["cart"] = cart_items
    return redirect(url_for("shop.cart"), code=303)


def orderable_cart(items=None):
    if items is None:
        items = cart_contents()
    if not items:
        abort(400, description="주문할 상품이 없습니다.")
    if any(not item["available"] for item in items):
        abort(400, description="판매 중지된 상품을 장바구니에서 삭제해 주세요.")
    if any(cart_blocked(item) for item in items):
        abort(400, description="품절되었거나 재고가 부족한 상품을 확인해 주세요.")
    return items


@shop.get("/order/checkout")
def checkout_review():
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    items = cart_contents()
    if not items or any(item.get("stock") == 0 for item in items):
        return redirect(url_for("shop.cart"), code=303)
    items = orderable_cart(items)
    g.cart_count = sum(item["quantity"] for item in items)
    subtotal, shipping, total = cart_amounts(items)
    return render_template(
        "checkout_review.html", items=items, subtotal=subtotal, shipping=shipping, total=total,
        form_values={}, error_message=None,
    )


@shop.post("/checkout")
def checkout():
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    if not dummy_payment_enabled():
        abort(403, description="테스트 환경에서만 사용할 수 있는 결제 기능입니다.")
    items = cart_contents()
    if not items or any(item.get("stock") == 0 for item in items):
        return redirect(url_for("shop.cart"), code=303)
    items = orderable_cart(items)
    phone, phone_values = checkout_phone(request.form)
    form_values = {
        "recipient_name": request.form.get("recipient_name", "").strip(),
        "address": request.form.get("address", "").strip(),
        "memo": request.form.get("memo", "").strip(),
        **phone_values,
    }
    if not form_values["recipient_name"]:
        error_message = "수령인 이름을 입력해 주세요."
    elif not normalize_phone(phone):
        error_message = "휴대폰 번호 앞자리 3자리와 뒷자리 8자리를 입력해 주세요."
    elif len(form_values["address"]) < 5:
        error_message = "배송 주소를 5자 이상 입력해 주세요."
    else:
        error_message = None

    if error_message:
        subtotal, shipping, total = cart_amounts(items)
        g.cart_count = sum(item["quantity"] for item in items)
        return render_template(
            "checkout_review.html", items=items, subtotal=subtotal, shipping=shipping, total=total,
            form_values=form_values, error_message=error_message,
        ), 400

    _, _, total = cart_amounts(items)
    try:
        deleted = (
            g.supabase.table("carts")
            .delete()
            .eq("profile_id", session["user_id"])
            .in_("id", [item["id"] for item in items])
            .execute()
            .data
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException) as exc:
        current_app.logger.error("데모 주문 장바구니 삭제 실패 (오류 유형: %s)", type(exc).__name__)
        abort(503, description="데모 주문을 완료하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    if len(deleted) != len(items):
        abort(409, description="장바구니가 변경되었습니다. 다시 확인해 주세요.")
    g.cart_count = 0
    return render_template("checkout.html", total=total)


@shop.post("/order/create")
def create_order():
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)

    toss_keys()

    items = user_cart_contents()
    if not items:
        return redirect(url_for("shop.cart"), code=303)
    if any(type(item["quantity"]) is not int or item["quantity"] < 1 for item in items):
        abort(400, description="주문 수량이 올바르지 않습니다.")
    if any(cart_blocked(item) for item in items):
        return redirect(url_for("shop.cart"), code=303)

    payload = request.get_json(silent=True)
    if request.is_json and not isinstance(payload, dict):
        return jsonify({"success": False, "message": "요청 형식이 올바르지 않습니다."}), 400
    if not request.is_json:
        payload = request.form
    recipient_name = payload.get("recipient_name", "")
    recipient_phone, phone_values = checkout_phone(payload)
    shipping_address = payload.get("shipping_address", payload.get("address", ""))
    memo = payload.get("memo", "")
    recipient_name = recipient_name.strip() if isinstance(recipient_name, str) else ""
    shipping_address = shipping_address.strip() if isinstance(shipping_address, str) else ""
    form_values = {
        "recipient_name": recipient_name,
        "address": shipping_address,
        "memo": memo.strip() if isinstance(memo, str) else "",
        **phone_values,
    }

    if not recipient_name:
        error_message = "수령인 이름을 입력해 주세요."
    elif not normalize_phone(recipient_phone):
        error_message = "휴대폰 번호 앞자리 3자리와 뒷자리 8자리를 입력해 주세요."
    elif len(shipping_address) < 5:
        error_message = "배송 주소를 5자 이상 입력해 주세요."
    else:
        error_message = None

    if error_message:
        if request.is_json:
            return jsonify({"success": False, "message": error_message}), 400
        subtotal, shipping, total = cart_amounts(items)
        g.cart_count = sum(item["quantity"] for item in items)
        return render_template(
            "checkout_review.html", items=items, subtotal=subtotal, shipping=shipping, total=total,
            form_values=form_values, error_message=error_message,
        ), 400

    order_number = "VF-" + uuid4().hex.upper()
    try:
        order_result = (
            g.supabase.table("orders")
            .insert({
                "profile_id": session["user_id"],
                "order_number": order_number,
                "shipping_address": shipping_address,
                "recipient_name": recipient_name,
                "recipient_phone": normalize_phone(recipient_phone),
                "shipping_memo": form_values["memo"] or None,
            })
            .select("id")
            .execute()
        )
        order_rows = order_result.data
        if not order_rows or not order_rows[0].get("id"):
            current_app.logger.error("주문 생성 응답에 주문 ID가 없습니다.")
            abort(503, description="주문을 생성하지 못했습니다. 잠시 후 다시 시도해 주세요.")
        order_id = order_rows[0]["id"]
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("주문 생성 실패 (오류 유형: %s)", type(exc).__name__)
        abort(503, description="주문을 생성하지 못했습니다. 잠시 후 다시 시도해 주세요.")

    order_items = [
        {
            "order_id": order_id,
            "product_id": item["product_id"],
            "option_id": item["option_id"],
            "product_name": item["product"]["name"],
            "color": item.get("color"),
            "size": item.get("size"),
            "quantity": item["quantity"],
            "price": item["product"]["price"],
        }
        for item in items
    ]
    try:
        g.supabase.table("order_items").insert(order_items).execute()
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("주문 항목 저장 실패 (오류 유형: %s)", type(exc).__name__)
        try:
            cleanup_result = (
                g.supabase.table("orders")
                .delete()
                .eq("id", order_id)
                .eq("profile_id", session["user_id"])
                .select("id")
                .execute()
            )
            if not cleanup_result.data:
                current_app.logger.error("불완전한 주문 정리 결과가 비어 있습니다.")
        except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as cleanup_exc:
            current_app.logger.error(
                "불완전한 주문 정리 실패 (오류 유형: %s)", type(cleanup_exc).__name__
            )
        abort(503, description="주문 항목을 저장하지 못했습니다. 다시 시도해 주세요.")

    try:
        _, shipping, total = verify_pending_order(order_id)
        shipping, total = payment_amount(shipping), payment_amount(total)
        rows = (
            payment_admin().table("orders")
            .update({"shipping_fee": shipping, "total_amount": total})
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .eq("status", "pending")
            .eq("total_amount", 0)
            .is_("payment_key", "null")
            .execute().data
        )
        require_one_row(rows, "주문 금액을 저장하지 못했습니다.")
    except PaymentError as exc:
        return payment_failure(order_id, order_number, "주문 검증", False, exc.message, exc.status)
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("결제 준비 실패 (오류 유형: %s)", type(exc).__name__)
        return payment_failure(order_id, order_number, "결제 준비", False, "결제를 준비하지 못했습니다.", 503)

    payment_url = url_for("shop.payment_checkout", order_id=order_id)
    if request.is_json:
        return jsonify({
            "success": True, "order_id": order_id, "order_number": order_number,
            "payment_url": payment_url,
        }), 201
    return redirect(payment_url, code=303)


def owned_order(field, value):
    rows = (
        g.supabase.table("orders")
        .select("id,profile_id,order_number,status,total_amount,shipping_fee,payment_key")
        .eq(field, value)
        .eq("profile_id", session["user_id"])
        .execute().data
    )
    if (
        len(rows) != 1
        or rows[0].get("profile_id") != session["user_id"]
        or str(rows[0].get(field)) != str(value)
    ):
        abort(404, description="주문을 찾을 수 없습니다.")
    return rows[0]


def validated_order_total(order):
    lines, shipping, total = verify_pending_order(order["id"])
    amount = payment_amount(order["total_amount"])
    if payment_amount(total) != amount or payment_amount(shipping) != payment_amount(order["shipping_fee"]):
        raise PaymentError("주문 금액이 변경되었습니다. 다시 주문해 주세요.")
    return lines, amount


@shop.get("/payment/checkout/<order_id>")
def payment_checkout(order_id):
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    try:
        order_id = str(UUID(order_id))
    except ValueError:
        abort(404, description="주문을 찾을 수 없습니다.")
    client_key, _ = toss_keys()
    try:
        order = owned_order("id", order_id)
        if order["status"] != "pending" or order["payment_key"] is not None:
            abort(409, description="결제할 수 없는 주문입니다.")
        lines, amount = validated_order_total(order)
    except PaymentError as exc:
        abort(exc.status, description=exc.message)
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("결제창 준비 실패 (오류 유형: %s)", type(exc).__name__)
        abort(503, description="결제 정보를 불러오지 못했습니다.")
    site_url = os.getenv("SITE_URL", "http://localhost:5000").rstrip("/")
    name = lines[0]["product"]["name"]
    if len(lines) > 1:
        name += f" 외 {len(lines) - 1}건"
    response = current_app.make_response(render_template(
        "payment_checkout.html", client_key=client_key, customer_key=session["user_id"],
        order=order, amount=amount, order_name=name[:100],
        success_url=site_url + url_for("shop.payment_success"),
        fail_url=site_url + url_for("shop.payment_fail"),
        test_payment=client_key.startswith("test_"),
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


def payment_recovery(order, stage, approval=None):
    status = {True: "승인 확인", False: "승인되지 않음", None: "확인 불가"}[approval]
    current_app.logger.critical(
        "결제 복구 필요 (주문 ID: %s, 단계: %s, 토스 조회: %s)", order["id"], stage, status,
    )
    return payment_failure(
        order["id"], order["order_number"], stage, True,
        "결제 또는 주문 처리 상태를 확인하지 못했습니다. 다시 결제하지 말고 이 페이지를 새로고침하거나 문의해 주세요.",
        503,
    )


def is_approval(data, payment_key, order_number, amount):
    if not isinstance(data, dict):
        return False
    try:
        return (
            data.get("status") == "DONE"
            and data.get("paymentKey") == payment_key
            and data.get("orderId") == order_number
            and payment_amount(data.get("totalAmount")) == amount
        )
    except PaymentError:
        return False


def lookup_approval(secret_key, payment_key, order_number, amount):
    try:
        response = requests.get(
            f"{TOSS_PAYMENTS_URL}/{payment_key}", auth=(secret_key, ""), timeout=10,
        )
        if response.status_code != 200:
            return None
        data = response.json()
    except (requests.RequestException, ValueError):
        return None
    if is_approval(data, payment_key, order_number, amount):
        return True
    if (
        isinstance(data, dict)
        and data.get("paymentKey") == payment_key
        and data.get("orderId") == order_number
        and data.get("status") in ("READY", "IN_PROGRESS", "ABORTED", "EXPIRED")
    ):
        return False
    return None


@shop.get("/payment/success")
def payment_success():
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    payment_key = request.args.get("paymentKey", "")
    order_number = request.args.get("orderId", "")
    raw_amount = request.args.get("amount", "")
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", payment_key)
        or not re.fullmatch(r"VF-[0-9A-F]{32}", order_number)
        or not re.fullmatch(r"[0-9]{1,16}", raw_amount)
    ):
        abort(400, description="결제 정보가 올바르지 않습니다.")
    try:
        amount = payment_amount(raw_amount)
    except PaymentError as exc:
        abort(exc.status, description=exc.message)
    if amount == 0:
        abort(400, description="결제 금액이 올바르지 않습니다.")
    _, secret_key = toss_keys()
    try:
        order = owned_order("order_number", order_number)
        if payment_amount(order["total_amount"]) != amount:
            abort(400, description="결제 금액이 일치하지 않습니다.")
        if order["status"] == "paid" and order["payment_key"] == payment_key:
            return redirect(url_for("shop.order_complete", order_id=order["id"]), code=303)
        if order["status"] != "pending" or order["payment_key"] is not None:
            abort(409, description="결제할 수 없는 주문입니다.")
        validation_error = None
        try:
            validated_order_total(order)
        except PaymentError as exc:
            validation_error = exc
    except PaymentError as exc:
        abort(exc.status, description=exc.message)
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, ServiceUnavailable) as exc:
        current_app.logger.critical(
            "결제 복구 필요 (주문번호: %s, 단계: 결제 검증, 오류 유형: %s)",
            order_number, type(exc).__name__,
        )
        abort(503, description="결제 정보를 확인하지 못했습니다. 다시 결제하지 말고 주문번호로 문의해 주세요.")

    approved = False
    if validation_error:
        approved = lookup_approval(secret_key, payment_key, order_number, amount)
        if approved is None:
            return payment_recovery(order, "주문 검증 후 승인 조회")
        if not approved:
            return payment_failure(order["id"], order_number, "주문 검증", False,
                                   validation_error.message, validation_error.status)
    else:
        try:
            response = requests.post(
                f"{TOSS_PAYMENTS_URL}/confirm",
                json={"paymentKey": payment_key, "orderId": order_number, "amount": amount},
                auth=(secret_key, ""), headers={"Idempotency-Key": payment_key}, timeout=10,
            )
            approved = response.status_code == 200 and is_approval(
                response.json(), payment_key, order_number, amount,
            )
        except (requests.RequestException, ValueError):
            approved = False
        if not approved:
            approved = lookup_approval(secret_key, payment_key, order_number, amount)
            if approved is not True:
                return payment_recovery(order, "토스 승인 결과 조회", approved)
    try:
        result = payment_admin().rpc("complete_payment", {
            "p_order_id": order["id"], "p_profile_id": session["user_id"],
            "p_payment_key": payment_key, "p_amount": amount,
        }).execute().data
        if result not in ("applied", "already_applied"):
            return payment_recovery(
                order, "주문 완료 RPC 응답",
                lookup_approval(secret_key, payment_key, order_number, amount),
            )
    except (PaymentError, APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("주문 완료 RPC 실패 (오류 유형: %s)", type(exc).__name__)
        return payment_recovery(
            order, "주문 완료 RPC",
            lookup_approval(secret_key, payment_key, order_number, amount),
        )
    return redirect(url_for("shop.order_complete", order_id=order["id"]), code=303)


def payment_fail_page(order_number=None):
    return render_template(
        "checkout.html", payment_error=request.args.get("message", "").strip()
        or "결제가 취소되었거나 인증에 실패했습니다.", order_number=order_number,
    )


@shop.get("/payment/fail")
def payment_fail():
    return payment_fail_page()


@shop.post("/order/<order_id>/refund")
def request_refund(order_id):
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    token = request.form.get("csrf_token", "")
    expected = session.get("refund_csrf", "")
    if not expected or not secrets.compare_digest(token.encode(), expected.encode()):
        abort(403, description="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요.")
    try:
        order_id = str(UUID(order_id))
    except ValueError:
        abort(404, description="주문을 찾을 수 없습니다.")
    category = request.form.get("category", "")
    reason = request.form.get("reason", "").strip()
    if category not in REFUND_CATEGORIES or not reason or len(reason) > 1000:
        abort(400, description="환불 사유와 상세 사유를 올바르게 입력해 주세요.")

    stage = "주문 조회"
    try:
        orders = (
            g.supabase.table("orders").select("id,status")
            .eq("id", order_id).eq("profile_id", session["user_id"]).execute().data
        )
        if len(orders) != 1:
            abort(404, description="주문을 찾을 수 없습니다.")
        if orders[0]["status"] != "delivered":
            abort(409, description="배송 완료된 주문만 환불 신청할 수 있습니다.")

        def existing_refund():
            return (
                g.supabase.table("refunds").select("id")
                .eq("order_id", order_id).eq("profile_id", session["user_id"])
                .eq("status", "requested").execute().data
            )

        stage = "기존 신청 조회"
        refunds = existing_refund()
        if not refunds:
            try:
                stage = "환불 신청 저장"
                g.supabase.table("refunds").insert({
                    "profile_id": session["user_id"],
                    "order_id": order_id,
                    "category": category,
                    "reason": reason,
                }).execute()
            except APIError as exc:
                if exc.code != "23505":
                    raise
                stage = "중복 신청 확인"
                if not existing_refund():
                    raise

        stage = "환불 처리 RPC"
        result = g.supabase.rpc("refund_order_atomic", {"p_order_id": order_id}).execute().data
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        code = getattr(exc, "code", None)
        if not isinstance(code, str) or not re.fullmatch(r"(?:[0-9A-Z]{5}|PGRST[0-9]{3})", code):
            code = "-"
        current_app.logger.error(
            "환불 신청 처리 실패 (단계: %s, 오류 유형: %s, 오류 코드: %s)",
            stage, type(exc).__name__, code,
        )
        abort(503, description="환불 신청을 완료하지 못했습니다. 다시 시도해 주세요.")

    if not isinstance(result, dict) or result.get("ok") is not True:
        current_app.logger.error("환불 처리 RPC가 신청을 완료하지 못했습니다.")
        abort(409, description="환불 신청을 완료하지 못했습니다. 주문 상태를 확인한 뒤 다시 시도해 주세요.")
    amount = result.get("refunded_amount")
    if (
        type(amount) not in (int, float) or not math.isfinite(amount)
        or amount < 0 or result.get("error_code") is not None
    ):
        current_app.logger.error("환불 처리 RPC 응답이 올바르지 않습니다.")
        abort(503, description="환불 처리 결과를 확인하지 못했습니다. 마이페이지에서 확인해 주세요.")
    session["refund_completed"] = True
    return redirect(url_for("shop.refund_complete"), code=303)


@shop.get("/order/refund/complete")
def refund_complete():
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    if not session.pop("refund_completed", False):
        return redirect(url_for("auth.mypage"), code=303)
    return render_template("refund_complete.html")


@shop.get("/order/complete/<order_id>")
def order_complete(order_id):
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    try:
        order_id = str(UUID(order_id))
    except ValueError:
        abort(404, description="주문을 찾을 수 없습니다.")
    try:
        orders = (
            g.supabase.table("orders")
            .select(
                "status,order_number,total_amount,shipping_fee,"
                "recipient_name,recipient_phone,shipping_address,shipping_memo,"
                "items:order_items(product_name,color,size,quantity,price)"
            )
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .execute()
            .data
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("주문 조회 실패 (오류 유형: %s)", type(exc).__name__)
        abort(503, description="주문 정보를 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")
    if not orders:
        abort(404, description="주문을 찾을 수 없습니다.")
    return render_template("order_complete.html", order=orders[0])
