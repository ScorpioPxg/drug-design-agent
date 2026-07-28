/** MolecularForge — Application */
(function() {
'use strict';

// ===================== State =====================
const S = {
  sessionId: null,
  running: false,
  msgSequence: [],     // ordered message + tool log for history
  pendingTools: {},    // key -> {el, args, toolName}
  toolCounter: 0,      // unique key per tool call
  abortController: null,
  knowledgeData: {},   // 累积的知识图谱数据
  currentModel: localStorage.getItem('mf-model') || 'deepseek',
  evoWs: null,         // evolutionary_optimize 进度推送 WebSocket
};

// ===================== DOM =====================
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

const dom = {
  get messages()   { return $('#chat-messages'); },
  get welcome()    { return $('#welcome'); },
  get input()      { return $('#chat-input'); },
  get sendBtn()    { return $('#btn-send'); },
  get papersList() { return $('#papers-list'); },
  get papersEmpty(){ return $('#papers-empty'); },
  get knowledgeList(){ return $('#knowledge-list'); },
  get knowledgeEmpty(){ return $('#knowledge-empty'); },
  get pdbList()    { return $('#pdb-list'); },
  get pdbEmpty()   { return $('#pdb-empty'); },
  get molList()    { return $('#molecules-list'); },
  get molEmpty()   { return $('#molecules-empty'); },
  get phaseBadge() { return $('#phase-badge'); },
  get modelSelect() { return $('#model-select'); },
  get modelStatus() { return $('#model-status'); },
  get sessionDisp(){ return $('#session-display'); },
  get historyList(){ return $('#history-list'); },
  get profileList(){ return $('#profile-list'); },
};

// ===================== Init =====================
async function init() {
  await newSession();
  bindEvents();
  renderHistoryList();
  // 初始化模型选择器:回显上次选择 + 测试当前模型
  if (dom.modelSelect) {
    dom.modelSelect.value = S.currentModel;
    testModel(S.currentModel);
  }
}

async function newSession(silent) {
  // Save current session to history before creating new one
  if (S.sessionId && S.msgSequence.length > 0 && !silent) {
    saveToHistory();
  }

  try {
    const r = await fetch('/api/session', { method: 'POST' });
    const d = await r.json();
    S.sessionId = d.session_id;
    S.msgSequence = [];
    S.pendingTools = {};
    S.knowledgeData = {_papers: []};
    dom.sessionDisp.textContent = S.sessionId;

    dom.messages.innerHTML = '';
    dom.messages.appendChild(createWelcome());
    // Reset all panels
    dom.papersList.innerHTML = '';
    dom.papersEmpty.classList.remove('hidden');
    dom.knowledgeList.innerHTML = '';
    dom.knowledgeEmpty.classList.remove('hidden');
    dom.pdbList.innerHTML = '';
    dom.pdbEmpty.classList.remove('hidden');
    dom.molList.innerHTML = '';
    dom.molEmpty.classList.remove('hidden');
    switchPanelTab('papers');
    setPhase('init');
    renderHistoryList();
  } catch(e) { console.error(e); }
}

function createWelcome() {
  const div = document.createElement('div');
  div.className = 'welcome';
  div.id = 'welcome';
  div.innerHTML = `
    <div class="welcome-mark">
      <svg width="64" height="64" viewBox="0 0 64 64" fill="none">
        <circle cx="28" cy="24" r="8" stroke="currentColor" stroke-width="1.5"/>
        <circle cx="40" cy="28" r="6" stroke="currentColor" stroke-width="1.5"/>
        <circle cx="32" cy="42" r="8" stroke="currentColor" stroke-width="1.5"/>
        <path d="M33 30l-2 8M38 32l-8 5" stroke="currentColor" stroke-width="1" opacity="0.3"/>
      </svg>
    </div>
    <h1 class="welcome-heading">AI 药物分子设计研究助手</h1>
    <p class="welcome-sub">输入靶点或研究方向，我将自动搜索论文、提取知识、设计候选分子并打分排名。</p>
    <div class="welcome-chips">
      <button class="chip" data-hint="帮我设计 HIV-1 蛋白酶抑制剂">HIV-1 蛋白酶抑制剂</button>
      <button class="chip" data-hint="帮我设计 SARS-CoV-2 Mpro 抑制剂">SARS-CoV-2 Mpro</button>
      <button class="chip" data-hint="帮我设计 EGFR 激酶抑制剂">EGFR 激酶抑制剂</button>
      <button class="chip" data-hint="帮我设计 流感神经氨酸酶的新型抑制剂">流感神经氨酸酶</button>
    </div>`;
  return div;
}

function setPhase(phase) {
  const labels = { init:'就绪', searching:'搜索中', analyzing:'分析中', designing:'设计中', done:'完成' };
  const cls = { init:'', searching:'active', analyzing:'active', designing:'active', done:'done' };
  dom.phaseBadge.querySelector('span:last-child').textContent = labels[phase] || phase;
  dom.phaseBadge.className = 'phase-badge ' + (cls[phase] || '');
}

// ===================== Model Selector =====================
async function testModel(modelVal) {
  if (!dom.modelStatus) return;
  const [model, quantization] = modelVal.includes(':') ? modelVal.split(':') : [modelVal, null];
  dom.modelStatus.textContent = '测试中…';
  dom.modelStatus.className = 'model-status testing';
  dom.modelStatus.title = '';
  try {
    const r = await fetch('/api/models/test', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({model, quantization}),
    });
    const d = await r.json();
    if (d.success) {
      dom.modelStatus.textContent = '✓ ' + d.message;
      dom.modelStatus.className = 'model-status ok';
      dom.modelStatus.title = d.reply || '';
    } else {
      const err = (d.error || '测试失败');
      dom.modelStatus.textContent = '✗ ' + err.slice(0, 60);
      dom.modelStatus.className = 'model-status err';
      dom.modelStatus.title = d.traceback || d.error || '';
    }
  } catch(e) {
    dom.modelStatus.textContent = '✗ 连接失败';
    dom.modelStatus.className = 'model-status err';
    dom.modelStatus.title = e.message;
  }
}

// ===================== Events =====================
function bindEvents() {
  $('#btn-new-session').addEventListener('click', () => newSession());
  $('#btn-history').addEventListener('click', toggleHistory);
  $('#btn-close-history').addEventListener('click', closeHistory);
  $('#history-overlay').addEventListener('click', closeHistory);

  // 用户画像 drawer
  $('#btn-profile').addEventListener('click', toggleProfile);
  $('#btn-close-profile').addEventListener('click', closeProfile);
  $('#profile-overlay').addEventListener('click', closeProfile);
  $('#btn-profile-add').addEventListener('click', () => addProfileRow('', ''));
  $('#btn-profile-save').addEventListener('click', saveProfile);
  $('#btn-profile-reset').addEventListener('click', loadProfile);

  // 模型选择:切换时持久化 + 测试
  if (dom.modelSelect) {
    dom.modelSelect.addEventListener('change', (e) => {
      S.currentModel = e.target.value;
      localStorage.setItem('mf-model', S.currentModel);
      testModel(S.currentModel);
    });
  }

  dom.sendBtn.addEventListener('click', () => {
    if (S.running) stop(); else send();
  });
  dom.input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  });
  dom.input.addEventListener('input', () => {
    dom.sendBtn.disabled = !dom.input.value.trim() || S.running;
  });

  // Hint chips
  dom.messages.addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (chip && chip.dataset.hint) {
      dom.input.value = chip.dataset.hint;
      send();
    }
    // Toggle tool-inline expansion
    const header = e.target.closest('.tool-inline-header');
    if (header) {
      header.parentElement.classList.toggle('expanded');
    }
  });

  // Panel tabs
  $$('.panel-tab').forEach(tab => {
    tab.addEventListener('click', () => switchPanelTab(tab.dataset.tab));
  });

}

