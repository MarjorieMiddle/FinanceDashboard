const STORAGE_KEY='finance-dashboard-offline-vault-v1';
const SNAPSHOT_CACHE='finance-dashboard-encrypted-snapshots-v1';
const SESSION_KEY='finance-dashboard-offline-vault-session-key-v1';
const PASSKEY_KEY='finance-dashboard-offline-passkey-v1';
const PASSKEY_PROMPT_KEY='finance-dashboard-passkey-prompt-v2';
const AUTO_PASSKEY_KEY='finance-dashboard-auto-passkey-v1';
const encoder=new TextEncoder(),decoder=new TextDecoder();
let activeVault;

// The owner sign-in page saves this short-lived token in sessionStorage. Add it
// to every same-origin write so the server can reject forged cross-site saves.
const nativeFetch=window.fetch.bind(window);
window.fetch=(input,init={})=>{
  const request=input instanceof Request?input:null;
  const method=(init.method||request?.method||'GET').toUpperCase();
  const url=new URL(request?.url||input,location.href);
  if(!['GET','HEAD','OPTIONS'].includes(method)&&url.origin===location.origin){
    const csrf=sessionStorage.getItem('finance-dashboard-csrf');
    if(csrf){
      const headers=new Headers(request?.headers||undefined);
      new Headers(init.headers||undefined).forEach((value,name)=>headers.set(name,value));
      headers.set('X-CSRF-Token',csrf);
      init={...init,headers};
    }
  }
  return nativeFetch(input,init);
};
async function restoreCsrfToken(){
  if(sessionStorage.getItem('finance-dashboard-csrf'))return;
  try{
    const response=await nativeFetch('/api/auth/csrf');
    if(!response.ok)return;
    const {csrf_token:csrf}=await response.json();
    if(csrf)sessionStorage.setItem('finance-dashboard-csrf',csrf);
  }catch{}
}

// Re-selecting an Income Tracker tab returns to its in-page navigation, while
// keeping the dashboard selector available when the user scrolls fully up.
document.addEventListener('click',event=>{
  const link=event.target.closest('a[href]');
  if(!link)return;
  const target=new URL(link.href,location.href);
  if(target.origin===location.origin&&target.pathname===location.pathname&&target.hash==='#top'){
    event.preventDefault();
    history.replaceState(null,'','#top');
    scrollToIncomeTrackerNav('smooth');
  }
});

function scrollToIncomeTrackerNav(behavior='auto'){
  const nav=document.getElementById('top');
  if(!nav)return;
  const position=nav.style.position;
  nav.style.position='static';
  const top=window.scrollY+nav.getBoundingClientRect().top;
  nav.style.position=position;
  window.scrollTo({top,behavior});
}

// A cross-page click reaches the destination before its sticky navigation has
// settled. Reapply the #top target after layout so the nav—not the page top—
// is aligned with the viewport on the first visit too.
if(location.hash==='#top'&&/^\/income-(tracker|history|spending)\.html$/.test(location.pathname)){
  requestAnimationFrame(()=>requestAnimationFrame(()=>scrollToIncomeTrackerNav()));
}

// Income Tracker keeps ISO dates in storage for safe sorting, but presents them
// in the same month/day/year format as the original Income Manager.
if(/^\/income-(tracker|history|spending)\.html$/.test(location.pathname)){
  const localizeDates=node=>{
    const walker=document.createTreeWalker(node,NodeFilter.SHOW_TEXT);
    const textNodes=[];
    while(walker.nextNode())textNodes.push(walker.currentNode);
    for(const textNode of textNodes){
      const parent=textNode.parentElement;
      if(!parent||parent.closest('script,style'))continue;
      textNode.nodeValue=textNode.nodeValue.replace(/\b(\d{4})-(\d{2})-(\d{2})\b/g,(_,year,month,day)=>`${Number(month)}/${Number(day)}/${year}`);
    }
  };
  localizeDates(document.body);
  new MutationObserver(records=>records.forEach(record=>record.addedNodes.forEach(node=>{
    if(node.nodeType===Node.TEXT_NODE){
      const wrapper=document.createElement('span');
      wrapper.textContent=node.nodeValue;
      localizeDates(wrapper);
      node.nodeValue=wrapper.textContent;
    }else if(node.nodeType===Node.ELEMENT_NODE)localizeDates(node);
  }))).observe(document.body,{childList:true,subtree:true});
}

