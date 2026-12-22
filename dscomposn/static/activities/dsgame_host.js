(function (global) {
  'use strict';

  function buildSdkScript(staticBase) {
    var safeBase = JSON.stringify(String(staticBase || ''));
    return [
      '(function(){',
      '  var _cbs = [];',
      '  var _pending = {};',
      '  var _seq = 1;',
      '  var _latest = null;',
      '  function _applyCtx(ctx) {',
      '    _latest = ctx;',
      '    DSGame.role = ctx.role || "student";',
      '    DSGame.session = ctx.session || {};',
      '    DSGame.me = ctx.me || null;',
      '    DSGame.myPrivate = ctx.myPrivate !== undefined ? ctx.myPrivate : null;',
      '    DSGame.playerStates = ctx.playerStates !== undefined ? ctx.playerStates : null;',
      '    DSGame.players = ctx.players || [];',
      '    DSGame.state = ctx.state || {};',
      '    DSGame.secret = ctx.secret || null;',
      '    DSGame.submissions = ctx.submissions || [];',
      '    DSGame.mySubmission = ctx.mySubmission || null;',
      '    DSGame.submittedCount = ctx.submittedCount || 0;',
      '    DSGame.actions = ctx.actions || [];',
      '    DSGame.myActions = ctx.myActions || [];',
      '    DSGame.actionCount = ctx.actionCount || 0;',
      '    DSGame.leaderboard = ctx.leaderboard || [];',
      '    DSGame.chat = ctx.chat || { enabled: false, messages: [] };',
      '    _cbs.forEach(function(fn){ try { fn(ctx); } catch(err) { _reportErr(err); } });',
      '    _reportHeight();',
      '  }',
      '  function _reportErr(err) {',
      '    var msg = (err && err.stack) ? err.stack : String(err || "Unknown error");',
      '    parent.postMessage({ __dsgame: true, type: "error", error: msg }, "*");',
      '  }',
      '  function _reportHeight() {',
      '    try {',
      '      var h = Math.max(260, document.documentElement ? document.documentElement.scrollHeight : 320);',
      '      parent.postMessage({ __dsgame: true, type: "height", height: h }, "*");',
      '    } catch(e) {}',
      '  }',
      '  function _rpc(action, args) {',
      '    return new Promise(function(resolve, reject) {',
      '      var id = _seq++;',
      '      _pending[id] = { resolve: resolve, reject: reject };',
      '      parent.postMessage({ __dsgame: true, type: "rpc", reqId: id, action: action, args: args || {} }, "*");',
      '    });',
      '  }',
      '  window.addEventListener("error", function(e){ _reportErr(e.error || e.message); });',
      '  window.addEventListener("unhandledrejection", function(e){ _reportErr(e.reason); });',
      '  window.addEventListener("message", function(ev) {',
      '    if (ev.source !== window.parent) return;',
      '    var d = ev.data;',
      '    if (!d || !d.__dsgame) return;',
      '    if (d.type === "state" && d.ctx) { _applyCtx(d.ctx); }',
      '    else if (d.type === "rpc_res" && _pending[d.reqId]) {',
      '      var p = _pending[d.reqId]; delete _pending[d.reqId];',
      '      if (d.ok) p.resolve(d.result);',
      '      else { var e = new Error(d.error || "Action failed"); _reportErr(e.message); p.reject(e); }',
      '    }',
      '  });',
      '  window.DSGame = {',
      '    version: 2,',
      '    staticBase: ' + safeBase + ',',
      '    role: "student",',
      '    session: {}, me: null, myPrivate: null, playerStates: null, players: [], state: {}, secret: null,',
      '    submissions: [], mySubmission: null, submittedCount: 0, actions: [], myActions: [], actionCount: 0, leaderboard: [], chat: { enabled: false, messages: [] },',
      '    onUpdate: function(fn) {',
      '      if (typeof fn === "function") { _cbs.push(fn); if (_latest) { try { fn(_latest); _reportHeight(); } catch(e){ _reportErr(e); } } }',
      '    },',
      '    esc: function(s) {',
      '      return String(s == null ? "" : s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");',
      '    },',
      '    renderTop20: function(el, rows) {',
      '      if (!el) return;',
      '      var clean = (rows || []).filter(function(r){ return Number(r.score || 0) > 0; }).slice();',
      '      clean.sort(function(a, b){ return Number(b.score) - Number(a.score); });',
      '      if (!clean.length) {',
      '        el.innerHTML = "<div class=\\"alert alert-light border text-center small mb-0\\">ยังไม่มีผู้ที่ได้คะแนน (ผู้ที่ได้ 0 คะแนนจะไม่แสดงใน TOP 20)</div>";',
      '        _reportHeight(); return;',
      '      }',
      '      var top20 = clean.slice(0, 20);',
      '      var prevS = null, curR = 0;',
      '      top20.forEach(function(r, idx){ if (prevS === null || r.score < prevS){ curR = idx + 1; prevS = r.score; } r._rank = curR; });',
      '      var cols = [0,1,2,3].map(function(ci) {',
      '        var start = ci * 5; var chunk = top20.slice(start, start + 5);',
      '        var rowsHtml = chunk.length ? chunk.map(function(r) {',
      '          var rk = r._rank === 1 ? "🥇" : (r._rank === 2 ? "🥈" : (r._rank === 3 ? "🥉" : ("#" + r._rank)));',
      '          return "<div class=\\"d-flex justify-content-between align-items-center px-2 py-1 border-bottom small " + (r.is_me ? "bg-success-subtle fw-bold" : "") + "\\">" +',
      '            "<span class=\\"text-truncate\\"><b class=\\"me-1\\">" + rk + "</b>" + DSGame.esc(r.code || r.name) + "</span>" +',
      '            "<span class=\\"fw-bold text-success\\">" + r.score + "</span></div>";',
      '        }).join("") : "<div class=\\"text-center text-muted small py-2\\">—</div>";',
      '        return "<div class=\\"col-12 col-md-6 col-xl-3\\"><div class=\\"border rounded overflow-hidden bg-white\\">" +',
      '          "<div class=\\"bg-success-subtle px-2 py-1 fw-bold text-success\\" style=\\"font-size:.75rem;\\">อันดับ " + (start + 1) + "–" + (start + 5) + "</div>" +',
      '          rowsHtml + "</div></div>";',
      '      }).join("");',
      '      el.innerHTML = "<div class=\\"card border-success mb-2\\"><div class=\\"card-header bg-success-subtle py-1 fw-bold small text-success\\">TOP 20 (4 คอลัมน์ × 5 คน)</div><div class=\\"card-body p-2\\"><div class=\\"row g-2\\">" + cols + "</div></div></div>";',
      '      _reportHeight();',
      '    },',
      '    startSession: function() { return _rpc("start_session", {}); },',
      '    setState: function(opts) { return _rpc("set_state", opts || {}); },',
      '    setPlayerState: function(userId, privateState) { return _rpc("set_player_state", { userId: userId, privateState: privateState }); },',
      '    setPlayersState: function(states, replace) { return _rpc("set_players_state", { states: states || {}, replace: !!replace }); },',
      '    getSubmissions: function(round) { return _rpc("get_submissions", { round: round }); },',
      '    clearSubmissions: function(round) { return _rpc("clear_submissions", { round: round }); },',
      '    getActions: function(round, sinceId) { return _rpc("get_actions", { round: round, sinceId: sinceId }); },',
      '    clearActions: function(round) { return _rpc("clear_actions", { round: round }); },',
      '    addScores: function(updates) { return _rpc("add_scores", { updates: updates }); },',
      '    resetScores: function() { return _rpc("reset_scores", {}); },',
      '    startCountdown: function(seconds) { return _rpc("start_countdown", { seconds: seconds || 30 }); },',
      '    cancelCountdown: function() { return _rpc("cancel_countdown", {}); },',
      '    finishSession: function() { return _rpc("finish_session", {}); },',
      '    clearChat: function() { return _rpc("clear_chat", {}); },',
      '    submit: function(payload, round) { return _rpc("submit", { payload: payload, round: round }); },',
      '    sendAction: function(actionType, payload, round) { return _rpc("send_action", { actionType: actionType || "action", payload: payload || {}, round: round }); },',
      '    sendChat: function(message) { return _rpc("send_chat", { message: message }); }',
      '  };',
      '  try { new ResizeObserver(_reportHeight).observe(document.body); } catch(e) {}',
      '  parent.postMessage({ __dsgame: true, type: "ready" }, "*");',
      '})();'
    ].join('\n');
  }

  function buildSrcdoc(userCode, staticBase) {
    var base = String(staticBase || window.location.origin || '').replace(/"/g, '');
    var safeCloseScript = '<' + '/script>';
    var sdkJs = buildSdkScript(base).replace(/<\/script>/gi, '<\\/script>');
    var csp = "default-src 'none'; style-src 'unsafe-inline' " + base + "; font-src " + base + " data:; img-src data: " + base + "; script-src 'unsafe-inline';";
    return [
      '<!DOCTYPE html>',
      '<html lang="th">',
      '<head>',
      '<meta charset="utf-8">',
      '<meta http-equiv="Content-Security-Policy" content="' + csp + '">',
      '<meta name="viewport" content="width=device-width, initial-scale=1">',
      '<link rel="stylesheet" href="' + base + '/static/vendor/fonts/sarabun.css">',
      '<link rel="stylesheet" href="' + base + '/static/vendor/bootstrap/bootstrap.min.css">',
      '<link rel="stylesheet" href="' + base + '/static/vendor/bootstrap-icons/bootstrap-icons.min.css">',
      '<style>body{font-family:"Sarabun",sans-serif;background:transparent;padding:4px 2px 12px;margin:0;}</style>',
      '</head>',
      '<body>',
      '<script>' + sdkJs + safeCloseScript,
      String(userCode || '<div class="alert alert-warning">ยังไม่ได้ใส่โค้ดเกม</div>'),
      '</body>',
      '</html>'
    ].join('\n');
  }

  function mountHost(opts) {
    var iframe = opts.iframe;
    var staticBase = opts.staticBase || window.location.origin;
    var latestCtx = opts.initialState || null;
    var isReady = false;

    // sandbox="allow-scripts" gives the iframe an opaque 'null' origin; parent verifies ev.source === iframe.contentWindow,
    // so targetOrigin '*' is required and safe for both directions.
    function pushState(ctx) {
      latestCtx = ctx;
      if (iframe && iframe.contentWindow && isReady) {
        iframe.contentWindow.postMessage({ __dsgame: true, type: 'state', ctx: ctx }, '*');
      }
    }

    function onMsg(ev) {
      if (!iframe || ev.source !== iframe.contentWindow) return;
      var d = ev.data;
      if (!d || !d.__dsgame) return;
      if (d.type === 'ready') {
        isReady = true;
        if (latestCtx) pushState(latestCtx);
      } else if (d.type === 'height' && d.height) {
        iframe.style.height = Math.max(280, Math.min(2400, Number(d.height) + 16)) + 'px';
      } else if (d.type === 'error') {
        if (typeof opts.onError === 'function') opts.onError(d.error);
      } else if (d.type === 'rpc') {
        Promise.resolve()
          .then(function () { return opts.onRpc(d.action, d.args || {}); })
          .then(function (result) {
            if (iframe && iframe.contentWindow) {
              iframe.contentWindow.postMessage({ __dsgame: true, type: 'rpc_res', reqId: d.reqId, ok: true, result: result }, '*');
            }
          })
          .catch(function (err) {
            if (iframe && iframe.contentWindow) {
              iframe.contentWindow.postMessage({ __dsgame: true, type: 'rpc_res', reqId: d.reqId, ok: false, error: (err && err.message) || String(err) }, '*');
            }
          });
      }
    }

    window.addEventListener('message', onMsg);
    iframe.srcdoc = buildSrcdoc(opts.code, staticBase);

    return {
      pushState: pushState,
      reloadCode: function (newCode) {
        isReady = false;
        iframe.srcdoc = buildSrcdoc(newCode, staticBase);
      },
      destroy: function () {
        window.removeEventListener('message', onMsg);
      }
    };
  }

  global.DSGameHost = {
    buildSrcdoc: buildSrcdoc,
    mountHost: mountHost
  };
})(window);
