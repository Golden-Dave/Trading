"""Pojistka Copy Trading – spouští GitHub Actions (workflow copy-trading.yml) každou hodinu.

Aplikace ukládá do Firestore (kolekce secrets):
  secrets/{id správce}.ctDeadline  – kdy odpočet dojde na 0 (ISO čas, UTC)
  secrets/{uid}.ctEmail / ctPass    – přihlašovací údaje účtu u providera
Když termín uplyne, odešle se každému účtu s vyplněným Emailem zpráva "Copy Trading"
(text: Email, pod ním Heslo) ze schránky na Seznamu. Odeslání se zapíše do ctSent,
takže se zprávy neposílají opakovaně; kliknutím na odpočet v aplikaci se vše nastaví znovu.
Tlačítko „Odeslat hned“ zapíše secrets/{id správce}.ctSendNow – zprávy se pak pošlou při nejbližší kontrole (zkouška).
Do výpisu běhu se nikdy nevypisují adresy ani hesla (výpisy mohou být veřejné).

Tajné údaje repozitáře (Settings → Secrets and variables → Actions):
  FIREBASE_SERVICE_ACCOUNT – celý obsah JSON klíče servisního účtu Firebase
  SEZNAM_EMAIL, SEZNAM_PASSWORD – schránka na Seznamu, ze které se posílá
"""
import json, os, smtplib, sys
from datetime import datetime, timezone
from email.message import EmailMessage

def warn(msg): print("::warning::" + msg)

def parse(t):
    return datetime.fromisoformat(str(t).replace("Z", "+00:00"))

def main():
    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa:
        warn("Chybí tajný údaj FIREBASE_SERVICE_ACCOUNT – pojistku nelze zkontrolovat.")
        return 0
    import firebase_admin
    from firebase_admin import credentials, firestore
    firebase_admin.initialize_app(credentials.Certificate(json.loads(sa)))
    db = firestore.client()
    now = datetime.now(timezone.utc)

    docs = [(d.id, d.to_dict() or {}) for d in db.collection("secrets").stream()]
    rc = send_now(db, docs, now)
    holders = [(i, x) for i, x in docs if x.get("ctDeadline")]
    if not holders:
        print("Pojistka není spuštěná (žádný termín).")
        return rc
    hid, h = max(holders, key=lambda p: parse(p[1]["ctDeadline"]))
    dl = parse(h["ctDeadline"])
    ref = db.collection("secrets").document(hid)
    if now < dl:
        left = dl - now
        print(f"Do odeslání zbývá {left.days} d {left.seconds // 3600} h.")
        return rc
    if h.get("ctSent"):
        print("Termín uplynul, zprávy už byly odeslány.")
        return rc

    user, pw = smtp_login()
    if not user:
        print("::error::Termín pojistky uplynul, ale chybí SEZNAM_EMAIL / SEZNAM_PASSWORD – zprávy nelze odeslat.")
        return 1
    # komu už bylo k tomuto termínu odesláno (při chybě se další běh pokusí jen o zbytek)
    done = h.get("ctSentTo") or {}
    sent = set(done.get("ids") or []) if done.get("deadline") == h["ctDeadline"] else set()
    todo = [(i, x) for i, x in docs if (x.get("ctEmail") or "").strip() and i not in sent]
    ok, fails = send_all(user, pw, todo)
    sent |= set(ok)
    upd = {"ctSentTo": {"deadline": h["ctDeadline"], "ids": sorted(sent)}}
    if not fails:
        upd["ctSent"] = now.isoformat()
    ref.update(upd)
    print(f"Termín uplynul: odesláno {len(sent)} zpráv, nepodařilo se {fails}.")
    return 1 if fails or rc else 0

def smtp_login():
    user, pw = os.environ.get("SEZNAM_EMAIL", "").strip(), os.environ.get("SEZNAM_PASSWORD", "")
    return (user, pw) if user and pw else (None, None)

def send_all(user, pw, todo):
    """Pošle zprávu "Copy Trading" (Email, pod ním Heslo) každému účtu z todo; vrátí (odeslaná id, počet chyb)."""
    ok, fails = [], 0
    if not todo:
        return ok, fails
    with smtplib.SMTP_SSL("smtp.seznam.cz", 465, timeout=30) as smtp:
        smtp.login(user, pw)
        for i, x in todo:
            to = x["ctEmail"].strip()
            m = EmailMessage()
            m["Subject"] = "Copy Trading"
            m["From"] = user
            m["To"] = to
            m.set_content(to + "\n" + (x.get("ctPass") or "") + "\n")
            try:
                smtp.send_message(m)
                ok.append(i)
            except Exception as e:  # jedna špatná adresa nezastaví ostatní
                fails += 1
                warn(f"Zprávu pro jeden účet se nepodařilo odeslat ({type(e).__name__}).")
    return ok, fails

def send_now(db, docs, now):
    """Zkušební odeslání hned (tlačítko „Odeslat hned“ v aplikaci): správce zapíše ctSendNow, tady se vyřídí jednou."""
    rc = 0
    for hid, h in docs:
        req = h.get("ctSendNow")
        if not req or h.get("ctSendNowDone") == req:
            continue
        user, pw = smtp_login()
        if not user:
            print("::error::Zkušební odeslání: chybí SEZNAM_EMAIL / SEZNAM_PASSWORD.")
            return 1
        todo = [(i, x) for i, x in docs if (x.get("ctEmail") or "").strip()]
        try:
            ok, fails = send_all(user, pw, todo)
        except Exception as e:  # např. špatné heslo ke schránce
            print(f"::error::Zkušební odeslání se nepodařilo ({type(e).__name__}).")
            ok, fails = [], len(todo)
        db.collection("secrets").document(hid).update({"ctSendNowDone": req, "ctSendNowRes": {"ok": len(ok), "fail": fails, "t": now.isoformat()}})
        print(f"Zkušební odeslání: odesláno {len(ok)} zpráv, nepodařilo se {fails}.")
        rc = 1 if fails else rc
    return rc

if __name__ == "__main__":
    sys.exit(main())
