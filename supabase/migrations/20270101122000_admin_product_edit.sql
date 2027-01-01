grant select (id, product_id, image_url, is_representative)
  on public.product_images to authenticated;
grant update (name, category_id, price, sale_price, description, thumbnail_url)
  on public.products to authenticated;
grant update (image_url) on public.product_images to authenticated;

drop policy if exists "관리자 상품 이미지 조회" on public.product_images;
create policy "관리자 상품 이미지 조회"
  on public.product_images for select to authenticated
  using (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ));

drop policy if exists "관리자 상품 수정" on public.products;
create policy "관리자 상품 수정"
  on public.products for update to authenticated
  using (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ))
  with check (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ));

drop policy if exists "관리자 상품 이미지 수정" on public.product_images;
create policy "관리자 상품 이미지 수정"
  on public.product_images for update to authenticated
  using (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ))
  with check (exists (
    select 1 from public.profiles
    where id = (select auth.uid()) and role = 'admin'
  ));
