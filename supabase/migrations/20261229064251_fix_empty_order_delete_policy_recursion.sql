-- orders와 order_items 정책이 서로 참조해 생기는 무한 재귀를 피하기 위한 함수
create schema if not exists private;
revoke all on schema private from public;
grant usage on schema private to authenticated;

create function private.order_has_items(p_order_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (select 1 from public.order_items where order_id = p_order_id);
$$;

revoke all on function private.order_has_items(uuid) from public, anon;
grant execute on function private.order_has_items(uuid) to authenticated;

alter policy "본인 빈 대기 주문 삭제" on public.orders
using (
  (select auth.uid()) = profile_id
  and status = 'pending'
  and not private.order_has_items(id)
);
