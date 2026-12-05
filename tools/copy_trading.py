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
    holders = [(i, x) for i, x in docs if x.get("ctDeadline")]
    if not holders:
        print("Pojistka není spuštěná (žádný termín).")
        return 0
    hid, h = max(holders, key=lambda p: parse(p[1]["ctDeadline"]))
    dl = parse(h["ctDeadline"])
    ref = db.collection("secrets").document(hid)
    if now < dl:
        left = dl - now
        print(f"Do odeslání zbývá {left.days} d {left.seconds // 3600} h.")
        ref.update({"ctChecked": now.isoformat()})
        return 0
    if h.get("ctSent"):
        print("Termín uplynul, zprávy už byly odeslány.")
        ref.update({"ctChecked": now.isoformat()})
        return 0

    user, pw = os.environ.get("SEZNAM_EMAIL", "").strip(), os.environ.get("SEZNAM_PASSWORD", "")
    if not user or not pw:
        print("::error::Termín pojistky uplynul, ale chybí SEZNAM_EMAIL / SEZNAM_PASSWORD – zprávy nelze odeslat.")
        return 1
    # komu už bylo k tomuto termínu odesláno (při chybě se další běh pokusí jen o zbytek)
    done = h.get("ctSentTo") or {}
    sent = set(done.get("ids") or []) if done.get("deadline") == h["ctDeadline"] else set()
    todo = [(i, x) for i, x in docs if (x.get("ctEmail") or "").strip() and i not in sent]
    fails = 0
    if todo:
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
                    sent.add(i)
                except Exception as e:  # jedna špatná adresa nezastaví ostatní
                    fails += 1
                    warn(f"Zprávu pro jeden účet se nepodařilo odeslat ({type(e).__name__}).")
    upd = {"ctSentTo": {"deadline": h["ctDeadline"], "ids": sorted(sent)}, "ctChecked": now.isoformat()}
    if not fails:
        upd["ctSent"] = now.isoformat()
    ref.update(upd)
    print(f"Termín uplynul: odesláno {len(sent)} zpráv, nepodařilo se {fails}.")
    return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
