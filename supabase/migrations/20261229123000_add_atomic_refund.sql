create unique index if not exists refunds_one_requested_per_order
  on public.refunds (order_id) where status = 'requested';

do $$
begin
  if not exists (
    select 1
    from pg_catalog.pg_index i
    join pg_catalog.pg_class idx on idx.oid = i.indexrelid
    join pg_catalog.pg_namespace ns on ns.oid = idx.relnamespace
    join pg_catalog.pg_attribute a on a.attrelid = i.indrelid and a.attnum = i.indkey[0]
    where ns.nspname = 'public'
      and idx.relname = 'refunds_one_requested_per_order'
      and i.indrelid = 'public.refunds'::regclass
      and i.indisunique and i.indisvalid and i.indisready
      and i.indnkeyatts = 1 and i.indnatts = 1
      and a.attname = 'order_id'
      and pg_catalog.pg_get_expr(i.indpred, i.indrelid) = '(status = ''requested''::text)'
  ) then
    raise exception '기존 환불 인덱스 정의가 올바르지 않습니다.';
  end if;
end;
$$;

revoke insert, update, delete on public.refunds from public, anon, authenticated;
revoke insert (id, order_id, profile_id, category, reason, amount, status, admin_memo, created_at, updated_at)
  on public.refunds from public, anon, authenticated;
revoke update (id, order_id, profile_id, category, reason, amount, status, admin_memo, created_at, updated_at)
  on public.refunds from public, anon, authenticated;
grant insert (profile_id, order_id, category, reason) on public.refunds to authenticated;

drop policy if exists "본인 배송완료 주문 환불 신청" on public.refunds;
create policy "본인 배송완료 주문 환불 신청"
  on public.refunds for insert to authenticated
  with check (true);

drop policy if exists "환불 신청 조건 제한" on public.refunds;
create policy "환불 신청 조건 제한"
  on public.refunds as restrictive for insert to authenticated
  with check (
    profile_id = (select auth.uid())
    and status = 'requested'
    and amount = 0
    and category in ('단순변심', '상품불량', '배송오류', '사이즈불일치', '기타')
    and length(reason) between 1 and 1000
    and reason ~ '[^[:space:]]'
    and exists (
      select 1 from public.orders o
      where o.id = refunds.order_id
        and o.profile_id = (select auth.uid())
        and o.status = 'delivered'
    )
  );

create or replace function public.refund_order_atomic(p_order_id uuid, p_reason text default null)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_user_id uuid := auth.uid();
  v_role text;
  v_order public.orders%rowtype;
  v_refund public.refunds%rowtype;
  v_subtotal numeric;
  v_amount numeric;
begin
  if v_user_id is null then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'unauthorized');
  end if;
  select role into v_role from public.profiles where id = v_user_id;
  if not found or v_role not in ('customer', 'admin') then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'unauthorized');
  end if;

  select * into v_order from public.orders
    where id = p_order_id and profile_id = v_user_id
    for update;
  if not found then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'order_not_found');
  end if;
  if v_order.status <> 'delivered' then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'invalid_order_status');
  end if;

  select * into v_refund from public.refunds
    where order_id = p_order_id and profile_id = v_user_id and status = 'requested'
    for update;
  if not found then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'refund_not_found');
  end if;
  if v_refund.category not in ('단순변심', '상품불량', '배송오류', '사이즈불일치', '기타')
     or length(v_refund.reason) not between 1 and 1000
     or v_refund.reason !~ '[^[:space:]]'
     or (p_reason is not null and p_reason <> v_refund.reason) then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'invalid_refund');
  end if;

  select sum(price * quantity) into v_subtotal
    from public.order_items where order_id = p_order_id;
  if v_subtotal is null then
    return jsonb_build_object('ok', false, 'refunded_amount', null, 'error_code', 'missing_order_items');
  end if;
  v_amount := v_subtotal + case
    when v_refund.category in ('상품불량', '배송오류') then v_order.shipping_fee
    else 0
  end;
  update public.refunds set amount = v_amount where id = v_refund.id;
  update public.orders set status = 'refund_requested' where id = p_order_id;
  return jsonb_build_object('ok', true, 'refunded_amount', v_amount, 'error_code', null);
end;
$$;

revoke all on function public.refund_order_atomic(uuid, text) from public, anon, authenticated;
grant execute on function public.refund_order_atomic(uuid, text) to authenticated;
