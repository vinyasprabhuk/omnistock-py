(function () {
  function ensureTooltip() {
    var tip = document.querySelector('.js-chart-tooltip');
    if (tip) return tip;
    tip = document.createElement('div');
    tip.className = 'js-chart-tooltip';
    tip.style.cssText = 'position:fixed;pointer-events:none;z-index:1000;display:none;' +
      'background:var(--foreground);color:var(--card);padding:6px 10px;border-radius:6px;' +
      'font-size:0.78rem;line-height:1.4;box-shadow:var(--shadow-md);white-space:nowrap;';
    document.body.appendChild(tip);
    return tip;
  }

  function showTooltip(tip, x, y, html) {
    tip.innerHTML = html;
    tip.style.display = 'block';
    var pad = 14;
    var left = x + pad, top = y + pad;
    var rect = tip.getBoundingClientRect();
    if (left + rect.width > window.innerWidth) left = x - rect.width - pad;
    if (top + rect.height > window.innerHeight) top = y - rect.height - pad;
    tip.style.left = left + 'px';
    tip.style.top = top + 'px';
  }

  function hideTooltip(tip) {
    tip.style.display = 'none';
  }

  document.addEventListener('DOMContentLoaded', function () {
    var tip = ensureTooltip();

    document.querySelectorAll('.js-bar-chart').forEach(function (chart) {
      chart.addEventListener('mousemove', function (e) {
        var bar = e.target.closest('.js-chart-bar');
        if (!bar) { hideTooltip(tip); return; }
        showTooltip(tip, e.clientX, e.clientY,
          '<strong>' + bar.dataset.label + '</strong><br>' + bar.dataset.valueFmt);
      });
      chart.addEventListener('mouseleave', function () { hideTooltip(tip); });

      // A bar with a date scrolls to that day's invoices on this page and highlights them.
      chart.addEventListener('click', function (e) { showDay(e.target.closest('.js-chart-bar[data-day]')); });
      chart.addEventListener('keydown', function (e) {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        var bar = e.target.closest('.js-chart-bar[data-day]');
        if (bar) { e.preventDefault(); showDay(bar); }
      });
    });

    function showDay(bar) {
      var card = bar && document.getElementById('day-' + bar.dataset.day);
      if (!card) return;
      hideTooltip(tip);
      document.querySelectorAll('.is-highlighted').forEach(function (el) { el.classList.remove('is-highlighted'); });
      card.classList.add('is-highlighted');
      card.scrollIntoView({behavior: 'smooth', block: 'start'});
    }

    // Shipments: a date in the Day by day table opens that day; printing opens every day.
    document.querySelectorAll('a[href^="#day-"]').forEach(function (link) {
      link.addEventListener('click', function () {
        var day = document.getElementById(link.getAttribute('href').slice(1));
        if (day) day.open = true;
      });
    });
    window.addEventListener('beforeprint', function () {
      document.querySelectorAll('details.day-card').forEach(function (day) { day.open = true; });
    });

    // Shipments item filter: search within the list, clear it, and keep the count on the button.
    document.querySelectorAll('.item-picker').forEach(function (picker) {
      var search = picker.querySelector('.js-item-search');
      var count = function () {
        var n = picker.querySelectorAll('input[name="item"]:checked').length;
        picker.querySelector('.js-item-count').textContent = n ? n + ' selected' : 'All';
      };
      search.addEventListener('input', function () {
        var text = search.value.trim().toLowerCase();
        picker.querySelectorAll('.item-group').forEach(function (group) {
          var shown = 0;
          group.querySelectorAll('.item-option').forEach(function (option) {
            var match = option.textContent.toLowerCase().indexOf(text) !== -1;
            option.hidden = !match;
            if (match) shown += 1;
          });
          group.hidden = !shown;
        });
      });
      search.addEventListener('keydown', function (e) { if (e.key === 'Enter') e.preventDefault(); });
      picker.querySelector('.js-item-clear').addEventListener('click', function () {
        picker.querySelectorAll('input[name="item"]').forEach(function (box) { box.checked = false; });
        count();
      });
      picker.addEventListener('change', count);
    });

    // Department Spend pie chart -- each slice carries its own data
    // attributes, so no embedded JSON/index math is needed the way the
    // line charts above require.
    document.querySelectorAll('.js-pie-slice').forEach(function (slice) {
      slice.addEventListener('mousemove', function (e) {
        showTooltip(tip, e.clientX, e.clientY,
          '<strong>' + slice.dataset.department + '</strong><br>' +
          '₹' + Number(slice.dataset.spend).toLocaleString('en-IN', {maximumFractionDigits: 2, minimumFractionDigits: 2}) +
          ' (' + slice.dataset.pct + '%)');
      });
      slice.addEventListener('mouseleave', function () { hideTooltip(tip); });
    });
  });
})();