if(location.pathname.endsWith('/income-tracker.html')){
  const statusNode=document.getElementById('status');
  let statusTimer;
  if(statusNode)new MutationObserver(()=>{
    if(!statusNode.textContent.trim()||statusNode.classList.contains('error'))return;
    clearTimeout(statusTimer);
    statusTimer=setTimeout(()=>{statusNode.textContent='';},3000);
  }).observe(statusNode,{childList:true,characterData:true,subtree:true});
}

const encode=value=>btoa(String.fromCharCode(...new Uint8Array(value)));
const decode=value=>Uint8Array.from(atob(value),char=>char.charCodeAt(0));
const stored=()=>{try{return JSON.parse(localStorage.getItem(STORAGE_KEY)||'null')}catch{return null}};
const persist=value=>localStorage.setItem(STORAGE_KEY,JSON.stringify(value));
const snapshotRequest=path=>new Request('/__offline-vault__/'+encodeURIComponent(path));
async function writeSnapshot(path,value){
  const cache=await caches.open(SNAPSHOT_CACHE);
  await cache.put(snapshotRequest(path),new Response(JSON.stringify(value),{headers:{'Content-Type':'application/json'}}));
}
async function readSnapshot(path){
  const cache=await caches.open(SNAPSHOT_CACHE),response=await cache.match(snapshotRequest(path));
  return response?response.json():null;
}

