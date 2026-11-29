(() => {
  'use strict';
  const form = document.getElementById('supportForm');
  const status = document.getElementById('supportStatus');
  const submit = form.querySelector('[type=submit]');
  const language = document.getElementById('language');
  const topic = new URLSearchParams(location.search).get('topic');
  if (['product', 'billing', 'privacy'].includes(topic)) form.elements.interest.value = 'support:' + topic;
  let lang = 'zh';
  try { if (localStorage.getItem('pm-lang') === 'en') lang = 'en'; } catch {}
  let state = '';
  let receipt;
  const messages = {
    sending: ['正在提交…', 'Sending…'],
    received: ['请求已收到。', 'Request received.'],
    reference: ['请求已收到，编号 #', 'Request received. Reference #'],
    rate: ['提交过于频繁，请稍后重试。', 'Too many requests. Please try again later.'],
    error: ['提交失败，请检查表单后重试。', 'Could not send the request. Check the form and try again.']
  };
  const t = choices => choices[lang === 'en' ? 1 : 0];

  function render() {
    document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN';
    document.title = lang === 'en' ? 'Contact support · ProteinMind Scientist' : '联系支持 · ProteinMind Scientist';
    language.textContent = lang === 'en' ? '中' : 'EN';
    for (const element of document.querySelectorAll('[data-en]')) {
      element.dataset.zh ??= element.textContent;
      element.textContent = lang === 'en' ? element.dataset.en : element.dataset.zh;
    }
    status.textContent = state ? t(messages[state]) + (state === 'reference' ? receipt + t(['。', '.']) : '') : '';
  }
  language.onclick = () => {
    lang = lang === 'en' ? 'zh' : 'en';
    try { localStorage.setItem('pm-lang',lang); } catch {}
    render();
  };
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const values = Object.fromEntries(new FormData(form));
    values.name = values.name.trim();
    values.message = values.message.trim();
    if (!values.name || !values.message) {
      state = 'error';
      render();
      status.focus();
      return;
    }
    values.consent = form.elements.consent.checked;
    submit.disabled = true;
    state = 'sending';
    render();
    try {
      const response = await fetch('/api/submissions', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(values),
        signal:AbortSignal.timeout(15000)
      });
      if (!response.ok) {
        state = response.status === 429 ? 'rate' : 'error';
      } else {
        const record = await response.json();
        receipt = Number.isSafeInteger(record.id) ? record.id : undefined;
        state = receipt ? 'reference' : 'received';
        form.reset();
        if (values.interest) form.elements.interest.value = values.interest;
      }
    } catch {
      state = 'error';
    } finally {
      submit.disabled = false;
      render();
      status.focus();
    }
  });
  render();
})();
