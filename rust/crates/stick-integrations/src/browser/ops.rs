//! JavaScript snippets for browser form interaction, navigation, and waiting.
//! Mirrors `backend/stick/browser_ops.py`. `fill_js` re-asserts `location.origin`
//! inside the page before typing so redirects can never exfiltrate credentials.

use serde_json::{json, Value};

fn js_str(s: &str) -> String {
    json!(s).to_string()
}

pub fn fill_js(selector: &str, value: &str, expected_origin: Option<&str>) -> String {
    let sel = js_str(selector);
    let val = js_str(value);
    let guard = match expected_origin {
        Some(orig) if !orig.trim().is_empty() => format!(
            "if (location.origin !== {}) return 'origin_mismatch';\n",
            js_str(orig.trim().trim_end_matches('/'))
        ),
        _ => String::new(),
    };
    format!(
        "(() => {{\n\
         {guard}\
         const el = document.querySelector({sel});\n\
         if (!el) return 'not_found';\n\
         el.focus();\n\
         el.value = {val};\n\
         el.dispatchEvent(new Event('input', {{ bubbles: true }}));\n\
         el.dispatchEvent(new Event('change', {{ bubbles: true }}));\n\
         return 'ok';\n\
         }})()"
    )
}

pub fn wait_js(selector: &str) -> String {
    format!("Boolean(document.querySelector({}))", js_str(selector))
}

pub fn press_js(key: &str) -> String {
    let k = js_str(key);
    format!(
        "(() => {{\n\
         const el = document.activeElement || document.body;\n\
         el.dispatchEvent(new KeyboardEvent('keydown', {{ key: {k}, bubbles: true }}));\n\
         el.dispatchEvent(new KeyboardEvent('keyup', {{ key: {k}, bubbles: true }}));\n\
         return true;\n\
         }})()"
    )
}

pub fn scroll_js(delta_y: i32) -> String {
    format!("window.scrollBy(0, {delta_y}); return window.scrollY;")
}

pub fn click_label_js(label: &str) -> String {
    let target = js_str(&label.trim().to_ascii_lowercase());
    format!(
        "(() => {{\n\
         const want = {target};\n\
         const els = document.querySelectorAll('a, button, [role=\"button\"], input[type=\"submit\"]');\n\
         for (const el of els) {{\n\
           const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();\n\
           if (txt === want || txt.includes(want)) {{ el.click(); return true; }}\n\
         }}\n\
         return false;\n\
         }})()"
    )
}

pub fn click_any_js(labels: &[&str]) -> String {
    let arr = json!(labels
        .iter()
        .map(|s| s.trim().to_ascii_lowercase())
        .collect::<Vec<_>>());
    format!(
        "(() => {{\n\
         const wants = {arr};\n\
         const els = document.querySelectorAll('a, button, [role=\"button\"], input[type=\"submit\"]');\n\
         for (const el of els) {{\n\
           const txt = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();\n\
           if (wants.some(w => txt === w || txt.includes(w))) {{ el.click(); return txt; }}\n\
         }}\n\
         return '';\n\
         }})()"
    )
}

pub fn dismiss_js() -> String {
    click_any_js(&[
        "accept all",
        "accept",
        "agree",
        "got it",
        "dismiss",
        "close",
        "not now",
    ])
}

pub fn state_js() -> &'static str {
    "({ url: location.href, title: document.title, ready: document.readyState })"
}

// ---------------- full browser_ops.py parity helpers ----------------

pub fn text_js() -> &'static str {
    "document.body ? document.body.innerText : ''"
}

pub fn links_js() -> &'static str {
    "JSON.stringify(Array.from(document.querySelectorAll('a[href]')).slice(0,60).map(a=>[(a.innerText||'').trim().slice(0,80),a.href]))"
}

pub fn has_form_js() -> &'static str {
    "!!document.querySelector('input:not([type=hidden]):not([type=search]):not([type=submit]),textarea,select')"
}

