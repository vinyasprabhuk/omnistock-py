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
      var cell = row.querySelector('.js-amount');
      if (!cell) return; // an item that can't be priced has no amount box
      var box = row.querySelector('.js-kg');
      var removed = row.querySelector('.js-remove');
      // A box the user types into, or (on an existing invoice line) a fixed kg.
      var kg = parseFloat(box ? box.value : row.dataset.kg);
      var rate = parseFloat(box && box.dataset.rate ? box.dataset.rate : row.dataset.rate);
      var amount = 0;
      if (isFinite(kg) && kg > 0 && !(removed && removed.checked)) {
        amount = round2(kg * rate);
      }
      cell.textContent = amount ? money(amount) : '–';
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

  // "Share on WhatsApp" on the transfer form: the indent for the kitchen team (dish and
  // kg only, no prices), built from what has been typed so far. Same wording as
  // indent_message() in app/services/franchise.py, which does it for a saved invoice.
  var share = form.querySelector('.js-whatsapp');
  if (share) {
    var months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    var kgText = function (n) { return String(parseFloat(n.toFixed(3))); };
    share.addEventListener('click', function () {
      var note = form.querySelector('.js-whatsapp-note');
      var dishes = [], lunch = [], grocery = [];
      form.querySelectorAll('.js-line').forEach(function (row) {
        var box = row.querySelector('.js-kg');
        if (!box) return;
        var qty = parseFloat(box.value);
        if (!isFinite(qty) || qty <= 0) return;
        var list = row.dataset.unit !== 'kg' ? grocery : (row.dataset.section === 'Lunch' ? lunch : dishes);
        list.push([row.cells[0].textContent.trim(), qty]);
      });
      if (!dishes.length && !lunch.length && !grocery.length) { note.textContent = 'Enter a quantity for at least one item first.'; return; }
      note.textContent = '';
      var shipment = form.querySelector('input[name="shipmentId"]:checked');
      var d = (form.querySelector('input[name="invoiceDate"]').value || '').split('-');
      var date = d.length === 3 ? d[2] + ' ' + months[parseInt(d[1], 10) - 1] + ' ' + d[0] : '';
      var outlet = form.dataset.location ? form.dataset.outlet + ' - ' + form.dataset.location : form.dataset.outlet;
      var total = 0;
      var text = ['*Indent - ' + (shipment ? shipment.nextElementSibling.textContent.trim() : 'Shipment') + '*',
                  'Outlet: ' + outlet, 'Date: ' + date, ''];
      var add = function (l, n) { total += l[1]; text.push(n + '. ' + l[0] + ' - ' + kgText(l[1]) + ' kg'); };
      dishes.forEach(function (l, i) { add(l, i + 1); });
      if (lunch.length) {
        if (dishes.length) text.push('');
        text.push('*Lunch*');
        lunch.forEach(function (l, i) { add(l, dishes.length + i + 1); });
      }
      if (dishes.length || lunch.length) text.push('', 'Total: ' + kgText(total) + ' kg');
      if (grocery.length) {
        text.push('', '*Grocery and utility items*');
        grocery.forEach(function (l, i) { text.push((i + 1) + '. ' + l[0] + ' - ' + kgText(l[1])); });
      }
      window.open('https://wa.me/' + (share.dataset.number || '') + '?text=' + encodeURIComponent(text.join('\n')), '_blank', 'noopener');
    });
  }

  form.addEventListener('input', recalc);
  form.addEventListener('change', recalc);
  recalc();
})();
