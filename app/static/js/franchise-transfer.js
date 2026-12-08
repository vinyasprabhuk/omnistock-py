// Live pricing for the Franchise Transfer and invoice-edit forms: every kg box
// (.js-kg, with data-rate) updates its row's amount, then the subtotal, the GST
// picked in the dropdown and the total. The server recomputes everything on save;
// this is only the preview.
(function () {
  var form = document.querySelector('[data-franchise-form]');
  if (!form) return;
  var gst = form.querySelector('select[name="gst"]');
  var money = function (n) {
    return '₹' + n.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };
  var round2 = function (n) { return Math.round((n + 1e-9) * 100) / 100; };

  function recalc() {
    var subtotal = 0;
    form.querySelectorAll('.js-line').forEach(function (row) {
      var box = row.querySelector('.js-kg');
      var removed = row.querySelector('.js-remove');
      var kg = parseFloat(box.value);
      var amount = 0;
      if (isFinite(kg) && kg > 0 && !(removed && removed.checked)) {
        amount = round2(kg * parseFloat(box.dataset.rate));
      }
      row.querySelector('.js-amount').textContent = amount ? money(amount) : '–';
      row.classList.toggle('line-removed', !!(removed && removed.checked));
      subtotal += amount;
    });
    subtotal = round2(subtotal);
    var rate = gst ? parseFloat(gst.value) || 0 : 0;
    var gstAmount = round2(subtotal * rate / 100);
    form.querySelector('.js-subtotal').textContent = money(subtotal);
    form.querySelector('.js-gst-amount').textContent = money(gstAmount);
    form.querySelector('.js-total').textContent = money(round2(subtotal + gstAmount));
  }

  form.addEventListener('input', recalc);
  form.addEventListener('change', recalc);
  recalc();
})();
