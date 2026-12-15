"""Public pages and calls for what visitors use: forms, chat and booking (all under /w/).

On the client's site, one script (loader.js) puts our pages in frames: forms and the booking calendar where the client
places them, and the chat bubble in the corner. Frames keep the client's theme from breaking our layout and keep
our code out of their page. Only the client's own domains may frame these pages (Content-Security-Policy)."""
import json
from datetime import date, timedelta

from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt

from data.models import Person

from . import booking as booking_
from . import chat as chat_
from . import forms_, notify, public
from . import hours as hours_
from .models import Appointment, BookingSettings, ChatThread, Form, Service


def _framed(request, resp, client):
    """Allow framing by the client's own sites (and ours); nobody else."""
    hosts = sorted(public.hosts(client))
    srcs = " ".join(f"https://{h}" for h in hosts)
    from django.conf import settings
    if settings.DEBUG:
        srcs += " http://localhost:* http://127.0.0.1:*"
    resp["Content-Security-Policy"] = f"frame-ancestors 'self' {srcs}"
    resp["X-Robots-Tag"] = "noindex"
    resp["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


def _widget(key):
    w = public.widget_for(key)
    if not w:
        raise Http404
    return w


def _options(request, client=None):
    return public.cors(HttpResponse(status=204), request, client)


def _ctx(w, **kw):
    return {"w": w, "client": w.client, "color": w.color, **kw}


# ------------------------------------------------------------------ the script the client's site loads

@never_cache
def loader(request, key):
    w = _widget(key)
    base = request.build_absolute_uri("/").rstrip("/")
    cfg = {"base": base, "key": w.key, "chat": w.chat_on, "pos": w.chat_position, "color": w.color}
    js = LOADER.replace("__CFG__", json.dumps(cfg))
    resp = HttpResponse(js, content_type="application/javascript; charset=utf-8")
    resp["Cache-Control"] = "public, max-age=300"
    resp["Access-Control-Allow-Origin"] = "*"
    return resp


LOADER = r"""/* Query Rocket: forms, chat and booking for this site. */
(function(w,d,C){
  if(w.__qrWidget)return;w.__qrWidget=1;
  function ck(n){var m=d.cookie.match('(?:^|; )'+n+'=([^;]*)');return m?decodeURIComponent(m[1]):'';}
  function vid(){var v=ck('qr_vid');try{v=v||w.localStorage.getItem('qr_vid')||'';}catch(e){}return /^[A-Za-z0-9_-]{8,48}$/.test(v)?v:'';}
  function src(path){var q='vid='+encodeURIComponent(vid())+'&page='+encodeURIComponent(location.href.slice(0,400));return C.base+'/w/'+C.key+path+(path.indexOf('?')<0?'?':'&')+q;}
  function frame(el,path,title){
    var f=d.createElement('iframe');f.src=src(path);f.title=title;f.loading='lazy';
    f.style.cssText='width:100%;border:0;display:block;min-height:320px;background:transparent;color-scheme:normal';
    f.setAttribute('allow','clipboard-write');el.innerHTML='';el.appendChild(f);return f;
  }
  var frames=[];
  function mount(){
    var fs=d.querySelectorAll('[data-qr-form]:not([data-qr-done])');
    for(var i=0;i<fs.length;i++){fs[i].setAttribute('data-qr-done','1');frames.push(frame(fs[i],'/f/'+encodeURIComponent(fs[i].getAttribute('data-qr-form'))+'/','Form'));}
    var bs=d.querySelectorAll('[data-qr-booking]:not([data-qr-done])');
    for(var j=0;j<bs.length;j++){bs[j].setAttribute('data-qr-done','1');var s=bs[j].getAttribute('data-qr-booking');frames.push(frame(bs[j],'/book/'+(s?'?service='+encodeURIComponent(s):''),'Book a time'));}
  }
  var chat=null;
  function bubble(){
    if(!C.chat||chat)return;
    chat=d.createElement('iframe');chat.src=src('/chat/');chat.title='Chat';
    var side=C.pos==='left'?'left':'right';
    chat.style.cssText='position:fixed;bottom:16px;'+side+':16px;width:84px;height:84px;border:0;z-index:2147483000;background:transparent;color-scheme:normal';
    d.body.appendChild(chat);
  }
  w.addEventListener('message',function(e){
    if(e.origin!==C.base)return;var m=e.data||{};
    if(m.qr==='height'){for(var i=0;i<frames.length;i++){if(frames[i].contentWindow===e.source){frames[i].style.height=Math.max(200,Math.min(4000,+m.h||0))+'px';}}}
    if(m.qr==='chat'&&chat&&chat.contentWindow===e.source){
      var small=w.innerWidth<520;
      if(m.open){chat.style.width=small?'100vw':'380px';chat.style.height=small?'100vh':'min(620px, calc(100vh - 32px))';if(small){chat.style.bottom='0';chat.style.left='0';chat.style.right='0';}}
      else{chat.style.width=(m.w||84)+'px';chat.style.height=(m.h||84)+'px';chat.style.bottom='16px';if(C.pos==='left'){chat.style.left='16px';chat.style.right='';}else{chat.style.right='16px';chat.style.left='';}}
    }
    if(m.qr==='redirect'&&/^https?:\/\//.test(m.url||''))location.href=m.url;
    if(m.qr==='event'&&w.qrTrack)try{w.qrTrack(m.kind,m.props||{});}catch(_){}
  });
  function go(){mount();bubble();}
  if(d.readyState==='loading')d.addEventListener('DOMContentLoaded',go);else go();
  if(w.MutationObserver)new MutationObserver(function(){mount();}).observe(d.documentElement,{childList:true,subtree:true});
})(window,document,__CFG__);
"""


# ------------------------------------------------------------------ forms

@xframe_options_exempt
def form_page(request, key, form_key):
    w = _widget(key)
    form = get_object_or_404(Form, key=form_key, client=w.client, active=True)
    resp = render(request, "crm/w/form.html", _ctx(w, form=form, fields=form.fields, vid=request.GET.get("vid", "")[:48],
                                                     page=request.GET.get("page", "")[:400], standalone="vid" not in request.GET,
                                                     preview=bool(request.GET.get("preview"))))
    return _framed(request, resp, w.client)


@csrf_exempt
def form_submit(request, key, form_key):
    w = _widget(key)
    if request.method == "OPTIONS":
        return _options(request, w.client)
    if request.method != "POST":
        return public.reply(request, {"ok": False}, w.client, 405)
    if not public.origin_ok(request, w.client) or public.limited(request, "form", 8):
        return public.reply(request, {"ok": False, "error": "Please wait a minute and try again."}, w.client, 429)
    form = Form.objects.filter(key=form_key, client=w.client, active=True).first()
    data = public.body(request)
    if not form or data is None:
        return public.reply(request, {"ok": False, "error": "This form isn't available."}, w.client, 404)
    ok, errors, entry = forms_.submit(form, data, request)
    if not ok:
        return public.reply(request, {"ok": False, "errors": errors}, w.client, 400)
    return public.reply(request, {"ok": True, "message": form.success_message, "redirect": form.redirect_url}, w.client)


# ------------------------------------------------------------------ chat

@xframe_options_exempt
def chat_page(request, key):
    w = _widget(key)
    if not w.chat_on:
        raise Http404
    resp = render(request, "crm/w/chat.html", _ctx(w, vid=request.GET.get("vid", "")[:48], page=request.GET.get("page", "")[:400],
                                                     staffed=chat_.staffed(w)))
    return _framed(request, resp, w.client)


def _thread(w, data_or_get):
    tok = str(data_or_get.get("token") or "")[:48]
    return ChatThread.objects.filter(client=w.client, token=tok).first() if tok else None


@csrf_exempt
def chat_api(request, key, action):
    w = _widget(key)
    if request.method == "OPTIONS":
        return _options(request, w.client)
    if not w.chat_on or not public.origin_ok(request, w.client):
        return public.reply(request, {"ok": False}, w.client, 403)
    if action == "poll":
        t = _thread(w, request.GET)
        if not t:
            return public.reply(request, {"ok": False}, w.client, 404)
        ChatThread.objects.filter(id=t.id).update(visitor_seen_at=timezone.now())
        chat_.maybe_ask(t, w)
        try:
            after = int(request.GET.get("after") or 0)
        except ValueError:
            after = 0
        return public.reply(request, {"ok": True, "messages": chat_.public_messages(t, after), "known": bool(t.person_id),
                                      "ask": t.asked_contact and not t.person_id}, w.client)
    if request.method != "POST":
        return public.reply(request, {"ok": False}, w.client, 405)
    data = public.body(request)
    if data is None:
        return public.reply(request, {"ok": False}, w.client, 400)
    if action == "start":
        if public.limited(request, "chat-start", 4):
            return public.reply(request, {"ok": False, "error": "Please wait a minute and try again."}, w.client, 429)
        body = str(data.get("body") or "").strip()
        if not body or public.looks_spammy(body, filled_trap=bool(data.get("website_url"))):
            return public.reply(request, {"ok": False, "error": "Type a message first."}, w.client, 400)
        t = chat_.start(w, body, page=str(data.get("page") or ""), vid=str(data.get("vid") or ""))
        return public.reply(request, {"ok": True, "token": t.token, "messages": chat_.public_messages(t)}, w.client)
    t = _thread(w, data)
    if not t:
        return public.reply(request, {"ok": False, "error": "This chat has ended. Start a new one."}, w.client, 404)
    if action == "send":
        if public.limited(request, "chat-send", 30):
            return public.reply(request, {"ok": False, "error": "Slow down a little."}, w.client, 429)
        chat_.visitor_says(t, w, str(data.get("body") or ""))
        return public.reply(request, {"ok": True}, w.client)
    if action == "contact":
        name, email, phone = (str(data.get(k) or "").strip()[:200] for k in ("name", "email", "phone"))
        if not (email or phone):
            return public.reply(request, {"ok": False, "error": "Leave a phone number or email."}, w.client, 400)
        if not chat_.identify(t, name=name, email=email, phone=phone):
            return public.reply(request, {"ok": False, "error": "That number or email doesn't look right."}, w.client, 400)
        chat_.say(t, "auto", f"Thanks{(' ' + name.split(' ')[0]) if name else ''}! We'll reach you at {email or phone} if we miss you here.")
        return public.reply(request, {"ok": True}, w.client)
    return public.reply(request, {"ok": False}, w.client, 404)


# ------------------------------------------------------------------ booking

@xframe_options_exempt
def book_page(request, key):
    w = _widget(key)
    s = booking_.settings_for(w.client)
    if not s.on:
        raise Http404
    services = list(Service.objects.filter(client=w.client, active=True))
    pick = request.GET.get("service", "")
    resp = render(request, "crm/w/book.html", _ctx(w, s=s, services=services, pick=pick, vid=request.GET.get("vid", "")[:48],
                                                     standalone="vid" not in request.GET, tzlabel=s.tz.split("/")[-1].replace("_", " ")))
    return _framed(request, resp, w.client)


def _service(w, raw):
    try:
        return Service.objects.filter(client=w.client, active=True, id=int(raw)).first()
    except (TypeError, ValueError):
        return None


def book_slots(request, key):
    w = _widget(key)
    s = booking_.settings_for(w.client)
    svc = _service(w, request.GET.get("service"))
    if not s.on or not svc:
        return public.reply(request, {"ok": False}, w.client, 404)
    try:
        start = date.fromisoformat(request.GET.get("from", ""))
    except ValueError:
        start = None
    tz = hours_.zone(s.tz)
    today = timezone.now().astimezone(tz).date()
    start = max(start or today, today)
    found = booking_.slots(w.client, svc, start_day=start, days=7)
    days = []
    for i in range(7):
        d = start + timedelta(days=i)
        days.append({"date": d.isoformat(), "label": d.strftime("%a"), "day": d.day, "month": d.strftime("%b"),
                     "times": [{"iso": t.isoformat(), "label": t.strftime("%-I:%M %p").lower()} for t in found.get(d, [])]})
    nxt = None
    if not any(x["times"] for x in days):
        first = booking_.first_open_day(w.client, svc)
        nxt = first.isoformat() if first and first > start else None
    last = today + timedelta(days=s.days_ahead)
    return public.reply(request, {"ok": True, "days": days, "prev": (start - timedelta(days=7)).isoformat() if start > today else None,
                                  "next": (start + timedelta(days=7)).isoformat() if start + timedelta(days=7) <= last else None,
                                  "jump": nxt}, w.client)


@csrf_exempt
def book_submit(request, key):
    w = _widget(key)
    if request.method == "OPTIONS":
        return _options(request, w.client)
    s = booking_.settings_for(w.client)
    if request.method != "POST" or not s.on:
        return public.reply(request, {"ok": False}, w.client, 405)
    if not public.origin_ok(request, w.client) or public.limited(request, "book", 6):
        return public.reply(request, {"ok": False, "error": "Please wait a minute and try again."}, w.client, 429)
    data = public.body(request)
    if data is None:
        return public.reply(request, {"ok": False}, w.client, 400)
    svc = _service(w, data.get("service"))
    start = booking_.parse_start(data.get("start"), w.client)
    name, email, phone, notes, address = (str(data.get(k) or "").strip() for k in ("name", "email", "phone", "notes", "address"))
    if not name:
        return public.reply(request, {"ok": False, "error": "Add your name."}, w.client, 400)
    if public.looks_spammy(notes, filled_trap=bool(data.get("website_url"))):
        return public.reply(request, {"ok": True, "message": "Thanks!"}, w.client)  # quietly drop bots
    if not svc or not start:
        return public.reply(request, {"ok": False, "error": "Pick a time."}, w.client, 400)
    try:
        appt = booking_.book(w.client, svc, start, name=name[:120], email=email[:254], phone=phone[:40], notes=notes[:2000],
                             address=address[:300], vid=str(data.get("vid") or ""))
    except booking_.CantBook as exc:
        return public.reply(request, {"ok": False, "error": str(exc)}, w.client, 409)
    return public.reply(request, {"ok": True, "when": booking_.local_label(appt), "manage": booking_.manage_url(appt)}, w.client)


@xframe_options_exempt
@csrf_exempt
def manage(request, token):
    appt = get_object_or_404(Appointment.objects.select_related("client", "service", "person"), token=token)
    w = public.widget_of(appt.client)
    msg, err = "", ""
    if request.method == "POST":
        if request.POST.get("do") == "cancel":
            if appt.starts_at <= timezone.now():
                err = "This appointment has already started."
            else:
                booking_.cancel(appt, why=request.POST.get("why", "")[:300])
                msg = "Cancelled. Thanks for letting us know."
        elif request.POST.get("do") == "move":
            start = booking_.parse_start(request.POST.get("start"), appt.client)
            try:
                if not start:
                    raise booking_.CantBook("Pick a time.")
                booking_.reschedule(appt, start)
                msg = f"Moved to {booking_.local_label(appt)}. A new confirmation is on its way."
            except booking_.CantBook as exc:
                err = str(exc)
        appt.refresh_from_db()
    s = booking_.settings_for(appt.client)
    resp = render(request, "crm/w/manage.html", _ctx(w, a=appt, s=s, when=booking_.local_label(appt), msg=msg, err=err,
                                                      past=appt.starts_at <= timezone.now()))
    resp["X-Robots-Tag"] = "noindex"
    return resp


def feed(request, token):
    s = get_object_or_404(BookingSettings.objects.select_related("client"), feed_token=token)
    since = timezone.now() - timedelta(days=60)
    appts = Appointment.objects.filter(client=s.client, starts_at__gte=since).select_related("person", "service")
    resp = HttpResponse(booking_.ics(appts, s.client), content_type="text/calendar; charset=utf-8")
    resp["Cache-Control"] = "private, max-age=300"
    return resp


# ------------------------------------------------------------------ follow-up email opt-out

@csrf_exempt
def optout(request, token):
    pid = notify.read_optout(token)
    person = Person.objects.select_related("client").filter(id=pid).first() if pid else None
    if not person:
        raise Http404
    done = False
    if request.method == "POST":
        person.emails_off = True
        person.save(update_fields=["emails_off"])
        from . import automation
        automation.stop(person, "Opted out of emails")
        done = True
    return render(request, "crm/w/optout.html", {"client": person.client, "done": done or person.emails_off})
