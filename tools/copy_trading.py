"""Pojistka Copy Trading – spouští GitHub Actions (workflow copy-trading.yml) každou hodinu.

Aplikace ukládá do Firestore (kolekce secrets):
  secrets/{id správce}.ctDeadline  – kdy odpočet dojde na 0 (ISO čas, UTC)
  secrets/{uid}.ctEmail / ctPass    – přihlašovací údaje účtu u providera
Když termín uplyne, odešle se každému účtu s vyplněným Emailem zpráva "Copy Trading"
(text: Email, pod ním Heslo) ze schránky na Seznamu. Odeslání se zapíše do ctSent,
takže se zprávy neposílají opakovaně; kliknutím na odpočet v aplikaci se vše nastaví znovu.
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
    rc = 0
    # platí jen termín v dokumentu správce (meta/admin.uid) – do svého dokumentu secrets smí zapisovat i běžný
    # uživatel, a nesmí tak pojistku spustit ani oddálit
    adm = db.collection("meta").document("admin").get()
    hid = (adm.to_dict() or {}).get("uid") if adm.exists else None
    h = dict(docs).get(hid) or {}
    if not h.get("ctDeadline"):
        print("Pojistka není spuštěná (žádný termín u správce).")
        return rc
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

if __name__ == "__main__":
    sys.exit(main())