async function keyFrom(password,salt){
  const material=await crypto.subtle.importKey('raw',encoder.encode(password),'PBKDF2',false,['deriveKey']);
  return crypto.subtle.deriveKey({name:'PBKDF2',salt,iterations:310000,hash:'SHA-256'},material,{name:'AES-GCM',length:256},true,['encrypt','decrypt']);
}
async function sessionKey(){
  const raw=sessionStorage.getItem(SESSION_KEY);
  return raw?crypto.subtle.importKey('raw',decode(raw),{name:'AES-GCM'},true,['encrypt','decrypt']):null;
}
async function rememberSession(key){
  sessionStorage.setItem(SESSION_KEY,encode(await crypto.subtle.exportKey('raw',key)));
}
function addLockControl(key,record){
  if(document.getElementById('offlineVaultLock'))return;
  const button=document.createElement('button');
  button.id='offlineVaultLock';
  button.className='offline-vault-lock';
  button.type='button';
  button.textContent='Lock offline data';
  button.style.cssText='position:static;z-index:auto;flex:none';
  button.onclick=()=>{sessionStorage.removeItem(SESSION_KEY);location.reload();};
  const personalFinances=document.querySelector('.workspace-tabs a[href="personal-finances.html"]');
  if(personalFinances)personalFinances.insertAdjacentElement('afterend',button);
  else document.body.append(button);
  addPasskeyControl(button,key,record);
}
async function seal(key,value){
  const iv=crypto.getRandomValues(new Uint8Array(12));
  const bytes=await crypto.subtle.encrypt({name:'AES-GCM',iv},key,encoder.encode(JSON.stringify(value)));
  return {iv:encode(iv),ciphertext:encode(bytes)};
}
async function unseal(key,value){
  const bytes=await crypto.subtle.decrypt({name:'AES-GCM',iv:decode(value.iv)},key,decode(value.ciphertext));
  return JSON.parse(decoder.decode(bytes));
}
function passkeysAvailable(){
  return location.protocol==='https:'&&window.isSecureContext&&window.PublicKeyCredential&&navigator.credentials;
}
function savedPasskey(record){
  try{
    const passkey=JSON.parse(localStorage.getItem(PASSKEY_KEY)||'null');
    return passkey?.vaultSalt===record?.salt?passkey:null;
  }catch{return null;}
}
async function prfKey(credential){
  const secret=credential?.getClientExtensionResults()?.prf?.results?.first;
  if(!secret||secret.byteLength!==32)throw Error('This passkey cannot encrypt offline data. Use Apple Passwords with an up-to-date version of Safari.');
  return crypto.subtle.importKey('raw',secret,{name:'AES-GCM'},false,['encrypt','decrypt']);
}
async function requestPasskey(passkey){
  const credential=await navigator.credentials.get({publicKey:{
    challenge:crypto.getRandomValues(new Uint8Array(32)),
    allowCredentials:[{type:'public-key',id:decode(passkey.credentialId),transports:['internal']}],
    userVerification:'required',
    extensions:{prf:{eval:{first:decode(passkey.prfSalt)}}}
  }});
  if(!credential||encode(credential.rawId)!==passkey.credentialId)throw Error('The saved passkey was not returned.');
  return prfKey(credential);
}
async function enrollPasskey(){
  const salt=crypto.getRandomValues(new Uint8Array(32));
  const credential=await navigator.credentials.create({publicKey:{
    challenge:crypto.getRandomValues(new Uint8Array(32)),
    rp:{name:'Finance Dashboard'},
    user:{id:crypto.getRandomValues(new Uint8Array(32)),name:'dashboard-offline',displayName:'Finance Dashboard offline unlock'},
    pubKeyCredParams:[{type:'public-key',alg:-7},{type:'public-key',alg:-257}],
    authenticatorSelection:{authenticatorAttachment:'platform',residentKey:'required',userVerification:'required'},
    attestation:'none',
    extensions:{prf:{eval:{first:salt}}}
  }});
  if(!credential)throw Error('No passkey was created.');
  return {credentialId:encode(credential.rawId),prfSalt:encode(salt)};
}
function addPasskeyControl(lockButton,key,record){
  const button=document.createElement('button');
  button.type='button';
  button.id='offlinePasskeySetup';
  button.className='offline-vault-lock';
  button.style.cssText='position:static;flex:none;margin-left:0';
  button.textContent='Settings';
  button.setAttribute('aria-haspopup','dialog');
  lockButton.insertAdjacentElement('beforebegin',button);
  button.onclick=()=>{
    if(document.getElementById('passkeySetupDialog'))return;
    sessionStorage.setItem(PASSKEY_PROMPT_KEY,record.salt);
    const node=document.createElement('div');
    node.id='passkeySetupDialog';
    node.setAttribute('role','dialog');
    node.setAttribute('aria-modal','true');
    node.setAttribute('aria-labelledby','passkeySetupTitle');
    node.style.cssText='position:fixed;inset:0;z-index:10000;display:grid;place-items:center;padding:20px;background:rgba(15,23,42,.58);font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
    const enrolled=Boolean(savedPasskey(record));
    node.innerHTML=`<section style="box-sizing:border-box;width:min(100%,390px);padding:24px;border-radius:16px;background:#fff;box-shadow:0 24px 60px rgba(0,0,0,.28)">
      <h1 id="passkeySetupTitle" style="margin:0 0 12px;font-size:22px;color:#172b40">Settings</h1>
      <p id="passkeySetupMessage" style="margin:0 0 18px;color:#536e86;font-size:14px;line-height:1.5" role="status">${enrolled?'Face ID / passkey is enabled. You can replace your existing passkey if needed.':'Use your iPhone’s native Face ID to unlock the dashboard. Your offline password will still work for recovery.'}</p>
      <label id="automaticFaceIdSetting" style="display:flex;align-items:center;gap:10px;margin:0 0 18px;color:#294761;font-size:14px;font-weight:600"><input id="automaticFaceId" type="checkbox" style="width:18px;height:18px;accent-color:#1e5a94">Automatically prompt for Face ID</label>
      <button id="passkeySetupContinue" type="button" style="display:block;width:100%;padding:12px;border:0;border-radius:8px;background:#1e5a94;color:#fff;font:inherit;font-weight:700">${enrolled?'Replace Face ID passkey':'Enable Face ID / passkey'}</button>
      <button id="passkeySetupClose" type="button" style="display:block;width:100%;margin-top:10px;padding:10px;border:1px solid #cdd9e5;border-radius:8px;background:#fff;color:#294761;font:inherit">Close</button>
    </section>`;
    document.body.append(node);
    const action=node.querySelector('#passkeySetupContinue'),close=node.querySelector('#passkeySetupClose'),message=node.querySelector('#passkeySetupMessage');
    close.onclick=()=>{node.remove();button.focus();};
    const automatic=node.querySelector('#automaticFaceId');
    automatic.checked=localStorage.getItem(AUTO_PASSKEY_KEY)!=='off';
    automatic.onchange=()=>localStorage.setItem(AUTO_PASSKEY_KEY,automatic.checked?'on':'off');
    if(!passkeysAvailable()){
      message.textContent='Passkeys are unavailable in this browser. Open the private HTTPS dashboard in Safari on iOS 18 or later and ensure Passwords & Passkeys AutoFill is enabled.';
      action.hidden=true;
      action.style.display='none';
      node.querySelector('#automaticFaceIdSetting').style.display='none';
      close.textContent='Close';
      close.focus();
      return;
    }
    let pending;
    let complete=false;
    action.onclick=async()=>{
      if(complete){lockButton.click();return;}
      action.disabled=true;
      close.disabled=true;
      lockButton.disabled=true;
      try{
        if(!pending){
          pending=await enrollPasskey();
          action.textContent='Finish Face ID setup';
          message.textContent='Passkey created. Tap Finish Face ID setup to confirm it can unlock your encrypted dashboard.';
          return;
        }
        const wrappingKey=await requestPasskey(pending);
        const wrappedKey=await seal(wrappingKey,{key:encode(await crypto.subtle.exportKey('raw',key))});
        if(stored()?.salt!==record.salt)throw Error('The offline vault changed. Reload the dashboard and try again.');
        localStorage.setItem(PASSKEY_KEY,JSON.stringify({...pending,vaultSalt:record.salt,wrappedKey}));
        complete=true;
        node.querySelector('#passkeySetupTitle').textContent='Face ID is ready';
        message.textContent='Your passkey is ready to unlock the dashboard. Keep your offline password for recovery.';
        action.textContent='Lock dashboard and try Face ID';
        close.textContent='Done';
      }catch(error){
        message.textContent=error.name==='NotAllowedError'?'The native passkey prompt was canceled or unavailable. Try again, or use your offline password.':error.message;
        action.textContent=pending?'Finish Face ID setup':'Try Face ID setup again';
      }finally{
        action.disabled=false;
        close.disabled=false;
        lockButton.disabled=false;
      }
    };
    action.focus();
  };
  if(location.protocol==='https:'&&!savedPasskey(record)&&sessionStorage.getItem(PASSKEY_PROMPT_KEY)!==record.salt)button.click();
}
async function unlockWithPasskey(record,passkey){
  const wrappingKey=await requestPasskey(passkey);
  const {key:raw}=await unseal(wrappingKey,passkey.wrappedKey);
  const key=await crypto.subtle.importKey('raw',decode(raw),{name:'AES-GCM'},true,['encrypt','decrypt']);
  await unseal(key,record.verifier);
  return key;
}
function dialog(record){
  return new Promise(resolve=>{
    const existing=Boolean(record),passkey=passkeysAvailable()&&savedPasskey(record);
    const node=document.createElement('div');
    node.style.cssText='position:fixed;inset:0;z-index:9999;display:grid;place-items:center;padding:20px;background:rgba(15,23,42,.58);font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif';
    node.innerHTML=`<form style="display:block;width:min(100%,390px);padding:24px;border-radius:16px;background:#fff;box-shadow:0 24px 60px rgba(0,0,0,.28)">
      <h1 style="margin:0 0 8px;font-size:22px;color:#172b40">${existing?'Unlock dashboard':'Protect offline data'}</h1>
      <p style="margin:0 0 18px;color:#536e86;font-size:14px;line-height:1.5">${passkey?'Unlock your encrypted financial snapshot with your passkey or offline password.':existing?'Enter the password that encrypts this phone’s offline financial snapshot.':'Create a password to encrypt financial snapshots saved on this phone. It is never sent to the server and cannot be recovered.'}</p>
      ${passkey?'<button id="vaultPasskey" type="button" style="display:block;width:100%;padding:12px;border:0;border-radius:8px;background:#1e5a94;color:#fff;font:inherit;font-weight:700">Unlock with Face ID / passkey</button>':''}
      <label style="display:grid;gap:6px;margin:12px 0;color:#294761;font-size:13px;font-weight:700">Password<input id="vaultPassword" name="password" type="password" autocomplete="${existing?'current-password':'new-password'}" required minlength="12" style="box-sizing:border-box;padding:11px;border:1px solid #cdd9e5;border-radius:8px;font:inherit"></label>
      ${existing?'':'<label style="display:grid;gap:6px;margin:12px 0;color:#294761;font-size:13px;font-weight:700">Confirm password<input id="vaultConfirm" name="confirm-password" type="password" autocomplete="new-password" required minlength="12" style="box-sizing:border-box;padding:11px;border:1px solid #cdd9e5;border-radius:8px;font:inherit"></label>'}
      <p id="vaultError" role="alert" style="min-height:18px;margin:10px 0;color:#c34350;font-size:13px"></p>
      <button type="submit" style="display:block;width:100%;padding:11px;border:1px solid #1e5a94;border-radius:8px;background:${passkey?'#fff':'#1e5a94'};color:${passkey?'#1e5a94':'#fff'};font:inherit;font-weight:700">${existing?'Unlock with password':'Create password'}</button>
      ${existing?'<button id="vaultReset" type="button" style="display:block;width:100%;margin-top:10px;padding:8px;border:0;background:transparent;color:#64788d;font:inherit;font-size:12px;text-decoration:underline">Forget password and erase this phone’s offline snapshot</button>':''}
    </form>`;
    document.body.append(node);
    const form=node.querySelector('form'),error=node.querySelector('#vaultError'),password=node.querySelector('#vaultPassword');
    if(!passkey)password.focus();
    async function attempt(unlockAction,failureMessage){
      const controls=form.querySelectorAll('button,input');
      controls.forEach(control=>control.disabled=true);
      error.textContent='';
      try{
        const result=await unlockAction();
        await rememberSession(result.key);
        node.remove();
        resolve(result);
      }catch{
        error.textContent=failureMessage;
        controls.forEach(control=>control.disabled=false);
      }
    }
    form.onsubmit=event=>{
      event.preventDefault();
      const confirmation=node.querySelector('#vaultConfirm');
      if(confirmation&&password.value!==confirmation.value){error.textContent='Passwords do not match.';return;}
      const value=password.value;
      attempt(async()=>{
        const salt=record?decode(record.salt):crypto.getRandomValues(new Uint8Array(16));
        const key=await keyFrom(value,salt);
        if(record)await unseal(key,record.verifier);
        else{
          record={version:1,salt:encode(salt),records:{},verifier:await seal(key,{verified:true})};
          persist(record);
        }
        return {key,record};
      },'Unable to unlock with that password. Please try again.');
    };
    const passkeyButton=node.querySelector('#vaultPasskey');
    if(passkeyButton){
      const usePasskey=async()=>{
        passkeyButton.textContent='Waiting for Face ID…';
        try{
          await attempt(async()=>({key:await unlockWithPasskey(record,passkey),record}),'Tap Unlock with Face ID / passkey to try again, or enter your offline password.');
        }finally{
          passkeyButton.textContent='Unlock with Face ID / passkey';
        }
      };
      passkeyButton.addEventListener('click',usePasskey);
      // Prompt once when the locked dashboard is visible. Safari may require
      // confirmation in its native passkey sheet; the manual fallback remains available.
      if(localStorage.getItem(AUTO_PASSKEY_KEY)!=='off'){
        if(document.visibilityState==='hidden'){
          document.addEventListener('visibilitychange',()=>{
            if(document.visibilityState==='visible'&&node.isConnected&&!passkeyButton.disabled)usePasskey();
          },{once:true});
        }else usePasskey();
      }
    }
    node.querySelector('#vaultReset')?.addEventListener('click',()=>{
      if(confirm('Erase this phone’s encrypted offline dashboard snapshot? You will need to reconnect to sync it again.')){
        localStorage.removeItem(STORAGE_KEY);
        localStorage.removeItem(PASSKEY_KEY);
        sessionStorage.removeItem(SESSION_KEY);
        sessionStorage.removeItem(PASSKEY_PROMPT_KEY);
        node.remove();
        resolve({reset:true});
      }
    });
  });
}
async function unlock(forceSetup=false){
  if(!window.crypto?.subtle)throw Error('This browser cannot securely encrypt offline data.');
  const record=forceSetup?null:stored();
  if(record){
    try{
      const remembered=await sessionKey();
      if(remembered){await unseal(remembered,record.verifier);return {key:remembered,record};}
    }catch{sessionStorage.removeItem(SESSION_KEY);}
  }
  const result=await dialog(record);
  return result.reset?unlock(true):result;
}
export async function getVault(forceSetup=false){
  if(!activeVault||forceSetup){
    activeVault=(async()=>{const {key,record}=await unlock(forceSetup);await restoreCsrfToken();addLockControl(key,record);if(location.protocol==='https:')navigator.serviceWorker?.register('/sw.js').catch(()=>{});navigator.storage?.persist?.().catch(()=>{});const storeJSON=async(path,value)=>{const encrypted=await seal(key,value);record.records[path]=encrypted;persist(record);await writeSnapshot(path,encrypted);};return {
      storeJSON,
      async getJSON(path){
        try{
          const response=await fetch(path);
          if(!response.ok)throw Error('Unable to load the current dashboard data.');
          const value=await response.json();
          await storeJSON(path,value);
          return {value,offline:false};
        }catch(error){
          const snapshot=await readSnapshot(path)||record.records[path];
          if(!snapshot)throw error;
          return {value:await unseal(key,snapshot),offline:true};
        }
      }
    };})();
  }
  return activeVault;
}
