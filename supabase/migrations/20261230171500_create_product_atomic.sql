-- 상품 등록에 필요한 컬럼만 INSERT를 허용하고, RLS로 관리자에게만 열어 둡니다.
grant insert (name, category_id, price, sale_price, description, thumbnail_url, is_active)
  on public.products to authenticated;
grant insert (product_id, image_url, is_representative)
  on public.product_images to authenticated;

drop policy if exists "관리자 상품 등록" on public.products;
create policy "관리자 상품 등록"
  on public.products for insert to authenticated
  with check (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ));

drop policy if exists "관리자 상품 이미지 등록" on public.product_images;
create policy "관리자 상품 이미지 등록"
  on public.product_images for insert to authenticated
  with check (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ));

create or replace function public.create_product_atomic(
  p_name text,
  p_category_id bigint,
  p_price numeric,
  p_sale_price numeric,
  p_description text,
  p_image_url text
)
returns uuid
language plpgsql
security invoker
set search_path = ''
as $$
declare
  v_product_id uuid;
begin
  if auth.uid() is null or not exists (
    select 1 from public.profiles
    where id = auth.uid() and role = 'admin'
  ) then
    raise exception '관리자 권한이 필요합니다.' using errcode = '42501';
  end if;
  if p_name is null or length(btrim(p_name)) not between 1 and 200
     or p_category_id is null or p_category_id <= 0
     or p_description is null or length(btrim(p_description)) not between 1 and 2000
     or p_image_url is null or length(p_image_url) > 2048
     or p_image_url !~ '^https?://[^/[:space:]]+'
     or p_price is null or p_price::text in ('NaN', 'Infinity', '-Infinity')
     or p_price <= 0
     or (p_sale_price is not null and
       (p_sale_price::text in ('NaN', 'Infinity', '-Infinity')
        or p_sale_price < 0 or p_sale_price > p_price)) then
    raise exception '상품 정보가 올바르지 않습니다.' using errcode = '22023';
  end if;

  insert into public.products (name, category_id, price, sale_price, description, thumbnail_url, is_active)
  values (btrim(p_name), p_category_id, p_price, p_sale_price, btrim(p_description), p_image_url, true)
  returning id into v_product_id;

  insert into public.product_images (product_id, image_url, is_representative)
  values (v_product_id, p_image_url, true);

  return v_product_id;
end;
$$;

revoke all on function public.create_product_atomic(text, bigint, numeric, numeric, text, text)
  from public, anon, authenticated;
grant execute on function public.create_product_atomic(text, bigint, numeric, numeric, text, text)
  to authenticated;
