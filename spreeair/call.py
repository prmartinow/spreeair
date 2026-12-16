"""A small, single-booking dialogue. Keep the decision separate from speech."""

from dataclasses import asdict
import re
from secrets import token_urlsafe
from threading import Lock

from statemachine import State, StateMachine

from .airline import Airline, BERLIN, Offer
from .language import approved, deadline, reference, words


class Journey(StateMachine):
    identify = State(initial=True)
    choose = State()
    review = State()
    waiting = State()
    complete = State(final=True)
    referred = State(final=True)
    stopped = State(final=True)

    verify = identify.to(choose)
    present = choose.to(review)
    revise = review.to(choose)
    correct = choose.to(identify) | review.to(identify)
    submit = review.to(waiting)
    refresh = waiting.to(choose)
    issued = waiting.to(complete)
    transfer = identify.to(referred) | choose.to(referred) | review.to(referred) | waiting.to(referred)
    leave = identify.to(stopped) | choose.to(stopped) | review.to(stopped)


class StaleTurn(Exception):
    pass


GREETING = (
    "Thanks for calling SpreeAir. I’m your virtual assistant. "
    "I can help with the strike at Berlin Airport. What’s your four-digit booking code?"
)


class Call:
    def __init__(self, airline: Airline, *, direct: bool = True):
        self.airline = airline
        self.direct = direct
        self.german = False
        self.flow = Journey()
        self.lock = Lock()
        self.version = 0
        self.offer: Offer | None = None
        self.decision = ""
        self.due = ""
        self.strict = False
        self.preference = ""
        self.history: list[dict] = []
        self.events: list[str] = []
        self.misses = 0
        self.reply = GREETING
        self._say(GREETING)

    @property
    def phase(self):
        return next(iter(self.flow.configuration)).id

    def _say(self, text):
        self.reply = text
        self.history.append({"role": "agent", "text": text})
        self.history = self.history[-41:]
        self.events = self.events[-20:]

    def _choices(self):
        if self.flow.identify.is_active:
            return ["4826", "Talk to a person"]
        if self.flow.choose.is_active:
            return ["Find a flight", "Train voucher", "Talk to a person"]
        if self.flow.review.is_active:
            if self.offer.kind == "rail":
                return ["Confirm voucher", "Find a flight", "Talk to a person"]
            return ["Confirm flight", "Later flight", "Train voucher", "Talk to a person"]
        if self.flow.waiting.is_active:
            return ["Check status", "Talk to a person"]
        return []

    def _expired(self):
        self._withdraw()
        return ("Dieses Angebot ist abgelaufen. Soll ich nach Alternativen suchen?" if self.german
                else "That offer is no longer available. Shall I check alternatives?")

    def refresh_offer(self):
        if self.flow.review.is_active and self.offer not in self.airline.options():
            self.version += 1
            self._say(self._expired())

    def data(self):
        self.refresh_offer()
        offer = asdict(self.offer) if self.offer else None
        expires = None
        if self.offer and self.offer.kind == "flight":
            depart, arrive = self.offer.departure_at, self.offer.arrival_at
            offer.update(departure=depart.strftime("%H:%M"), arrival=arrive.strftime("%H:%M"),
                         date=depart.date().isoformat(), arrival_date=arrive.date().isoformat())
            if self.flow.review.is_active:
                expires = max(0, (depart - self.airline.clock()).total_seconds())
        return {
            "version": self.version, "phase": self.phase, "reply": self.reply,
            "history": list(self.history), "activity": list(self.events),
            "booking": self.airline.snapshot(), "choices": self._choices(),
            "offer": offer, "expires_in": expires,
            "decision": self.decision if self.flow.review.is_active and self.direct else "",
            "deadline": self.due,
        }

    def turn(self, raw: str, *, version: int | None = None, decision: str = ""):
        with self.lock:
            if version is not None and version != self.version:
                raise StaleTurn
            if self.phase in {"complete", "stopped", "referred"}:
                return self.data()
            self.version += 1
            self.history.append({"role": "caller", "text": raw})
            self._say(self._respond(raw, decision))
            # A late approval for an earlier prompt cannot approve the next one.
            if self.flow.review.is_active:
                asked = self.reply.endswith(self._confirmation())
                self.decision = token_urlsafe(16) if asked else ""
            return self.data()

    def _respond(self, raw, decision):
        text = words(raw)
        if re.search(r"\b(deutsch|hallo|buchungsnummer|buchungscode|flug|umbuchen|gutschein|bahn)\b", text):
            self.german = True
        elif text in ("english", "english please"):
            self.german = False
        wants_help = re.search(
            r"\b(?:talk|speak|transfer|connect|reach|speak with|need|want|give me|get me|can i have)\b"
            r".*\b(?:human|person|representative|operator|agent|someone|staff)\b", text
        )
        if (wants_help and not re.search(r"\b(?:dont|do not|not|never)\b", text)) or text in {
            "human", "person", "agent", "a person", "a human", "human please", "real person",
            "operator", "customer service", "escalate", "representative", "open a case",
        }:
            return self._handoff()
        if self.flow.waiting.is_active:
            return self._resolve()
        if re.search(r"\b(?:leave (?:it|my booking) alone|never mind|nevermind|stop|goodbye|hang up|no changes|end call)\b", text):
            self.flow.leave()
            self.offer = None
            self.events.append("Closed without changing the booking")
            return "I’ve left your booking unchanged. Take care."
        code = reference(text)
        if code and not self.flow.identify.is_active and (
            re.search(r"\b(?:reference|code|pin|booking number|actually|correction)\b", text)
            or text.isdigit() or len(text.split()) == 4 and not re.search(r"\b\d{4}\b", text)
        ):
            self.flow.correct()
            self.offer, self.due, self.preference = None, "", ""
            self.strict = False
        if self.flow.identify.is_active:
            if re.search(r"\b(rail|train|voucher)\b", text):
                self.preference = "rail"
            if limit := deadline(text):
                self.due = limit
                self.strict = "before" in text
            if not code:
                return self._retry("I can help with your journey. What’s the four-digit code?")
            if not self.airline.verify(code):
                self.events.append("Booking lookup failed")
                return self._retry("That code didn’t match. Please say the four digits separately.")
            self.flow.verify()
            self.misses = 0
            self.events.append("Verified SP 112 for two travellers")
            verified_now = True
        else:
            verified_now = False

        if re.search(r"\b(three|four|five|one|3|4|5|1) (of us|people|passengers?|travell?ers?|tickets?|seats?)\b|just me|travelling alone|traveling alone|add a passenger|split (the|our) booking", text):
            self._withdraw()
            return ("This booking covers two people. A person at the service desk needs to check a different party size. "
                    "Shall I open a case? Say “talk to a person”.")
        if re.search(r"\b(tomorrow|next week|friday|thursday|next day)\b", text):
            self._withdraw()
            return "I can check today’s departures only. Say “talk to a person” for another date."
        if verified_now:
            if self.german:
                return "Ihr Flug nach München fällt leider aus. " + self._search(self.preference)
            return ("Your flight to Munich was cancelled. I’m sorry for the disruption. "
                    + self._search(self.preference))
        if text in ("deutsch", "deutsch bitte", "english", "english please"):
            return ("Wir sprechen Deutsch. Wie kann ich helfen?" if self.german
                    else "We can speak English. How can I help?")
        if text in ("nein", "nein danke", "nicht umbuchen"):
            self._withdraw()
            return "Ihre Buchung bleibt unverändert. Möchten Sie eine andere Verbindung?"
        if text in ("no", "no thanks", "no thank you", "decline", "dont book it", "cancel", "cancel that"):
            self._withdraw()
            return "I haven’t changed the booking. Would you prefer a different flight, a train voucher, or a person?"
        if limit := deadline(text):
            self.due = limit
            self.strict = "before" in text
            self.events.append(f"Arrival deadline updated to {limit}")
            bound = "before" if self.strict else "by"
            return f"I’ll check arrival {bound} today at {limit}. " + self._search()
        if re.search(r"\b(no deadline|any time|anytime|no time limit|whenever)\b", text):
            self.due = ""
            return self._search()

        available = self.airline.options() if self.offer else []
        if self.offer and self.offer not in available:
            if any(o.id == self.offer.id for o in available):
                return ("Dieses Angebot hat sich geändert. " if self.german
                        else "That offer has changed. ") + self._search()
            return self._expired()
        if self.flow.choose.is_active and text in {"yes", "yes please", "ja", "ja bitte"}:
            return self._search()
        if self.offer and approved(raw, self.offer.kind):
            if not self.direct:
                return ("I can’t verify approval on this channel. I haven’t changed the booking. "
                        "Say “talk to a person” to open a service case.")
            if not decision or decision != self.decision:
                return "Please check the current option. " + self._readback()
            self.flow.submit()
            self.events.append(f"Approval received for {self.offer.number}")
            outcome = self.airline.commit(self.offer.id, self.decision, expected=self.offer)
            if outcome in ("sold_out", "rejected"):
                self.flow.refresh()
                self.offer = None
                if outcome == "rejected":
                    return "I couldn’t apply that change. Would you like a person to help?"
                self.events.append("Seat unavailable · no change")
                return "Those seats just sold out. Nothing changed. " + self._search()
            if outcome == "unknown":
                self.events.append("Response missing · checking receipt")
            return self._resolve()

        if re.search(r"\b(bags?|luggage|baggage|suitcases?|checked bag)\b", text):
            return ("Checked bags transfer to a replacement flight. For rail, collect them first. "
                    + self._resume())
        if re.search(r"\b(cost|costs|price|pay|charge|expensive|free|how much)\b", text):
            return "The alternatives I can offer are free for both travellers. " + self._resume()
        if re.search(r"\b(refund|compensation|hotel|cancel my|cancel the|wheelchair|medical|policy|pet|passport|visa)\b", text):
            return ("A person at the service desk can check that request. I haven’t made any changes. "
                    "Say “talk to a person” to open a case.")
        if re.search(r"\b(?:not|no|dont)\b.*\b(?:rail|train|voucher)\b", text):
            return self._search()
        if re.search(r"\b(train|trains|rail|voucher|vouchers|railway|bahn|zug|gutschein)\b", text):
            return self._search("rail")
        if re.search(r"\b(later|second|last flight|next flight|other flight|späteren?|späterer|318)\b", text):
            return self._search("later")
        if re.search(r"\b(flight|flights|fly|earlier|earliest|first|plane|options|alternatives|alternativen|rebook|204|start over|flug|umbuchen)\b", text):
            return self._search()
        if re.search(r"\b(repeat|again|pardon|sorry|what time)\b", text):
            return self._readback() if self.offer else self._resume()
        if re.search(r"\b(angry|ridiculous|outrageous|waiting|frustrated|terrible|awful)\b", text):
            return "I’m sorry you’ve had such a long wait. " + self._resume()
        return self._retry("I can help with your disrupted trip. " + self._resume())

    def _retry(self, message):
        self.misses += 1
        if self.misses >= 2:
            return "We seem to be stuck. Say “talk to a person” for service desk help, or try again."
        return message

    def _withdraw(self):
        if self.flow.review.is_active:
            self.flow.revise()
        self.offer = None
        self.decision = ""

    def _search(self, preference=""):
        self._withdraw()
        self.misses = 0
        options = self.airline.options()
        today = self.airline.clock().astimezone(BERLIN).date()
        flights = sorted((o for o in options if o.kind == "flight" and (
            not self.due or (o.arrival_at.date() == today and
                             (o.arrival_at.strftime("%H:%M") < self.due if self.strict else
                              o.arrival_at.strftime("%H:%M") <= self.due))
        )), key=lambda o: o.departure_at)
        rail = next((o for o in options if o.kind == "rail"), None)
        reason = ""
        if preference == "rail":
            self.offer = rail
        elif flights:
            self.offer = flights[-1] if preference == "later" else flights[0]
            if preference == "later" and len(flights) == 1:
                reason = "There’s only one matching flight. "
        else:
            reason = "No flight fits that deadline. " if self.due else "There are no replacement flights. "
            self.offer = rail
        if not self.offer:
            return "I can’t find a suitable option. Would you like a person to help?"
        self.flow.present()
        self.events.append(f"Offered {self.offer.number}")
        return reason + self._readback()

    def _date(self, when):
        if self.german:
            months = "Januar Februar März April Mai Juni Juli August September Oktober November Dezember"
            return f"{when.day}. {months.split()[when.month - 1]}"
        return f"{when:%B} {when.day}"

    def _readback(self):
        o = self.offer
        arrival = ""
        if o.kind == "flight":
            arrival = o.arrival_at.strftime("%H:%M")
            if o.departure_at.date() != o.arrival_at.date():
                arrival += (" Uhr am " if self.german else " on ") + self._date(o.arrival_at)
            elif self.german:
                arrival += " Uhr"
        if self.german:
            detail = ("Ein Sitzplatz ist nicht garantiert." if o.kind == "rail"
                      else f"Sie kommen um {arrival} an. Die Umbuchung ist kostenlos.")
            return detail + " " + self._confirmation()
        if o.kind == "rail":
            return ("I can issue a free rail voucher for both of you instead of flying. "
                    "It doesn’t guarantee a seat or arrival time. " + self._resume())
        return (f"You’ll arrive at {arrival} local time at no extra cost. " + self._confirmation())

    def _resume(self):
        if not self.offer:
            return "Shall I check flights or rail?"
        return self._confirmation()

    def _confirmation(self):
        o = self.offer
        if o.kind == "rail":
            if self.german:
                return "Soll ich Ihnen beiden statt des Fluges einen kostenlosen Bahn-Gutschein nach München ausstellen?"
            return "Shall I issue a free train voucher to Munich for both of you instead of flying?"
        if self.german:
            return f"Soll ich Sie beide auf {o.number} nach München am {self._date(o.departure_at)} um {o.departure_at:%H:%M} Uhr umbuchen?"
        return f"Shall I rebook both of you on {o.number} to Munich on {self._date(o.departure_at)} at {o.departure_at:%H:%M}?"

    def _resolve(self):
        if self.airline.status(self.decision) == "confirmed":
            record = self.airline.snapshot()
            if record["selected"] == self.offer.id and record["receipt"]:
                self.flow.issued()
                self.events.append(f"Verified receipt {record['receipt']}")
                if self.german:
                    if self.offer.kind == "rail":
                        return f"Ihr Bahn-Gutschein ist {record['receipt']}. Bitte holen Sie Ihr Gepäck ab."
                    return (f"Sie sind beide auf {self.offer.number} umgebucht. "
                            f"Abflug am {self._date(self.offer.departure_at)} um {self.offer.departure_at:%H:%M} Uhr. Ihr Beleg ist {record['receipt']}.")
                if self.offer.kind == "rail":
                    return (f"Your rail voucher is {record['receipt']}. Collect your bags and show the voucher "
                            "at the Berlin Hauptbahnhof ticket desk for tickets. No seat is reserved.")
                return (f"You’re both rebooked on {self.offer.number}, leaving Berlin at {self.offer.departure_at:%H:%M} "
                        f"on {self._date(self.offer.departure_at)}. Your receipt is {record['receipt']}. Check the departure board for your gate.")
        self.events.append("Outcome unresolved · further changes blocked")
        return ("I can’t verify whether the change went through. I won’t make another change. "
                "Say “check status” or “talk to a person”.")

    def _handoff(self):
        state = self.airline.snapshot()["status"]
        item = self.offer.number if self.offer else "No active offer"
        summary = f"BER to MUC for two. {item}. Booking status: {state}."
        if self.due:
            summary += f" Arrival needed by {self.due}."
        if self.flow.waiting.is_active:
            summary += " Approved, outcome unknown. Check issuance before making another change."
        else:
            summary += " No change submitted. Caller requested a human."
        case_id = self.airline.handoff(summary)
        if not case_id:
            self.events.append("Desk unavailable · no case created")
            return "The desk couldn’t open a case. You’re still here with me. " + self._resume()
        self.flow.transfer()
        self.events.append(f"Service case {case_id} opened")
        return f"I’ve opened service case {case_id}. You’re not connected to a live agent. Keep that reference for the desk."
