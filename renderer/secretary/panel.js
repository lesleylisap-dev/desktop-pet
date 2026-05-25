'use strict';

const API = 'http://127.0.0.1:7789';

// ── API helper ──
async function api(method, path, body) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } };
  if (body) opts.body = JSON.stringify(body);
  try {
    const r = await fetch(API + path, opts);
    return await r.json();
  } catch (e) {
    return { error: e.message };
  }
}

// ── Toast ──
function toast(msg, ms = 2500) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), ms);
}

// ── Tab switching ──
document.querySelectorAll('.tab').forEach(tab => {
  tab.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    tab.classList.add('active');
    document.getElementById('panel-' + tab.dataset.tab).classList.add('active');
    if (tab.dataset.tab === 'calendar') loadCalendar();
    if (tab.dataset.tab === 'memo') loadMemos();
  });
});

// ════════════════════════
//  TODO
// ════════════════════════
async function loadTodos() {
  const list = document.getElementById('todo-list');
  list.innerHTML = '<div class="empty">加载中…</div>';
  const data = await api('GET', '/todos?status=open');
  if (!Array.isArray(data)) { list.innerHTML = '<div class="empty">无法连接到后端</div>'; return; }
  if (data.length === 0) { list.innerHTML = '<div class="empty">暂无待办 ✓</div>'; return; }
  list.innerHTML = '';
  data.forEach(t => list.appendChild(makeTodoItem(t)));
}

function makeTodoItem(t) {
  const div = document.createElement('div');
  div.className = `item p${t.priority || 1}`;
  const remind = t.remind_at ? `<span class="remind-badge">${t.remind_at.slice(5, 16)}</span>` : '';
  div.innerHTML = `
    <div class="item-body">
      <div class="item-title">${esc(t.title)}${remind}</div>
      ${t.detail ? `<div class="item-meta">${esc(t.detail)}</div>` : ''}
    </div>
    <div class="item-actions">
      <button class="icon-btn" title="完成" data-done="${t.id}">✓</button>
      <button class="icon-btn" title="删除" data-del="${t.id}">✕</button>
    </div>`;
  div.querySelector('[data-done]').addEventListener('click', async () => {
    await api('POST', `/todos/${t.id}/done`);
    toast('已完成 ✓');
    loadTodos();
  });
  div.querySelector('[data-del]').addEventListener('click', async () => {
    await api('DELETE', `/todos/${t.id}`);
    loadTodos();
  });
  return div;
}

document.getElementById('todo-add').addEventListener('click', addTodo);
document.getElementById('todo-input').addEventListener('keydown', e => { if (e.key === 'Enter') addTodo(); });

async function addTodo() {
  const input = document.getElementById('todo-input');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  // Try natural language parsing first
  const parsed = await api('POST', '/ai/parse-todo', { text });
  if (parsed && parsed.title) {
    await api('POST', '/todos', parsed);
    const timeHint = parsed.remind_at ? ` ⏰ ${parsed.remind_at.slice(5, 16)}` : '';
    toast(`已添加：${parsed.title}${timeHint}`);
  } else {
    await api('POST', '/todos', { title: text });
    toast('已添加');
  }
  loadTodos();
}

// ════════════════════════
//  CALENDAR
// ════════════════════════
async function loadCalendar() {
  const list = document.getElementById('cal-list');
  list.innerHTML = '<div class="empty">加载中…</div>';
  const data = await api('GET', '/calendar/upcoming?hours=48');
  if (!Array.isArray(data)) { list.innerHTML = '<div class="empty">无法读取日历</div>'; return; }
  if (data.length === 0) { list.innerHTML = '<div class="empty">未来48小时无会议</div>'; return; }
  list.innerHTML = '';
  const now = new Date();
  data.forEach(m => {
    const div = document.createElement('div');
    const start = new Date(m.start_time);
    const minsUntil = Math.round((start - now) / 60000);
    const soon = minsUntil >= 0 && minsUntil <= 15;
    div.className = `item meeting-item${soon ? ' soon' : ''}`;
    const timeStr = fmtMeetingTime(m.start_time);
    const countdown = minsUntil > 0 && minsUntil <= 60 ? ` (${minsUntil}分钟后)` : '';
    div.innerHTML = `
      <div class="item-body">
        <div class="item-title">${esc(m.subject)}</div>
        <div class="meeting-time">${timeStr}${countdown}${m.location ? ' · ' + esc(m.location) : ''}</div>
      </div>
      ${m.join_url ? `<div class="item-actions"><button class="btn" style="font-size:11px;padding:4px 8px" data-url="${esc(m.join_url)}">加入</button></div>` : ''}`;
    if (m.join_url) {
      div.querySelector('[data-url]').addEventListener('click', () => {
        window.open(m.join_url);
      });
    }
    list.appendChild(div);
  });
}

document.getElementById('cal-refresh').addEventListener('click', async () => {
  await api('POST', '/calendar/refresh');
  loadCalendar();
});

