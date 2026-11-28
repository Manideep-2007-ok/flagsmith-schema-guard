// Schema Guard: show refused saves in the Flagsmith dashboard.
// Flagsmith 2.295.2 renders a value-save error inside the hidden "Segment Overrides" tab, so a refusal
// would otherwise look like nothing happened. This watches API responses for the gate's header.
(function () {
  if (window.__schemaGuard) return;
  window.__schemaGuard = true;

  function show(message) {
    var box = document.createElement('div');
    box.setAttribute('role', 'alert');
    box.style.cssText = 'position:fixed;top:16px;left:50%;transform:translateX(-50%);z-index:2147483647;' +
      'max-width:640px;padding:14px 44px 14px 16px;border-radius:8px;background:#2b0f12;color:#ffe1e1;' +
      'border:1px solid #e5484d;font:14px/1.45 system-ui,sans-serif;box-shadow:0 6px 24px rgba(0,0,0,.35)';
    var title = document.createElement('div');
    title.textContent = 'Schema Guard refused this change';
    title.style.cssText = 'font-weight:600;margin-bottom:4px;color:#ff9592';
    var body = document.createElement('div');
    body.textContent = message;
    var close = document.createElement('button');
    close.textContent = '×';
    close.setAttribute('aria-label', 'Dismiss');
    close.style.cssText = 'position:absolute;top:8px;right:10px;background:none;border:0;color:#ffe1e1;' +
      'font-size:20px;cursor:pointer';
    close.onclick = function () { box.remove(); };
    box.appendChild(title); box.appendChild(body); box.appendChild(close);
    document.body.appendChild(box);
    setTimeout(function () { box.remove(); }, 12000);
  }

  function handle(text) {
    try { show(JSON.parse(text).detail); } catch (e) { show('The value does not match this flag’s schema.'); }
  }

  var origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function () {
      return origFetch.apply(this, arguments).then(function (res) {
        if (res.headers && res.headers.get('x-schema-guard') === 'refused') res.clone().text().then(handle);
        return res;
      });
    };
  }
  var origOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function () {
    this.addEventListener('load', function () {
      if (this.getResponseHeader('x-schema-guard') === 'refused') handle(this.responseText);
    });
    return origOpen.apply(this, arguments);
  };
})();
