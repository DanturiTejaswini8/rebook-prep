"""Rebook Prep: a customer-side planner for the next 90 days of home services.
It never books, messages Urban Company, or touches an account. Everything stays on the page."""
import json, os, re, uuid
from datetime import date, timedelta
import streamlit as st

st.set_page_config(page_title="Rebook Prep", page_icon="🏠", layout="centered")

# Typical gaps between services (days). General guidance only; the customer's own appliance manual always wins.
SERVICES = {
    "AC service":               {"every": 180, "why": "Filters clog with use; many people service before the hot months."},
    "Deep home cleaning":       {"every": 150, "why": "Often done every 4 to 6 months, or before festivals and guests."},
    "Bathroom / kitchen cleaning": {"every": 90, "why": "Heavy-use rooms collect scale and grease faster."},
    "Sofa / carpet cleaning":   {"every": 180, "why": "Fabric holds dust; twice a year is common."},
    "Pest control":             {"every": 90, "why": "Treatments wear off; many homes repeat every 3 months."},
    "Water purifier service":   {"every": 120, "why": "Filters have a rated life; check your purifier's manual."},
    "Salon / massage at home":  {"every": 35, "why": "A personal routine, usually every 4 to 6 weeks."},
    "Plumber / electrician / carpenter": {"every": None, "why": "Usually reactive. There is no fixed schedule."},
    "Appliance repair":         {"every": None, "why": "Usually reactive. There is no fixed schedule."},
}
SINCE = {"Within the last 3 months": 45, "3 to 6 months ago": 135, "6 to 12 months ago": 270,
         "Over a year ago": 500, "Never": None, "Don't remember": None}
MAX_SHOWN = 3
WINDOW = 90
MAX_AI_TRIES = 6

BAD_MONEY = re.compile(r"discount|coupon|offer|cheap|cashback|₹|\brs\.?\s?\d|\bprice|membership|\bfree\b", re.I)
BAD_PRESSURE = re.compile(r"hurry|limited time|last chance|don't miss|act now|before it'?s too late|urgent", re.I)
BAD_CLAIM = re.compile(r"urban company will|we will|guarantee|promise|we assure", re.I)
BAD_CONTACT = re.compile(r"\d{10}|@")


def checks(text, max_words):
    """Six simple code checks on any AI-written text. Returns the list of failed checks."""
    fails = []
    if BAD_MONEY.search(text): fails.append("mentions money or offers")
    if BAD_PRESSURE.search(text): fails.append("uses pressure words")
    if BAD_CLAIM.search(text): fails.append("makes a promise for the company")
    if BAD_CONTACT.search(text): fails.append("contains contact details")
    if len(text.split()) > max_words: fails.append("too long")
    if not text.strip(): fails.append("empty")
    return fails


def plan_services(selected, last_service, last_date, since_answers):
    """Code, not AI, does the date maths. Returns (due_soon, not_due)."""
    today = date.today()
    items = []
    for name in selected:
        every = SERVICES[name]["every"]
        if name == last_service:
            days_ago = (today - last_date).days
        else:
            days_ago = SINCE.get(since_answers.get(name, "Don't remember"))
        if name != last_service and since_answers.get(name) == "Never":
            items.append({"name": name, "kind": "never", "when": None,
                          "note": "You haven't had this done, so there is no schedule to follow. Only look at it if you actually use it."})
            continue
        if every is None:
            items.append({"name": name, "kind": "reactive", "when": None, "note": SERVICES[name]["why"]})
        elif days_ago is None:
            items.append({"name": name, "kind": "unknown", "when": None,
                          "note": "You don't remember when it was last done, so there is nothing to calculate. Check it yourself: " + SERVICES[name]["why"]})
        else:
            due = today + timedelta(days=every - days_ago)
            items.append({"name": name, "kind": "dated", "when": due, "note": SERVICES[name]["why"]})
    soon, later = [], []
    for it in items:
        if it["kind"] == "dated" and (it["when"] - today).days <= WINDOW:
            soon.append(it)
        else:
            later.append(it)
    soon.sort(key=lambda x: x["when"])
    return soon[:MAX_SHOWN], later + soon[MAX_SHOWN:]