const FIND_FIELDS_JS: &str = r#"
const NORM=x=>String(x||'').toLowerCase().replace(/[^a-z0-9]/g,'');
const HINT=s=>{const m=String(s).match(/(?:name|id|placeholder|aria-label|for)\s*[~|^$*]?=\s*["']?([^"'\]\s]+)/i)||String(s).match(/^[#.]?([\w-]+)$/);return m?m[1]:''};
const TYPES={email:'email',mail:'email',tel:'tel',phone:'tel',telephone:'tel',mobile:'tel',password:'password',pass:'password',url:'url',search:'search',date:'date',time:'time',number:'number'};
const F0=(t)=>{
 if(!t)return null; const q=String(t).toLowerCase().trim(), n=NORM(t);
 const sub=(h)=>n.length>=3&&NORM(h).includes(n);
 for(const l of document.querySelectorAll('label')){
  const lt=(l.innerText||'').toLowerCase().trim();
  if(lt.replace(/[:*]/g,'').trim()===q||(n.length>=3&&(lt.includes(q)||sub(l.innerText)))){
   const c=l.control||(l.htmlFor&&document.getElementById(l.htmlFor))||l.querySelector('input,select,textarea');
   if(c)return c}}
 const all=Array.from(document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]),textarea,select,[contenteditable=true],[contenteditable=""]'));
 const attrs=e=>[e.placeholder,e.name,e.id,e.getAttribute('aria-label'),e.title];
 let hit=all.find(e=>attrs(e).some(v=>v&&String(v).toLowerCase()===q))
  ||(n.length>=3&&all.find(e=>attrs(e).some(v=>v&&String(v).toLowerCase().includes(q))))
  ||all.find(e=>attrs(e).some(v=>v&&sub(v)));
 if(!hit&&TYPES[n]){
  const ok=all.filter(e=>(e.type||'').toLowerCase()===TYPES[n]);
  const first=ok.filter(e=>!/confirm|repeat|retype|again|verify/i.test(attrs(e).join(' ')));
  hit=first[0]||null}
 if(!hit&&n.length>=3){const p=Array.from(document.querySelectorAll('p,div,td,th,span,dt')).find(e=>e.children.length<4&&NORM(e.innerText)&&NORM(e.innerText).length<60&&NORM(e.innerText).includes(n));
  if(p){hit=p.querySelector('input,select,textarea')||(p.nextElementSibling&&p.nextElementSibling.querySelector&&p.nextElementSibling.querySelector('input,select,textarea'))}}
 return hit||null};
const F=(s,t)=>{
 let e=null;
 if(s){try{e=document.querySelector(s)}catch(x){e=null}}
 if(e)return e;
 return F0(t)||(s?F0(HINT(s)):null)};
const FIRE=(e,n)=>e.dispatchEvent(new Event(n,{bubbles:true}));
const SET=(e,v)=>{
 const P=e.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:
        e.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype;
 try{const d=Object.getOwnPropertyDescriptor(P,'value');
 if(d&&d.set)d.set.call(e,v);else e.value=v}catch(x){e.value=v}
 FIRE(e,'input');FIRE(e,'change')};
"#;

/// Fill one or more form fields (`selector`/`label`/`value`). Re-asserts
/// `location.origin === expected_origin` inside the page before writing any
/// value so a race redirect can never capture a credential.
pub fn fill_fields_js(fields: &Value, submit: bool, expected_origin: Option<&str>) -> String {
    let items = serde_json::to_string(fields).unwrap_or_else(|_| "[]".to_string());
    let want_origin = js_str(
        expected_origin
            .map(|s| s.trim().trim_end_matches('/'))
            .unwrap_or(""),
    );
    let submit_js = if submit {
        "if(last&&last.form){last.form.requestSubmit?last.form.requestSubmit():last.form.submit()}"
    } else {
        ""
    };
    let mut out = String::from("(()=>{");
    out.push_str(FIND_FIELDS_JS);
    out.push_str("const out=[];const items=");
    out.push_str(&items);
    out.push_str(";const wantOrigin=");
    out.push_str(&want_origin);
    out.push_str(r#";if(wantOrigin&&location.origin!==wantOrigin){return JSON.stringify(items.map(it=>({k:it.selector||it.label,ok:false,why:'the page moved to another origin'})))}"#);
    out.push_str(r#"let last=null;for(const it of items){const e=F(it.selector,it.label);if(!e){out.push({k:it.selector||it.label,ok:false,why:'not found'});continue}last=e;e.scrollIntoView({block:'center'});const tag=e.tagName,ty=(e.type||'').toLowerCase(),v=it.value;try{if(tag==='SELECT'){const want=String(v).toLowerCase();const o=Array.from(e.options).find(o=>o.value.toLowerCase()===want)||Array.from(e.options).find(o=>o.text.trim().toLowerCase()===want)||Array.from(e.options).find(o=>o.text.toLowerCase().includes(want));if(!o){out.push({k:it.selector||it.label,ok:false,why:'no such option'});continue}o.selected=true;e.selectedIndex=o.index;FIRE(e,'input');FIRE(e,'change');out.push({k:it.selector||it.label,ok:true,on:e.name||e.id||e.tagName,set:o.text.trim()});}else if(ty==='checkbox'){const want=!(v===false||/^(false|no|off|0|uncheck)$/i.test(String(v)));if(e.checked!==want)e.click();out.push({k:it.selector||it.label,ok:e.checked===want,set:e.checked});}else if(ty==='radio'){let r=e;if(e.name&&v!==undefined&&v!==true&&v!==''){const grp=Array.from(document.querySelectorAll('input[type=radio]')).filter(x=>x.name===e.name);const w=String(v).toLowerCase();r=grp.find(x=>x.value.toLowerCase()===w)||grp.find(x=>{const l=x.labels&&x.labels[0];return l&&l.innerText.trim().toLowerCase()===w})||e}if(!r.checked)r.click();out.push({k:it.selector||it.label,ok:r.checked,set:r.value});}else if(ty==='file'){out.push({k:it.selector||it.label,ok:false,why:'use the upload tool for files'});}else if(e.isContentEditable){e.focus();e.textContent=String(v);FIRE(e,'input');out.push({k:it.selector||it.label,ok:true});}else{e.focus();SET(e,String(v));out.push({k:it.selector||it.label,ok:true,on:(e.name||e.id||e.type||e.tagName)});}}catch(x){out.push({k:it.selector||it.label,ok:false,why:String(x).slice(0,60)})}}"#);
    out.push_str(submit_js);
    out.push_str("return JSON.stringify(out)})()");
    out
}

/// Model-blind vault fill matching Python `browser.py::_FILL_JS`.
pub fn vault_fill_js(origin: &str, selector: &str, value: &str) -> String {
    let want = js_str(origin.trim().trim_end_matches('/'));
    let sel = js_str(selector);
    let val = js_str(value);
    format!(
        "(() => {{\n  const want = {want}, sel = {sel}, val = {val};\n  if (location.origin !== want) return \"origin-moved\";\n  const el = document.querySelector(sel);\n  if (!el) return \"no-field\";\n  el.focus();\n  el.value = val;\n  el.dispatchEvent(new Event(\"input\", {{bubbles: true}}));\n  el.dispatchEvent(new Event(\"change\", {{bubbles: true}}));\n  return el.value === val ? \"ok\" : \"not-set\";\n}})()"
    )
}

pub fn wait_full_js(selector: &str, text: &str, gone: bool) -> String {
    let sel = js_str(selector);
    let txt = js_str(&text.to_lowercase());
    let cond = if gone { "!hit" } else { "hit" };
    format!(
        "(()=>{{const s={sel},t={txt};const vis=e=>{{if(!e)return false;const r=e.getBoundingClientRect();return r.width>0&&r.height>0}};let hit=true;if(s){{let e=null;try{{e=document.querySelector(s)}}catch(x){{}}hit=vis(e)}}if(hit&&t){{hit=((document.body&&document.body.innerText)||'').toLowerCase().includes(t)}}return {cond}}})()"
    )
}

pub fn dismiss_full_js() -> String {
    r#"(()=>{
const CLOSE=/^(close|dismiss|no thanks|no,? thanks|not now|maybe later|×|x)$/i;
const CONSENT=/^(accept( all)?( cookies)?|allow( all)?( cookies)?|agree|i agree|i accept|got it|ok(ay)?|reject( all)?|decline|continue|understood)$/i;
const COOKIE=/(cookie|consent|gdpr|privacy|banner)/i;
const MODAL=/(modal|popup|pop-up|overlay|dialog|newsletter|subscribe|interstitial)/i;
const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};
const ctx=e=>{let c=false,m=false;for(let p=e;p&&p!==document.body;p=p.parentElement){
 const k=(p.id||'')+' '+(typeof p.className==='string'?p.className:'');
 if(COOKIE.test(k))c=true;
 if(MODAL.test(k)||(p.getAttribute&&(p.getAttribute('role')==='dialog'||p.getAttribute('aria-modal')==='true')))m=true}
 return {c,m}};
const done=[];
for(let round=0;round<3;round++){
 const c=Array.from(document.querySelectorAll('button,a,[role=button],input[type=button],input[type=submit],.modal-footer *,[class*=close],[id*=close],[aria-label=Close],[class*=modal] p,[class*=modal] span'))
  .filter(e=>vis(e)&&e.children.length===0).map(e=>({e,t:(e.innerText||e.value||e.getAttribute('aria-label')||'').trim(),x:ctx(e)}))
  .filter(o=>((o.x.c&&(CONSENT.test(o.t)||CLOSE.test(o.t)))||(o.x.m&&CLOSE.test(o.t))));
 if(!c.length)break;
 const pref=c.find(o=>o.x.c&&/accept|agree|allow|got it|ok/i.test(o.t))||c[0];
 done.push(pref.t.slice(0,30));
 pref.e.click();
}
return JSON.stringify(done)})()"#
        .to_string()
}

pub fn scroll_dir_js(direction: &str) -> String {
    let d = match direction {
        "up" => "window.scrollBy(0,-innerHeight*0.9)",
        "top" => "window.scrollTo(0,0)",
        "bottom" => "window.scrollTo(0,document.body.scrollHeight)",
        _ => "window.scrollBy(0,innerHeight*0.9)",
    };
    format!("(()=>{{{d};return Math.round(window.scrollY)}})()")
}

pub fn state_list_js(limit: usize) -> String {
    r#"(()=>{
const vis=e=>{const r=e.getBoundingClientRect();const st=getComputedStyle(e);
 return r.width>0&&r.height>0&&st.visibility!=='hidden'&&st.display!=='none'};
const sel='a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[onclick],[contenteditable=true],summary';
document.querySelectorAll('[data-stick-id]').forEach(e=>e.removeAttribute('data-stick-id'));
const out=[];let n=0;
for(const e of document.querySelectorAll(sel)){
 if(!vis(e))continue; n++; if(n>__MAXN__)break;
 e.setAttribute('data-stick-id',String(n));
 const tag=e.tagName.toLowerCase(),ty=(e.type||'').toLowerCase();
 const isf=tag==='input'||tag==='select'||tag==='textarea';
 const btn=ty==='submit'||ty==='button'||ty==='reset';
 let lab=isf&&!btn?((e.labels&&e.labels[0]?e.labels[0].innerText:'')||e.getAttribute('aria-label')||e.placeholder||e.name||e.id||''):(e.innerText||e.value||e.getAttribute('aria-label')||e.title||'');
 lab=lab.trim().replace(/\s+/g,' ').slice(0,60);
 let extra='';
 if(tag==='select')extra=' options: '+Array.from(e.options).slice(0,8).map(o=>o.text.trim()).join(' | ')+' (now: '+(e.selectedOptions[0]?e.selectedOptions[0].text.trim():'')+')';
 else if(ty==='checkbox'||ty==='radio')extra=e.checked?' [checked]':' [unchecked]';
 else if((tag==='input'&&!btn)||tag==='textarea')extra=e.value&&ty!=='password'?' value: '+e.value.slice(0,40):(ty==='password'&&e.value?' value: (hidden)':'');
 if(e.disabled)extra+=' [disabled]';
 const kind=tag==='a'?'link':tag==='input'?(ty||'text'):tag;
 out.push('['+n+'] '+kind+' "'+lab+'"'+extra);
}
return JSON.stringify(out)})()"#
        .replace("__MAXN__", &limit.to_string())
}