// ===================== History =====================
async function saveToHistory() {
  const firstUserMsg = S.msgSequence.find(m => m.type === 'user');
  const title = firstUserMsg ? firstUserMsg.content.slice(0, 60) : '空会话';
  try {
    await fetch(`/api/history/${S.sessionId}`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({title, sequence: S.msgSequence}),
    });
  } catch(e) { console.error('Save history failed:', e); }
}

async function renderHistoryList() {
  try {
    const resp = await fetch('/api/history');
    const sessions = await resp.json();

    if (!sessions.length) {
      dom.historyList.innerHTML = '<div class="empty-state"><p>暂无历史记录</p></div>';
      return;
    }

    dom.historyList.innerHTML = sessions.map(s => `
      <div class="history-item" data-id="${s.id}">
        <button class="history-item-delete" data-action="delete" data-id="${s.id}">&times;</button>
        <div class="history-item-title">${esc(s.title)}</div>
        <div class="history-item-meta">
          <span>${formatTime(s.timestamp * 1000)}</span>
          <span>${s.id}</span>
        </div>
      </div>
    `).join('');

    dom.historyList.querySelectorAll('.history-item').forEach(item => {
      item.addEventListener('click', async (e) => {
        if (e.target.dataset.action === 'delete') {
          e.stopPropagation();
          await deleteHistory(e.target.dataset.id);
          return;
        }
        await restoreHistory(item.dataset.id);
        closeHistory();
      });
    });
  } catch(e) {
    dom.historyList.innerHTML = '<div class="empty-state"><p>加载失败</p></div>';
  }
}

async function restoreHistory(id) {
  try {
    const resp = await fetch(`/api/history/${id}`);
    if (!resp.ok) return;
    const entry = await resp.json();

    S.sessionId = entry.id;
    S.msgSequence = entry.sequence;
    dom.sessionDisp.textContent = entry.id;

    // Rebuild UI
    dom.messages.innerHTML = '';
    hideWelcome();

    // Reset panels before restoring
    dom.papersList.innerHTML = '';
    dom.papersEmpty.classList.remove('hidden');
    dom.knowledgeList.innerHTML = '';
    dom.knowledgeEmpty.classList.remove('hidden');
    dom.pdbList.innerHTML = '';
    dom.pdbEmpty.classList.remove('hidden');
    dom.molList.innerHTML = '';
    dom.molEmpty.classList.remove('hidden');
    switchPanelTab('papers');
    S.pendingTools = {};

    entry.sequence.forEach(item => {
      switch (item.type) {
        case 'user':
          appendMsgEl('user', item.content);
          break;
        case 'ai':
          appendMsgEl('ai', item.content);
          break;
        case 'tool':
          const el = createToolInlineEl(item.tool, item.args, item.status, item.result);
          if (el) dom.messages.appendChild(el);
          if (item.result) {
            _routeToolResult(item.tool, item.result);
          }
          break;
      }
    });

    scrollBottom();
    setPhase('done');
  } catch(e) { console.error('Restore history failed:', e); }
}

async function deleteHistory(id) {
  try {
    await fetch(`/api/history/${id}`, { method: 'DELETE' });
    renderHistoryList();
  } catch(e) { console.error('Delete history failed:', e); }
}

function toggleHistory() {
  const drawer = $('#history-drawer');
  const overlay = $('#history-overlay');
  const isOpen = !drawer.classList.contains('hidden');
  if (isOpen) { closeHistory(); } else {
    renderHistoryList();
    drawer.classList.remove('hidden');
    overlay.classList.remove('hidden');
  }
}

function closeHistory() {
  $('#history-drawer').classList.add('hidden');
  $('#history-overlay').classList.add('hidden');
}

// ===================== 用户画像 =====================
function toggleProfile() {
  const drawer = $('#profile-drawer');
  const overlay = $('#profile-overlay');
  const isOpen = !drawer.classList.contains('hidden');
  if (isOpen) { closeProfile(); } else {
    loadProfile();
    drawer.classList.remove('hidden');
    overlay.classList.remove('hidden');
  }
}

function closeProfile() {
  $('#profile-drawer').classList.add('hidden');
  $('#profile-overlay').classList.add('hidden');
}

async function loadProfile() {
  try {
    const resp = await fetch('/api/profile');
    const data = await resp.json();
    dom.profileList.innerHTML = '';
    const profile = data.profile || {};
    const keys = Object.keys(profile);
    if (keys.length === 0) {
      addProfileRow('', '');
    } else {
      keys.forEach(k => {
        const v = profile[k];
        const vs = Array.isArray(v) ? v.join(', ') : String(v);
        addProfileRow(k, vs);
      });
    }
  } catch(e) {
    dom.profileList.innerHTML = '<div class="empty-state"><p>加载失败</p></div>';
  }
}

function addProfileRow(key, value) {
  const row = document.createElement('div');
  row.className = 'profile-row';
  row.innerHTML = `
    <input class="profile-key" placeholder="字段名(如 name)" value="${esc(key)}">
    <input class="profile-value" placeholder="值(多个用逗号分隔)" value="${esc(value)}">
    <button class="profile-row-del" title="删除">&times;</button>`;
  row.querySelector('.profile-row-del').addEventListener('click', () => row.remove());
  dom.profileList.appendChild(row);
}

function collectProfile() {
  const profile = {};
  dom.profileList.querySelectorAll('.profile-row').forEach(row => {
    const k = row.querySelector('.profile-key').value.trim();
    if (!k) return;
    let v = row.querySelector('.profile-value').value.trim();
    if (v.includes(',')) {
      v = v.split(',').map(s => s.trim()).filter(s => s);
    }
    profile[k] = v;
  });
  return profile;
}

async function saveProfile() {
  const profile = collectProfile();
  try {
    await fetch('/api/profile', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({profile}),
    });
    closeProfile();
  } catch(e) {
    console.error('Save profile failed:', e);
  }
}

