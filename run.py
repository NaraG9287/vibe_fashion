"""개발용 서버 실행 파일."""

import os
import re
import secrets
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from threading import Timer
from typing import Callable, TypeVar
from urllib.parse import urlsplit
import webbrowser

from flask import g, jsonify, redirect, render_template, request, session, url_for
from httpx import HTTPError, InvalidURL
from postgrest.exceptions import APIError
from postgrest.types import CountMethod
from supabase._sync.client import SupabaseException

from app import create_app
from app.routes.auth import KST, _log_auth_error, login_required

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


def _exact_count(query):
    count = query.execute().count
    if type(count) is not int or count < 0:
        raise ValueError("정확한 조회 건수가 반환되지 않았습니다.")
    return count


def _today_sales(column, start, end):
    total = Decimal(0)
    offset = 0
    while True:
        response = (
            g.supabase.table("orders")
            .select("total_amount", count=CountMethod.exact)
            .gte(column, start)
            .lt(column, end)
            .in_("status", ["paid", "preparing", "shipped", "delivered"])
            .order("id")
            .range(offset, offset + 99)
            .execute()
        )
        if type(response.count) is not int or response.count < 0:
            raise ValueError("매출 조회 건수가 반환되지 않았습니다.")
        if not response.data and offset < response.count:
            raise ValueError("매출 조회 결과가 누락되었습니다.")
        for row in response.data:
            amount = Decimal(str(row["total_amount"]))
            if not amount.is_finite():
                raise ValueError("매출 금액이 올바르지 않습니다.")
            total += amount
        offset += len(response.data)
        if offset >= response.count:
            return total


def _admin_dashboard_data():
    now = datetime.now(KST)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    end = (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat()
    orders = _exact_count(
        g.supabase.table("orders").select("id", count=CountMethod.exact, head=True)
        .gte("created_at", start).lt("created_at", end).neq("status", "cancelled")
    )
    paid_sales = _today_sales("paid_at", start, end)
    ordered_sales = _today_sales("created_at", start, end)
    refunds = _exact_count(
        g.supabase.table("refunds").select("id", count=CountMethod.exact, head=True)
        .eq("status", "requested")
    )
    members = _exact_count(
        g.supabase.table("profiles").select("id", count=CountMethod.exact, head=True)
    )
    recent = (
        g.supabase.table("orders")
        .select("order_number,profile_id,total_amount,status,created_at")
        .order("created_at", desc=True)
        .order("id", desc=True)
        .limit(5)
        .execute()
        .data
    )
    profile_ids = list({row["profile_id"] for row in recent if row.get("profile_id")})
    emails = {}
    if profile_ids:
        profiles = g.supabase.table("profiles").select("id,email").in_("id", profile_ids).execute().data
        emails = {profile["id"]: profile["email"] for profile in profiles}
    for row in recent:
        created_at = datetime.fromisoformat(row["created_at"])
        if created_at.tzinfo is None:
            raise ValueError("주문 시각에 시간대 정보가 없습니다.")
        row["created_at"] = created_at.astimezone(KST)
        row["customer_email"] = emails.get(row.get("profile_id"))
    return {
        "today_orders": orders,
        "paid_sales": paid_sales,
        "ordered_sales": ordered_sales,
        "pending_refunds": refunds,
        "member_count": members,
        "recent_orders": recent,
    }


def _admin_all_rows(table, columns):
    rows = []
    while True:
        response = (
            g.supabase.table(table)
            .select(columns, count=CountMethod.exact)
            .order("id")
            .range(len(rows), len(rows) + 99)
            .execute()
        )
        if type(response.count) is not int or response.count < 0:
            raise ValueError("정확한 조회 건수가 반환되지 않았습니다.")
        if not response.data and len(rows) < response.count:
            raise ValueError("조회 결과가 누락되었습니다.")
        rows.extend(response.data)
        if len(rows) >= response.count:
            return rows


def _validate_product_prices(price_text, sale_price_text):
    def parse_price(value):
        if len(value) > 100 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
            raise ValueError("가격은 유효한 숫자로 입력해 주세요.")
        return Decimal(value)

    price = parse_price(price_text)
    if price <= 0:
        raise ValueError("정가는 0보다 커야 합니다.")
    sale_price = parse_price(sale_price_text) if sale_price_text else None
    if sale_price is not None and sale_price > price:
        raise ValueError("판매가는 0 이상 정가 이하여야 합니다.")
    return price, sale_price


@app.get("/admin")
@login_required
@admin_required
def admin():
    try:
        dashboard = _admin_dashboard_data()
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, TypeError, KeyError, InvalidOperation) as exc:
        _log_auth_error(exc, "관리자 대시보드 조회")
        return "관리자 대시보드를 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.", 503
    return render_template("admin/dashboard.html", **dashboard)


