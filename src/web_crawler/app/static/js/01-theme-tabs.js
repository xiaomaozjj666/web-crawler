    /* ========== 通用交互辅助（IME 防护 + 剪贴板回退） ========== */
    function isImeComposing(e) {
      return Boolean(e && (e.isComposing || e.keyCode === 229));
    }
    function copyToClipboard(text, btn) {
      var str = String(text == null ? '' : text);
      if (!str) return Promise.resolve(false);
      var flash = function(ok) {
        if (!btn) return;
        if (!btn.dataset.origText) btn.dataset.origText = btn.textContent;
        btn.textContent = ok ? '已复制' : '复制失败';
        clearTimeout(btn._copyTimer);
        btn._copyTimer = setTimeout(function() {
          btn.textContent = btn.dataset.origText;
        }, 1500);
      };
      var fallbackCopy = function() {
        try {
          var ta = document.createElement('textarea');
          ta.value = str;
          ta.setAttribute('readonly', '');
          ta.style.position = 'fixed';
          ta.style.top = '-9999px';
          ta.style.left = '-9999px';
          document.body.appendChild(ta);
          ta.select();
          var ok = document.execCommand('copy');
          ta.remove();
          flash(ok);
          return ok;
        } catch (_) {
          flash(false);
          return false;
        }
      };
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        return navigator.clipboard.writeText(str).then(
          function() { flash(true); return true; },
          function() { return fallbackCopy(); }
        );
      }
      return Promise.resolve(fallbackCopy());
    }

    /* ========== 主题切换 ========== */
    function syncThemeButton() {
      var btn = document.querySelector('.theme-toggle');
      if (btn) {
        btn.setAttribute('aria-pressed', String(document.documentElement.getAttribute('data-theme') === 'dark'));
      }
    }
    (function() {
      try {
        var theme = localStorage.getItem('crawler-theme');
        if (theme === 'dark') document.documentElement.setAttribute('data-theme', 'dark');
      } catch (_) {}
      syncThemeButton();
    })();
    function toggleTheme() {
      var html = document.documentElement;
      var isDark = html.getAttribute('data-theme') === 'dark';
      if (isDark) {
        html.removeAttribute('data-theme');
        try { localStorage.setItem('crawler-theme', 'light'); } catch (_) {}
      } else {
        html.setAttribute('data-theme', 'dark');
        try { localStorage.setItem('crawler-theme', 'dark'); } catch (_) {}
      }
      syncThemeButton();
    }

    /* ========== Tab 切换 ========== */
    function activateTab(tab) {
      document.querySelectorAll('.tab').forEach(function(t) {
        var on = (t === tab);
        t.classList.toggle('active', on);
        t.setAttribute('aria-selected', on ? 'true' : 'false');
        t.tabIndex = on ? 0 : -1;
      });
      document.querySelectorAll('.tab-content').forEach(function(c) { c.classList.remove('active'); });
      document.getElementById('tab-' + tab.dataset.tab).classList.add('active');
      if (tab.dataset.tab === 'history') loadHistory(1);
    }
    document.querySelectorAll('.tab').forEach(function(tab) {
      tab.tabIndex = tab.classList.contains('active') ? 0 : -1;
      tab.onclick = function() { activateTab(tab); };
    });
    var activityButtons = document.querySelectorAll('.activity-item');
    activityButtons.forEach(function(button) {
      button.onclick = function() {
        var tab = document.getElementById('tabbtn-' + button.dataset.targetTab);
        activateTab(tab);
        tab.focus();
      };
    });
    var activityTimer = null;
    async function refreshActivity() {
      clearTimeout(activityTimer);
      try {
        if (document.hidden) return;
        var response = await fetch('/activity', { signal: AbortSignal.timeout(5000) });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        var counts = (await response.json()).active;
        activityButtons.forEach(function(button) {
          var count = counts[button.dataset.targetTab] || 0;
          button.dataset.active = count > 0 ? 'true' : 'false';
          button.querySelector('span').textContent = count ? count + ' 个运行中' : '空闲';
        });
      } catch (_) {
        activityButtons.forEach(function(button) {
          button.dataset.active = 'false';
          button.querySelector('span').textContent = '状态不可用';
        });
      } finally {
        activityTimer = setTimeout(refreshActivity, 5000);
      }
    }
    document.addEventListener('visibilitychange', function() {
      if (!document.hidden) refreshActivity();
    });
    refreshActivity();
    /* 页签键盘操作：左右方向键切换（role=tab 的无障碍惯例） */
    document.querySelector('.tabs').addEventListener('keydown', function(e) {
      var step = e.key === 'ArrowRight' ? 1 : (e.key === 'ArrowLeft' ? -1 : 0);
      if (!step) { return; }
      var tabs = Array.prototype.slice.call(document.querySelectorAll('.tab'));
      var i = tabs.indexOf(document.activeElement);
      if (i < 0) { return; }
      e.preventDefault();
      var next = tabs[(i + step + tabs.length) % tabs.length];
      next.focus();
      activateTab(next);
    });
