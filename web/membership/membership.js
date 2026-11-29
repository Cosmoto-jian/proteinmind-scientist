(() => {
  'use strict';
  const id = key => document.getElementById(key);
  let lang = 'zh';
  try { if (localStorage.getItem('pm-lang') === 'en') lang = 'en'; } catch {}
  let state, busy = false, notice = '';
  const t = (zh, en) => lang === 'zh' ? zh : en;
  const notices = {
    error: ['暂时无法确认付款状态，请重试。', 'Could not confirm the payment status. Please try again.'],
    checking: ['正在向 Waffo 核对付款状态…', 'Checking payment status with Waffo…'],
    cancelled: ['已取消自动续费。', 'Automatic renewal has been canceled.']
  };
  async function api(route, method = 'GET', payload = {}) {
    const res = await fetch('/api/billing/' + route, {
      method, credentials:'same-origin', cache:'no-store', signal:AbortSignal.timeout(25000),
      ...(method === 'POST' ? {headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)} : {})
    });
    if (!res.ok) throw Object.assign(new Error('Request failed'), {status:res.status});
    return res.json();
  }
  function render() {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';
    id('language').textContent = t('EN','中');
    for (const e of document.querySelectorAll('[data-en]')) {
      e.dataset.zh ??= e.textContent;
      e.textContent = t(e.dataset.zh,e.dataset.en);
    }
    id('checkoutConsent').querySelector('a').href = lang === 'en' ? '/terms/#en' : '/terms/#billing';
    const s = state || {};
    const checkoutReady = s.provider === 'waffo' && s.configured === true;
    const pending = ['APPROVAL_PENDING','CREATING','APPROVED','PENDING'].includes(s.subscription_status);
    const active = s.subscription_status === 'ACTIVE';
    const suspended = ['SUSPENDED','PAST_DUE'].includes(s.subscription_status);
    const ending = ['CANCELING','CANCELLING','CANCELED','CANCELLED'].includes(s.subscription_status);
    const expires = s.expires_at && new Date(s.expires_at).toLocaleDateString(lang === 'zh' ? 'zh-CN' : 'en-US');
    const summary = s.member
      ? ending ? t('续费已取消，会员有效至 ' + expires, 'Renewal canceled. Membership through ' + expires)
        : t('会员有效至 ' + expires, 'Membership through ' + expires)
      : active || pending ? t('等待 Waffo 确认付款。','Waiting for payment confirmation from Waffo.')
      : suspended ? t('续费未完成，请核对付款状态。','The renewal is still unpaid. Check your payment status.')
      : state && !s.anonymous && !checkoutReady ? t('暂未开放新订阅。','New subscriptions are temporarily unavailable.')
      : !state ? t('正在读取会员状态…','Loading membership…') : '';
    id('status').textContent = summary;
    id('login').hidden = !s.anonymous;
    id('subscribe').hidden = !(checkoutReady && s.can_subscribe);
    id('checkoutConsent').hidden = id('subscribe').hidden;
    id('subscribe').textContent = pending
      ? t('继续前往 Waffo','Continue to Waffo')
      : t('通过 Waffo 订阅','Subscribe with Waffo');
    id('cancel').hidden = !checkoutReady || !s.can_cancel;
    id('refresh').hidden = !(notice === 'error' || (checkoutReady && (active || pending || suspended || s.member)));
    for (const key of ['subscribe','cancel','refresh']) id(key).disabled = busy;
    id('subscribe').disabled = busy || !id('acceptTerms').checked;
    id('feedback').textContent = notices[notice] ? t(...notices[notice]) : '';
  }
  function approve(url) {
    const dest = new URL(url);
    const hostedCheckout = dest.hostname === 'pancake.waffo.ai' && /^\/store\/[^/]+\/checkout\/[^/]+\/?$/.test(dest.pathname)
      || dest.hostname === 'checkout.waffo.ai' && /^\/[^/]+\/checkout\/[^/]+\/?$/.test(dest.pathname);
    if (dest.protocol !== 'https:' || !hostedCheckout || dest.port || dest.username || dest.password) {
      throw Error('Unexpected approval destination');
    }
    location.assign(dest.href);
  }
  async function action(work) {
    if (busy) return;
    busy = true; notice = ''; render();
    try { await work(); }
    catch (error) {
      if (error.status === 401) {state = {anonymous:true};}
      else {notice = 'error';}
    } finally {busy = false; render();}
  }
  id('language').onclick = () => {
    lang = lang === 'zh' ? 'en' : 'zh';
    try {localStorage.setItem('pm-lang',lang);} catch {}
    render();
  };
  id('acceptTerms').onchange = render;
  id('subscribe').onclick = () => action(async () => {
    if (!id('acceptTerms').checked) return;
    const result = await api('subscribe','POST', {terms_accepted:true});
    approve(result.url);
  });
  id('cancel').onclick = () => {
    if (confirm(t('取消自动续费？会员权益会保留至当期结束。','Cancel automatic renewal? Access will continue through the current paid period.'))) {
      action(async () => { state = await api('cancel','POST'); notice = 'cancelled'; });
    }
  };
  id('refresh').onclick = () => action(async () => {
    state = state?.provider === 'waffo' && state.configured ? await api('sync','POST') : await api('status');
  });
  action(async () => {
    state = await api('status');
    if (new URLSearchParams(location.search).get('checkout') === 'return' && state.provider === 'waffo' && state.configured) {
      notice = 'checking'; render();
      state = await api('sync','POST'); notice = '';
    }
    if (location.search) history.replaceState(null,'','/membership/');
  });
  window.addEventListener('pageshow', event => { if(event.persisted) location.reload(); });
})();