def fallback_note(d):
    parts = [f"Hi, this is a repeat booking for {d['service']}."]
    if d["went"] == "Not great":
        parts.append("Last visit wasn't great, so I'd appreciate extra care this time.")
    if d["same"]:
        parts.append("Please keep the same: " + ", ".join(x.replace("The same ", "").lower() for x in d["same"]) + ".")
    same_pro = "The same professional" in d["same"]
    if d["went"] == "Not great" and not same_pro:
        parts.append("I'd prefer a different professional this time if possible.")
    elif same_pro or (d["pro"] and d["went"] != "Not great"):
        who = d["pro"] or "the professional from last time"
        parts.append(f"If {who} is available, I would like to book with them again. If not, a different professional is fine.")
    else:
        parts.append("I have no preference on the professional.")
    if d["change"].strip():
        parts.append("One thing I would like done differently: " + d["change"].strip())
    return " ".join(parts)


def fallback_summary(soon):
    if not soon:
        return "Nothing looks due in the next 90 days. That is a fine answer. Skip anything you don't actually need."
    return "In the next 90 days these may be worth a look: " + ", ".join(s["name"] for s in soon) + ". Skip any that your home doesn't actually need."


def ai_write(d, soon):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        try: key = st.secrets["GEMINI_API_KEY"]
        except Exception: key = None
    if not key:
        return None, "no AI key set"
    try:
        from google import genai
        client = genai.Client(api_key=key)
        facts = {"last_service": d["service"], "went": d["went"], "wants_same": d["same"], "professional_first_name": d["pro"] or None,
                 "wants_changed": d["change"], "possibly_due_soon": [s["name"] for s in soon]}
        prompt = ("Write two short pieces of plain English for a customer of a home-services app in India. Use ONLY the facts given.\n"
                  "1) note: a polite note (max 80 words, first person) the customer can paste into their next booking's notes. "
                  "It says what they liked last time and mentions what they'd like changed (if anything). Ask for the same professional only if wants_same includes 'The same professional' and went is not 'Not great' (say a different one is fine if unavailable). "
                  "If went is 'Not great' and they did not ask for the same professional, say they would prefer a different one. Otherwise say they have no preference. Do not invent names, prices, offers or promises.\n"
                  "2) summary: max 60 words. Say which of 'possibly_due_soon' may be worth considering and that skipping is fine. No urgency.\n"
                  'Return ONLY JSON: {"note": "...", "summary": "..."}\nFacts: ' + json.dumps(facts))
        resp = client.models.generate_content(model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"), contents=prompt,
                                              config={"response_mime_type": "application/json", "temperature": 0.3})
        out = json.loads(resp.text)
        return {"note": out["note"], "summary": out["summary"]}, None
    except Exception as e:
        return None, str(e)[:100]


def build_ics(soon):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//RebookPrep//EN"]
    for s in soon:
        lines += ["BEGIN:VEVENT", f"UID:{uuid.uuid4()}@rebookprep", f"DTSTAMP:{date.today():%Y%m%d}T000000Z",
                  f"DTSTART;VALUE=DATE:{max(s['when'], date.today() + timedelta(days=1)):%Y%m%d}", f"SUMMARY:Check: does my home need {s['name'].lower()}?",
                  "DESCRIPTION:A reminder you set for yourself. Skip it if you do not need it.", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)


# ---------------- UI ----------------
st.title("Rebook Prep")
st.write("A few answers and you get: what your home may need in the next 90 days, and a short note to paste into your next booking. "
         "**It does not book anything or contact anyone.** Nothing you type is saved.")
st.caption("Please don't type phone numbers, addresses or full names.")

st.subheader("1. Your last service")
service = st.selectbox("What did you last get done?", list(SERVICES))
last_date = st.date_input("When was it done?", value=date.today() - timedelta(days=30), max_value=date.today())
went = st.radio("How did it go?", ["Went well", "Mostly fine", "Not great"], horizontal=True)
same = st.multiselect("What would you want the same next time?",
                      ["The same professional", "The same time of day", "The same products or materials", "The same checklist of tasks", "Nothing in particular"])
