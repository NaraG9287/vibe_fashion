const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function setup(responses) {
  const classes = () => ({
    values: new Set(["d-none"]),
    add(value) { this.values.add(value); },
    remove(value) { this.values.delete(value); },
  });
  const error = {classList: classes(), textContent: ""};
  const message = {classList: classes(), textContent: ""};
  const submit = {disabled: false};
  const modal = {};
  const editModal = {
    addEventListener(event, callback) { this[event] = callback; },
  };
  const editSubmit = {disabled: false};
  const fields = Object.fromEntries(
    ["name", "category_id", "price", "sale_price", "description", "image_url"]
      .map((field) => [field, {value: ""}])
  );
  fields.category_id.options = [{text: "상의"}];
  fields.category_id.selectedIndex = 0;
  const editForm = {
    elements: fields,
    querySelector: () => editSubmit,
    addEventListener(_event, callback) { this.submit = callback; },
  };
  const editError = {classList: classes(), textContent: ""};
  const cells = Object.fromEntries(["name", "category", "price"].map((key) => [key, {textContent: ""}]));
  const row = {
    dataset: {product: JSON.stringify({name: "기존", category_id: 1, price: 100,
      sale_price: 0, description: "기존 설명", image_url: "https://example.com/old.jpg"})},
    querySelector(selector) { return cells[selector.match(/"(.+)"/)[1]]; },
  };
  const list = {replaceWith(value) { this.replacement = value; }};
  const form = {
    action: "/admin/products",
    dataset: {listUrl: "/admin/products"},
    querySelector: () => submit,
    addEventListener(_event, callback) { this.submit = callback; },
    reset() { this.resetCalled = true; },
  };
  const elements = {
    "product-create-form": form, "product-create-modal": modal,
    "product-create-error": error, "product-list-message": message, "product-list": list,
    "product-edit-form": editForm, "product-edit-modal": editModal, "product-edit-error": editError,
  };
  const requests = [];
  let hidden = false;
  const document = {getElementById: (id) => elements[id]};
  const fetch = async (...args) => {
    requests.push(args);
    const response = responses.shift();
    if (response instanceof Error) throw response;
    return response;
  };
  const bootstrap = {Modal: {getOrCreateInstance: () => ({hide() { hidden = true; }})}};
  class DOMParser {
    parseFromString() { return {getElementById: () => ({updated: true})}; }
  }
  class FormData {}
  const source = fs.readFileSync(path.join(__dirname, "..", "app", "static", "js", "admin_products.js"), "utf8");
  vm.runInNewContext(source, {document, fetch, bootstrap, DOMParser, FormData});
  return {form, error, message, submit, list, requests, editModal, editForm, editError,
    editSubmit, row, cells, isHidden: () => hidden};
}

test("상품 등록 성공 시 모달을 닫고 페이지 이동 없이 목록을 교체한다", async () => {
  const state = setup([
    {ok: true, redirected: false},
    {ok: true, redirected: false, text: async () => "<tbody></tbody>"},
  ]);
  await state.form.submit({preventDefault() {}});
  assert.equal(state.isHidden(), true);
  assert.equal(state.form.resetCalled, true);
  assert.equal(state.list.replacement.updated, true);
  assert.equal(state.requests.length, 2);
  assert.equal(state.requests[0][1].method, "POST");
  assert.equal(state.submit.disabled, false);
});

test("등록 오류는 모달에 표시하고 목록을 갱신하지 않는다", async () => {
  const state = setup([{ok: false, redirected: false, json: async () => ({error: "가격 오류"})}]);
  await state.form.submit({preventDefault() {}});
  assert.equal(state.error.textContent, "가격 오류");
  assert.equal(state.error.classList.values.has("d-none"), false);
  assert.equal(state.isHidden(), false);
  assert.equal(state.requests.length, 1);
  assert.equal(state.submit.disabled, false);
});

test("등록 성공 후 목록 갱신에 실패하면 별도로 알린다", async () => {
  const state = setup([{ok: true, redirected: false}, {ok: false, redirected: false}]);
  await state.form.submit({preventDefault() {}});
  assert.equal(state.isHidden(), true);
  assert.match(state.message.textContent, /등록되었지만 목록을 갱신하지 못했습니다/);
  assert.equal(state.message.classList.values.has("d-none"), false);
});

test("수정 모달에 기존 값을 채우고 성공 시 해당 행만 갱신한다", async () => {
  const updated = {name: "새 상품", category_id: 1, price: "1200", sale_price: null,
    description: "새 설명", image_url: "https://example.com/new.jpg"};
  const state = setup([{ok: true, redirected: false, json: async () => updated}]);
  const button = {dataset: {url: "/admin/products/id"}, closest: () => state.row};
  state.editModal["show.bs.modal"]({relatedTarget: button});
  assert.equal(state.editForm.elements.sale_price.value, 0);
  assert.equal(state.editForm.elements.image_url.value, "https://example.com/old.jpg");
  await state.editForm.submit({preventDefault() {}});
  assert.equal(state.requests.length, 1);
  assert.equal(state.requests[0][0], "/admin/products/id");
  assert.equal(state.requests[0][1].method, "PATCH");
  assert.equal(state.cells.name.textContent, "새 상품");
  assert.equal(state.cells.category.textContent, "상의");
  assert.equal(state.cells.price.textContent, "1,200원");
  assert.equal(JSON.parse(state.row.dataset.product).sale_price, null);
  assert.equal(state.isHidden(), true);
  state.editModal["show.bs.modal"]({relatedTarget: button});
  assert.equal(state.editForm.elements.sale_price.value, "");
  assert.equal(state.editForm.elements.name.value, "새 상품");
});

test("수정 실패 시 행을 변경하지 않고 모달에 오류를 표시한다", async () => {
  const state = setup([{ok: false, redirected: false, json: async () => ({error: "가격 오류"})}]);
  state.editModal["show.bs.modal"]({relatedTarget: {dataset: {url: "/admin/products/id"}, closest: () => state.row}});
  await state.editForm.submit({preventDefault() {}});
  assert.equal(state.editError.textContent, "가격 오류");
  assert.equal(JSON.parse(state.row.dataset.product).name, "기존");
  assert.equal(state.isHidden(), false);
  assert.equal(state.editSubmit.disabled, false);
});
