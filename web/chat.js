(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const strings = {
    host: ['How is the Huawei host doing?', '华为主机目前的状态如何？'],
    services: ['List the running services on the Huawei host.', '列出华为主机上正在运行的服务。'],
    health: ['Check the health of the ppb service.', '检查 ppb 服务的健康状态。'],
    liveLink: ['Live chat with Pi', 'Pi 实时对话'],
    scope: ['Check running services and ppb health, or ask Pi to compare adenylate kinase structures 4AKE and 1AKE (chain A).', '查询华为主机和 ppb 状态，或请 Pi 用 ppb 比较腺苷酸激酶 4AKE 与 1AKE 的 A 链构象。'],
    prompt: ['Ask Pi about the host or the ppb service…', '询问 Pi 有关主机或 ppb 服务的状态…'],
    ready: ['Ready for a message.', '可以发送消息了。'],
    connecting: ['Connecting…', '连接中…'],
    restoring: ['Updating conversation history…', '正在更新对话记录…'],
    thinking: ['Thinking…', '思考中…'],
    replying: ['Replying…', '回复中…'],
    tool: ['Running a tool…', '工具运行中…'],
    waiting: ['Waiting for the ppb job…', '正在等待 ppb 任务…'],
    stopped: ['Stopped.', '已停止。'],
    stopping: ['Stopping…', '正在停止…'],
    interrupted: ['Reply interrupted.', '回复已中断。'],
    cancelError: ['Stream closed. The server could not confirm cancellation.', '连接已关闭，服务器未能确认取消。'],
    busy: ['A reply is already in progress.', '当前对话正在生成回复。'],
    limit: ['This conversation has reached its limit.', '本次对话额度已用完。'],
    rate: ['Too many requests. Please try again later.', '请求过于频繁，请稍后重试。'],
    outputLimit: ['The model reached its output limit. Try a shorter request.', '模型已达到单次输出上限，请缩短问题后重试。'],
    budget: ['Today’s model quota has been used up.', '今日模型额度已用完。'],
    offline: ['The chat bridge is offline. Please try again later.', '对话桥接服务离线，请稍后重试。'],
    invalid: ['Check your access code and try again.', '请检查访问码后重试。'],
    error: ['The request failed. Please try again.', '请求失败，请重试。'],
    done: ['Reply complete.', '回复完成。'],
    you: ['You', '你'],
    activity: ['Agent activity', 'Agent 活动'],
    start: ['Started', '已启动'],
    end: ['Finished', '已结束'],
    failed: ['Failed', '失败'],
    turns: ['Turns left', '剩余轮次'],
    received: ['Received. We’ll be in touch.', '已收到，我们会尽快联系你。'],
    submitting: ['Submitting…', '提交中…']
  };
  const t = key => strings[key][curLang() === 'zh' ? 1 : 0];
  function label(el, key) {
    el.dataset.label = key;
    el.textContent = key ? t(key) : '';
  }
  const composer = byId('chatInput');
  const transcript = byId('chatTranscript');
  const gate = byId('chatGate');
  const status = byId('chatStatus');
  let code = '', session = '', unlocked = false, restoring = false, active = null, remaining = null;

  function saveSession() {
    try {
      for (const [key, value] of [['pm_access_code', code], ['pm_session_id', session]]) {
        if (value) sessionStorage.setItem(key, value);
        else sessionStorage.removeItem(key);
      }
    } catch {}
  }
  function updateControls() {
    const cannotSend = !!active || restoring || remaining === 0;
    byId('chatSend').disabled = cannotSend || !composer.value.trim();
    byId('chatStop').hidden = !active;
    byId('chatStop').disabled = !!active?.stopping;
    byId('gateUnlock').disabled = restoring;
    byId('runBtn').disabled = unlocked && (cannotSend || !promptBox.value.trim());
    document.querySelectorAll('[data-live]').forEach(button => { button.disabled = cannotSend; });
  }
  function refreshText() {
    document.querySelectorAll('[data-label]').forEach(el => label(el, el.dataset.label));
    if (unlocked) {
      byId('heroMode').textContent = t('liveLink');
      document.querySelector('.mobile-trial').textContent = t('liveLink');
      byId('runBtn').setAttribute('aria-label', byId('chatSend').textContent);
      promptBox.placeholder = t('prompt');
    }
    const intro = byId('suiteIntro');
    intro.textContent = unlocked ? t('scope') : curLang() === 'zh' ? I18N_ZH0['suite.p'] : I18N_EN['suite.p'];
    composer.placeholder = t('prompt');
    transcript.setAttribute('aria-label', t('liveLink'));
    byId('turnsLeft').textContent = remaining == null ? '' : t('turns') + ' · ' + remaining;
    updateControls();
  }
  function setMode(live) {
    unlocked = live;
    for (const id of ['demoChat', 'demoChips', 'demoScenarios', 'demoHeading']) byId(id).hidden = live;
    for (const id of ['livePanel', 'liveScenarios', 'liveChips', 'liveHeading']) byId(id).hidden = !live;
    gate.hidden = live;
    byId('consoleResult').classList.remove('show');
    promptBox.value = '';
    syncSend();
    if (!live) applyLang(curLang());
    refreshText();
  }
  function failKey(code, httpStatus) {
    if (code === 'OUTPUT_LIMIT') return 'outputLimit';
    if (code === 'BUDGET_EXHAUSTED') return 'budget';
    if (code === 'TURN_LIMIT' || code === 'INPUT_LIMIT') return 'limit';
    if (code === 'SESSION_BUSY' || httpStatus === 409) return 'busy';
    if (httpStatus === 401) return 'invalid';
    if (httpStatus === 429) return 'rate';
    if (/^(BRIDGE_|MODEL_UNAVAILABLE)/.test(code) || [502,503,504].includes(httpStatus)) return 'offline';
    return 'error';
  }
  function lock() {
    code = ''; unlocked = false; remaining = null;
    saveSession();
    transcript.replaceChildren();
    setMode(false);
    label(byId('gateStatus'), 'invalid');
  }
  async function check(response, auth = false) {
    if (response.ok) return response;
    const info = await response.json().catch(() => ({}));
    if (auth && response.status === 401) lock();
    const key = failKey(info.detail?.code || info.error?.type?.toUpperCase() || '', response.status);
    throw Object.assign(new Error(key), {key, status: response.status});
  }
  function headers() {
    return {'Content-Type': 'application/json', 'X-Access-Code': code};
  }
  function el(tag, className) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    return item;
  }
  function message(role, content = '') {
    const row = el('div', 'chat-msg ' + (role === 'user' ? 'user' : 'assistant'));
    const who = el('span', 'who');
    if (role === 'user') label(who, 'you');
    else who.textContent = 'Pi';
    const text = el('div', 'live-text');
    text.textContent = content;
    row.append(who, text);
    transcript.append(row);
    return {row, text};
  }
  function addTool(row, data) {
    let list = row.querySelector('ul');
    if (!list) {
      const details = el('details', 'agent-activity');
      const summary = el('summary');
      label(summary, 'activity');
      list = el('ul');
      details.append(summary, list);
      row.append(details);
    }
    const li = el('li');
    const phase = el('span');
    label(phase, data.phase === 'start' ? 'start' : data.ok === false ? 'failed' : 'end');
    const info = [data.name, data.summary, Number.isFinite(data.duration_ms) ? data.duration_ms + ' ms' : ''].filter(Boolean);
    li.append(phase, ' · ' + info.join(' · '));
    list.append(li);
  }
  function endNote(row, key) {
    const note = el('small', 'feedback');
    label(note, key);
    row.append(note);
  }
  async function readStream(body, onEvent) {
    const reader = body.getReader(), decoder = new TextDecoder();
    let pending = '';
    try {
      while (true) {
        const {done, value} = await reader.read();
        pending += decoder.decode(value, {stream: !done});
        const frames = pending.split(/\r?\n\r?\n/);
        pending = frames.pop();
        if (done && pending.trim()) frames.push(pending);
        for (const frame of frames) {
          let name = 'message';
          const data = [];
          for (const line of frame.split(/\r?\n/)) {
            if (line.startsWith('event:')) name = line.slice(6).trim();
            if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
          }
          if (data.length) onEvent(name, JSON.parse(data.join('\n')));
        }
        if (done) break;
      }
    } finally {
      reader.releaseLock();
    }
  }
  async function restoreHistory() {
    if (!session) return;
    const res = await fetch('/api/chat/history', {headers: {...headers(), 'X-Session-Id': session}, cache: 'no-store', signal: AbortSignal.timeout(15000)});
    if (res.status === 404) { session = ''; saveSession(); return; }
    await check(res, true);
    const history = await res.json();
    transcript.replaceChildren();
    for (const entry of history.messages) {
      const {row} = message(entry.role, entry.content);
      for (const tool of entry.tool_log || []) addTool(row, tool);
      if (entry.role === 'assistant' && ['interrupted', 'error'].includes(entry.status)) {
        endNote(row, entry.status === 'error' ? 'error' : 'interrupted');
      }
    }
    remaining = history.remaining_turns;
    return history.messages.some(entry => entry.status === 'streaming');
  }
  async function unlock(candidate) {
    if (restoring || !candidate) return;
    restoring = true;
    updateControls();
    label(byId('gateStatus'), 'connecting');
    try {
      const res = await fetch('/api/chat/unlock', {method: 'POST', headers: {'X-Access-Code': candidate}});
      await check(res, true);
      code = candidate;
      let pending = await restoreHistory();
      saveSession();
      setMode(true);
      byId('gateCode').value = '';
      label(byId('gateStatus'), '');
      transcript.scrollTop = transcript.scrollHeight;
      let delay = 600;
      while (pending) {
        label(status, 'restoring');
        await new Promise(resolve => setTimeout(resolve, delay));
        const atBottom = transcript.scrollHeight - transcript.clientHeight - transcript.scrollTop < 40;
        pending = await restoreHistory();
        if (atBottom) transcript.scrollTop = transcript.scrollHeight;
        delay = Math.min(delay * 2, 5000);
      }
      label(status, 'ready');
    } catch (error) {
      label(unlocked ? status : byId('gateStatus'), error.key || 'error');
    } finally {
      restoring = false;
      updateControls();
    }
  }
  async function send() {
    const content = composer.value.trim();
    if (!unlocked || active || restoring || !content || remaining === 0) return;
    const run = {controller: new AbortController(), stopping: false};
    active = run;
    composer.value = '';
    updateControls();
    label(status, 'connecting');
    const user = message('user', content);
    const reply = message('assistant');
    transcript.scrollTop = transcript.scrollHeight;
    let accepted = false, terminal = false;
    try {
      if (!session) session = crypto.randomUUID();
      saveSession();
      const res = await fetch('/api/chat/stream', {
        method: 'POST', headers: headers(), body: JSON.stringify({session_id: session, message: content}), signal: run.controller.signal
      });
      await check(res, true);
      accepted = true;
      await readStream(res.body, (name, data) => {
        if (run.stopping || terminal) return;
        const atBottom = transcript.scrollHeight - transcript.clientHeight - transcript.scrollTop < 40;
        switch (name) {
          case 'meta':
            session = data.session_id;
            remaining = data.remaining_turns;
            saveSession();
            refreshText();
            label(status, 'thinking');
            break;
          case 'text':
            reply.text.append(document.createTextNode(data.delta));
            label(status, 'replying');
            break;
          case 'tool':
            addTool(reply.row, data);
            label(status, data.phase === 'start' ? 'tool' : 'thinking');
            break;
          case 'status':
            label(status, /wait|ppb/i.test(data.message) ? 'waiting' : 'thinking');
            break;
          case 'done':
            terminal = true;
            label(status, data.ok ? 'done' : data.aborted ? 'stopped' : 'error');
            if (!data.ok) endNote(reply.row, status.dataset.label);
            break;
          case 'error':
            terminal = true;
            label(status, failKey(data.code || ''));
            endNote(reply.row, status.dataset.label);
            break;
        }
        if (atBottom) transcript.scrollTop = transcript.scrollHeight;
      });
      if (!terminal && !run.stopping) throw new Error('Interrupted stream');
    } catch (error) {
      if (!run.stopping) {
        const key = error.key || (accepted ? 'interrupted' : 'error');
        label(status, key);
        if (accepted) endNote(reply.row, key);
        else {
          user.row.remove(); reply.row.remove();
          if (!composer.value) composer.value = content;
        }
      }
    } finally {
      if (run.stopping) {
        const cancelKey = await run.cancellation;
        label(status, cancelKey);
        endNote(reply.row, cancelKey);
      }
      active = null;
      updateControls();
    }
  }
  byId('chatStop').addEventListener('click', () => {
    if (!active || active.stopping) return;
    active.stopping = true;
    label(status, 'stopping');
    updateControls();
    active.cancellation = fetch('/api/chat/cancel', {method: 'POST', headers: headers(),
      body: JSON.stringify({session_id: session})}).then(res => check(res, true)).then(() => 'stopped', () => 'cancelError');
    active.controller.abort();
  });
  gate.addEventListener('submit', e => { e.preventDefault(); unlock(byId('gateCode').value.trim()); });
  byId('chatComposer').addEventListener('submit', e => { e.preventDefault(); send(); });
  composer.addEventListener('input', updateControls);
  promptBox.addEventListener('input', updateControls);
  function submitFrom(source) {
    if (active || !source.trim()) return;
    composer.value = source;
    byId('liveChat').scrollIntoView({block: 'center'});
    send();
  }
  function heroSubmit() {
    if (unlocked) submitFrom(promptBox.value);
    else runDemo();
  }
  byId('runBtn').addEventListener('click', heroSubmit);
  for (const field of [composer, promptBox]) {
    field.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        if (field === composer) send();
        else if (!byId('runBtn').disabled) heroSubmit();
      }
    });
  }
  document.querySelectorAll('[data-live]').forEach(button => button.addEventListener('click', () => {
    if (!unlocked || active) return;
    const question = t(button.dataset.live);
    if (button.closest('#liveChips')) { promptBox.value = question; syncSend(); }
    submitFrom(question);
  }));
  const accessForm = byId('accessForm');
  accessForm.addEventListener('submit', async event => {
    event.preventDefault();
    const button = accessForm.querySelector('button');
    if (button.disabled) return;
    const fields = Object.fromEntries(new FormData(accessForm));
    fields.name = fields.name.trim();
    if (!fields.name) { accessForm.elements.name.value = ''; accessForm.reportValidity(); return; }
    fields.consent = accessForm.elements.consent.checked;
    button.disabled = true;
    label(byId('formStatus'), 'submitting');
    try {
      const res = await fetch('/api/submissions', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(fields)});
      await check(res);
      accessForm.reset();
      label(byId('formStatus'), 'received');
    } catch (error) {
      label(byId('formStatus'), error.key || 'error');
    } finally {
      button.disabled = false;
    }
  });
  document.addEventListener('pm-language', refreshText);
  refreshText();
  try {
    session = sessionStorage.getItem('pm_session_id') || '';
    const saved = sessionStorage.getItem('pm_access_code');
    if (saved) unlock(saved);
  } catch {}
})();
