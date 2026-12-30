"""상품 목록과 데모 장바구니 페이지."""

import math
import os
import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for
from httpx import HTTPError, InvalidURL
from postgrest.exceptions import APIError
from supabase import create_client
from supabase._sync.client import SupabaseException

shop = Blueprint("shop", __name__)

REFUND_CATEGORIES = {"단순변심", "상품불량", "배송오류", "사이즈불일치", "기타"}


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
    """하이픈 유무와 관계없이 010-0000-0000 형식으로 바꾸고, 잘못된 번호는 None을 반환합니다."""
    match = re.fullmatch(r"010(-?)([0-9]{4})\1([0-9]{4})", value)
    return f"010-{match[2]}-{match[3]}" if match else None


def dummy_payment_enabled():
    return os.getenv("APP_ENV") == "test"


def toss_test_enabled():
    return os.getenv("TOSS_PAYMENT_TEST") == "1" and dummy_payment_enabled()


def toss_test_keys():
    client_key = os.getenv("TOSSPAYMENTS_CLIENT_KEY") or os.getenv("TOSS_CLIENT_KEY", "")
    secret_key = os.getenv("TOSSPAYMENTS_SECRET_KEY") or os.getenv("TOSS_SECRET_KEY", "")
    if not client_key.startswith("test_gck") or not secret_key.startswith("test_gsk"):
        abort(503, description="토스페이먼츠 결제창형 테스트 키를 확인해 주세요.")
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
        if Decimal(str(item["product"]["price"])) != Decimal(str(detail["price"])):
            raise PaymentError("상품 가격이 변경되었습니다. 장바구니에서 다시 주문해 주세요.")
        lines.append(item)

    _, shipping, total = cart_amounts(lines)
    return lines, json_number(shipping), json_number(total)


def require_one_row(rows, message):
    if len(rows) != 1:
        raise PaymentError(message)