// ════════════════════════
//  MEMO
// ════════════════════════
async function loadMemos() {
  const list = document.getElementById('memo-list');
  list.innerHTML = '<div class="empty">加载中…</div>';
  const data = await api('GET', '/memos');
  if (!Array.isArray(data)) { list.innerHTML = '<div class="empty">无法连接到后端</div>'; return; }
  if (data.length === 0) { list.innerHTML = '<div class="empty">暂无备忘录</div>'; return; }
  list.innerHTML = '';
  data.forEach(m => {
    const div = document.createElement('div');
    div.className = 'item';
    div.innerHTML = `
      <div class="item-body">
        <div class="item-title" style="white-space:normal;line-height:1.4">${esc(m.content)}</div>
        <div class="item-meta">${m.created_at.slice(0, 16)}</div>
      </div>
      <div class="item-actions">
        <button class="icon-btn" title="删除" data-del="${m.id}">✕</button>
      </div>`;
    div.querySelector('[data-del]').addEventListener('click', async () => {
      await api('DELETE', `/memos/${m.id}`);
      loadMemos();
    });
    list.appendChild(div);
  });
}

document.getElementById('memo-add').addEventListener('click', addMemo);
document.getElementById('memo-input').addEventListener('keydown', e => { if (e.key === 'Enter') addMemo(); });

async function addMemo() {
  const input = document.getElementById('memo-input');
  const content = input.value.trim();
  if (!content) return;
  input.value = '';
  await api('POST', '/memos', { content });
  toast('已保存');
  loadMemos();
}

document.getElementById('memo-do-search').addEventListener('click', searchMemos);
document.getElementById('memo-search').addEventListener('keydown', e => { if (e.key === 'Enter') searchMemos(); });

async function searchMemos() {
  const query = document.getElementById('memo-search').value.trim();
  if (!query) { document.getElementById('memo-answer').style.display = 'none'; return; }
  const answerEl = document.getElementById('memo-answer');
  answerEl.style.display = 'block';
  answerEl.textContent = '搜索中…';
  const data = await api('POST', '/memos/search', { query });
  answerEl.textContent = data.answer || '未找到相关内容';
}

// ════════════════════════
//  CHAT
// ════════════════════════
document.getElementById('chat-send').addEventListener('click', sendChat);
document.getElementById('chat-input').addEventListener('keydown', e => { if (e.key === 'Enter') sendChat(); });

async function sendChat() {
  const input = document.getElementById('chat-input');
  const msg = input.value.trim();
  if (!msg) return;
  input.value = '';
  appendMsg('user', msg);
  const thinking = appendMsg('bot', '思考中…', 'thinking');
  const data = await api('POST', '/ai/chat', { message: msg });
  thinking.remove();
  appendMsg('bot', data.reply || '出错了，请稍后重试');
}

function appendMsg(role, text, extra = '') {
  const el = document.createElement('div');
  el.className = `msg ${role} ${extra}`;
  el.textContent = text;
  const container = document.getElementById('chat-messages');
  container.appendChild(el);
  container.scrollTop = container.scrollHeight;
  return el;
}

// ════════════════════════
//  SSE events from backend
// ════════════════════════
function connectSSE() {
  const es = new EventSource(API + '/events');
  es.onmessage = (e) => {
    try {
      const ev = JSON.parse(e.data);
      if (ev.type === 'reminder') toast(`⏰ ${ev.message}`, 5000);
      if (ev.type === 'calendar-alert') toast(`📅 ${ev.message}`, 5000);
      if (ev.type === 'claude-done') toast('✅ Claude 任务完成');
      if (ev.type === 'todo-created') loadTodos();
      if (ev.type === 'daily-briefing') {
        // Switch to chat tab and show briefing
        document.querySelector('[data-tab="chat"]').click();
        appendMsg('bot', '早安！正在生成今日日报…');
        api('POST', '/ai/daily-briefing').then(d => {
          appendMsg('bot', d.briefing || '早安！加油！');
        });
      }
    } catch {}
  };
  es.onerror = () => { es.close(); setTimeout(connectSSE, 5000); };
}
connectSSE();

// ── Calendar time label: Today/Tomorrow/MM-DD + HH:MM ──
function fmtMeetingTime(isoStr) {
  const start = new Date(isoStr);
  const today = new Date();
  const tomorrow = new Date(today);
  tomorrow.setDate(today.getDate() + 1);
  const sameDay = (a, b) =>
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate();
  const hhmm = isoStr.slice(11, 16);
  if (sameDay(start, today))
    return `<span class="date-badge date-today">Today</span>${hhmm}`;
  if (sameDay(start, tomorrow))
    return `<span class="date-badge date-tomorrow">Tomorrow</span>${hhmm}`;
  return `<span class="date-badge date-other">${isoStr.slice(5, 10)}</span>${hhmm}`;
}

// ── Utils ──
function esc(s) {
  return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

// ── Init: retry until backend is ready (up to ~15s) ──
let _initRetries = 0;
async function initWhenReady() {
  const data = await api('GET', '/todos?status=open');
  if (data && data.error) {
    if (_initRetries < 5) {
      _initRetries++;
      const list = document.getElementById('todo-list');
      list.innerHTML = `<div class="empty">连接后端中… (${_initRetries}/5)</div>`;
      setTimeout(initWhenReady, 3000);
    } else {
      document.getElementById('todo-list').innerHTML = '<div class="empty">无法连接到后端</div>';
    }
    return;
  }
  // Backend is ready — render todos and stop retrying
  const list = document.getElementById('todo-list');
  if (!Array.isArray(data)) { list.innerHTML = '<div class="empty">无法连接到后端</div>'; return; }
  if (data.length === 0) { list.innerHTML = '<div class="empty">暂无待办 ✓</div>'; return; }
  list.innerHTML = '';
  data.forEach(t => list.appendChild(makeTodoItem(t)));
}
initWhenReady();
