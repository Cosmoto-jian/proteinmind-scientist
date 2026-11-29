(() => {
  'use strict';
  const gate = document.getElementById('chatGate');
  const accessForm = document.getElementById('accessForm');
  const text = (en, zh) => curLang() === 'zh' ? zh : en;
  const workspace = '/workspace/';
  let legacy = false;
  function savedCode() {
    try { return sessionStorage.getItem('pm_access_code'); } catch { return null; }
  }
  function setEntryLinks() {
    for (const link of document.querySelectorAll('#heroMode,.mobile-trial,[data-i18n="cta.login"]')) {
      link.href = legacy ? (savedCode() ? workspace : '#chatGate') : '/login/';
    }
  }
  window.addEventListener('pageshow', setEntryLinks);
  async function configure() {
    try {
      const res=await fetch('/api/auth/config',{cache:'no-store',signal:AbortSignal.timeout(12000)});
      if (!res.ok) return;
      legacy=(await res.json()).mode==='access_code';
      gate.hidden=!legacy;
      setEntryLinks();
      if (legacy && location.hash==='#chatGate') gate.scrollIntoView();
    } catch {}
  }
  configure();
  gate.addEventListener('submit', async event => {
    event.preventDefault();
    const button = document.getElementById('gateUnlock'), input = document.getElementById('gateCode');
    const status = document.getElementById('gateStatus'), candidate = input.value.trim();
    if (!candidate || button.disabled) return;
    button.disabled = true; status.textContent = text('Connecting…','连接中…');
    try {
      const res = await fetch('/api/chat/unlock',{method:'POST',headers:{'X-Access-Code':candidate},signal:AbortSignal.timeout(15000)});
      if (!res.ok) {
        status.textContent = res.status === 401 ? text('Check your access code.','请检查访问码。') :
          res.status === 429 ? text('Too many attempts. Please try later.','尝试次数过多，请稍后重试。') : text('Could not connect.','暂时无法连接。');
        return;
      }
      if (savedCode() && savedCode() !== candidate) {
        sessionStorage.removeItem('pm_recent_chats'); sessionStorage.removeItem('pm_session_id');
      }
      sessionStorage.setItem('pm_access_code',candidate); input.value = '';
      location.assign(workspace);
    } catch { status.textContent = text('Could not enter the workspace. Please try again.','暂时无法进入工作区，请重试。'); }
    finally { button.disabled = false; }
  });
  function run() {
    if (legacy && savedCode()) {
      const draft = promptBox.value.trim();
      if (draft) sessionStorage.setItem('pm_workspace_draft',draft);
      location.assign(workspace);
    } else runDemo();
  }
  document.getElementById('runBtn').addEventListener('click',run);
  promptBox.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {e.preventDefault(); run();}
  });
  accessForm.addEventListener('submit', async event => {
    event.preventDefault();
    const button = accessForm.querySelector('button'), status = document.getElementById('formStatus');
    if (button.disabled) return;
    const fields = Object.fromEntries(new FormData(accessForm));
    fields.name = fields.name.trim();
    if (!fields.name) {accessForm.elements.name.value='';accessForm.reportValidity();return;}
    fields.consent = accessForm.elements.consent.checked;
    button.disabled = true; status.textContent = text('Submitting…','提交中…');
    try {
      const response = await fetch('/api/submissions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(fields)});
      if (!response.ok) {status.textContent = response.status === 429 ? text('Too many requests. Please try again later.','请求过于频繁，请稍后再试。') : text('The request failed. Please try again.','请求失败，请重试。');return;}
      accessForm.reset();status.textContent = text('Received. We’ll be in touch.','已收到，我们会尽快联系你。');
    } catch {status.textContent = text('The request failed. Please try again.','请求失败，请重试。');}
    finally {button.disabled=false;}
  });
})();
