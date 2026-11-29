(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const shell = byId('appShell'), composer = byId('chatInput'), transcript = byId('chatTranscript'), status = byId('chatStatus');
  let lang = 'zh';
  try { if (localStorage.getItem('pm-lang') === 'en') lang = 'en'; } catch {}
  const strings = {
    host: ['How is the Huawei host doing?', '华为主机目前的状态如何？'],
    services: ['List the running services on the Huawei host.', '列出华为主机上正在运行的服务。'],
    health: ['Check the health of the ppb service.', '检查 ppb 服务的健康状态。'],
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
    serverBusy: ['The server’s task slots are full. Try again shortly.', '服务器任务已满，请稍后重试。'],
    limit: ['This conversation has reached its limit.', '本次对话额度已用完。'],
    rate: ['Too many requests. Please try again later.', '请求过于频繁，请稍后重试。'],
    accountRate: ['This account has reached its recent request limit.', '当前账号的近期请求已达到额度。'],
    networkRate: ['This network has reached its recent request limit.', '当前网络的近期请求已达到额度。'],
    outputLimit: ['The model reached its output limit. Try a shorter request.', '模型已达到单次输出上限，请缩短问题后重试。'],
    budget: ['Today’s model quota has been used up.', '今日模型额度已用完。'],
    offline: ['The chat bridge is offline. Please try again later.', '对话桥接服务离线，请稍后重试。'],
    membership: ['Membership is required for this model. Choose a basic model or check your membership.', '该模型需要有效会员资格。请选择基础模型，或查看会员状态。'],
    modelUnavailable: ['This model is unavailable. Choose another model and send again.', '该模型暂不可用，请选择其他模型后重新发送。'],
    invalid: ['Check your access code and try again.', '请检查访问码后重试。'],
    error: ['The request failed. Please try again.', '请求失败，请重试。'],
    badResearch: ['Check the selected research options and try again.', '请检查所选研究选项后重试。'],
    missingAlignment: ['This alignment could not be found in the conversation.', '本对话中找不到所选比对。'],
    incompatibleAlignment: ['Choose an MSA that contains both structure sequences.', '请选择包含两个结构对应序列的 MSA。'],
    researchFailed: ['The research task failed. Please try again.', '研究任务失败，请重试。'],
    signOutError: ['Could not sign out. Please try again.', '暂时无法退出，请重试。'],
    done: ['Reply complete.', '回复完成。'],
    you: ['You', '你'],
    activity: ['Tool log', '工具记录'],
    start: ['Started', '已启动'],
    end: ['Finished', '已结束'],
    failed: ['Failed', '失败'],
    turns: ['Turns left', '剩余轮次'],
    received: ['Received. We’ll be in touch.', '已收到，我们会尽快联系你。'],
    submitting: ['Submitting…', '提交中…']
  };
  const t = key => strings[key][lang === 'zh' ? 1 : 0];
  const tr = (en, zh) => lang === 'zh' ? zh : en;
  const examples = {
    structure: ['6B3R', '6B3R'],
    pair: ['Compare 4AKE and 1AKE', '比较 4AKE 和 1AKE'],
    host: strings.services, health: strings.health
  };
  let accountMode = false, user = null;
  let code = '', session = '', recent = [], active = null, remaining = null, unlocked = false, restoring = false;
  const fallbackModel = {id:'DeepSeek-V4.1-Flash-1017', label:'DeepSeek V4.1', tier:'standard', available:true};
  let catalog = null, selectedModel = fallbackModel.id, catalogRequest = null, expiryTimer;
  const modelDialog = byId('modelDialog');
  const settingsDialog = byId('settingsDialog');
  let settingsOpener = byId('openSettings');
  const narrow = matchMedia('(max-width:700px)');
  const research = window.createResearchControls({translate:tr, authExpired:lock, submit:submitResearch});
  const results = window.createResultsPanel({translate:tr, authExpired:lock,
    openPair:(trigger, alignmentId) => research.open('pair', trigger, alignmentId),
    onAlignments:research.setAlignments});
  function saveSession() {
    if (session) sessionStorage.setItem('pm_session_id', session);
    else sessionStorage.removeItem('pm_session_id');
    if (!accountMode) sessionStorage.setItem('pm_recent_chats', JSON.stringify(recent));
  }
  function clearIdentity() {
    for (const key of ['pm_access_code', 'pm_recent_chats', 'pm_session_id', 'pm_workspace_draft', 'pm_owner']) sessionStorage.removeItem(key);
  }
  function lock() {
    results.setConversation('');
    clearIdentity();
    if (settingsDialog.open) settingsDialog.close();
    shell.hidden = true;
    location.replace(accountMode ? '/login/' : '/#chatGate');
  }
  async function signOut() {
    if (accountMode) {
      byId('signOut').disabled = true;
      label(byId('settingsStatus'), '');
      try {
        const r = await fetch('/api/auth/signout', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}', signal:AbortSignal.timeout(15000)});
        if (!r.ok && r.status !== 401) throw Error();
      } catch {
        label(byId('settingsStatus'), 'signOutError');
        byId('signOut').disabled = false;
        return;
      }
    }
    lock();
  }
  function label(el, key, retryAfter = 0) {
    el.dataset.label = key;
    el.dataset.retryAfter = String(retryAfter);
    el.textContent = key ? t(key) : '';
    if (key === 'accountRate' || key === 'networkRate') {
      if (!retryAfter) {
        el.textContent += tr(' Try again later.', '请稍后重试。');
      } else {
        const minutes = retryAfter >= 60;
        const wait = minutes ? Math.ceil(retryAfter / 60) : retryAfter;
        const unit = minutes ? 'minute' : 'second';
        el.textContent += tr(` Try again in about ${wait} ${unit}${wait === 1 ? '' : 's'}.`,
          `约 ${wait} ${minutes ? '分钟' : '秒'}后可重试。`);
      }
    }
  }
  function setSidebar(open) {
    shell.classList.toggle('side-closed', !open);
    byId('tasksNav').setAttribute('aria-expanded', String(open));
    byId('scrim').hidden = !open || !narrow.matches;
  }
  function renderList() {
    const list = byId('recentChats'), filter = byId('searchInput').value.trim().toLocaleLowerCase();
    list.replaceChildren();
    for (const item of recent.filter(item => item.title.toLocaleLowerCase().includes(filter))) {
      const button = el('button','thread'), name = el('span'); name.textContent = item.title;
      button.classList.toggle('current', item.id === session);
      if (item.id === session) button.setAttribute('aria-current','true');
      button.disabled = !!active || restoring; button.append(name);
      button.addEventListener('click', () => openChat(item.id)); list.append(button);
    }
    byId('emptyList').textContent = list.children.length ? '' : filter ? tr('No matching chats.', '没有匹配的对话。') : tr('Your chats will appear here.', '新对话会显示在这里。');
    byId('threadTitle').textContent = recent.find(item => item.id === session)?.title || '';
  }
  function remember(content) {
    const old = recent.find(item => item.id === session);
    recent = [old || {id:session, title:content.trim().slice(0,65)}, ...recent.filter(item => item.id !== session)];
    saveSession(); renderList();
  }
  function expiryTime(value) {
    if (value == null) return null;
    if (typeof value === 'number') return value < 1e12 ? value * 1000 : value;
    return Date.parse(value);
  }
  function hasMembership() {
    return catalog?.member === true && (catalog.expires == null || catalog.expires > Date.now());
  }
  function selectable(model) {
    return model?.available === true && (model.tier === 'standard' || hasMembership());
  }
  function internalCheckout(path) {
    if (typeof path !== 'string' || !path.startsWith('/')) return null;
    try {
      const url = new URL(path, location.origin);
      return url.origin === location.origin ? url.href : null;
    } catch { return null; }
  }
  function displayName() {
    return user?.name?.trim() || user?.email?.split('@')[0] || tr('Access-code session', '访问码会话');
  }
  function renderIdentity() {
    const name = displayName();
    const words = name.match(/[\p{L}\p{N}][\p{L}\p{N}\p{M}]*/gu) || [];
    const cjk = words[0]?.match(/^[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]{1,2}/u);
    const initials = user ? cjk?.[0] || words.slice(0, 2).map(word => Array.from(word)[0].toUpperCase()).join('') : '';
    for (const avatar of document.querySelectorAll('.account-avatar')) avatar.textContent = initials || 'PM';
    const title = tr('Account settings', '账号设置');
    byId('openSettings').setAttribute('aria-label', user ? title + ' · ' + name : title);
    byId('openSettings').title = title;
    byId('settingsName').textContent = name;
    byId('settingsEmail').textContent = user?.email || '';
    byId('settingsEmail').hidden = !user?.email;
    byId('settingsLanguage').value = lang;
    byId('settingsBilling').hidden = !accountMode;
    byId('signOut').textContent = accountMode ? tr('Sign out', '退出登录') : tr('Leave workspace', '退出工作区');
  }
  function renderSettingsAccess() {
    if (!settingsDialog.open) return;
    const member = hasMembership();
    byId('settingsPlan').textContent = !catalog
      ? catalogRequest ? tr('Checking membership…', '正在查询会员状态…') : tr('Membership status unavailable', '会员状态暂不可用')
      : member ? tr('Pro membership active', 'Pro 会员有效') : tr('Basic account', '基础账号');
    const expiry = byId('settingsExpiry');
    expiry.hidden = !member || !Number.isFinite(catalog?.expires);
    if (!expiry.hidden) {
      const date = new Date(catalog.expires).toLocaleDateString(document.documentElement.lang, {dateStyle:'medium'});
      expiry.textContent = tr('Valid until ' + date, '有效期至 ' + date);
    }
    byId('settingsBillingLink').href = internalCheckout(catalog?.checkout_url) || '/membership/';
    byId('settingsBillingHint').textContent = catalog?.checkout_enabled
      ? tr('US$20/month via Waffo Pancake.', '通过 Waffo Pancake 订阅，US$20/月。')
      : tr('New subscriptions are temporarily unavailable.', '暂未开放新订阅。');
    const unavailable = accountMode && !catalog;
    const notice = byId('settingsPermissionStatus');
    notice.hidden = !unavailable;
    notice.textContent = catalogRequest ? tr('Loading model access…', '正在读取模型权限…') : tr('Could not load model access.', '暂时无法读取模型权限。');
    byId('settingsReload').hidden = !unavailable || !!catalogRequest;
    const modelStates = {
      offline: tr('Not connected', '尚未接入'),
      available: tr('Available', '可使用'),
      locked: tr('Membership required', '需开通会员')
    };
    const models = accountMode ? catalog?.models || [] : [fallbackModel];
    byId('settingsPermissions').replaceChildren(...models.map(model => {
      const row = el('li'), name = el('span'), access = el('span', 'settings-access');
      name.textContent = model.label;
      access.dataset.state = !model.available ? 'offline' : selectable(model) ? 'available' : 'locked';
      access.textContent = modelStates[access.dataset.state];
      row.append(name, access);
      return row;
    }));
  }
  function openSettings(section, opener) {
    settingsOpener = opener;
    label(byId('settingsStatus'), '');
    settingsDialog.showModal();
    const focused = section === 'billing' ? byId('settingsBillingTitle') : byId('closeSettings');
    focused.focus();
    if (accountMode) loadModels();
    renderSettingsAccess();
  }
  function renderModels() {
    const models = catalog?.models || [fallbackModel];
    const previous = selectedModel;
    let selected = models.find(model => model.id === selectedModel && selectable(model));
    if (!selected) selected = models.find(model => model.id === catalog?.default_model && selectable(model)) || models.find(selectable);
    selectedModel = selected?.id || '';
    byId('currentModel').textContent = selected?.label || tr('Choose model','选择模型');
    byId('chooseModel').setAttribute('aria-label', tr('Choose a model','选择模型') + (selected ? ' · ' + selected.label : ''));
    const focused = document.activeElement?.dataset?.model;
    for (const [tier, listId] of [['standard','standardModels'], ['pro','premiumModels']]) {
      const list = byId(listId);
      list.replaceChildren();
      for (const model of models.filter(model => model.tier === tier)) {
        const button = el('button'), detail = el('span','model-detail');
        button.type = 'button';
        button.dataset.model = model.id;
        button.setAttribute('aria-pressed', String(selectedModel === model.id));
        button.disabled = !selectable(model);
        detail.textContent = !model.available ? tr('Not connected','尚未接入')
          : button.disabled ? tr('Membership required','需开通会员')
          : model.id === selectedModel ? tr('✓ Selected','✓ 已选') : '';
        button.append(model.label, detail);
        list.append(button);
      }
    }
    if (focused && modelDialog.open) {
      const buttons = [...modelDialog.querySelectorAll('[data-model]')];
      (buttons.find(b => b.dataset.model === focused && !b.disabled) || byId('closeModels')).focus({preventScroll:true});
    }
    byId('premiumSection').hidden = !models.some(model => model.tier === 'pro');
    const member = hasMembership();
    byId('modelNote').textContent = !accountMode
      ? tr('Access-code chats use the default model.', '访问码对话使用默认模型。')
      : !catalog ? tr('The model list is unavailable. You can still use the default model.', '暂时无法加载模型列表，仍可使用默认模型。')
      : member ? (catalog.expires == null ? tr('Membership active.', '会员资格已生效。')
        : tr('Membership ends ', '会员有效期至 ') + new Date(catalog.expires).toLocaleString(lang === 'zh' ? 'zh-CN' : 'en'))
      : tr('A Pro subscription unlocks connected premium models.', '开通 Pro 会员后，可使用已接入的会员模型。');
    byId('membershipLink').hidden = !accountMode;
    byId('retryModels').hidden = !accountMode || !!catalog;
    if (previous && previous !== selectedModel && !active) {
      const old = models.find(model => model.id === previous);
      label(status, old?.available && old.tier === 'pro' ? 'membership' : 'modelUnavailable');
    }
    updateControls();
    renderSettingsAccess();
  }
  function watchExpiry() {
    clearTimeout(expiryTimer);
    if (!hasMembership() || !Number.isFinite(catalog.expires)) return;
    expiryTimer = setTimeout(() => { renderModels(); watchExpiry(); }, Math.min(2147483647, catalog.expires - Date.now() + 1));
  }
  async function loadModels() {
    if (!accountMode) return;
    if (catalogRequest) return catalogRequest;
    catalogRequest = (async () => {
      try {
        const res = await fetch('/api/chat/models', {headers:headers(), cache:'no-store', signal:AbortSignal.timeout(6000)});
        await check(res, true);
        const data = await res.json();
        if (!Array.isArray(data.models) || !data.models.length || !data.models.every(model =>
          typeof model?.id === 'string' && typeof model.label === 'string' && ['standard','pro'].includes(model.tier) && typeof model.available === 'boolean'
        )) throw Error('Invalid model catalog');
        catalog = {...data, expires:expiryTime(data.expires_at)};
      } catch { catalog = null; }
      finally { catalogRequest = null; renderModels(); watchExpiry(); }
    })();
    return catalogRequest;
  }
  function updateControls() {
    const busy = !!active || restoring;
    byId('chooseModel').disabled = !unlocked || busy;
    byId('chatSend').disabled = !selectedModel || !unlocked || busy || remaining === 0 || !composer.value.trim();
    byId('chatSend').hidden = !!active; byId('chatStop').hidden = !active;
    byId('chatStop').disabled = !!active?.stopping;
    byId('newChat').disabled = busy;
    for (const btn of document.querySelectorAll('.thread')) btn.disabled = busy;
    byId('turnsLeft').textContent = remaining == null ? '' : t('turns') + ' · ' + remaining;
  }
  function refreshText() {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
    document.title = tr('Research workspace · ProteinMind Scientist', '研究工作区 · ProteinMind Scientist');
    for (const e of document.querySelectorAll('[data-en]')) {
      e.dataset.zh ??= e.textContent;
      e.textContent = tr(e.dataset.en, e.dataset.zh);
    }
    for (const e of document.querySelectorAll('[data-en-aria]')) {
      e.dataset.zhAria ??= e.getAttribute('aria-label');
      e.setAttribute('aria-label', tr(e.dataset.enAria,e.dataset.zhAria));
    }
    renderIdentity();
    if (user) {
      const name = displayName();
      byId('welcome').querySelector('h1').textContent = tr('Hello, ' + name + '.', '你好，' + name);
      byId('helpHistory').textContent = tr('Your recent chats follow your account across devices.', '用同一个账号登录其他设备，也可以继续之前的对话。');
    }
    for (const e of document.querySelectorAll('[data-label]')) label(e, e.dataset.label, Number(e.dataset.retryAfter || 0));
    byId('searchInput').placeholder = tr('Search chats', '搜索对话');
    composer.placeholder = tr('Ask a research question, or continue an earlier task…','描述你的研究问题，或继续上一次任务…');
    byId('promptOptions').replaceChildren(...Object.keys(examples).filter(key => accountMode || key !== 'pair').map(key => {
      const btn = el('button'); btn.dataset.prompt = key; btn.textContent = examples[key][lang === 'zh' ? 1 : 0]; return btn;
    }));
    renderList(); renderModels(); results.render(); research.render();
  }
  function syncView() {
    shell.classList.toggle('in-chat', !!transcript.childElementCount);
    updateControls(); renderList();
  }
  function failKey(code, httpStatus) {
    if (code === 'BAD_RESEARCH_REQUEST') return 'badResearch';
    if (code === 'ALIGNMENT_NOT_FOUND') return 'missingAlignment';
    if (code === 'INCOMPATIBLE_ALIGNMENT') return 'incompatibleAlignment';
    if (code === 'RESEARCH_FAILED') return 'researchFailed';
    if (code === 'MEMBERSHIP_REQUIRED') return 'membership';
    if (code === 'MODEL_UNAVAILABLE' || code === 'UNKNOWN_MODEL') return 'modelUnavailable';
    if (code === 'OUTPUT_LIMIT') return 'outputLimit';
    if (code === 'BUDGET_EXHAUSTED') return 'budget';
    if (code === 'TURN_LIMIT' || code === 'INPUT_LIMIT') return 'limit';
    if (code === 'SERVER_BUSY') return 'serverBusy';
    if (code === 'RATE_LIMIT') return 'accountRate';
    if (accountMode && code === 'RATE_LIMITED') return 'networkRate';
    if (code === 'SESSION_BUSY' || httpStatus === 409) return 'busy';
    if (httpStatus === 401) return 'invalid';
    if (httpStatus === 429) return 'rate';
    if (/^BRIDGE_/.test(code) || [502,503,504].includes(httpStatus)) return 'offline';
    return 'error';
  }
  async function check(response, auth = false) {
    if (response.ok) return response;
    const info = await response.json().catch(() => ({}));
    if (auth && response.status === 401) lock();
    const key = failKey(info.detail?.code || info.error?.type?.toUpperCase() || '', response.status);
    const delay = Number(response.headers.get('Retry-After'));
    const retryAfter = Number.isInteger(delay) && delay > 0 && delay <= 86400 ? delay : 0;
    throw Object.assign(new Error(key), {key, status: response.status, retryAfter});
  }
  function headers() {
    return accountMode ? {'Content-Type':'application/json'} : {'Content-Type':'application/json','X-Access-Code':code};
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
    else who.textContent = 'ProteinMind Agent';
    const text = el('div', 'live-text');
    // Legacy access-code history predates the server's public-name formatting.
    text.textContent = role === 'assistant' && !accountMode ? content
      .replace(/(?<![A-Za-z0-9_])pi(?:[\s*-]+coding)?[\s*-]*agent(?![A-Za-z0-9_])/gi, 'ProteinMind Agent')
      .replace(/(我是\s*|我叫\s*|\bI(?: am|['’]m) |\bMy name is )Pi(?![A-Za-z0-9_])/g, '$1ProteinMind Agent') : content;
    row.append(who, text);
    transcript.append(row);
    return {row, text};
  }
  function addTool(row, data, fromStream = false) {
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
    const structure = data.name === 'public_structure';
    const info = [structure ? 'RCSB PDB' : data.name, data.summary, Number.isFinite(data.duration_ms) ? data.duration_ms + ' ms' : ''].filter(Boolean);
    li.append(phase, ' · ' + info.join(' · '));
    let resultKind = '';
    if (accountMode && data.name === 'ppb_api') {
      if (data.phase === 'start') {
        row.dataset.ppbAction = data.summary || '';
      } else if (data.phase === 'end') {
        const providesResult = ['submit','status','result'].includes(row.dataset.ppbAction);
        delete row.dataset.ppbAction;
        if (providesResult && data.ok) resultKind = 'ppb';
      }
    }
    if (accountMode && structure && data.phase === 'end' && data.ok) resultKind = 'structure';
    if (accountMode && data.phase === 'end' && data.ok) {
      if (data.name === 'research_msa') resultKind = 'msa';
      if (data.name === 'research_pair') resultKind = 'pair';
    }
    if (resultKind) {
      if (!row.querySelector(`[data-result-link="${resultKind}"]`)) {
        const button = el('button','result-log-link');
        button.type = 'button';
        button.dataset.resultLink = resultKind;
        button.dataset.en = structure ? 'View latest structure' : 'View result';
        button.dataset.zh = structure ? '查看最新结构' : '查看结果';
        button.textContent = tr(button.dataset.en, button.dataset.zh);
        button.addEventListener('click', () => results.reveal(button, resultKind));
        li.append(button);
      }
      if (fromStream) results.refreshAfterTool(resultKind);
    }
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
    if (res.status === 404) {
      recent = recent.filter(item => item.id !== session);
      session = ''; results.setConversation(''); remaining = null; transcript.replaceChildren(); saveSession(); renderList(); return false;
    }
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
    const first = history.messages.find(entry => entry.role === 'user');
    if (first && !recent.some(item => item.id === session)) remember(first.content);
    remaining = history.remaining_turns;
    return history.messages.some(entry => entry.status === 'streaming');
  }

  async function loadHistory() {
    let delay = 600;
    while (await restoreHistory()) {
      syncView(); label(status, 'restoring');
      await new Promise(resolve => setTimeout(resolve, delay));
      delay = Math.min(5000, delay * 2);
    }
    transcript.scrollTop = transcript.scrollHeight;
  }
  async function openChat(id) {
    if (restoring || active || (id && session === id && transcript.childElementCount)) return;
    session = id; remaining = null; restoring = true;
    results.setConversation(id);
    transcript.replaceChildren(); composer.value = ''; label(status,'');
    saveSession(); syncView(); closePanels(); if (narrow.matches) setSidebar(false);
    try { await loadHistory(); }
    catch (e) { label(status,e.key || 'error'); }
    finally { restoring = false; syncView(); transcript.scrollTop = transcript.scrollHeight; }
  }
  function submitResearch(command) {
    if (!accountMode || !unlocked || active || restoring || remaining === 0) return false;
    closePanels();
    send(command);
    return true;
  }
  async function send(command = '') {
    const content = command || composer.value.trim();
    if (!unlocked || active || restoring || !content || remaining === 0) return;
    const choice = command ? fallbackModel : (catalog?.models || [fallbackModel]).find(model => model.id === selectedModel);
    if (!selectable(choice)) { renderModels(); return; }
    const run = {controller: new AbortController(), stopping: false};
    active = run;
    if (!command) composer.value = '';
    updateControls();
    label(status, 'connecting');
    const user = message('user', content);
    const reply = message('assistant');
    transcript.scrollTop = transcript.scrollHeight;
    syncView();
    let accepted = false, terminal = false;
    try {
      if (!session) session = crypto.randomUUID();
      saveSession();
      const res = await fetch('/api/chat/stream', {
        method: 'POST', headers: headers(), body: JSON.stringify({session_id: session, message: content, model: choice.id}), signal: run.controller.signal
      });
      await check(res, true);
      accepted = true;
      remember(content);
      await readStream(res.body, (name, data) => {
        if (run.stopping || terminal) return;
        const atBottom = transcript.scrollHeight - transcript.clientHeight - transcript.scrollTop < 40;
        switch (name) {
          case 'meta':
            session = data.session_id;
            remaining = data.remaining_turns;
            results.setConversation(session);
            saveSession();
            refreshText();
            label(status, 'thinking');
            break;
          case 'text':
            reply.text.append(document.createTextNode(data.delta));
            label(status, 'replying');
            break;
          case 'tool':
            addTool(reply.row, data, true);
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
            if (['membership','modelUnavailable'].includes(status.dataset.label)) loadModels();
            endNote(reply.row, status.dataset.label);
            break;
        }
        if (atBottom) transcript.scrollTop = transcript.scrollHeight;
      });
      if (!terminal && !run.stopping) throw new Error('Interrupted stream');
    } catch (error) {
      if (!run.stopping) {
        const key = error.key || (accepted ? 'interrupted' : 'error');
        label(status, key, error.retryAfter);
        if (['membership','modelUnavailable'].includes(key)) await loadModels();
        if (accepted) endNote(reply.row, key);
        else {
          user.row.remove(); reply.row.remove();
          if (!command && !composer.value) composer.value = content;
        }
      }
    } finally {
      if (run.stopping) {
        const cancelKey = await run.cancellation;
        label(status, cancelKey);
        endNote(reply.row, cancelKey);
      }
      active = null;
      syncView();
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

  const panels = [byId('prompts'), byId('toolPanel')];
  function closePanels() { for (const panel of panels) panel.open = false; }
  function togglePanel(panel) {
    const opening = !panel.open; closePanels(); panel.open = opening;
    if (opening) panel.scrollIntoView({block:'nearest'});
  }
  for (const panel of panels) panel.addEventListener('toggle', () => {
    byId('toolsNav').setAttribute('aria-pressed', String(byId('toolPanel').open));
  });
  byId('chatComposer').addEventListener('submit', e => {e.preventDefault(); closePanels(); send();});
  composer.addEventListener('input',updateControls);
  composer.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {e.preventDefault(); closePanels(); send();}
  });
  byId('searchInput').addEventListener('input',renderList);
  byId('newChat').addEventListener('click', () => openChat(''));
  byId('tasksNav').onclick = () => setSidebar(shell.classList.contains('side-closed'));
  byId('openSide').onclick = () => setSidebar(true);
  byId('hideSide').onclick = byId('scrim').onclick = () => setSidebar(false);
  byId('toolsNav').onclick = () => {if(narrow.matches) setSidebar(false); togglePanel(byId('toolPanel'));};
  byId('suggest').onclick = () => togglePanel(byId('prompts'));
  byId('chooseModel').onclick = () => {
    modelDialog.showModal();
    (modelDialog.querySelector('[aria-pressed=true]') || byId('closeModels')).focus();
    loadModels();
  };
  byId('closeModels').onclick = () => modelDialog.close();
  byId('retryModels').onclick = loadModels;
  modelDialog.addEventListener('click', event => {
    const button = event.target.closest('button[data-model]');
    if (!button || button.disabled) return;
    const model = (catalog?.models || [fallbackModel]).find(model => model.id === button.dataset.model);
    if (!selectable(model)) { renderModels(); return; }
    selectedModel = model.id;
    modelDialog.close();
    renderModels();
  });
  byId('helpNav').onclick = () => byId('helpDialog').showModal();
  byId('closeHelp').onclick = () => byId('helpDialog').close();
  byId('openSettings').onclick = event => openSettings('account', event.currentTarget);
  byId('closeSettings').onclick = () => settingsDialog.close();
  settingsDialog.addEventListener('close', () => settingsOpener.focus({preventScroll:true}));
  byId('membershipLink').onclick = () => {
    modelDialog.close();
    openSettings('billing', byId('chooseModel'));
  };
  byId('settingsLanguage').onchange = event => {
    lang = event.currentTarget.value;
    try { localStorage.setItem('pm-lang', lang); } catch {}
    refreshText();
  };
  byId('settingsReload').onclick = () => {
    loadModels();
    renderSettingsAccess();
  };
  byId('signOut').onclick = signOut;
  function fillPrompt(key) {
    composer.value = examples[key][lang === 'zh' ? 1 : 0];
    closePanels();
    updateControls();
    composer.focus();
  }
  shell.addEventListener('click', e => {
    const key = e.target.closest('[data-prompt]')?.dataset.prompt;
    if (key && examples[key]) fillPrompt(key);
  });
  narrow.addEventListener('change', () => setSidebar(!narrow.matches));
  window.addEventListener('focus', () => {
    if (unlocked && (modelDialog.open || settingsDialog.open)) loadModels();
  });
  byId('retry').onclick = () => location.reload();
  window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
  async function start() {
    try {
      const cfg = await fetch('/api/auth/config',{cache:'no-store',signal:AbortSignal.timeout(15000)});
      if (!cfg.ok) throw Error('Account settings unavailable');
      const {mode} = await cfg.json();
      accountMode = mode === 'neon';
      if (accountMode) {
        if (location.hostname === 'www.proteinmind.cn') { location.replace('https://proteinmind.cn/workspace/'); return; }
        const identity = await fetch('/api/auth/session',{cache:'no-store',signal:AbortSignal.timeout(15000)});
        await check(identity,true); user = (await identity.json()).user;
        if (!user?.id || !user.emailVerified) { lock(); return; }
        if (sessionStorage.getItem('pm_after_login') === '/membership/') {
          sessionStorage.removeItem('pm_after_login');
          location.replace('/membership/'); return;
        }
        if (sessionStorage.getItem('pm_owner') !== user.id) clearIdentity();
        sessionStorage.removeItem('pm_access_code');
        sessionStorage.removeItem('pm_recent_chats');
        sessionStorage.setItem('pm_owner',user.id);
        const response = await fetch('/api/chat/sessions',{cache:'no-store',signal:AbortSignal.timeout(15000)});
        await check(response,true); recent = (await response.json()).sessions;
        const last = sessionStorage.getItem('pm_session_id');
        session = recent.some(item => item.id === last) ? last : '';
      } else if (mode === 'access_code') {
        code = sessionStorage.getItem('pm_access_code');
        if (!code) { location.replace('/#chatGate'); return; }
        session = sessionStorage.getItem('pm_session_id') || '';
        try { recent = JSON.parse(sessionStorage.getItem('pm_recent_chats') || '[]').filter(item => typeof item?.id === 'string' && typeof item.title === 'string'); } catch { recent = []; }
        await check(await fetch('/api/chat/unlock', {method:'POST',headers:headers(),signal:AbortSignal.timeout(15000)}),true);
      } else throw Error('Unknown authentication mode');
      results.setEnabled(accountMode);
      research.setEnabled(accountMode);
      results.setConversation(session);
      refreshText(); setSidebar(!narrow.matches);
      unlocked = true; loadModels(); restoring = true; updateControls();
      shell.hidden = false; byId('boot').hidden = true;
      composer.value = sessionStorage.getItem('pm_workspace_draft') || '';
      sessionStorage.removeItem('pm_workspace_draft');
      await loadHistory();
    } catch (e) {
      if (unlocked) label(status,e.key || 'error');
      else { byId('bootText').textContent = tr('Could not open the workspace. Please try again.','暂时无法进入工作区，请重试。'); byId('retry').hidden = false; }
    } finally { restoring = false; syncView(); transcript.scrollTop = transcript.scrollHeight; }
  }
  start();
})();
