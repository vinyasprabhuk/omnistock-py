// Live pricing for the Franchise Transfer and invoice-edit forms: every row
// (.js-line: kg from a .js-kg box or the row's data-kg, rate from data-rate)
// shows its amount, then the subtotal, the GST picked in the dropdown and the
// total. The server recomputes everything on save; this is only the preview.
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
      // A box the user types into, or (on an existing invoice line) a fixed kg.
      var kg = parseFloat(box ? box.value : row.dataset.kg);
      var rate = parseFloat(box && box.dataset.rate ? box.dataset.rate : row.dataset.rate);
      var amount = 0;
      if (isFinite(kg) && kg > 0 && !(removed && removed.checked)) {
        amount = round2(kg * rate);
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
