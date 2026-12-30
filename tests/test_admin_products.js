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
  return {form, error, message, submit, list, requests, isHidden: () => hidden};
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
