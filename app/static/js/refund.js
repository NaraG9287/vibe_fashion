function refundAmount(subtotal, shipping, includeShipping) {
  const [whole, fraction = ""] = subtotal.split(".");
  const [shippingWhole, shippingFraction = ""] = shipping.split(".");
  const precision = Math.max(fraction.length, shippingFraction.length);
  const toUnits = (integer, decimals) => BigInt(integer + decimals.padEnd(precision, "0"));
  const total = toUnits(whole, fraction) +
    (includeShipping ? toUnits(shippingWhole, shippingFraction) : 0n);
  const digits = total.toString().padStart(precision + 1, "0");
  const integerPart = precision ? digits.slice(0, -precision) : digits;
  const decimalPart = precision ? digits.slice(-precision).replace(/0+$/, "") : "";
  return integerPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",") +
    (decimalPart ? "." + decimalPart : "") + "원";
}

document.querySelectorAll(".refund-form").forEach((form) => {
  const category = form.querySelector(".refund-category");
  const estimate = form.querySelector(".refund-estimate");
  const updateEstimate = () => {
    if (!category.value) {
      estimate.textContent = "사유를 선택해 주세요.";
      return;
    }
    estimate.textContent = refundAmount(
      form.dataset.subtotal,
      form.dataset.shipping,
      category.value === "상품불량" || category.value === "배송오류",
    );
  };
  category.addEventListener("change", updateEstimate);
  updateEstimate();
});
