"""Form and page operations shared by both browser backends.

Everything here is a page script run through the backend's own eval, so the
app WebView and headless Chromium behave the same: fill many fields in one
call (text, select, checkbox, radio), wait for dynamic content, press keys,
dismiss cookie banners and pop-ups, scroll. Backends add what only they can
do (real key events, file upload, tabs, downloads).
"""

from __future__ import annotations

import asyncio
import json
import time


def _js(s) -> str:
    return json.dumps(s)


# find a field by CSS selector, or by its label, placeholder, name, id or
# aria-label text when no selector is known
_FIND = r"""
const NORM=x=>String(x||'').toLowerCase().replace(/[^a-z0-9]/g,'');
const HINT=s=>{const m=String(s).match(/(?:name|id|placeholder|aria-label|for)\s*[~|^$*]?=\s*["']?([^"'\]\s]+)/i)||String(s).match(/^[#.]?([\w-]+)$/);return m?m[1]:''};
const TYPES={email:'email',mail:'email',tel:'tel',phone:'tel',telephone:'tel',mobile:'tel',password:'password',pass:'password',url:'url',search:'search',date:'date',time:'time',number:'number'};
const F0=(t)=>{
 if(!t)return null; const q=String(t).toLowerCase().trim(), n=NORM(t);
 const sub=(h)=>n.length>=3&&NORM(h).includes(n);       // no 2-letter guesses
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
"""


def fill_js(fields: list[dict], submit: bool = False, origin: str = "") -> str:
    """The page script that types the fields.

    `origin` is the origin the credential was checked against, and the script
    re-asserts it before it writes anything: a redirect between the check in
    this process and the typing in the page is the whole attack, so the page
    checks again (the same guard browser_vault's fill has always had). Empty
    means no credential was resolved, so there is nothing to re-check.
    """
    return ("(()=>{" + _FIND + "const out=[];const items=" + _js(fields) + ";"
            "const wantOrigin=" + _js(origin) + ";"
            "if(wantOrigin&&location.origin!==wantOrigin){"
            "return JSON.stringify(items.map(it=>({k:it.selector||it.label,"
            "ok:false,why:'the page moved to another origin'})))}"
            "let last=null;"
            "for(const it of items){"
            " const e=F(it.selector,it.label);"
            " if(!e){out.push({k:it.selector||it.label,ok:false,why:'not found'});continue}"
            " last=e;e.scrollIntoView({block:'center'});"
            " const tag=e.tagName,ty=(e.type||'').toLowerCase(),v=it.value;"
            " try{"
            " if(tag==='SELECT'){"
            "  const want=String(v).toLowerCase();"
            "  const o=Array.from(e.options).find(o=>o.value.toLowerCase()===want)"
            "   ||Array.from(e.options).find(o=>o.text.trim().toLowerCase()===want)"
            "   ||Array.from(e.options).find(o=>o.text.toLowerCase().includes(want));"
            "  if(!o){out.push({k:it.selector||it.label,ok:false,why:'no such option'});continue}"
            "  o.selected=true;e.selectedIndex=o.index;FIRE(e,'input');FIRE(e,'change');out.push({k:it.selector||it.label,ok:true,on:e.name||e.id||e.tagName,set:o.text.trim()});"
            " }else if(ty==='checkbox'){"
            "  const want=!(v===false||/^(false|no|off|0|uncheck)$/i.test(String(v)));"
            "  if(e.checked!==want)e.click();"
            "  out.push({k:it.selector||it.label,ok:e.checked===want,set:e.checked});"
            " }else if(ty==='radio'){"
            "  let r=e;"
            "  if(e.name&&v!==undefined&&v!==true&&v!==''){"
            "   const grp=Array.from(document.querySelectorAll('input[type=radio]')).filter(x=>x.name===e.name);"
            "   const w=String(v).toLowerCase();"
            "   r=grp.find(x=>x.value.toLowerCase()===w)||grp.find(x=>{"
            "    const l=x.labels&&x.labels[0];return l&&l.innerText.trim().toLowerCase()===w})||e}"
            "  if(!r.checked)r.click();"
            "  out.push({k:it.selector||it.label,ok:r.checked,set:r.value});"
            " }else if(ty==='file'){"
            "  out.push({k:it.selector||it.label,ok:false,why:'use the upload tool for files'});"
            " }else if(e.isContentEditable){"
            "  e.focus();e.textContent=String(v);FIRE(e,'input');out.push({k:it.selector||it.label,ok:true});"
            " }else{"
            "  e.focus();SET(e,String(v));out.push({k:it.selector||it.label,ok:true,on:(e.name||e.id||e.type||e.tagName)});"
            " }}catch(x){out.push({k:it.selector||it.label,ok:false,why:String(x).slice(0,60)})}"
            "}"
            + ("if(last&&last.form){last.form.requestSubmit?last.form.requestSubmit():last.form.submit()}"
               if submit else "")
            + "return JSON.stringify(out)})()")


