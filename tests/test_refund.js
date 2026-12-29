const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function setupForm(subtotal, shipping, selected = "") {
  const category = {
    value: selected,
    addEventListener(event, callback) {
      assert.equal(event, "change");
      this.change = callback;
    },
  };
  const estimate = {textContent: ""};
  const form = {
    dataset: {subtotal, shipping},
    querySelector(selector) {
      return selector === ".refund-category" ? category : estimate;
    },
  };
  return {form, category, estimate};
}

test("환불 사유가 바뀌면 배송비 포함 여부와 금액이 갱신된다", () => {
  const first = setupForm("20000", "3000");
  const second = setupForm("0.1", "0.2", "상품불량");
  const document = {querySelectorAll: () => [first.form, second.form]};
  const source = fs.readFileSync(path.join(__dirname, "..", "app", "static", "js", "refund.js"), "utf8");
  vm.runInNewContext(source, {document});

  assert.equal(first.estimate.textContent, "사유를 선택해 주세요.");
  assert.equal(second.estimate.textContent, "0.3원");
  for (const [category, expected] of [
    ["단순변심", "20,000원"],
    ["상품불량", "23,000원"],
    ["배송오류", "23,000원"],
    ["사이즈불일치", "20,000원"],
    ["기타", "20,000원"],
    ["", "사유를 선택해 주세요."],
  ]) {
    first.category.value = category;
    first.category.change();
    assert.equal(first.estimate.textContent, expected);
    assert.equal(second.estimate.textContent, "0.3원");
  }
});
