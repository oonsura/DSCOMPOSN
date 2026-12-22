/**
 * Shared client utilities for DS-COMPOSN activities.
 * Exposes window.DSActivity = { escHtml, getCookie, postJson, createPoller }.
 */
(function (win, doc) {
  'use strict';

  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getCookie(name) {
    var cookies = doc.cookie ? doc.cookie.split(';') : [];
    for (var i = 0; i < cookies.length; i++) {
      var c = cookies[i].trim();
      if (c.indexOf(name + '=') === 0) {
        return decodeURIComponent(c.slice(name.length + 1));
      }
    }
    return '';
  }

  function postJson(url, body, opts) {
    opts = opts || {};
    var csrfToken = opts.csrfToken || getCookie('csrftoken');
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': csrfToken,
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: JSON.stringify(body == null ? {} : body),
    }).then(function (resp) {
      if (resp.status === 401 && opts.loginUrl) {
        win.location.href = opts.loginUrl;
        return Promise.reject(new Error('Unauthorized'));
      }
      return resp.json().then(function (data) {
        return { ok: resp.ok, status: resp.status, data: data };
      });
    });
  }

  function createPoller(options) {
    var cfg = options || {};
    var currentUrl = cfg.url || '';
    var intervalMs = Math.max(1000, Number(cfg.intervalMs) || 3000);
    var loginUrl = cfg.loginUrl || '/login/';
    var timerId = null;
    var stopped = false;
    var inFlight = false;

    function stop() {
      stopped = true;
      if (timerId !== null) {
        clearInterval(timerId);
        timerId = null;
      }
      doc.removeEventListener('visibilitychange', handleVisibility);
    }

    function pollNow() {
      if (stopped || !currentUrl || doc.hidden || inFlight) {
        return Promise.resolve(null);
      }
      inFlight = true;
      return fetch(currentUrl, {
        credentials: 'same-origin',
        headers: {
          'X-Requested-With': 'XMLHttpRequest',
          'X-Background-Poll': '1',
        },
      })
        .then(function (resp) {
          if (resp.status === 401) {
            stop();
            win.location.href = loginUrl;
            return null;
          }
          if (!resp.ok) {
            return null;
          }
          return resp.json();
        })
        .then(function (data) {
          if (!data || stopped) return data;
          if (typeof cfg.onData === 'function') {
            cfg.onData(data);
          }
          if (typeof cfg.isFinished === 'function' && cfg.isFinished(data)) {
            stop();
          }
          return data;
        })
        .catch(function () {
          return null;
        })
        .finally(function () {
          inFlight = false;
        });
    }

    function handleVisibility() {
      if (!doc.hidden && !stopped) {
        pollNow();
      }
    }

    timerId = setInterval(pollNow, intervalMs);
    doc.addEventListener('visibilitychange', handleVisibility);

    return {
      stop: stop,
      pollNow: pollNow,
      setUrl: function (nextUrl) {
        currentUrl = nextUrl || '';
      },
    };
  }

  win.DSActivity = {
    escHtml: escHtml,
    getCookie: getCookie,
    postJson: postJson,
    createPoller: createPoller,
  };
})(window, document);