def wait_js(selector: str, text: str, gone: bool) -> str:
    return ("(()=>{const s=" + _js(selector) + ",t=" + _js(text.lower()) + ";"
            "const vis=e=>{if(!e)return false;const r=e.getBoundingClientRect();"
            "return r.width>0&&r.height>0};"
            "let hit=true;"
            "if(s){let e=null;try{e=document.querySelector(s)}catch(x){}hit=vis(e)}"
            "if(hit&&t){hit=((document.body&&document.body.innerText)||'')"
            ".toLowerCase().includes(t)}"
            "return " + ("!hit" if gone else "hit") + "})()")


_DISMISS = r"""(()=>{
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
  // consent words only inside a cookie/consent box; plain closers also in modals
  .filter(o=>((o.x.c&&(CONSENT.test(o.t)||CLOSE.test(o.t)))||(o.x.m&&CLOSE.test(o.t))));
 if(!c.length)break;
 const pref=c.find(o=>o.x.c&&/accept|agree|allow|got it|ok/i.test(o.t))||c[0];
 done.push(pref.t.slice(0,30));
 pref.e.click();
}
return JSON.stringify(done)})()"""


def press_js(key: str) -> str:
    return ("(()=>{const k=" + _js(key) + ";const e=document.activeElement||document.body;"
            "const o={key:k,code:k,bubbles:true,cancelable:true};"
            "e.dispatchEvent(new KeyboardEvent('keydown',o));"
            "e.dispatchEvent(new KeyboardEvent('keypress',o));"
            "if(k==='Enter'&&e.form&&e.tagName!=='TEXTAREA'){"
            "e.form.requestSubmit?e.form.requestSubmit():e.form.submit()}"
            "e.dispatchEvent(new KeyboardEvent('keyup',o));return true})()")


def scroll_js(direction: str) -> str:
    d = {"down": "window.scrollBy(0,innerHeight*0.9)",
         "up": "window.scrollBy(0,-innerHeight*0.9)",
         "top": "window.scrollTo(0,0)",
         "bottom": "window.scrollTo(0,document.body.scrollHeight)"}.get(
        direction, "window.scrollBy(0,innerHeight*0.9)")
    return f"(()=>{{{d};return Math.round(window.scrollY)}})()"


_STATE = r"""(()=>{
const vis=e=>{const r=e.getBoundingClientRect();const st=getComputedStyle(e);
 return r.width>0&&r.height>0&&st.visibility!=='hidden'&&st.display!=='none'};
const sel='a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[onclick],[contenteditable=true],summary';
document.querySelectorAll('[data-stick-id]').forEach(e=>e.removeAttribute('data-stick-id'));
const out=[];let n=0;
for(const e of document.querySelectorAll(sel)){
 if(!vis(e))continue; n++; if(n>MAXN)break;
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
return JSON.stringify(out)})()"""


def click_label_js(text: str) -> str:
    """Click the control behind a label, option or role=radio/checkbox whose
    visible text matches: what "click Large" means on a form."""
    return ("(()=>{const t=" + _js(text.lower().strip()) + ";"
            "const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};"
            "const nm=e=>((e.innerText||e.textContent||'').trim().toLowerCase());"
            "const cands=Array.from(document.querySelectorAll("
            "'label,[role=radio],[role=checkbox],[role=option],[role=tab],[role=menuitem],option,summary,li'))"
            ".filter(e=>e.tagName==='OPTION'||vis(e));"
            "const hit=cands.find(e=>nm(e)===t)||cands.find(e=>nm(e).includes(t));"
            "if(!hit)return false;"
            "if(hit.tagName==='OPTION'){const s=hit.parentElement.closest('select');"
            "if(s){s.value=hit.value;s.dispatchEvent(new Event('input',{bubbles:true}));"
            "s.dispatchEvent(new Event('change',{bubbles:true}));return true}return false}"
            "const c=hit.control||hit.querySelector('input')||hit;"
            "c.scrollIntoView({block:'center'});c.click();return true})()")