pub fn click_label_full_js(text: &str) -> String {
    r#"(()=>{const t=__TXT__;
const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};
const nm=e=>((e.innerText||e.textContent||'').trim().toLowerCase());
const cands=Array.from(document.querySelectorAll('label,[role=radio],[role=checkbox],[role=option],[role=tab],[role=menuitem],option,summary,li')).filter(e=>e.tagName==='OPTION'||vis(e));
const hit=cands.find(e=>nm(e)===t)||cands.find(e=>nm(e).includes(t));
if(!hit)return false;
if(hit.tagName==='OPTION'){const s=hit.parentElement.closest('select');if(s){s.value=hit.value;s.dispatchEvent(new Event('input',{bubbles:true}));s.dispatchEvent(new Event('change',{bubbles:true}));return true}return false}
const c=hit.control||hit.querySelector('input')||hit;
c.scrollIntoView({block:'center'});c.click();return true})()"#
        .replace("__TXT__", &js_str(&text.trim().to_lowercase()))
}

pub fn click_any_text_js(text: &str) -> String {
    r#"(()=>{const t=__TXT__;
const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};
const nm=e=>((e.innerText||e.value||e.getAttribute('aria-label')||e.title||'').trim().toLowerCase().replace(/\s+/g,' '));
const all=Array.from(document.querySelectorAll('a,button,input,summary,label,[role],[onclick],[tabindex],li,span,p,div,h1,h2,h3,h4')).filter(e=>vis(e)&&nm(e)&&nm(e).length<=Math.max(t.length*3,40));
const top=l=>l.filter(e=>!l.some(o=>o!==e&&e.contains(o)));
let ex=top(all.filter(e=>nm(e)===t));
let hit=ex.find(e=>/^(a|button|input|summary)$/i.test(e.tagName))||ex[0];
if(!hit){const m=top(all.filter(e=>t.length>=3&&nm(e).includes(t)));if(m.length>1)return 'ambiguous:'+m.length;hit=m[0]}
if(!hit)return false;
const c=hit.closest('a,button')||hit;
c.scrollIntoView({block:'center'});c.click();
return 'clicked:'+nm(hit).slice(0,40)})()"#
        .replace("__TXT__", &js_str(&text.trim().to_lowercase()))
}
