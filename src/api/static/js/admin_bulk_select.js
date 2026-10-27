// Admin /admin/users: "select all on the page" for the bulk action.
// Without JS the "all" checkbox stays hidden, and the form works on the checked rows.
(function () {
  var all = document.querySelector("[data-bulk-all]");
  if (!all) return;
  var rows = Array.prototype.slice.call(document.querySelectorAll("[data-bulk-row]"));
  all.hidden = false;
  all.addEventListener("change", function () {
    rows.forEach(function (r) { r.checked = all.checked; });
  });
  rows.forEach(function (r) {
    r.addEventListener("change", function () {
      all.checked = rows.every(function (x) { return x.checked; });
    });
  });
})();