pro = st.text_input("Professional's first name (optional)", max_chars=20)
change = st.text_area("Anything you'd want done differently? (optional)", max_chars=200, height=80)

st.subheader("2. Anything else your home has needed")
others = st.multiselect("Tick services your home uses or might need", [s for s in SERVICES if s != service])
since_answers = {}
for name in others:
    if SERVICES[name]["every"] is not None:
        since_answers[name] = st.selectbox(f"When was '{name}' last done?", list(SINCE), key=f"since_{name}", index=5)

if st.button("Prepare my next 90 days", type="primary"):
    selected = [service] + others
    soon, later = plan_services(selected, service, last_date, since_answers)
    scrub = lambda t: re.sub(r"\d{10}|\S+@\S+", "[removed]", t)   # never carry phone numbers or emails into the note
    if scrub(change) != change or scrub(pro) != pro:
        st.warning("We removed what looked like a phone number or email from your text. Please don't type contact details here.")
    d = {"service": service, "went": went, "same": [x for x in same if x != "Nothing in particular"], "pro": scrub(pro).strip(), "change": scrub(change)}
    st.session_state.setdefault("ai_tries", 0)
    ai, ai_note = None, None
    if st.session_state["ai_tries"] < MAX_AI_TRIES:
        st.session_state["ai_tries"] += 1
        ai, ai_note = ai_write(d, soon)
    else:
        ai_note = "demo AI limit reached"
    note, summary, source, why_fail = fallback_note(d), fallback_summary(soon), "Written from a template", ai_note
    if ai:
        f1, f2 = checks(ai["note"], 90), checks(ai["summary"], 70)
        if not f1 and not f2:
            note, summary, source, why_fail = ai["note"], ai["summary"], "Written by AI, 6 of 6 checks passed", None
        else:
            why_fail = "AI text failed checks: " + "; ".join(f1 + f2)
    st.session_state["result"] = {"soon": soon, "later": later, "note": note, "summary": summary, "source": source, "why_fail": why_fail, "service": service}

r = st.session_state.get("result")
if r:
    st.divider()
    st.subheader("Your next 90 days")
    st.write(r["summary"])
    if r["soon"]:
        for s in r["soon"]:
            days = (s["when"] - date.today()).days
            st.markdown(f"**{s['name']}**: {'due now' if days <= 0 else 'around ' + s['when'].strftime('%d %b %Y')}  \n{s['note']}  \n*Skip it if you don't use it or it still works fine.*")
        st.download_button("Add reminders to my own calendar (.ics)", build_ics(r["soon"]), file_name="my_home_reminders.ics", mime="text/calendar")
    else:
        st.info("Nothing looks due. No need to book anything right now.")
    if r["later"]:
        with st.expander("Not due in the next 90 days, or no fixed schedule"):
            for s in r["later"]:
                st.markdown(f"- **{s['name']}**: {s['note']}")

    st.subheader("Note to paste into your next booking")
    st.text_area("Copy this (you can edit it)", r["note"], height=120, key="note_box")
    st.caption(r["source"] + ("" if not r["why_fail"] else f" ({r['why_fail']})"))

    st.subheader("If your usual professional isn't free")
    st.markdown("- **Wait a day or two** if the job isn't urgent, and ask for the same person again.\n"
                "- **Take a different professional** and paste the note above, so they know what you liked last time.\n"
                "- **Book a slot earlier** than you think you need, so you have room to choose.")
    st.subheader("Was this useful?")
    fb = st.radio("Would you use this?", ["Yes, I'd use this", "Maybe", "No"], horizontal=True, index=None, label_visibility="collapsed")
    if fb:
        st.success("Thanks. Tell the person who gave you this link what was missing.")
st.divider()
st.caption("Prototype for a course project. General guidance only; follow your appliance manual. Not affiliated with Urban Company.")