def click_any_js(text: str) -> str:
    """Click the element whose visible text, aria-label, title or value
    matches. An exact match wins. A fuzzy match is used only when it is
    the only one: "Pay" must never click the wrong "Delete". Returns
    "clicked:<text>", "ambiguous:<n>", or false."""
    return ("(()=>{const t=" + _js(text.lower().strip()) + ";"
            "const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0};"
            "const nm=e=>((e.innerText||e.value||e.getAttribute('aria-label')||e.title||'').trim().toLowerCase().replace(/\\s+/g,' '));"
            "const all=Array.from(document.querySelectorAll('a,button,input,summary,label,[role],[onclick],[tabindex],li,span,p,div,h1,h2,h3,h4'))"
            ".filter(e=>vis(e)&&nm(e)&&nm(e).length<=Math.max(t.length*3,40));"
            "const top=l=>l.filter(e=>!l.some(o=>o!==e&&e.contains(o)));"
            "let ex=top(all.filter(e=>nm(e)===t));"
            "let hit=ex.find(e=>/^(a|button|input|summary)$/i.test(e.tagName))||ex[0];"
            "if(!hit){const m=top(all.filter(e=>t.length>=3&&nm(e).includes(t)));"
            "if(m.length>1)return 'ambiguous:'+m.length;hit=m[0]}"
            "if(!hit)return false;"
            "const c=hit.closest('a,button')||hit;"
            "c.scrollIntoView({block:'center'});c.click();"
            "return 'clicked:'+nm(hit).slice(0,40)})()")


class FormOps:
    """Mixin. A backend supplies ``_js(expr)`` (run a page script, return
    its value) and ``_changed()`` (let the page settle and re-read it)."""

    async def _js(self, expr: str):          # pragma: no cover
        raise NotImplementedError

    async def _changed(self) -> None:        # pragma: no cover
        await asyncio.sleep(0.6)

    async def fill(self, fields: list[dict], submit: bool = False,
                   origin: str = "") -> list[dict]:
        raw = await self._js(fill_js(fields, submit, origin))
        try:
            res = json.loads(raw) if isinstance(raw, str) else list(raw or [])
        except (ValueError, TypeError):
            res = []
        await self._changed()
        return res

    async def wait_for(self, selector: str = "", text: str = "",
                       gone: bool = False, timeout: float = 10) -> bool:
        if not selector and not text:
            await asyncio.sleep(min(max(timeout, 0), 10))
            await self._changed()
            return True
        end = time.monotonic() + min(max(timeout, 0.5), 30)
        js = wait_js(selector, text, gone)
        while True:
            try:
                if await self._js(js):
                    await self._changed()
                    return True
            except Exception:
                pass
            if time.monotonic() >= end:
                await self._changed()
                return False
            await asyncio.sleep(0.25)

    async def has_form(self) -> bool:
        """True when the page has fields to type into (a real login form)."""
        try:
            return bool(await self._js(
                "!!document.querySelector('input:not([type=hidden])"
                ":not([type=search]):not([type=submit]),textarea,select')"))
        except Exception:
            return False

    async def click_label(self, text: str) -> bool:
        def yes(v):
            return v is True or str(v).lower() in ("true", "1")
        self.last_click = ""
        ok = yes(await self._js(click_label_js(text)))
        if not ok:
            v = await self._js(click_any_js(text))
            if isinstance(v, str) and v.startswith("clicked:"):
                self.last_click = v[8:]
                ok = True
            elif isinstance(v, str) and v.startswith("ambiguous:"):
                self.last_click = v
        if ok:
            await self._changed()
        return ok

    async def press(self, key: str) -> None:
        await self._js(press_js(key))
        await self._changed()

    async def dismiss(self) -> list[str]:
        done: list = []
        for attempt in range(3):
            raw = await self._js(_DISMISS)
            try:
                done = json.loads(raw) if isinstance(raw, str) \
                    else list(raw or [])
            except (ValueError, TypeError):
                done = []
            if done:
                break
            # a banner that is injected or painted just after load is not
            # there on the first look; look again briefly before saying so
            if attempt < 2:
                await asyncio.sleep(0.3)
        if done:
            await self._changed()
        return done

    async def state(self, limit: int = 60) -> list[str]:
        """Number the visible interactive elements (data-stick-id) and list
        them, so the model can say "click 7" instead of guessing selectors."""
        raw = await self._js(_STATE.replace("MAXN", str(int(limit))))
        try:
            rows = json.loads(raw) if isinstance(raw, str) else list(raw or [])
        except (ValueError, TypeError):
            rows = []
        return [str(r) for r in rows]

    async def scroll(self, direction: str = "down") -> int:
        y = await self._js(scroll_js(direction))
        await self._changed()
        return int(y or 0)