function formatTime(ts) {
  const d = new Date(ts);
  const now = new Date();
  const diff = now - d;
  if (diff < 3600000) return Math.floor(diff/60000) + ' 分钟前';
  if (diff < 86400000) return Math.floor(diff/3600000) + ' 小时前';
  return d.toLocaleDateString('zh-CN');
}

// ===================== Chat Messages =====================
function appendMsgEl(role, content) {
  hideWelcome();
  const div = document.createElement('div');
  div.className = `msg msg-${role}`;
  // 用户消息原样转义显示（不做 Markdown 解析）
  // AI 消息才走 renderMD 处理 DeepSeek 的畸形输出
  const body = role === 'user'
    ? esc(content).replace(/\n/g, '<br>')
    : renderMD(content);
  div.innerHTML = `
    <div class="msg-label">${role === 'user' ? 'YOU' : 'AI'}</div>
    <div class="msg-bubble"><div class="msg-content">${body}</div></div>`;
  dom.messages.appendChild(div);
  scrollBottom();
  return div;
}

function createStreamingMsgEl(showSpinner) {
  hideWelcome();
  const div = document.createElement('div');
  div.className = 'msg msg-ai';
  const spinnerHTML = showSpinner ? '<span class="loading-spinner"></span>' : '';
  div.innerHTML = `
    <div class="msg-label">AI</div>
    <div class="msg-bubble"><div class="msg-content">${spinnerHTML}</div></div>`;
  dom.messages.appendChild(div);
  scrollBottom();
  return { el: div.querySelector('.msg-content'), text: '', hasContent: false };
}

function hideWelcome() {
  const w = $('#welcome');
  if (w) w.classList.add('hidden');
}

function scrollBottom() {
  const el = dom.messages;
  // Only auto-scroll if user is near the bottom (within 120px)
  const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
  if (distFromBottom < 120) {
    requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
  }
}

function esc(s) {
  if (!s) return '';
  const d = document.createElement('div');
  d.textContent = String(s);
  return d.innerHTML;
}

// ===================== Markdown Renderer v3 (marked.js) =====================
// 用 marked.js 解析 + 自写预清洗处理 DeepSeek 畸形输出
// 处理：空标题 / 标题挤压 / 多行表格单元 / 代码块断裂 / 标题层级错乱 / 列表连写

function _ensureMarked() {
  if (typeof marked === 'undefined') {
    console.warn('[renderMD] marked.js 还未加载，回退到纯文本');
    return false;
  }
  if (typeof marked.__configured === 'undefined') {
    marked.setOptions({
      gfm: true,           // 启用 GitHub 风格（表格、删除线、任务列表等）
      breaks: true,        // 单换行变 <br>
      pedantic: false,     // 不严格
      headerIds: false,    // 不生成 id（避免重复）
      mangle: false,       // 不转义 email
    });
    marked.__configured = true;
  }
  return true;
}

function renderMD(text) {
  if (!text) return '';
  let s = String(text).replace(/\r\n/g, '\n').replace(/\r/g, '\n');

  // 预清洗
  s = _mdPreprocess(s);

  if (!_ensureMarked()) {
    // marked.js 未加载，回退到 esc + 换行转 <br>
    return esc(s).replace(/\n/g, '<br>');
  }
  try {
    return marked.parse(s);
  } catch (e) {
    console.error('[renderMD] marked 解析失败:', e);
    return esc(s).replace(/\n/g, '<br>');
  }
}