def pay_order(order_id, order_number, *, toss_confirmed=False):
    """테스트 결제 후 DB를 순서대로 갱신합니다. 자동 롤백은 없습니다."""
    stage = "주문 검증"
    changed = False
    try:
        lines, shipping, total = verify_pending_order(order_id)

        url = os.getenv("SUPABASE_URL")
        secret_key = os.getenv("SUPABASE_SECRET_KEY")
        if not url or not secret_key:
            raise PaymentError("결제 서버 설정이 올바르지 않습니다.", 503)
        admin = create_client(url, secret_key)

        stage = "재고 차감"
        for line in lines:
            # 검증 때 읽은 재고가 그대로일 때만 차감합니다.
            rows = (
                admin.table("product_options")
                .update({"stock": line["stock"] - line["quantity"]})
                .eq("id", line["option_id"])
                .eq("product_id", line["product_id"])
                .eq("stock", line["stock"])
                .execute()
                .data
            )
            require_one_row(rows, "재고가 변경되어 결제를 완료하지 못했습니다.")
            changed = True

        stage = "주문 금액 저장"
        rows = (
            admin.table("orders")
            .update({"total_amount": total, "shipping_fee": shipping})
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .eq("status", "pending")
            .execute()
            .data
        )
        require_one_row(rows, "주문 금액을 저장하지 못했습니다.")

        stage = "장바구니 삭제"
        for line in lines:
            rows = (
                g.supabase.table("carts")
                .delete()
                .eq("id", line["id"])
                .eq("profile_id", session["user_id"])
                .eq("quantity", line["quantity"])
                .execute()
                .data
            )
            require_one_row(rows, "장바구니가 변경되어 결제를 완료하지 못했습니다.")

        stage = "결제 완료 저장"
        rows = (
            admin.table("orders")
            .update({"status": "paid", "paid_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .eq("status", "pending")
            .execute()
            .data
        )
        require_one_row(rows, "결제 완료 상태를 저장하지 못했습니다.")
    except PaymentError as exc:
        message = exc.message
        if toss_confirmed:
            message = "테스트 결제 승인 후 주문 처리를 완료하지 못했습니다. " + message
        return payment_failure(
            order_id, order_number, stage, changed or toss_confirmed, message, exc.status
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        # 통신 오류는 DB에 반영됐는지 알 수 없으므로 변경된 것으로 간주합니다.
        unknown = stage != "주문 검증" and not isinstance(exc, APIError)
        current_app.logger.error("결제 요청 실패 (오류 유형: %s)", type(exc).__name__)
        return payment_failure(
            order_id, order_number, stage, changed or unknown or toss_confirmed,
            ("테스트 결제 승인 후 주문 처리를 완료하지 못했습니다." if toss_confirmed
             else "결제를 처리하지 못했습니다. 잠시 후 확인해 주세요."), 503,
        )

    return redirect(url_for("shop.order_complete", order_id=order_id), code=303)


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
        form_values={}, error_message=None, toss_test=toss_test_enabled(),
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
    form_values = {
        "recipient_name": request.form.get("recipient_name", "").strip(),
        "phone": request.form.get("phone", "").strip(),
        "address": request.form.get("address", "").strip(),
        "memo": request.form.get("memo", "").strip(),
    }
    if not form_values["recipient_name"]:
        error_message = "수령인 이름을 입력해 주세요."
    elif not normalize_phone(form_values["phone"]):
        error_message = "휴대폰 번호를 010-0000-0000 또는 01000000000 형식으로 입력해 주세요."
    elif len(form_values["address"]) < 5:
        error_message = "배송 주소를 5자 이상 입력해 주세요."
    else:
        error_message = None

    if error_message:
        subtotal, shipping, total = cart_amounts(items)
        g.cart_count = sum(item["quantity"] for item in items)
        return render_template(
            "checkout_review.html", items=items, subtotal=subtotal, shipping=shipping, total=total,
            form_values=form_values, error_message=error_message, toss_test=toss_test_enabled(),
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

    if os.getenv("TOSS_PAYMENT_TEST") == "1":
        if not toss_test_enabled():
            abort(503, description="토스 테스트 결제는 테스트 환경에서만 사용할 수 있습니다.")
        toss_test_keys()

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
    recipient_phone = payload.get("recipient_phone", payload.get("phone", ""))
    shipping_address = payload.get("shipping_address", payload.get("address", ""))
    memo = payload.get("memo", "")
    recipient_name = recipient_name.strip() if isinstance(recipient_name, str) else ""
    recipient_phone = recipient_phone.strip() if isinstance(recipient_phone, str) else ""
    shipping_address = shipping_address.strip() if isinstance(shipping_address, str) else ""
    form_values = {
        "recipient_name": recipient_name,
        "phone": recipient_phone,
        "address": shipping_address,
        "memo": memo.strip() if isinstance(memo, str) else "",
    }

    if not recipient_name:
        error_message = "수령인 이름을 입력해 주세요."
    elif not normalize_phone(recipient_phone):
        error_message = "휴대폰 번호를 010-0000-0000 또는 01000000000 형식으로 입력해 주세요."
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
            form_values=form_values, error_message=error_message, toss_test=toss_test_enabled(),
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

    if toss_test_enabled():
        try:
            _, _, total = verify_pending_order(order_id)
        except PaymentError as exc:
            return payment_failure(order_id, order_number, "주문 검증", False, exc.message, exc.status)
        except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
            current_app.logger.error("결제 준비 실패 (오류 유형: %s)", type(exc).__name__)
            return payment_failure(
                order_id, order_number, "주문 검증", False, "결제를 준비하지 못했습니다.", 503
            )
        if type(total) is not int or total <= 0:
            return payment_failure(
                order_id, order_number, "주문 검증", False, "결제 금액이 올바르지 않습니다.", 400
            )
        session["toss_test_payment"] = {
            "order_id": order_id,
            "order_number": order_number,
            "amount": total,
            "user_id": session["user_id"],
            "csrf": secrets.token_urlsafe(32),
            "state": "ready",
        }
        if request.is_json:
            return jsonify({
                "success": True, "order_id": order_id, "order_number": order_number,
                "payment_url": url_for("shop.toss_test_payment"),
            }), 201
        return redirect(url_for("shop.toss_test_payment"), code=303)

    if dummy_payment_enabled():
        return pay_order(order_id, order_number)

    g.cart_count = sum(item["quantity"] for item in items)
    if request.is_json:
        return jsonify({
            "success": True,
            "order_id": order_id,
            "order_number": order_number,
        }), 201
    return render_template("checkout.html", order_number=order_number), 201


@shop.get("/payment/toss")
def toss_test_payment():
    if not toss_test_enabled():
        abort(404)
    if not session.get("user_id"):
        return redirect(url_for("auth.login", error="login_required"), code=303)
    client_key, _ = toss_test_keys()
    payment = session.get("toss_test_payment")
    if not payment or payment["user_id"] != session["user_id"] or payment["state"] != "ready":
        abort(409, description="결제할 주문을 확인할 수 없습니다.")
    site_url = os.getenv("SITE_URL", "http://localhost:5000").rstrip("/")
    response = current_app.make_response(render_template(
        "toss_payment.html", client_key=client_key, payment=payment,
        success_url=site_url + url_for("shop.toss_test_success"),
        fail_url=site_url + url_for("shop.toss_test_fail"),
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


@shop.get("/payment/toss/success")
def toss_test_success():
    if not toss_test_enabled():
        abort(404)
    payment = session.get("toss_test_payment")
    if not session.get("user_id") or not payment or payment["user_id"] != session["user_id"]:
        abort(409, description="결제 세션이 만료되었습니다. 주문번호로 문의해 주세요.")
    response = current_app.make_response(render_template(
        "toss_confirm.html", csrf=payment["csrf"], payment_key=request.args.get("paymentKey", ""),
        order_number=request.args.get("orderId", ""), amount=request.args.get("amount", ""),
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@shop.post("/confirm")
def confirm_payment():
    if not toss_test_enabled():
        abort(404)
    _, secret_key = toss_test_keys()
    payment = session.get("toss_test_payment")
    if not session.get("user_id") or not payment or payment["user_id"] != session["user_id"]:
        abort(409, description="결제 세션이 만료되었습니다. 주문번호로 문의해 주세요.")
    token = request.form.get("csrf_token", "")
    if not secrets.compare_digest(token.encode(), payment["csrf"].encode()):
        abort(403, description="결제 요청을 확인할 수 없습니다.")
    amount = request.form.get("amount", "")
    payment_key = request.form.get("paymentKey", "")
    if (
        payment["state"] != "ready"
        or request.form.get("orderId") != payment["order_number"]
        or not amount.isascii() or not amount.isdecimal()
        or len(amount) > 10 or int(amount) != payment["amount"]
        or not payment_key or len(payment_key) > 200
    ):
        abort(400, description="결제 정보가 올바르지 않습니다.")
    try:
        _, _, current_total = verify_pending_order(payment["order_id"])
    except PaymentError as exc:
        return payment_failure(
            payment["order_id"], payment["order_number"], "주문 검증", False, exc.message, exc.status
        )
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError) as exc:
        current_app.logger.error("결제 검증 실패 (오류 유형: %s)", type(exc).__name__)
        abort(503, description="결제 정보를 확인하지 못했습니다. 다시 시도해 주세요.")
    if current_total != payment["amount"]:
        abort(409, description="결제 금액이 변경되었습니다. 다시 주문해 주세요.")

    payment["state"] = "checking"
    session["toss_test_payment"] = payment
    try:
        result = httpx.post(
            "https://api.tosspayments.com/v1/payments/confirm",
            json={"paymentKey": payment_key, "orderId": payment["order_number"], "amount": payment["amount"]},
            auth=(secret_key, ""), timeout=10.0,
        )
        if result.status_code != 200:
            current_app.logger.error(
                "토스 테스트 결제 승인 실패 (주문번호: %s, HTTP 상태: %s)",
                payment["order_number"], result.status_code,
            )
            abort(502, description="결제 승인 결과를 확인해 주세요. 다시 결제하지 말고 주문번호로 문의해 주세요.")
        data = result.json()
    except (HTTPError, ValueError) as exc:
        current_app.logger.error("토스 테스트 결제 승인 응답 오류 (오류 유형: %s)", type(exc).__name__)
        abort(502, description="결제 승인 결과를 확인할 수 없습니다. 다시 결제하지 말고 주문번호로 문의해 주세요.")
    if (
        not isinstance(data, dict) or data.get("status") != "DONE"
        or data.get("paymentKey") != payment_key or data.get("orderId") != payment["order_number"]
        or type(data.get("totalAmount")) is not int or data["totalAmount"] != payment["amount"]
    ):
        current_app.logger.error("토스 테스트 결제 승인 응답 불일치 (주문번호: %s)", payment["order_number"])
        abort(502, description="결제 승인 결과가 올바르지 않습니다. 다시 결제하지 말고 주문번호로 문의해 주세요.")
    session.pop("toss_test_payment", None)
    return pay_order(payment["order_id"], payment["order_number"], toss_confirmed=True)


@shop.get("/payment/toss/fail")
def toss_test_fail():
    if not toss_test_enabled():
        abort(404)
    payment = session.get("toss_test_payment")
    if not session.get("user_id") or not payment or payment["user_id"] != session["user_id"]:
        abort(409, description="결제 세션이 만료되었습니다. 주문번호로 문의해 주세요.")
    if request.args.get("orderId") == payment["order_number"] and payment["state"] == "ready":
        session.pop("toss_test_payment", None)
    return payment_fail_page(payment["order_number"])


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
