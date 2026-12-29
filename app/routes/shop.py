"""상품 목록과 데모 장바구니 페이지."""

import os
from uuid import UUID
from urllib.parse import quote

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, session, url_for
from httpx import HTTPError, InvalidURL
from postgrest.exceptions import APIError
from supabase import create_client
from supabase._sync.client import SupabaseException

shop = Blueprint("shop", __name__)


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
            .select("size,stock")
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
            item = {
                "id": cart_key,
                "quantity": quantity,
                "available": True,
                "product": {"name": product["name"], "price": selling_price(product)},
            }
            if isinstance(value, dict):
                item["color"] = value.get("color")
                item["size"] = value.get("size")
            items.append(item)
    return items


@shop.app_context_processor
def cart_count():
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


@shop.get("/products/<product_id>/sizes")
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
    return jsonify({"sizes": sizes})


@shop.route("/cart")
def cart():
    items = cart_contents()
    total = sum(item["product"]["price"] * item["quantity"] for item in items if item["available"])
    return render_template("cart.html", items=items, total=total,
                           has_unavailable=any(not item["available"] for item in items))


@shop.post("/cart/add")
def add_to_cart():
    product_id = product_id_from(request.form.get("product_id"), status=400)
    try:
        products = fetch_products(product_ids=[product_id])
    except ProductLookupError:
        abort(503, description="상품 정보를 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")
    if not products:
        abort(400, description="상품을 찾을 수 없습니다.")

    try:
        quantity = int(request.form.get("quantity", "1"))
    except (TypeError, ValueError):
        abort(400, description="수량을 확인해 주세요.")
    if not 1 <= quantity <= 10:
        abort(400, description="수량은 1개부터 10개까지 선택할 수 있습니다.")

    cart_items = session.get("cart", {})
    color = request.form.get("color", "").strip()
    size = request.form.get("size", "").strip()
    if color or size:
        if not color or not size:
            abort(400, description="색상과 사이즈를 모두 선택해 주세요.")
        try:
            sizes = fetch_color_sizes(product_id, color)
        except ProductLookupError:
            abort(503, description="상품 옵션을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.")
        selected = next((option for option in sizes if option["size"] == size), None)
        if selected is None:
            abort(400, description="선택한 옵션을 찾을 수 없습니다.")
        if selected["stock"] < 1:
            abort(400, description="선택한 옵션은 품절되었습니다.")
        cart_key = "{}|{}|{}".format(product_id, quote(color, safe=""), quote(size, safe=""))
        existing = cart_item_quantity(cart_items.get(cart_key, 0))
        if existing + quantity > selected["stock"]:
            abort(400, description="선택한 옵션의 재고보다 많은 수량을 담을 수 없습니다.")
        cart_items[cart_key] = {"color": color, "size": size, "quantity": existing + quantity}
    else:
        cart_items[product_id] = cart_items.get(product_id, 0) + quantity
    session["cart"] = cart_items
    return redirect(url_for("shop.cart"), code=303)


@shop.post("/cart/remove")
def remove_from_cart():
    cart_items = session.get("cart", {})
    cart_items.pop(request.form.get("product_id"), None)
    session["cart"] = cart_items
    return redirect(url_for("shop.cart"), code=303)


@shop.post("/checkout")
def checkout():
    if not session.get("cart", {}):
        abort(400, description="주문할 상품이 없습니다.")
    items = cart_contents()
    if any(not item["available"] for item in items):
        abort(400, description="판매 중지된 상품을 장바구니에서 삭제해 주세요.")
    total = sum(item["product"]["price"] * item["quantity"] for item in items)
    session.pop("cart", None)
    return render_template("checkout.html", total=total)
