// Schema Guard in the Flagsmith dashboard.
// 1. Checks the value as you type, under each value editor of a guarded flag, and shows its rules.
// 2. Shows refused saves: Flagsmith 2.295.2 renders a value-save error inside the hidden "Segment
//    Overrides" tab, so a refusal would otherwise look like nothing happened.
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

  // The dashboard's own login header, so the live check runs with the viewer's permissions.
  var auth = null;
  function remember(headers) {
    if (!headers) return;
    var v = typeof headers.get === 'function' ? headers.get('Authorization') : (headers.Authorization || headers.authorization);
    if (v) auth = v;
  }

  var origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function (input, init) {
      try { remember(init && init.headers); if (input && input.headers) remember(input.headers); } catch (e) {}
      return origFetch.apply(this, arguments).then(function (res) {
        if (res.headers && res.headers.get('x-schema-guard') === 'refused') res.clone().text().then(handle);
        return res;
      });
    };
  }
  var origSet = XMLHttpRequest.prototype.setRequestHeader;
  XMLHttpRequest.prototype.setRequestHeader = function (k, v) {
    if (String(k).toLowerCase() === 'authorization') auth = v;
    return origSet.apply(this, arguments);
  };
  var origOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function () {
    this.addEventListener('load', function () {
      if (this.getResponseHeader('x-schema-guard') === 'refused') handle(this.responseText);
    });
    return origOpen.apply(this, arguments);
  };

  // ---- check as you type ------------------------------------------------------------------
  function describe(s) {
    if (!s || typeof s !== 'object') return '';
    if (s.enum) return s.enum.join(' | ');
    if (s.const !== undefined) return String(s.const);
    var t = Array.isArray(s.type) ? s.type.join(' or ') : (s.type || '');
    var lo = s.minimum, hi = s.maximum;
    if (t === 'integer' || t === 'number') {
      if (lo !== undefined && hi !== undefined) return t + ' ' + lo + '–' + hi;
      if (lo !== undefined) return t + ' ≥ ' + lo;
      if (hi !== undefined) return t + ' ≤ ' + hi;
      return t;
    }
    if (t === 'string') {
      var parts = ['text'];
      if (s.maxLength !== undefined) parts.push('up to ' + s.maxLength + ' chars');
      if (s.pattern) parts.push('matching ' + s.pattern);
      if (s.format) parts.push(s.format);
      return parts.join(', ');
    }
    if (t === 'array') {
      var inner = describe(s.items);
      return 'list' + (inner ? ' of ' + inner : '');
    }
    if (t === 'object' && s.properties) {
      var keys = Object.keys(s.properties);
      var req = s.required || [];
      return keys.slice(0, 6).map(function (k) {
        return k + (req.indexOf(k) >= 0 ? '' : '?') + ': ' + describe(s.properties[k]);
      }).join(' · ') + (keys.length > 6 ? ' · …' : '');
    }
    return t;
  }

  var C = { ok: '#30a46c', bad: '#e5484d', muted: '#8b8d98' };
  // Which flag an editor belongs to: the feature panel has ?feature=<id>; identity pages only show
  // the name in the panel title ("Edit User Feature:<name>"), so send the project id and the name.
  function target(ed) {
    var m = /[?&]feature=(\d+)/.exec(location.search);
    if (m) return { feature: Number(m[1]) };
    var proj = /\/project\/(\d+)\//.exec(location.pathname);
    if (!proj) return null;
    var n = ed.parentNode;
    while (n && n !== document.body) {
      var title = n.querySelector && n.querySelector('.modal-title');
      if (title) {
        var t = /Edit (?:User )?Feature:\s*(\S+)\s*$/.exec(title.textContent);
        return t ? { project: Number(proj[1]), name: t[1] } : null;
      }
      n = n.parentNode;
    }
    return null;
  }
  function editorValue(ed) {
    var ta = ed.querySelector('textarea');
    if (ta) return ta.value;
    var code = ed.querySelector('code, pre');
    return code ? code.textContent : null;
  }

  function run(ed, line, tgt, value) {
    var key = JSON.stringify(tgt) + '\u0000' + value;
    if (line.__key === key) return;
    line.__key = key;
    clearTimeout(line.__timer);   // one timer per editor: a flag can have several editors open
    line.__timer = setTimeout(function () {
      var h = { 'Content-Type': 'application/json' };
      if (auth) h.Authorization = auth;
      origFetch('/__schema-guard/check', { method: 'POST', headers: h,
        body: JSON.stringify(Object.assign({ value: value }, tgt)) })
        .then(function (r) {
          if (!r.ok) { line.__key = null; return null; }   // e.g. login header not seen yet: retry
          return r.json();
        })
        .then(function (d) { paint(line, d); })
        .catch(function () {});
    }, 350);
  }

  function paint(line, d) {
    if (!d || !d.guarded) { line.style.display = 'none'; return; }
    line.style.display = 'block';
    var status = line.querySelector('[data-sg=status]');
    var rules = line.querySelector('[data-sg=rules]');
    status.textContent = d.ok ? '✓ Matches the schema' : '✗ ' + d.problem;
    status.style.color = d.ok ? C.ok : C.bad;
    var why = d.schema.title || d.schema.description;
    rules.textContent = 'Schema Guard: ' + describe(d.schema) +
      (d.schema['x-format'] && d.schema['x-format'] !== 'json' ? ' (' + d.schema['x-format'].toUpperCase() + ')' : '') +
      (why ? ' — ' + why : '');
  }

  function scan() {
    var eds = document.querySelectorAll('.value-editor');
    for (var i = 0; i < eds.length; i++) {
      var ed = eds[i];
      var tgt = target(ed);
      if (!tgt) continue;
      var line = ed.nextElementSibling;
      if (!line || !line.hasAttribute('data-schema-guard')) {
        line = document.createElement('div');
        line.setAttribute('data-schema-guard', '');
        line.setAttribute('aria-live', 'polite');
        line.style.cssText = 'display:none;margin-top:6px;font:13px/1.45 system-ui,sans-serif';
        line.innerHTML = '<div data-sg="status" style="font-weight:600"></div>' +
          '<div data-sg="rules" style="color:' + C.muted + ';margin-top:2px"></div>';
        ed.parentNode.insertBefore(line, ed.nextSibling);
      }
      var v = editorValue(ed);
      if (v !== null) run(ed, line, tgt, v);
    }
  }
  setInterval(scan, 400);
})();
