  // ===== 验证码识别 tab =====
  (function() {
    var capJobTimer = null;
    var capPageBtn = document.getElementById('cap-page-btn');
    var capPageUrl = document.getElementById('cap-page-url');
    var capPageStatus = document.getElementById('cap-page-status');
    var capPageResult = document.getElementById('cap-page-result');
    var capPageCopy = document.getElementById('cap-page-copy');
    var capImgBtn = document.getElementById('cap-img-btn');
    var capImgCopy = document.getElementById('cap-img-copy');
    var capLastImgText = '';

    function capSetStatus(msg) {
      if (capPageStatus) capPageStatus.textContent = msg;
    }

    function capPoll(id) {
      if (capJobTimer) clearInterval(capJobTimer);
      capJobTimer = setInterval(function() {
        var xhr = new XMLHttpRequest();
        xhr.open('GET', '/captcha/status?id=' + encodeURIComponent(id));
        xhr.onload = function() {
          if (xhr.status < 200 || xhr.status >= 300) return;
          var st;
          try { st = JSON.parse(xhr.responseText); } catch (e) { return; }
          var label = (typeof STATUS_LABELS !== 'undefined' && STATUS_LABELS[st.status]) || st.status;
          capSetStatus('状态: ' + label + (st.error ? (' — ' + st.error) : ''));
          if (st.status === 'done' || st.status === 'error' || st.status === 'missing') {
            clearInterval(capJobTimer);
            capJobTimer = null;
            if (capPageBtn) capPageBtn.disabled = false;
            if (capPageResult) {
              capPageResult.style.display = 'block';
              capPageResult.textContent = JSON.stringify(st.result || { error: st.error || st.status }, null, 2);
            }
            if (capPageCopy) capPageCopy.hidden = false;
            capRefreshJobs();
          }
        };
        xhr.send();
      }, 2500);
    }

    function capRefreshJobs() {
      if (document.hidden) return;
      var xhr = new XMLHttpRequest();
      xhr.open('GET', '/captcha/jobs');
      xhr.onload = function() {
        if (xhr.status < 200 || xhr.status >= 300) return;
        var data;
        try { data = JSON.parse(xhr.responseText); } catch (e) { return; }
        var tbody = document.querySelector('#cap-jobs tbody');
        if (!tbody) return;
        tbody.replaceChildren();
        var jobs = data.jobs || [];
        if (!jobs.length) {
          var emptyRow = document.createElement('tr');
          var emptyCell = document.createElement('td');
          emptyCell.colSpan = 3;
          emptyCell.style.color = 'var(--muted)';
          emptyCell.textContent = '暂无识别记录';
          emptyRow.appendChild(emptyCell);
          tbody.appendChild(emptyRow);
          return;
        }
        jobs.forEach(function(j) {
          var tr = document.createElement('tr');
          var tdTime = document.createElement('td');
          tdTime.textContent = j.created_at ? new Date(j.created_at * 1000).toLocaleTimeString() : '-';
          var tdUrl = document.createElement('td');
          tdUrl.className = 'cap-url';
          tdUrl.textContent = j.url || '';
          tdUrl.title = j.url || '';
          var tdStatus = document.createElement('td');
          var badge = document.createElement('span');
          badge.className = 'status-badge ' + (j.status === 'done' ? 'done' : j.status === 'error' ? 'error' : 'running');
          badge.textContent = (typeof STATUS_LABELS !== 'undefined' && STATUS_LABELS[j.status]) || j.status || '';
          tdStatus.appendChild(badge);
          tr.append(tdTime, tdUrl, tdStatus);
          tbody.appendChild(tr);
        });
      };
      xhr.send();
    }

    function submitCaptchaPage() {
      var url = capPageUrl ? capPageUrl.value.trim() : '';
      if (!url) {
        capSetStatus('请输入目标页面 URL');
        if (capPageUrl) capPageUrl.focus();
        return;
      }
      if (capPageBtn) capPageBtn.disabled = true;
      if (capPageResult) capPageResult.style.display = 'none';
      if (capPageCopy) capPageCopy.hidden = true;
      capSetStatus('已提交，Camoufox 启动并求解中（约 1-3 分钟，请勿关闭页面）…');
      var body = 'url=' + encodeURIComponent(url) +
        '&headless=' + (document.getElementById('cap-page-headless').checked ? '1' : '0');
      var xhr = new XMLHttpRequest();
      xhr.open('POST', '/captcha/run');
      xhr.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded');
      xhr.onload = function() {
        var data;
        try { data = JSON.parse(xhr.responseText); } catch (e) {
          if (capPageBtn) capPageBtn.disabled = false;
          capSetStatus('提交失败');
          return;
        }
        if (xhr.status >= 200 && xhr.status < 300 && data.id) {
          capPoll(data.id);
          capRefreshJobs();
        } else {
          if (capPageBtn) capPageBtn.disabled = false;
          capSetStatus('提交失败: ' + (data.error || ('HTTP ' + xhr.status)));
        }
      };
      xhr.onerror = function() {
        if (capPageBtn) capPageBtn.disabled = false;
        capSetStatus('网络错误');
      };
      xhr.send(body);
    }

    if (capPageBtn) capPageBtn.addEventListener('click', submitCaptchaPage);
    if (capPageUrl) {
      capPageUrl.addEventListener('keydown', function(e) {
        if (isImeComposing(e)) return;
        if (e.key === 'Enter' && capPageBtn && !capPageBtn.disabled) {
          e.preventDefault();
          submitCaptchaPage();
        }
      });
    }
    if (capPageCopy && capPageResult) {
      capPageCopy.addEventListener('click', function() {
        copyToClipboard(capPageResult.textContent, capPageCopy);
      });
    }
    if (capImgCopy) {
      capImgCopy.addEventListener('click', function() {
        if (capLastImgText) copyToClipboard(capLastImgText, capImgCopy);
      });
    }

    if (capImgBtn) {
      capImgBtn.addEventListener('click', function() {
        var fileInput = document.getElementById('cap-img-file');
        var out = document.getElementById('cap-img-result');
        if (!fileInput.files.length) {
          out.textContent = '请先选择图片文件';
          out.style.color = 'var(--danger-text)';
          return;
        }
        capImgBtn.disabled = true;
        if (capImgCopy) capImgCopy.hidden = true;
        capLastImgText = '';
        var reader = new FileReader();
        reader.onerror = function() {
          capImgBtn.disabled = false;
          out.textContent = '读取图片失败';
          out.style.color = 'var(--danger-text)';
        };
        reader.onload = function() {
          out.textContent = '识别中…';
          out.style.color = 'inherit';
          var body = 'image=' + encodeURIComponent(reader.result) +
            '&math=' + (document.getElementById('cap-img-math').checked ? '1' : '0');
          var xhr = new XMLHttpRequest();
          xhr.open('POST', '/captcha/image');
          xhr.setRequestHeader('Content-Type', 'application/x-www-form-urlencoded');
          xhr.onload = function() {
            capImgBtn.disabled = false;
            var data;
            try { data = JSON.parse(xhr.responseText); } catch (e) {
              out.textContent = '解析失败';
              out.style.color = 'var(--danger-text)';
              return;
            }
            if (xhr.status >= 200 && xhr.status < 300 && data.ok) {
              capLastImgText = String(data.text || '');
              out.textContent = '识别结果: ' + capLastImgText + (data.math ? '（算式答案）' : '');
              out.style.color = 'var(--ok-text)';
              if (capImgCopy && capLastImgText) capImgCopy.hidden = false;
            } else {
              out.textContent = '识别失败: ' + (data.error || ('HTTP ' + xhr.status));
              out.style.color = 'var(--danger-text)';
            }
          };
          xhr.onerror = function() {
            capImgBtn.disabled = false;
            out.textContent = '网络错误';
            out.style.color = 'var(--danger-text)';
          };
          xhr.send(body);
        };
        reader.readAsDataURL(fileInput.files[0]);
      });
    }

    capRefreshJobs();
    setInterval(capRefreshJobs, 15000);
  })();