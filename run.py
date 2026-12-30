"""개발용 서버 실행 파일."""

import os
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from threading import Timer
from typing import Callable, TypeVar
import webbrowser

from flask import g, redirect, render_template, session, url_for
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
            "products", "id,name,price,is_active,category:categories(name)"
        )
        options = _admin_all_rows(
            "product_options", "id,product_id,color,size,stock"
        )
        options_by_product = {}
        for option in options:
            options_by_product.setdefault(option["product_id"], []).append(option)
    except (APIError, HTTPError, InvalidURL, SupabaseException, ValueError, TypeError, KeyError) as exc:
        _log_auth_error(exc, "관리자 상품 조회")
        return "상품 목록을 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.", 503
    return render_template(
        "admin/products.html", products=products, options_by_product=options_by_product
    )


if __name__ == "__main__":
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        browser_timer = Timer(1, webbrowser.open, args=("http://localhost:8080",))
        browser_timer.daemon = True
        browser_timer.start()
    app.run(host="127.0.0.1", port=8080)