// ---------- 预清洗：把畸形 Markdown 规范化 ----------
function _mdPreprocess(s) {
  // 1. 合并 "#\n# 标题" 双标题行：保留第二个（更具体的）
  s = s.replace(/^#{1,6}\s*$\n(#{1,6}\s+[^\n]+)/gm, '$1');

  // 2. 移除完全空的标题行（# / ## / ### 后只跟空白）
  s = s.replace(/^#{1,6}\s*$/gm, '');

  // 3. 规范化 "##" "###" 标题前缀与文本之间加空格
  s = s.replace(/^(#{1,6})([^\s#])/gm, '$1 $2');
  // 3.0.5 处理"## 后面跟 \s 后又是 #"的复合情况
  //     例："## 标题\n### 子标题" → "## 标题\n### 子标题" (正常)
  //     例："## 标题### 子标题" → "## 标题\n### 子标题" (切分)
  //     例："### 标题" 已经规范化
  //     重新做一次规则 3 因为前面的 3.5/3.6 可能改变了行首
  s = s.replace(/^(#{1,6})([^\s#])/gm, '$1 $2');

  // 3.5 处理行中间的标题：DeepSeek 有时输出 "内容###标题" 或 "## 标题###子标题"
  //     在 # 前加换行（不在行首）
  s = s.replace(/([^\n])(\s+)(#{1,6}\s+[^\n]+)/g, (m, prev, sp, h) => {
    return prev + '\n' + h;
  });
  // 3.6 处理"### 紧跟前一个非空白字符"的情况（无空格分隔）
  //     例："内容###子标题" → "内容\n###子标题"
  //     至少 2 个 # 才像 H2+ 标题（避免误切单 #）
  //     只切"前一个字符是 \S 且 # 后面也是 \S"的情况（行首 H3 不切）
  s = s.replace(/(\S)(#{2,5}\S)/g, '$1\n$2');
  // 3.6.5 3.6 切完后再做一次行首规范化（把 "### 紧跟字符" 变成 "### 字符"）
  s = s.replace(/^(#{1,6})([^\s#])/gm, '$1 $2');

  // 4. 修复"# 标题---"或"## 标题---"：标题后紧跟水平线 → 在 --- 前加换行
  //     只切行尾的 ---（独立水平线）
  s = s.replace(/^(#{1,6}\s+[^\n]*?)-{3,}\s*$/gm, (m) => {
    return m.replace(/-{3,}\s*$/, '\n---');
  });

  // 4.6 修复"## 标题```"或"### 标题```"：标题后紧跟代码块标记 → 在 ``` 前加换行
  s = s.replace(/^(#{1,6}\s+[^\n]*?)(```[^\n]*)$/gm, '$1\n$2');

  // 4.7 修复行内 ``` 包裹的代码：当 ``` 在段落中（非独立行），
  //     把它提到独立行（marked 只能识别独立行的 ``` 标记）
  //     只处理"段落中第一个 ```"和"对应的结束 ```"
  s = s.replace(/([^\n])```/g, '$1\n```');
  s = s.replace(/```([^\n])/g, '```\n$1');

  // 5. 修复"##标题|列1|列2"：标题后紧跟表格 → 在 | 前加换行
  s = s.replace(/^(#{1,6}\s+[^\n|]+)(\|[^\n]+\|)/gm, '$1\n$2');

  // 6. 修复被截断的表格分隔行 "|:\n---\n-:|" → 拼成一行
  //    模式 A：三行形式
  s = s.replace(/(\|[\s\S]*?)\s*\n\s*([-:]+)\s*\n([-:|]+)/g, (m, a, b, c) => a + b + c);
  //    模式 B：两行形式 "|-\n---|" 之类
  s = s.replace(/(\|[-:]+)\s*\n\s*([-:]+)\|/g, '$1$2|');

  // 7. 修复多行表格单元：DeepSeek 偶尔会切分单元格
  //    形式 A：`| ...值A |\n- | - | - |` → 直接删除伪分隔行
  s = s.replace(/^\|(?:[ \t]*-[ \t]*\|)+\s*$/gm, '');
  //    形式 B：`| 替拉那韦 |0.04 |\n- | - | - |非肽类...|` → 伪分隔+后续值在同一行
  //             把"前 N 列 - | 最后一列 真值"形式合并到上一行末尾
  s = s.replace(/(\|[^\n]*\|)\n((?:[ \t]*-[ \t]*\|)+[^\n|]+(?:\|[^\n]*)?)$/gm, (m, prev, cont) => {
    const cells = cont.split('|').map(c => c.trim()).filter(c => c !== '');
    const realValues = cells.filter(c => c !== '-');
    if (realValues.length === 0) return m;
    return prev + ' ' + realValues.join(' ');
  });

  // 8. 合并挤一行的有序列表 "1. **xxx** 2. **yyy**"
  s = s.replace(/(\d+\.\s+\*\*[^*]+\*\*[^\n]+?)(?=\s*\d+\.\s+\*\*)/g, '$1\n');
  // 8.5 合并挤一行的有序列表（无粗体） "1. xxx 2. yyy"
  s = s.replace(/(\d+\.\s+[^\n]+?)(?=\s*\d+\.\s+)/g, (m) => {
    // 避免误切（如 "1. 排名第一" 中 "1." 紧跟空格）
    // 用更严格的检测：要求后面是 "数字. "
    return m;
  });
  // 用更简单的方式：检测"X. "后接"<数字>. "的模式
  s = s.replace(/(\S|^)(\d+\.\s+[^.\n]+?)(\s+\d+\.\s+)/g, '$1$2\n$3');

  // 9. 合并 "> xxx\n>\n> yyy" 这种被空引用打断的 blockquote
  s = s.replace(/(^>[^\n]*)\n>(\s*)\n(>[^\n]*)/gm, '$1\n$3');

  // 10. 把独立的 ">" 空行去掉
  s = s.replace(/^>\s*$/gm, '');

  // 10.5 切分无序列表挤一行 "- **A**：xxx- **B**：yyy" → 多行
  s = s.replace(/(- [^\n]+?)(?=-\s+\*\*)/g, '$1\n');

  // 11. 规范化水平线 "---" / "***" / "___"
  s = s.replace(/^[\s]*(?:---|\*\*\*|___)[\s]*$/gm, '\n---\n');

  // 12. 标题后紧跟正文（无空行）时加换行（非贪婪 + 强制换行边界）
  s = s.replace(/^(#{1,6}\s+[^\n]+?)(\n)([^\n|\->])/gm, '$1$2\n$3');

  // 13. 清理连续空行
  s = s.replace(/\n{3,}/g, '\n\n');

  // 14. 单元格内被 marked 误判的粗体：marked 在含中文括号或中文前后时不识别 **...**
  //     对含 | 的行（疑似表格行）和 H1-H6 标题行预处理，避免破坏普通文本
  s = s.replace(/^(.*\|.*|#{1,6}\s+.*)$/gm, (line) => {
    return line.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
  });

  return s;
}

// ===================== Inline Tool Cards =====================
function createToolInlineEl(toolName, args, status, result) {
  const wrapper = document.createElement('div');
  wrapper.className = 'msg msg-tool';

  const div = document.createElement('div');
  div.className = `tool-inline ${status || 'running'}`;

  const statusLabel = { running: 'RUNNING', done: 'DONE', error: 'ERROR' };
  const briefArgs = _briefArgs(toolName, args);

  div.innerHTML = `
    <div class="tool-inline-header">
      <span class="tool-inline-spinner"></span>
      <span class="tool-inline-icon">${status === 'done' ? 'OK' : '>>'}</span>
      <span class="tool-inline-name">${esc(toolName)}</span>
      <span class="tool-inline-status ${status || 'running'}">${statusLabel[status || 'running']}</span>
    </div>
    <div class="tool-inline-args">${esc(briefArgs)}</div>
    <div class="tool-inline-result">${result ? esc(result) : ''}</div>`;

  wrapper.innerHTML = '<div class="msg-label">TOOLS</div>';
  wrapper.appendChild(div);
  return wrapper;
}

function _briefArgs(toolName, args) {
  // Return a short human-readable summary instead of raw JSON
  if (!args || !Object.keys(args).length) return '';
  const a = args;
  switch (toolName) {
    case 'search_papers':
      return a.query ? `搜索: "${a.query}"` : '';
    case 'screen_and_analyze':
      return a.target_description ? `分析目标: "${a.target_description.slice(0, 80)}"` : '';
    case 'generate_and_score':
      return a.target ? `靶点: ${a.target}${a.smiles_list ? ' | SMILES已提供' : ''}` : '';
    case 'search_pdb':
      return a.target_name ? `搜索PDB: ${a.target_name}` : '';
    case 'query_knowledge':
      return `查询知识库: ${a.query_type} / ${a.target}`;
    default:
      return '';
  }
}

function addToolInline(toolName, args) {
  hideWelcome();
  const key = toolName + '_' + (++S.toolCounter);
  const wrapper = createToolInlineEl(toolName, args, 'running', '');
  dom.messages.appendChild(wrapper);
  scrollBottom();

  const inner = wrapper.querySelector('.tool-inline');
  S.pendingTools[key] = { el: inner, wrapper, args, toolName };
  S.msgSequence.push({ type: 'tool', key, tool: toolName, args, status: 'running', result: '' });
}

function updateToolInline(toolName, status, result) {
  // Find the oldest pending entry for this tool that's still running
  const keys = Object.keys(S.pendingTools);
  let targetKey = null;
  for (const k of keys) {
    if (S.pendingTools[k].toolName === toolName) {
      const el = S.pendingTools[k].el;
      if (el.classList.contains('running')) {
        targetKey = k;
        break;
      }
    }
  }

  if (!targetKey) return;
  const pending = S.pendingTools[targetKey];
  const el = pending.el;

  el.classList.remove('running');
  el.classList.add(status === 'error' ? 'error' : 'done');

  const statusEl = el.querySelector('.tool-inline-status');
  statusEl.classList.remove('running');
  statusEl.classList.add(status === 'error' ? 'error' : 'done');
  statusEl.textContent = status === 'error' ? 'ERROR' : 'DONE';

  const iconEl = el.querySelector('.tool-inline-icon');
  if (iconEl) iconEl.textContent = status === 'error' ? '!!' : 'OK';

  if (result) {
    const resultEl = el.querySelector('.tool-inline-result');
    if (resultEl) resultEl.textContent = result;
  }

  // Update history
  const seqEntry = S.msgSequence.find(m => m.type === 'tool' && m.key === targetKey);
  if (seqEntry) {
    seqEntry.status = status === 'error' ? 'error' : 'done';
    seqEntry.result = result || '';
  }

  scrollBottom();
}

// ===================== Evolution Progress (WebSocket) =====================
function ensureEvoWs() {
  if (!S.sessionId) return;
  if (S.evoWs && S.evoWs.readyState === 1 && S.evoWs._sid === S.sessionId) return;
  if (S.evoWs) { try { S.evoWs.close(); } catch(e){} }
  try {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws/tools/${S.sessionId}`);
    ws._sid = S.sessionId;
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'evolution_gen') renderEvoGen(msg.data || {});
      } catch(e) {}
    };
    ws.onclose = () => { if (S.evoWs === ws) S.evoWs = null; };
    S.evoWs = ws;
  } catch(e) { /* WebSocket 不可用不影响主流程 */ }
}

function renderEvoGen(d) {
  // 找当前 running 的 evolutionary_optimize 工具 inline,把每代进展 append 到它的 wrapper
  let target = null;
  for (const k in S.pendingTools) {
    const p = S.pendingTools[k];
    if (p.toolName === 'evolutionary_optimize' && p.el && p.el.classList.contains('running')) {
      target = p; break;
    }
  }
  if (!target) return;
  let box = target.wrapper.querySelector('.evo-progress');
  if (!box) {
    box = document.createElement('div');
    box.className = 'evo-progress';
    target.wrapper.appendChild(box);
  }
  const row = document.createElement('div');
  row.className = 'evo-gen-row';
  row.innerHTML =
    `<span class="evo-gen">Gen ${esc(d.gen || '-')}</span>` +
    `<span class="evo-score">⭐ ${(d.best_score||0).toFixed(4)}</span>` +
    `<span class="evo-layers">L1 ${(d.l1||0).toFixed(2)} · L2 ${(d.l2||0).toFixed(2)} · L3 ${(d.l3||0).toFixed(2)} · L4 ${(d.l4||0).toFixed(2)}</span>` +
    `<span class="evo-gate">${esc(d.gate || '')}</span>` +
    `<span class="evo-smiles" title="${esc(d.best_smiles||'')}">${esc((d.best_smiles||'').slice(0,40))}${(d.best_smiles||'').length>40?'…':''}</span>` +
    `<div class="evo-exp">${esc((d.experience||'').slice(0,120))}</div>`;
  box.appendChild(row);
  box.querySelectorAll('.evo-gen-row').forEach(r => r.classList.remove('best'));
  row.classList.add('best');
  scrollBottom();
}

// ===================== SSE Chat Flow =====================
async function send() {
  const msg = dom.input.value.trim();
  if (!msg || S.running) return;
  dom.input.value = '';
  S.running = true;
  dom.sendBtn.classList.add('running');
  dom.sendBtn.disabled = false;
  dom.input.style.height = 'auto';

  appendMsgEl('user', msg);
  S.msgSequence.push({ type: 'user', content: msg });
  console.log('[YOU] 输入:', msg);

  // Track AI text segments for history (interleaved with tools)
  const aiSegments = [];
  let curStream = createStreamingMsgEl(true);  // Only first one shows spinner
  S.abortController = new AbortController();

  try {
    ensureEvoWs();
    const resp = await fetch(`/api/chat/${S.sessionId}`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: msg, model: S.currentModel}),
      signal: S.abortController.signal,
    });

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '', evType = 'message';

    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += decoder.decode(value, {stream: true});
      const lines = buf.split('\n');
      buf = lines.pop() || '';

      for (const line of lines) {
        if (line.startsWith('event: ')) { evType = line.slice(7).trim(); continue; }
        if (!line.startsWith('data: ')) continue;

        try {
          const data = JSON.parse(line.slice(6));
          switch (evType) {
            case 'message':
              if (data.type === 'text') {
                if (!curStream.hasContent) {
                  curStream.hasContent = true;
                }
                curStream.text += data.content;
                curStream.el.innerHTML = renderMD(curStream.text);
                scrollBottom();
              }
              break;
            case 'tool_start':
              // If current AI msg has content, save it; if empty, remove it
              if (curStream.text) {
                aiSegments.push(curStream.text);
                S.msgSequence.push({ type: 'ai', content: curStream.text });
              } else {
                curStream.el.parentElement.parentElement.remove();
              }
              addToolInline(data.tool, data.args);
              curStream = createStreamingMsgEl(true);
              if (data.tool === 'search_papers') setPhase('searching');
              else if (data.tool === 'screen_and_analyze') setPhase('analyzing');
              else if (data.tool === 'generate_and_score') setPhase('designing');
              break;
            case 'tool_end':
              updateToolInline(data.tool, data.status || 'done', data.result_summary || '');
              // Route tool results to right panel tabs
              if (data.result_summary) {
                _routeToolResult(data.tool, data.result_summary);
              }
              break;
            case 'evolution_gen':
              renderEvoGen(data);
              break;
            case 'error':
              curStream.el.innerHTML += `<p style="color:var(--red)">${esc(data.error)}</p>`;
              break;
          }
        } catch(e) { /* skip */ }
      }
    }

    // Save final segment
    if (curStream.text) {
      S.msgSequence.push({ type: 'ai', content: curStream.text });
    }

  } catch(e) {
    if (e.name === 'AbortError') {
      if (curStream) curStream.el.innerHTML += '<br><br>_已终止。_';
    } else {
      if (curStream) curStream.el.textContent = '连接失败: ' + e.message;
    }
  } finally {
    S.running = false;
    S.abortController = null;
    dom.sendBtn.classList.remove('running');
    dom.sendBtn.disabled = false;
    dom.input.focus();
    setPhase('done');
    saveToHistory();
    renderHistoryList();
  }
}

async function stop() {
  if (S.abortController) {
    S.abortController.abort();
    // 通知后端终止 Agent 工作流
    try {
      await fetch(`/api/chat/${S.sessionId}/stop`, { method: 'POST' });
    } catch(e) { /* ignore */ }
    S.running = false;
    dom.sendBtn.classList.remove('running');
    dom.sendBtn.disabled = false;
    setPhase('done');
  }
}

// ===================== Panel Tabs =====================
function switchPanelTab(tabName) {
  $$('.panel-tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tabName));
  $$('.panel-tab-content').forEach(c => c.classList.toggle('active', c.id === 'tab-' + tabName));
}

function _routeToolResult(toolName, resultSummary) {
  let r;
  try {
    r = JSON.parse(resultSummary);
  } catch(e) {
    // Try to extract JSON from ToolMessage str() representation
    const m = resultSummary.match(/content=['"](.+?)['"]\s*(?:additional_kwargs|response_metadata|tool_call_id|$)/);
    if (m) {
      try { r = JSON.parse(m[1]); } catch(e2) {}
    }
    if (!r) {
      console.error('Failed to parse tool result:', toolName, resultSummary.slice(0, 200));
      return;
    }
  }

  switch (toolName) {
    case 'search_papers': {
      const papers = r.papers || [];
      if (papers.length) {
        mergePapers(papers);
        renderPapers(S.knowledgeData._papers || []);
        switchPanelTab('papers');
      }
      break;
    }
    case 'screen_and_analyze': {
      mergeKnowledgeData(r);
      renderKnowledge(S.knowledgeData);
      switchPanelTab('knowledge');
      break;
    }
    case 'search_pdb': {
      const entries = r.pdb_entries || [];
      if (entries.length) {
        renderPDB(entries);
        switchPanelTab('pdb');
      }
      break;
    }
    case 'query_knowledge': {
      mergeKnowledgeData(r);
      renderKnowledge(S.knowledgeData);
      switchPanelTab('knowledge');
      break;
    }
    case 'evolution_step': {
      // 累积所有代的分子（gen1 清空，后续追加去重）
      const evoMols = r.molecules || (r.gen_best ? [r.gen_best] : []);
      if (evoMols.length) {
        if (r.generation === 1 || !S.evoAllMols) S.evoAllMols = [];
        const existing = new Set(S.evoAllMols.map(m => m.smiles));
        evoMols.forEach(m => { if (m.smiles && !existing.has(m.smiles)) S.evoAllMols.push(m); });
        S.evoAllMols.sort((a, b) => (b.final_score || 0) - (a.final_score || 0));
        renderMolecules(S.evoAllMols);
        switchPanelTab('molecules');
      }
      break;
    }
    case 'generate_and_score':
    case 'score_molecules_advanced': {
      const mols = r.top_molecules || r.molecules || [];
      if (mols.length) {
        renderMolecules(mols);
        switchPanelTab('molecules');
      } else if (r.message) {
        dom.molEmpty.classList.remove('hidden');
        dom.molEmpty.querySelector('p').textContent = r.message;
        dom.molList.innerHTML = '';
      } else if (r.error) {
        dom.molEmpty.classList.remove('hidden');
        dom.molEmpty.querySelector('p').textContent = r.error;
        dom.molList.innerHTML = '';
      }
      break;
    }
    case 'export_graph_data':
    case 'query_knowledge_graph': {
      if (r.nodes && r.edges) {
        renderGraph(r);
        switchPanelTab('knowledge');
      } else {
        mergeKnowledgeData(r);
        renderKnowledge(S.knowledgeData);
        switchPanelTab('knowledge');
      }
      break;
    }
  }
}

// ===================== Knowledge Data Merge =====================
function mergeKnowledgeData(newData) {
  // 累积合并知识数据，不会覆盖之前的内容
  const d = S.knowledgeData;

  // 合并论文列表（去重）
  if (newData.papers && newData.papers.length) {
    const existing = new Set((d.papers || []).map(p => p.id));
    const merged = [...(d.papers || [])];
    newData.papers.forEach(p => {
      if (!existing.has(p.id)) merged.push(p);
    });
    d.papers = merged;
  }

  // 合并化合物列表（去重）
  if (newData.compounds && newData.compounds.length) {
    const existing = new Set((d.compounds || []).map(c => c.name || c.smiles));
    const merged = [...(d.compounds || [])];
    newData.compounds.forEach(c => {
      const key = c.name || c.smiles;
      if (!existing.has(key)) merged.push(c);
    });
    d.compounds = merged;
  }

  // 合并SAR规则
  if (newData.sar_rules && newData.sar_rules.length) {
    d.sar_rules = [...(d.sar_rules || []), ...newData.sar_rules];
  }

  // 合并方法
  if (newData.methods && newData.methods.length) {
    const existing = new Set((d.methods || []).map(m => m.name));
    const merged = [...(d.methods || [])];
    newData.methods.forEach(m => {
      if (!existing.has(m.name)) merged.push(m);
    });
    d.methods = merged;
  }

  // 合并疾病
  if (newData.diseases && newData.diseases.length) {
    const existing = new Set((d.diseases || []).map(ds => ds.name));
    const merged = [...(d.diseases || [])];
    newData.diseases.forEach(ds => {
      if (!existing.has(ds.name)) merged.push(ds);
    });
    d.diseases = merged;
  }

  // 合并时间线
  if (newData.timeline && newData.timeline.length) {
    d.timeline = newData.timeline;
  }

  // 合并分析统计（取最新的）
  if (newData.tier1_total !== undefined) {
    d.tier1_total = newData.tier1_total;
    d.tier1_high_relevance = newData.tier1_high_relevance;
    d.tier2_analyzed = newData.tier2_analyzed;
    d.compounds_found = newData.compounds_found;
    d.sar_rules_found = newData.sar_rules_found;
  }

  // 合并靶点信息
  if (newData.target_info && Object.keys(newData.target_info).length) {
    d.target_info = newData.target_info;
  }

  // 合并图谱统计
  if (newData.overall) {
    d.overall = newData.overall;
  }
  if (newData.target) {
    d.target = newData.target;
  }

  S.knowledgeData = d;
}

// ===================== Panel: Papers =====================
function mergePapers(newPapers) {
  if (!S.knowledgeData._papers) S.knowledgeData._papers = [];
  const existing = new Set(S.knowledgeData._papers.map(p => p.id || p.source_id || ''));
  newPapers.forEach(p => {
    const key = p.id || p.source_id || '';
    if (key && !existing.has(key)) {
      S.knowledgeData._papers.push(p);
      existing.add(key);
    }
  });
}

function renderPapers(papers) {
  dom.papersEmpty.classList.add('hidden');
  dom.papersList.innerHTML = papers.map(p => `
    <div class="paper-item">
      <div class="paper-title">${esc(p.title || '无标题')}</div>
      <div class="paper-meta">
        <span class="paper-source">${esc(p.source || '')}</span>
        ${esc(p.year || '')} &middot; ${esc((p.authors || '').slice(0, 60))}
      </div>
    </div>
  `).join('');
}

// ===================== Panel: Knowledge =====================
function renderKnowledge(data) {
  // 从累积数据 S.knowledgeData 渲染，每次都全量重绘（accumulated in mergeKnowledgeData）
  const listEl = document.getElementById('knowledge-list');
  const emptyEl = document.getElementById('knowledge-empty');
  if (!listEl) return;
  if (emptyEl) emptyEl.classList.add('hidden');
  let html = '';  // 每次重绘，不复用已有的 DOM 内容

  // Error message
  if (data.error) {
    html += `<div class="kb-section">
      <div class="kb-item" style="color:var(--red)">
        <div class="kb-item-name">错误: ${esc(data.error)}</div>
      </div>
    </div>`;
  }

  // Message (info or warning)
  if (data.message) {
    html += `<div class="kb-section">
      <div class="kb-item">
        <div class="kb-item-name">${esc(data.message)}</div>
      </div>
    </div>`;
  }

  // Summary stats
  if (data.tier1_total !== undefined) {
    html += `<div class="kb-section">
      <div class="kb-section-title">分析统计</div>
      <div class="kb-item">
        <div class="kb-item-name">筛选论文: ${data.tier1_total} 篇</div>
        <div class="kb-item-detail">高相关: ${data.tier1_high_relevance || 0} &middot; 深度分析: ${data.tier2_analyzed || 0}</div>
      </div>
      <div class="kb-item">
        <div class="kb-item-name">提取化合物: ${data.compounds_found || 0} &middot; SAR规则: ${data.sar_rules_found || 0}</div>
      </div>
    </div>`;
  }

  // Papers list
  const papers = data.papers || [];
  if (papers.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">论文 (${papers.length})</div>`;
    papers.forEach(p => {
      const title = p.title || `Paper (${p.year || '?'})`;
      const meta = [p.year, p.doi].filter(Boolean).join(' · ');
      html += `<div class="kb-item">
        <div class="kb-item-name">${esc(title)}</div>
        <div class="kb-item-detail">${esc(meta)} &middot; 相关度: ${p.relevance_score || '?'}</div>
      </div>`;
    });
    html += '</div>';
  }

  // Timeline data (from query_knowledge)
  const timeline = data.timeline || [];
  if (timeline.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">研究时间线</div>`;
    timeline.forEach(t => {
      html += `<div class="kb-item">
        <div class="kb-item-name">${t.year} 年</div>
        <div class="kb-item-detail">论文: ${t.papers} &middot; 化合物: ${t.compounds}</div>
      </div>`;
    });
    html += '</div>';
  }

  // Methods
  const methods = data.methods || [];
  if (methods.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">研究方法 (${methods.length})</div>`;
    methods.forEach(m => {
      html += `<div class="kb-item">
        <div class="kb-item-name">${esc(m.name)}</div>
        <div class="kb-item-detail">${esc(m.category || '')} &middot; 论文数: ${m.paper_count || 1}</div>
      </div>`;
    });
    html += '</div>';
  }

  // Diseases
  const diseases = data.diseases || [];
  if (diseases.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">相关疾病 (${diseases.length})</div>`;
    diseases.forEach(d => {
      html += `<div class="kb-item">
        <div class="kb-item-name">${esc(d.name)}</div>
        <div class="kb-item-detail">${esc(d.disease_type || '')}</div>
      </div>`;
    });
    html += '</div>';
  }

  // Compounds
  const comps = data.top_compounds || data.compounds || [];
  if (comps.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">活性化合物 (${comps.length})</div>`;
    comps.forEach(c => {
      const name = c.name || c.compound_name || c.smiles || '?';
      const activity = c.activity_value || c.ic50 || c.ki || '';
      const type = c.activity_type || '';
      html += `<div class="kb-item">
        <div class="kb-item-name">${esc(name)}</div>
        <div class="kb-item-detail">${esc(type)} ${esc(String(activity))} &middot; ${esc((c.smiles || '').slice(0, 40))}</div>
      </div>`;
    });
    html += '</div>';
  }

  // SAR Rules
  const sars = data.sar_rules || data.sar || [];
  if (sars.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">SAR 规则 (${sars.length})</div>`;
    sars.forEach(s => {
      const desc = typeof s === 'string' ? s : (s.description || s.rule || JSON.stringify(s));
      html += `<div class="kb-item">
        <div class="kb-item-name">${esc(desc.slice(0, 120))}</div>
      </div>`;
    });
    html += '</div>';
  }

  // Target info
  if (data.target_info && Object.keys(data.target_info).length) {
    const t = data.target_info;
    html += `<div class="kb-section">
      <div class="kb-section-title">靶点信息</div>
      <div class="kb-item">
        <div class="kb-item-name">${esc(t.name || t.target_name || '?')}</div>
        <div class="kb-item-detail">${esc(t.function || t.mechanism || '')}</div>
      </div>
    </div>`;
  }

  // Timeline data
  if (data.years && data.years.length) {
    html += `<div class="kb-section">
      <div class="kb-section-title">研究时间线 (${esc(data.target || '')})</div>`;
    data.years.forEach(y => {
      html += `<div class="kb-item">
        <div class="kb-item-name">${y.year} 年</div>
        <div class="kb-item-detail">论文: ${y.papers} &middot; 化合物: ${y.compounds} &middot; 最佳${y.best_activity_type || '活性'}: ${y.best_activity || 'N/A'} ${y.best_activity_unit || ''}</div>
      </div>`;
    });
    html += '</div>';
  }

  // Overall stats (from summary query)
  if (data.overall) {
    html += `<div class="kb-section">
      <div class="kb-section-title">图谱统计</div>`;
    const o = data.overall;
    html += `<div class="kb-item">
      <div class="kb-item-name">论文: ${o.papers || 0} &middot; 化合物: ${o.compounds || 0} &middot; 靶点: ${o.targets || 0}</div>
      <div class="kb-item-detail">骨架: ${o.scaffolds || 0} &middot; 活性数据: ${o.activities || 0} &middot; 作者: ${o.authors || 0}</div>
    </div>`;
    if (data.target && data.target.papers !== undefined) {
      html += `<div class="kb-item">
        <div class="kb-item-name">当前靶点相关: 论文 ${data.target.papers} &middot; 化合物 ${data.target.compounds}</div>
      </div>`;
    }
    html += '</div>';
  }

  // Fallback: if nothing rendered, show empty state
  if (!html) {
    if (emptyEl) emptyEl.classList.remove('hidden');
    return;
  }
  listEl.innerHTML = html;
}

// ===================== Panel: Knowledge Graph =====================
let _cy = null; // Cytoscape instance

function renderGraph(data) {
  dom.knowledgeEmpty.classList.add('hidden');
  const container = document.getElementById('graph-container');
  const legend = document.getElementById('graph-legend');
  const listEl = document.getElementById('knowledge-list');

  if (!data.nodes || !data.nodes.length) {
    container.style.display = 'none';
    legend.style.display = 'none';
    return;
  }

  // 追加图谱概览到知识列表（不覆盖已有内容）
  const stats = data.stats || {};
  const existing = listEl.innerHTML || '';
  const statsHTML = `<div class="kb-section">
    <div class="kb-section-title">图谱概览</div>
    <div class="kb-item">
      <div class="kb-item-name">节点: ${stats.total_nodes || data.nodes.length} &middot; 边: ${stats.total_edges || data.edges.length}</div>
    </div>
  </div>`;
  // 只在还没有图谱概览时追加
  if (!existing.includes('图谱概览')) {
    listEl.innerHTML = existing + statsHTML;
  }

  // Show container and legend
  container.style.display = 'block';
  legend.style.display = 'block';

  // Destroy old instance
  if (_cy) { _cy.destroy(); _cy = null; }

  // Node type → style mapping
  const nodeStyles = {
    paper:     { shape: 'rectangle', bg: '#3498DB', fontSize: 9 },
    compound:  { shape: 'ellipse',   bg: '#2ECC71', fontSize: 9 },
    target:    { shape: 'diamond',   bg: '#E74C3C', fontSize: 10 },
    scaffold:  { shape: 'hexagon',   bg: '#9B59B6', fontSize: 9 },
    author:    { shape: 'round-rectangle', bg: '#95A5A6', fontSize: 8 },
  };

  // Edge type → style mapping
  const edgeStyles = {
    activity:       { color: '#2ECC71', width: 2, style: 'solid' },
    scaffold:       { color: '#9B59B6', width: 1.5, style: 'solid' },
    paper_target:   { color: '#3498DB', width: 1.5, style: 'solid' },
    paper_compound: { color: '#3498DB', width: 1, style: 'dashed' },
  };

  _cy = cytoscape({
    container: container,
    elements: {
      nodes: data.nodes.map(n => {
        const s = nodeStyles[n.data.type] || nodeStyles.paper;
        return {
          data: { ...n.data, label: n.data.label || n.data.id },
          classes: n.data.type,
        };
      }),
      edges: data.edges.map(e => {
        const s = edgeStyles[e.data.type] || {};
        return {
          data: {
            ...e.data,
            lineColor: s.color || '#ABB2B9',
            lineWidth: s.width || 1,
          },
          classes: e.data.type,
        };
      }),
    },
    style: [
      {
        selector: 'node',
        style: {
          'label': 'data(label)',
          'font-size': 9,
          'text-valign': 'bottom',
          'text-halign': 'center',
          'color': '#1a1c1e',
          'text-margin-y': 4,
          'width': 30,
          'height': 30,
          'border-width': 1.5,
          'border-color': '#e4e1dc',
        }
      },
      { selector: 'node.paper',     style: { 'shape': 'rectangle',      'background-color': '#3498DB', 'width': 28, 'height': 28 } },
      { selector: 'node.compound',  style: { 'shape': 'ellipse',        'background-color': '#2ECC71', 'width': 34, 'height': 34 } },
      { selector: 'node.target',    style: { 'shape': 'diamond',        'background-color': '#E74C3C', 'width': 40, 'height': 40 } },
      { selector: 'node.scaffold',  style: { 'shape': 'hexagon',        'background-color': '#9B59B6', 'width': 30, 'height': 30 } },
      { selector: 'node.author',    style: { 'shape': 'round-rectangle','background-color': '#95A5A6', 'width': 22, 'height': 22 } },
      {
        selector: 'edge',
        style: {
          'label': 'data(label)',
          'font-size': 7,
          'color': '#9a9c9f',
          'text-rotation': 'autorotate',
          'curve-style': 'bezier',
          'target-arrow-shape': 'triangle',
          'arrow-scale': 0.6,
          'line-color': 'data(lineColor)',
          'target-arrow-color': 'data(lineColor)',
          'width': 'data(lineWidth)',
          'opacity': 0.7,
        }
      },
      { selector: 'edge.scaffold',       style: { 'line-style': 'dashed' } },
      { selector: 'edge.paper_compound', style: { 'line-style': 'dashed', 'opacity': 0.5 } },
      {
        selector: 'node:selected',
        style: {
          'border-width': 3,
          'border-color': '#F39C12',
          'background-color': '#F39C12',
        }
      },
      {
        selector: 'edge:selected',
        style: {
          'line-color': '#F39C12',
          'target-arrow-color': '#F39C12',
          'width': 3,
          'opacity': 1,
        }
      },
    ],
    layout: {
      name: 'cose',
      idealEdgeLength: 100,
      nodeOverlap: 20,
      refresh: 20,
      fit: true,
      padding: 30,
      randomize: false,
      componentSpacing: 60,
      nodeRepulsion: 4000,
      edgeElasticity: 100,
      nestingFactor: 5,
      gravity: 0.25,
      numIter: 1500,
      animate: false,
    },
    minZoom: 0.3,
    maxZoom: 3,
  });

  // Hover tooltip
  _cy.on('mouseover', 'node', function(e) {
    const d = e.target.data();
    let tip = d.type.toUpperCase() + ': ' + d.label;
    if (d.smiles) tip += '\nSMILES: ' + d.smiles;
    if (d.activity_value) tip += '\n' + d.activity_type + ': ' + d.activity_value;
    if (d.year) tip += '\nYear: ' + d.year;
    e.target.style('tooltip', tip);
  });
}

// ===================== Panel: PDB =====================
function renderPDB(entries) {
  dom.pdbEmpty.classList.add('hidden');
  dom.pdbList.innerHTML = entries.map(e => `
    <div class="pdb-item">
      <div class="pdb-id">${esc(e.pdb_id)}</div>
      <div class="pdb-title">${esc(e.title || '')}</div>
      <div class="pdb-meta">
        分辨率: ${esc(String(e.resolution || 'N/A'))} &middot; ${esc(e.method || '')}
      </div>
    </div>
  `).join('');
}

// ===================== Panel: Molecules =====================
function renderMolecules(mols) {
  dom.molEmpty.classList.add('hidden');
  dom.molList.innerHTML = '';
  mols.forEach((m, i) => {
    const card = document.createElement('div');
    card.className = 'mol-card';

    // 四层漏斗字段
    const l1 = m.layer1_score ?? m.l1_molecular_quality ?? 0;
    const l2n = m.docking_normalized ?? m.l2_binding ?? 0;
    const l2raw = m.docking_score_kcal_mol;
    const l3 = m.admet_score ?? m.l3_admet ?? 0;
    const l4 = m.unimol_score ?? m.l4_drug_likeness ?? 0;
    const final = m.final_score ?? 0;
    const method = m.docking_method;

    const l2rawText = (l2raw !== undefined && l2raw !== null && l2raw !== '')
      ? `<div class="si-sub">${esc(String(l2raw))} kcal/mol${method ? ' · ' + esc(method) : ''}</div>`
      : '';

    card.innerHTML = `
      <div class="mol-header">
        <span class="mol-rank">#${m.rank || (i + 1)}</span>
        <span class="mol-score">${(+final).toFixed(3)}</span>
      </div>
      <div class="mol-smiles">${esc(m.smiles || '')}</div>
      <div class="mol-scores">
        <div class="si">
          <div class="si-label">L1 分子质量</div>
          <div class="si-value">${(+l1).toFixed(2)}</div>
        </div>
        <div class="si">
          <div class="si-label">L2 结合亲和力</div>
          <div class="si-value">${(+l2n).toFixed(2)}</div>
          ${l2rawText}
        </div>
        <div class="si">
          <div class="si-label">L3 ADMET</div>
          <div class="si-value">${(+l3).toFixed(2)}</div>
        </div>
        <div class="si">
          <div class="si-label">L4 UniMol</div>
          <div class="si-value">${(+l4).toFixed(2)}</div>
        </div>
      </div>
    `;
    dom.molList.appendChild(card);
  });
  switchPanelTab('molecules');
}

// ===================== Start =====================
document.addEventListener('DOMContentLoaded', init);
})();