@app.get("/admin/products")
@login_required
@admin_required
def admin_products():
    try:
        products = _admin_all_rows(
            "products", "id,name,category_id,price,sale_price,description,is_active,category:categories(name)"
        )
        options = _admin_all_rows(
            "product_options", "id,product_id,color,size,stock"
        )
        categories = _admin_all_rows("categories", "id,name")
        images = _admin_all_rows("product_images", "id,product_id,image_url,is_representative")
        images_by_product = {}
        for image in images:
            if image.get("is_representative"):
                images_by_product.setdefault(image["product_id"], image["image_url"])
        for product in products:
            product["image_url"] = images_by_product.get(product["id"], "")
        options_by_product = {}
        for option in options:
            options_by_product.setdefault(option["product_id"], []).append(option)
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, TypeError, KeyError) as exc:
        _log_auth_error(exc, "관리자 상품 조회")
        return "상품 목록을 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.", 503
    if not session.get("admin_product_csrf"):
        session["admin_product_csrf"] = secrets.token_urlsafe(32)
    return render_template(
        "admin/products.html", products=products, options_by_product=options_by_product,
        categories=categories, product_csrf=session["admin_product_csrf"]
    )


def _product_form_data():
    name = request.form.get("name", "").strip()
    category_id = request.form.get("category_id", "").strip()
    description = request.form.get("description", "").strip()
    image_url = request.form.get("image_url", "").strip()
    price, sale_price = _validate_product_prices(
        request.form.get("price", "").strip(),
        request.form.get("sale_price", "").strip(),
    )
    if not name or len(name) > 200 or not description or len(description) > 2000:
        raise ValueError("이름과 설명을 올바르게 입력해 주세요.")
    if (not re.fullmatch(r"[0-9]{1,19}", category_id)
            or not 1 <= int(category_id) <= 9223372036854775807):
        raise ValueError("카테고리를 선택해 주세요.")
    try:
        url = urlsplit(image_url)
        valid_url = (
            len(image_url) <= 2048 and url.scheme in ("http", "https")
            and url.hostname and not url.username and not url.password
            and not any(char.isspace() for char in image_url)
        )
        _ = url.port
    except ValueError:
        valid_url = False
    if not valid_url:
        raise ValueError("올바른 이미지 URL을 입력해 주세요.")
    return {
        "p_name": name, "p_category_id": int(category_id), "p_price": str(price),
        "p_sale_price": str(sale_price) if sale_price is not None else None,
        "p_description": description, "p_image_url": image_url,
    }


def _valid_product_csrf():
    token = request.form.get("csrf_token", "")
    expected = session.get("admin_product_csrf", "")
    return bool(expected) and secrets.compare_digest(token.encode(), expected.encode())


@app.post("/admin/products")
@login_required
@admin_required
def create_admin_product():
    if not _valid_product_csrf():
        return jsonify(error="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요."), 403
    try:
        product_data = _product_form_data()
    except (ValueError, InvalidOperation) as exc:
        return jsonify(error=str(exc)), 400

    try:
        result = g.supabase.rpc("create_product_atomic", product_data).execute().data
        if not isinstance(result, str) or not result:
            raise ValueError("상품 등록 결과가 반환되지 않았습니다.")
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, TypeError) as exc:
        _log_auth_error(exc, "관리자 상품 등록")
        return jsonify(error="상품 등록 결과를 확인할 수 없습니다. 중복 등록 전에 목록을 확인해 주세요."), 503
    return jsonify(id=result), 201


@app.patch("/admin/products/<uuid:product_id>")
@login_required
@admin_required
def update_admin_product(product_id):
    if not _valid_product_csrf():
        return jsonify(error="요청을 확인할 수 없습니다. 페이지를 새로고침해 주세요."), 403
    try:
        data = _product_form_data()
    except (ValueError, InvalidOperation) as exc:
        return jsonify(error=str(exc)), 400

    product_id = str(product_id)
    try:
        products = g.supabase.table("products").select("id").eq("id", product_id).execute().data
        if not products:
            return jsonify(error="상품을 찾을 수 없거나 수정 권한이 없습니다."), 404
        images = (g.supabase.table("product_images").select("id")
                  .eq("product_id", product_id).eq("is_representative", True)
                  .order("id").limit(1).execute().data)
        updated = (g.supabase.table("products").update({
            "name": data["p_name"], "category_id": data["p_category_id"],
            "price": data["p_price"], "sale_price": data["p_sale_price"],
            "description": data["p_description"], "thumbnail_url": data["p_image_url"],
        }).eq("id", product_id).execute().data)
        if not updated:
            raise ValueError("상품 수정 결과가 반환되지 않았습니다.")
        if images:
            result = (g.supabase.table("product_images").update({"image_url": data["p_image_url"]})
                      .eq("id", images[0]["id"]).eq("product_id", product_id).execute().data)
        else:
            result = g.supabase.table("product_images").insert({
                "product_id": product_id, "image_url": data["p_image_url"],
                "is_representative": True,
            }).execute().data
        if not result:
            raise ValueError("상품 이미지 수정 결과가 반환되지 않았습니다.")
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, TypeError, KeyError) as exc:
        _log_auth_error(exc, "관리자 상품 수정")
        return jsonify(error="상품 수정 결과를 확인할 수 없습니다. 일부 정보가 저장되었을 수 있으므로 새로고침하여 확인해 주세요."), 503
    return jsonify(id=product_id, name=data["p_name"], category_id=data["p_category_id"],
                   price=data["p_price"], sale_price=data["p_sale_price"],
                   description=data["p_description"], image_url=data["p_image_url"])


if __name__ == "__main__":
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        browser_timer = Timer(1, webbrowser.open, args=("http://localhost:8080",))
        browser_timer.daemon = True
        browser_timer.start()
    app.run(host="127.0.0.1", port=8080, debug=False, use_reloader=False)