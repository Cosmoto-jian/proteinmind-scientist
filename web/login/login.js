(() => {
  'use strict';
  const id = name => document.getElementById(name);
  let lang = 'zh', mode = 'signin', busy = false, verification = 'otp';
  try {lang = localStorage.getItem('pm-lang') === 'en' ? 'en' : 'zh';} catch {}
  const tr = (en,zh) => lang==='zh' ? zh : en;
  const auth = '/api/auth/';
  if (new URLSearchParams(location.search).get('next') === 'membership') {
    sessionStorage.setItem('pm_after_login','/membership/');
  }
  function signedInDestination() {
    const next = sessionStorage.getItem('pm_after_login');
    sessionStorage.removeItem('pm_after_login');
    return next === '/membership/' ? next : '/workspace/';
  }
  function render() {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en';id('language').textContent=tr('中','EN');
    for(const e of document.querySelectorAll('[data-en]')) {e.dataset.zh ??= e.textContent;e.textContent=tr(e.dataset.en,e.dataset.zh);}
    const verifying=mode==='verify', signup=mode==='signup', link=verifying && verification==='link';
    id('title').textContent=verifying?tr('Verify your email','验证邮箱'):tr('Enter your workspace','进入研究工作区');
    id('intro').textContent=verifying?(link?tr('Check your inbox and follow the verification link.','请打开邮件中的验证链接。'):tr('Enter the code sent to your email.','请输入邮件中的验证码。')):tr('Sign in to chat with ProteinMind Scientist.','登录后，与 ProteinMind Scientist 开始研究对话。');
    id('providers').hidden=verifying;id('nameRow').hidden=!signup;id('name').required=signup;id('email').readOnly=verifying;
    id('pwRow').hidden=verifying;id('password').required=!verifying;id('password').minLength=signup?8:1;
    id('password').autocomplete=signup?'new-password':'current-password';
    id('otpRow').hidden=!verifying||link;id('otp').required=verifying&&!link;id('resend').hidden=!verifying;id('back').hidden=!verifying;
    id('submit').hidden=link;id('submit').textContent=verifying?tr('Verify email','验证邮箱'):signup?tr('Create account','创建账号'):tr('Sign in','登录');
    for(const k of ['signin','signup'])id(k).setAttribute('aria-pressed',String(k===mode));
    for(const k of ['signin','signup','google','submit','resend','back'])id(k).disabled=busy;
  }
  function change(next) {mode=next;id('feedback').textContent='';id('otp').value='';render();}
  async function api(route,data) {
    const res=await fetch(auth+route,{method:data?'POST':'GET',credentials:'same-origin',cache:'no-store',signal:AbortSignal.timeout(20000),...(data?{headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{})});
    const body=await res.json().catch(()=>({}));
    if(!res.ok)throw Object.assign(new Error(),{status:res.status,code:body.code||body.detail?.code});
    return body;
  }
  async function perform(action) {
    if(busy)return;
    busy=true;render();id('feedback').textContent=tr('Please wait…','请稍候…');
    try {await action();}
    catch(e) {
      if(e.code==='EMAIL_NOT_VERIFIED')change('verify');
      else id('feedback').textContent=e.status===429?tr('Too many attempts. Please try later.','尝试次数过多，请稍后重试。'):
        e.status===401||e.status===403?tr('Check your email and password, or verify your email.','请核对邮箱和密码，并确认邮箱已验证。'):
        e.status===400||e.status===422?tr('Check your details and try again.','请检查填写的信息后重试。'):
        tr('The request could not be completed. Please try again.','暂时无法完成请求，请稍后重试。');
    } finally {busy=false;render();}
  }
  async function enterWorkspace() {
    const {user}=await api('session');
    if(user?.id && user.emailVerified) {location.replace(signedInDestination());return;}
    change('signin');id('feedback').textContent=tr('Email verified. Sign in to continue.','邮箱已验证，请登录进入工作区。');
  }
  id('language').onclick=()=>{lang=lang==='zh'?'en':'zh';try{localStorage.setItem('pm-lang',lang)}catch{}render()};
  id('signup').onclick=()=>change('signup');id('signin').onclick=id('back').onclick=()=>change('signin');
  id('google').onclick=()=>perform(async()=>{const {url}=await api('google',{});const dest=new URL(url);if(dest.protocol!=='https:')throw Error();location.assign(dest.href);});
  id('resend').onclick=()=>perform(async()=>{await api('resend',{email:id('email').value.trim()});id('feedback').textContent=tr('Check your inbox.','请查收验证邮件。');});
  id('authForm').onsubmit=e=>{
    e.preventDefault();perform(async()=>{
      const email=id('email').value.trim(),password=id('password').value;
      if(mode==='verify'){await api('verify',{email,otp:id('otp').value.trim()});await enterWorkspace();return;}
      if(mode==='signup'){
        const result=await api('signup',{name:id('name').value.trim(),email,password});
        id('password').value='';
        if(result.verificationRequired){change('verify');return;}
      }else{await api('signin',{email,password});id('password').value='';}
      await enterWorkspace();
    });
  };
  id('retryLogin').onclick=()=>location.reload();
  async function start() {
    render();
    try{
      const config=await api('config');
      if(config.mode!=='neon'){location.replace('/#chatGate');return;}
      if(location.hostname==='www.proteinmind.cn'){location.replace('https://proteinmind.cn/login/');return;}
      verification=config.verification||'otp';
      if(!config.configured)throw Error('Account configuration missing');
      id('google').hidden=!config.google;
      if((await api('session')).user?.emailVerified){location.replace(signedInDestination());return;}
      id('authControls').hidden=false;render();
      if(new URLSearchParams(location.search).get('auth_error')==='google') id('feedback').textContent=tr('Google sign-in did not finish. Please try again.','Google 登录未完成，请重试。');
    }catch{ id('feedback').textContent=tr('Account service unavailable. Please retry.','账号服务暂不可用，请重试。');id('retryLogin').hidden=false; }
  }
  start();
})();
