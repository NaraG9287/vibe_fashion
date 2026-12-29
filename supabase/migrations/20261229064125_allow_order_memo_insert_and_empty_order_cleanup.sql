grant insert (shipping_memo) on public.orders to authenticated;
grant delete on public.orders to authenticated;

create policy "본인 빈 대기 주문 삭제" on public.orders
for delete to authenticated
using (
  (select auth.uid()) = profile_id
  and status = 'pending'
  and not exists (
    select 1 from public.order_items oi where oi.order_id = orders.id
  )
);
