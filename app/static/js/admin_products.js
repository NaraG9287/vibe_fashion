const productForm = document.getElementById("product-create-form");
const productModal = document.getElementById("product-create-modal");
const productError = document.getElementById("product-create-error");
const productListMessage = document.getElementById("product-list-message");
const productSubmit = productForm.querySelector('button[type="submit"]');

productForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  productError.classList.add("d-none");
  productSubmit.disabled = true;
  try {
    const response = await fetch(productForm.action, {
      method: "POST",
      body: new FormData(productForm),
      headers: {"Accept": "application/json"},
    });

    if (response.redirected) {
      throw new Error("로그인 상태를 확인한 후 다시 시도해 주세요.");
    }
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "상품 등록 결과를 확인할 수 없습니다. 중복 등록 전에 목록을 확인해 주세요.");
    }
    bootstrap.Modal.getOrCreateInstance(productModal).hide();
    productForm.reset();
    try {
      const listResponse = await fetch(productForm.dataset.listUrl, {cache: "no-store"});
      if (!listResponse.ok || listResponse.redirected) throw new Error();
      const page = new DOMParser().parseFromString(await listResponse.text(), "text/html");
      const newList = page.getElementById("product-list");
      if (!newList) throw new Error();
      document.getElementById("product-list").replaceWith(newList);
      productListMessage.classList.add("d-none");
    } catch {
      productListMessage.textContent = "상품은 등록되었지만 목록을 갱신하지 못했습니다. 페이지를 새로고침해 주세요.";
      productListMessage.classList.remove("d-none");
    }
  } catch (error) {
    productError.textContent = error instanceof TypeError
      ? "상품 등록 결과를 확인할 수 없습니다. 중복 등록 전에 목록을 확인해 주세요."
      : error.message;
    productError.classList.remove("d-none");
  } finally {
    productSubmit.disabled = false;
  }
});

const editForm = document.getElementById("product-edit-form");
const editModal = document.getElementById("product-edit-modal");
const editError = document.getElementById("product-edit-error");
const editSubmit = editForm.querySelector('button[type="submit"]');
let editingRow;

editModal.addEventListener("hide.bs.modal", (event) => {
  if (editSubmit.disabled) event.preventDefault();
});

editModal.addEventListener("show.bs.modal", (event) => {
  const button = event.relatedTarget;
  editingRow = button.closest("tr");
  const product = JSON.parse(editingRow.dataset.product);
  editForm.action = button.dataset.url;
  for (const field of ["name", "category_id", "price", "sale_price", "description", "image_url"]) {
    editForm.elements[field].value = product[field] ?? "";
  }
  editError.classList.add("d-none");
});

editForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  editError.classList.add("d-none");
  editSubmit.disabled = true;
  const row = editingRow;
  const category = editForm.elements.category_id;
  const categoryName = category.options[category.selectedIndex].text;
  try {
    const response = await fetch(editForm.action, {
      method: "PATCH",
      body: new FormData(editForm),
      headers: {"Accept": "application/json"},
    });
    if (response.redirected) throw new Error("로그인 상태를 확인한 후 다시 시도해 주세요.");
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "상품 수정 결과를 확인할 수 없습니다. 새로고침하여 확인해 주세요.");
    }
    const product = await response.json();
    row.dataset.product = JSON.stringify(product);
    row.querySelector('[data-field="name"]').textContent = product.name;
    row.querySelector('[data-field="category"]').textContent = categoryName;
    row.querySelector('[data-field="price"]').textContent =
      `${Number(product.price).toLocaleString("ko-KR", {maximumFractionDigits: 0})}원`;
    editSubmit.disabled = false;
    bootstrap.Modal.getOrCreateInstance(editModal).hide();
    productListMessage.classList.add("d-none");
  } catch (error) {
    editError.textContent = error instanceof TypeError || error instanceof SyntaxError
      ? "상품 수정 결과를 확인할 수 없습니다. 새로고침하여 확인해 주세요."
      : error.message;
    editError.classList.remove("d-none");
  } finally {
    editSubmit.disabled = false;
  }
});
