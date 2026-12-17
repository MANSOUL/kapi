/* Kapi 前端（2026-12-08 改版）：Vue 3 + marked + DOMPurify，
   三个库都 vendored 在 /static/vendor/ 本地伺服，不走外网 CDN
   （服务器在大陆，CDN 不可靠；也不需要服务器上有 Node 构建）。
   网关登录页和 agent 直连页共用这一份代码，靠 <html data-mode>
   区分：gateway = 登录+聊天，agent = 只有聊天（靠 cookie 认身份）。
   身份全靠 cookie：登录时服务器种 HttpOnly 的 mt_token（12 小时），
   浏览器每次请求自动带上，JS 不读也不存 token。 */
(function () {
  'use strict';
  var MODE = document.documentElement.dataset.mode || 'gateway';

  // ---------- Markdown：marked 渲染 + DOMPurify 防 XSS ----------
  marked.setOptions({ gfm: true, breaks: true });

  function renderMarkdown(src) {
    var math = [];
    var code = [];

    function addMath(tex, displayMode) {
      var index = math.length;
      math.push({ tex: tex, displayMode: displayMode });
      return displayMode
        ? '<div class="kapi-math-block kapi-math-placeholder-' + index + '"></div>'
        : '<span class="kapi-math-inline kapi-math-placeholder-' + index + '"></span>';
    }

    function escapeHtml(value) {
      return String(value)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    function addCode(value, block) {
      var index = code.length;
      code.push({ value: value, block: block });
      return block
        ? '<div class="kapi-code-block kapi-code-placeholder-' + index + '"></div>'
        : '<code class="kapi-code-inline kapi-code-placeholder-' + index + '"></code>';
    }

    var text = String(src || '');

    // 代码里的美元符号不应被识别为公式。
    text = text.replace(/(?:```|~~~)[^\n]*\n[\s\S]*?(?:```|~~~)/g, function (match) {
      var newline = match.indexOf('\n');
      var opener = newline >= 0 ? match.slice(0, newline) : '';
      var language = opener.replace(/^[`~]+/, '').trim();
      var closing = newline >= 0 ? match.slice(newline + 1).replace(/(?:```|~~~)\s*$/, '') : '';
      return addCode(JSON.stringify({ language: language, value: closing }), true);
    });
    text = text.replace(/`[^`\n]*`/g, function (match) {
      return addCode(match.slice(1, -1), false);
    });

    // 先保护公式，避免 marked 将下划线、花括号和反斜杠改成 Markdown。
    text = text.replace(/\\\[([\s\S]*?)\\\]|\$\$([\s\S]*?)\$\$/g, function (match, bracket, dollars) {
      return addMath(bracket !== undefined ? bracket : dollars, true);
    });
    text = text.replace(/\\\(([\s\S]*?)\\\)|(^|[^\\$])\$((?:\\.|[^$\n])+?)\$(?!\$)/gm,
      function (match, parens, prefix, dollars) {
        if (parens !== undefined) return addMath(parens, false);
        return (prefix || '') + addMath(dollars, false);
      });

    // 裸 /files/ 相对链接 marked 不会自动链接，先补成 Markdown 链接
    // （代码块里的也会被补，属可接受的小瑕疵，链接本身无害）。
    text = text.replace(
      /(?<![\w(\[])(\/files\/[^\s<>"'，。；：、）】]+)/g, '[$1]($1)');
    var html = DOMPurify.sanitize(marked.parse(text));

    if (code.length) {
      html = html.replace(
        /<(div|code) class="kapi-code-(block|inline) kapi-code-placeholder-(\d+)"><\/\1>/g,
        function (match, tag, kind, index) {
          var item = code[Number(index)];
          if (!item) return '';
          if (!item.block) return '<code>' + escapeHtml(item.value) + '</code>';
          try {
            var fenced = JSON.parse(item.value);
            var language = /^[a-z0-9_+-]+$/i.test(fenced.language)
              ? ' class="language-' + fenced.language + '"' : '';
            return '<pre><code' + language + '>' + escapeHtml(fenced.value) + '</code></pre>';
          } catch (error) {
            return '<pre><code>' + escapeHtml(item.value) + '</code></pre>';
          }
        });
    }

    if (typeof katex !== 'undefined' && math.length) {
      html = html.replace(
        /<(span|div) class="kapi-math-(inline|block) kapi-math-placeholder-(\d+)"><\/\1>/g,
        function (match, tag, kind, index) {
          var item = math[Number(index)];
          if (!item) return '';
          try {
            return katex.renderToString(item.tex, {
              displayMode: item.displayMode,
              throwOnError: false,
              strict: false,
              trust: false,
              output: 'htmlAndMathml'
            });
          } catch (error) {
            var fallback = String(item.tex)
              .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
            return item.displayMode
              ? '<div class="kapi-math-error">' + fallback + '</div>'
              : '<span class="kapi-math-error">' + fallback + '</span>';
          }
        });
    }

    return html.replace(/<a href=/g, '<a target="_blank" rel="noopener" href=');
  }

  // ---------- 小工具 ----------
  function fmtNum(n) { return (n || 0).toLocaleString('en-US'); }
  function fmtSize(n) {
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(1) + ' MB';
  }
  function fmtTime(ts) {
    return new Date(ts * 1000).toLocaleString('zh-CN',
      { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  }
  function usageText(u) {
    if (!u) return '';
    var s = 'Token：输入 ' + fmtNum(u.input_tokens);
    if (u.cached_tokens) s += '（缓存 ' + fmtNum(u.cached_tokens) + '）';
    s += ' · 输出 ' + fmtNum(u.output_tokens);
    if (u.reasoning_tokens) s += '（思考 ' + fmtNum(u.reasoning_tokens) + '）';
    s += ' · 合计 ' + fmtNum(u.total_tokens);
    if (u.cost_usd != null) s += ' · 约 $' + Number(u.cost_usd).toFixed(4);
    if (u.tenant_usage) {
      var t = u.tenant_usage;
      s += ' ｜ 累计 ' + fmtNum(t.tokens_total) + ' tokens';
      if (t.cost_estimate != null) s += ' · 约 $' + Number(t.cost_estimate).toFixed(4);
    }
    return s;
  }
  function fileHref(node) {
    return '/files/' + node.path.split('/').map(encodeURIComponent).join('/');
  }
  function countFiles(node) {
    return (node.children || []).reduce(function (a, c) {
      return a + (c.type === 'dir' ? countFiles(c) : 1);
    }, 0);
  }
  var TEXT_EXT = /\.(txt|md|markdown|html?|css|js|ts|py|json|ya?ml|toml|ini|cfg|sh|csv|xml|svg|log|env|gitignore)$/i;
  var IMG_EXT = /\.(png|jpe?g|gif|webp|bmp|ico)$/i;
  var MD_EXT = /\.(md|markdown)$/i;

  var FOLDER_SVG = '<svg class="fp-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
  var FILE_SVG = '<svg class="fp-icon file" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2h8l4 4v16H6z"/><path d="M14 2v4h4"/></svg>';

  // ---------- 文件树节点（递归组件） ----------
  var FileNode = {
    name: 'FileNode',
    props: { node: Object, selectedPath: String },
    emits: ['select'],
    data: function () { return { open: false }; },
    computed: {
      isDir: function () { return this.node.type === 'dir'; },
      meta: function () {
        return this.isDir
          ? (this.node.children || []).length + ' 项'
          : fmtSize(this.node.size) + ' · ' + fmtTime(this.node.mtime);
      }
    },
    methods: {
      onClick: function () {
        if (this.isDir) this.open = !this.open;
        else this.$emit('select', this.node);
      }
    },
    template:
      '<div>' +
      '  <div class="fp-row" :class="{open: open, selected: !isDir && selectedPath === node.path}" @click="onClick">' +
      '    <span v-if="isDir" class="fp-caret">›</span><span v-else class="fp-caret-spacer"></span>' +
      '    <span v-html="isDir ? folderSvg : fileSvg"></span>' +
      '    <span class="fp-name">{{ node.name }}</span>' +
      '    <span v-if="node.public" class="fp-badge">公开</span>' +
      '    <span class="fp-meta">{{ meta }}</span>' +
      '  </div>' +
      '  <div v-if="isDir && open" class="fp-children">' +
      '    <file-node v-for="c in node.children" :key="c.path" :node="c"' +
      '      :selected-path="selectedPath" @select="$emit(\'select\', $event)"></file-node>' +
      '    <div v-if="!node.children || !node.children.length" class="fp-empty" style="padding:12px">空文件夹</div>' +
      '  </div>' +
      '</div>',
    created: function () { this.folderSvg = FOLDER_SVG; this.fileSvg = FILE_SVG; }
  };

  var nextId = 1;

  var app = Vue.createApp({
    components: { FileNode: FileNode },
    data: function () {
      return {
        mode: MODE,
        view: MODE === 'agent' ? 'chat' : 'login',
        username: '', password: '', loginMsg: '', loggingIn: false,
        who: '', menuOpen: false,
        messages: [], input: '', sending: false,
        filesOpen: false, filesRoot: null, filesState: 'idle',
        selected: null, preview: null, previewState: 'idle',
        permBusy: false, permMsg: ''
      };
    },
    computed: {
      filesCount: function () {
        return this.filesRoot ? countFiles(this.filesRoot) : 0;
      },
      selectedHref: function () { return this.selected ? fileHref(this.selected) : '#'; }
    },
    mounted: function () {
      document.addEventListener('click', this.onDocClick);
      if (this.mode === 'gateway') this.restore();
      else this.loadHistory();
    },
    beforeUnmount: function () {
      document.removeEventListener('click', this.onDocClick);
    },
    methods: {
      renderMarkdown: renderMarkdown,
      usageText: usageText,
      fmtSize: fmtSize,
      fmtTime: fmtTime,
      onDocClick: function (e) {
        if (this.menuOpen && !e.target.closest('.menu-wrap')) this.menuOpen = false;
      },
      scrollBottom: function () {
        this.$nextTick(function () {
          var log = this.$refs.log;
          if (log) log.scrollTop = log.scrollHeight;
        }.bind(this));
      },
      // ---------- 登录 / 会话 ----------
      restore: function () {
        // 刷新后：cookie 还在就问一句 /api/me，认得出直接进聊天。
        var self = this;
        fetch('/api/me').then(function (r) {
          if (!r.ok) return null;
          return r.json();
        }).then(function (d) {
          if (d) self.showChat(d.tenant || '');
        }).catch(function () { /* 网络问题，留在登录页 */ });
      },
      login: function () {
        var self = this;
        if (this.loggingIn) return;
        this.loggingIn = true;
        this.loginMsg = '';
        fetch('/api/login', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: this.username.trim(), password: this.password })
        }).then(function (r) {
          return r.json().then(function (d) { return { ok: r.ok, d: d }; });
        }).then(function (res) {
          self.loggingIn = false;
          if (!res.ok) {
            self.loginMsg = (res.d.error && res.d.error.message) || res.d.error || '登录失败';
            return;
          }
          self.password = '';
          self.showChat(res.d.tenant);
        }).catch(function () {
          self.loggingIn = false;
          self.loginMsg = '网络出错了，请再试一次';
        });
      },
      showChat: function (name) {
        this.view = 'chat';
        this.who = name;
        this.menuOpen = false;
        this.loadHistory();
        this.$nextTick(function () {
          if (this.$refs.q) this.$refs.q.focus();
        }.bind(this));
      },
      showLogin: function (msg) {
        this.view = 'login';
        this.messages = [];
        if (msg) this.loginMsg = msg;
      },
      logout: function () {
        // 清掉登录 cookie（HttpOnly 的 JS 读不到，但按名+路径删是删得掉的）。
        document.cookie = 'mt_token=; path=/; max-age=0; SameSite=Lax';
        this.menuOpen = false;
        this.showLogin();
      },
      // ---------- 历史 ----------
      loadHistory: function () {
        // 刷新后恢复历史：读服务端的 chat_log，不是 localStorage。
        var self = this;
        fetch('/api/history').then(function (r) {
          if (!r.ok) return null; // 401 未登录或服务异常：不挡聊天
          return r.json().catch(function () { return {}; });
        }).then(function (d) {
          if (!d) return;
          var msgs = (d.messages || []).filter(function (m) { return m.content; });
          self.messages = msgs.map(function (m) {
            return { id: nextId++, role: m.role === 'user' ? 'user' : 'ai',
                     text: m.content, thinkLines: [], reasoning: '',
                     usage: null, error: false, streaming: false,
                     approvals: [] };
          }).concat(self.messages);
          if (msgs.length) self.scrollBottom();
        }).catch(function () { /* 历史读不到也不挡聊天 */ });
      },
      // ---------- 发送 ----------
      autogrow: function () {
        var q = this.$refs.q;
        if (!q) return;
        q.style.height = 'auto';
        q.style.height = Math.min(q.scrollHeight, 180) + 'px';
        q.style.overflowY = q.scrollHeight > 180 ? 'auto' : 'hidden';
      },
      onKeydown: function (e) {
        // Enter 发送，Shift+Enter 换行；输入法组词中不误发。
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          this.send();
        }
      },
      postChat: function (path, t) {
        return fetch(path, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: t })
        });
      },
      send: function () {
        var t = this.input.trim();
        if (!t || this.sending) return;
        this.input = '';
        this.$nextTick(this.autogrow);
        this.messages.push({ id: nextId++, role: 'user', text: t });
        var msg = Vue.reactive({
          id: nextId++, role: 'ai', text: '', thinkLines: [], reasoning: '',
          usage: null, error: false, streaming: true, approvals: []
        });
        this.messages.push(msg);
        this.sending = true;
        this.scrollBottom();
        this.streamChat(t, msg);
      },
      finishMsg: function (msg) {
        msg.streaming = false;
        this.sending = false;
        // 流结束了还挂着的授权请求（超时/断开）统一标成已结束，按钮不再可点。
        (msg.approvals || []).forEach(function (a) {
          if (a.state === 'pending' && !a.busy) {
            a.state = 'expired';
            a.statusText = '请求已结束';
          }
        });
        this.scrollBottom();
      },
      fallback: function (t, msg, note) {
        var self = this;
        return this.postChat('/api/chat', t).then(function (r) {
          if (r.status === 401) { self.unauthorized(msg); return; }
          return r.json().catch(function () { return {}; }).then(function (d) {
            msg.text = d.reply || (d.error && d.error.message) || d.error || '出错了';
            if (d.usage) msg.usage = d.usage;
            msg.thinkLines.push(note);
            self.finishMsg(msg);
          });
        });
      },
      unauthorized: function (msg) {
        this.sending = false;
        if (this.mode === 'gateway') this.showLogin('登录已过期，请重新登录');
        else {
          msg.text = '未登录：请先通过网关（:8080）登录，再打开本页';
          msg.error = true;
          msg.streaming = false;
        }
      },
      streamChat: function (t, msg) {
        var self = this;
        var gotEvent = false;
        this.postChat('/api/chat/stream', t).then(function (r) {
          if (r.status === 401) { self.unauthorized(msg); return; }
          if (!r.ok || !r.body) {
            return self.fallback(t, msg, '（流式不可用，已回退到整段返回）');
          }
          var reader = r.body.getReader();
          var dec = new TextDecoder();
          var buf = '';
          function pump() {
            return reader.read().then(function (res) {
              if (res.done) {
                if (!gotEvent) {
                  return self.fallback(t, msg, '（流式无事件，已回退到整段返回）');
                }
                if (msg.streaming) self.finishMsg(msg);
                return;
              }
              buf += dec.decode(res.value, { stream: true });
              var idx;
              while ((idx = buf.indexOf('\n\n')) >= 0) {
                var raw = buf.slice(0, idx);
                buf = buf.slice(idx + 2);
                raw.split('\n').forEach(function (line) {
                  if (line.indexOf('data:') !== 0) return;
                  var ev;
                  try { ev = JSON.parse(line.slice(5).trim()); } catch (_) { return; }
                  gotEvent = true;
                  self.onEvent(ev, msg);
                });
              }
              self.scrollBottom();
              return pump();
            });
          }
          return pump();
        }).catch(function () {
          self.fallback(t, msg, '（流式失败，已回退到整段返回）')
            .catch(function () {
              msg.text = '网络出错了，请再试一次';
              msg.error = true;
              self.finishMsg(msg);
            });
        });
      },
      onEvent: function (ev, msg) {
        if (ev.type === 'status') msg.thinkLines.push(ev.text || ev.stage);
        else if (ev.type === 'reasoning') msg.reasoning += ev.text;
        else if (ev.type === 'token') msg.text += ev.text;
        else if (ev.type === 'approval_request') {
          if (!msg.approvals) msg.approvals = [];
          msg.approvals.push({
            id: ev.request_id, domains: ev.domains || [], state: 'pending',
            busy: false, decision: '', statusText: '', error: ''
          });
          msg.thinkLines.push('🔐 等待网络授权：' + (ev.domains || []).join('、'));
          this.$nextTick(this.scrollBottom);
        } else if (ev.type === 'tool_call') {
          msg.thinkLines.push('🔧 调用工具 ' + ev.name + '(' + JSON.stringify(ev.args || {}) + ')');
        } else if (ev.type === 'tool_result') {
          msg.thinkLines.push('✓ ' + (ev.name || '工具') + ' 返回：' + (ev.result || ''));
        } else if (ev.type === 'reminder_delivered') {
          msg.thinkLines.push('⏰ 到点提醒：' + ev.text);
        } else if (ev.type === 'usage') msg.usage = ev;
        else if (ev.type === 'done') {
          if (ev.reply) msg.text = ev.reply;
          if (ev.usage) msg.usage = ev.usage;
          this.finishMsg(msg);
        } else if (ev.type === 'error') {
          msg.text = ev.message || '出错了';
          msg.error = true;
          this.finishMsg(msg);
        }
      },
      // ---------- 人在回路：网络域名授权（仅本次 / 永久 / 拒绝） ----------
      answerApproval: function (a, decision) {
        if (!a || a.state !== 'pending' || a.busy) return;
        var self = this;
        a.busy = true;
        a.error = '';
        fetch('/api/network/approvals/' + encodeURIComponent(a.id), {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ decision: decision })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (d) {
            return { ok: r.ok, d: d };
          });
        }).then(function (res) {
          a.busy = false;
          if (!res.ok) {
            a.error = (res.d.error && res.d.error.message) || '授权处理失败';
            return;
          }
          a.state = 'done';
          a.decision = decision;
          a.statusText = decision === 'once' ? '已允许（仅本次）'
            : decision === 'permanent' ? '已永久允许这些域名' : '已拒绝';
        }).catch(function () {
          a.busy = false;
          a.error = '网络出错了，请再试一次';
        });
      },
      // ---------- 文件浏览器（两栏） ----------
      toggleFiles: function () {
        this.filesOpen = !this.filesOpen;
        this.menuOpen = false;
        if (this.filesOpen) this.loadFiles();
      },
      loadFiles: function () {
        var self = this;
        this.filesState = 'loading';
        fetch('/api/files').then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.json();
        }).then(function (d) {
          self.filesRoot = d.files;
          self.filesState = 'ready';
          // 默认选中第一个文件，右栏不空着（窄屏堆叠时也一样）。
          if (!self.selected) {
            var first = self.firstFile(d.files);
            if (first) self.selectFile(first);
          }
        }).catch(function () { self.filesState = 'error'; });
      },
      firstFile: function (node) {
        var kids = (node && node.children) || [];
        for (var i = 0; i < kids.length; i++) {
          if (kids[i].type !== 'dir') return kids[i];
        }
        for (var j = 0; j < kids.length; j++) {
          var f = this.firstFile(kids[j]);
          if (f) return f;
        }
        return null;
      },
      selectFile: function (node) {
        this.selected = node;
        this.preview = null;
        this.permMsg = '';
        var name = node.name;
        if (IMG_EXT.test(name)) {
          this.previewState = 'ready';
          this.preview = { kind: 'image' };
          return;
        }
        if (!TEXT_EXT.test(name) || node.size > 512 * 1024) {
          this.previewState = 'ready';
          this.preview = { kind: 'binary' };
          return;
        }
        var self = this;
        this.previewState = 'loading';
        fetch(fileHref(node)).then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          return r.text();
        }).then(function (text) {
          if (!self.selected || self.selected.path !== node.path) return; // 已切走，丢弃迟到响应（按 path 比，Vue 代理后对象恒等不成立）
          self.previewState = 'ready';
          self.preview = MD_EXT.test(name)
            ? { kind: 'markdown', html: renderMarkdown(text) }
            : { kind: 'text', text: text };
        }).catch(function () {
          if (self.selected && self.selected.path === node.path) self.previewState = 'error';
        });
      },
      // ---------- 文件权限：设为公开后可用 /pub/<租户>/<路径> 免登录访问 ----------
      togglePublic: function () {
        var node = this.selected;
        if (!node || this.permBusy) return;
        var self = this;
        this.permBusy = true;
        this.permMsg = '';
        fetch('/api/files/permission', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: node.path, public: !node.public })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (d) {
            return { ok: r.ok, d: d };
          });
        }).then(function (res) {
          self.permBusy = false;
          if (!res.ok) {
            self.permMsg = (res.d.error && res.d.error.message) || '设置失败，请稍后再试';
            return;
          }
          node.public = !!res.d.public;
          node.public_url = res.d.public_url || '';
          self.permMsg = node.public
            ? '已设为公开：未登录也能用公开链接访问'
            : '已设为私有：只有登录后能访问';
        }).catch(function () {
          self.permBusy = false;
          self.permMsg = '网络出错了，请再试一次';
        });
      },
      copyPublicLink: function (node) {
        var url = node && node.public_url;
        if (!url) return;
        var full = window.location.origin + url;
        var self = this;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(full).then(function () {
            self.permMsg = '公开链接已复制';
          }).catch(function () { self.permMsg = full; });
        } else {
          self.permMsg = full;
        }
      }
    }
  });
  app.mount('#app');
})();
