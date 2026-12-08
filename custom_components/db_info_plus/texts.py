"""Alert texts (push message and spoken text) in German and English."""

from __future__ import annotations

import re

TEXTS = {
    "de": {
        "kind": {"bus": "Bus", "tram": "Straßenbahn", "train": "Zug", "subway": "U-Bahn"},
        "minutes": lambda n: "eine Minute" if n == 1 else f"{n} Minuten",
        "minutes_in": lambda n: "einer Minute" if n == 1 else f"{n} Minuten",
        "delay_msg": "{icon} {name} ({planned}, {stop}) {delay} · ab {real}",
        "delay_plus": "+{n} min",
        "on_time": "pünktlich",
        "delay_speech": "{kind} {line} hat jetzt {mins} Verspätung. Neue Abfahrt um {real}.",
        "ontime_speech": "{kind} {line} ist wieder pünktlich. Abfahrt um {real}.",
        "at": "um",
        "cancel_msg": "❌ Fahrt mit {trip} fällt aus!",
        "cancel_speech": "Achtung. Deine Fahrt mit {trip} fällt aus.",
        "cancel_leg_msg": "❌ {leg} fällt aus! (Fahrt mit {trip})",
        "cancel_leg_speech": "Achtung. Bei deiner Fahrt mit {trip} fällt {leg} aus.",
        "missing_msg": "❓ Fahrt mit {trip} ist nicht mehr im Fahrplan – vielleicht fällt sie aus.",
        "missing_speech": "Achtung. Deine Fahrt mit {trip} ist nicht mehr im Fahrplan.",
        "conn_msg": "⚠️ Anschluss gefährdet: {leg} ab {stop}!",
        "conn_speech": "Achtung. Du verpasst vielleicht den Anschluss an {leg} in {stop}.",
        "conn_trip_msg": "⚠️ Anschluss gefährdet (Fahrt mit {trip})!",
        "conn_trip_speech": "Achtung. Bei deiner Fahrt mit {trip} verpasst du vielleicht den Anschluss.",
        "ok_msg": "✅ Fahrt mit {trip} klappt wieder.",
        "ok_speech": "Deine Fahrt mit {trip} ist wieder in Ordnung.",
        "change_msg": "🔁 Anschluss {name} fährt in {n} min ab {stop} ({dep}{platform})",
        "change_speech": "Anschluss: {kind} {line} fährt in {mins} ab {stop}, um {dep}.",
        "change_late_msg": "⚠️ {prev} kommt erst um {arr} an – Anschluss wahrscheinlich weg!",
        "change_late_speech": "{prev_kind} {prev_line} kommt erst um {arr} an. Den Anschluss schaffst du wahrscheinlich nicht.",
        "platform": " · Gl. {p}",
        "arr_msg": "🏁 Ankunft jetzt {arr} (geplant {planned})",
        "arr_speech": "Ankunft jetzt um {arr} statt {planned}.",
        "arr_ok_msg": "🏁 Ankunft wieder pünktlich um {arr}",
        "arr_ok_speech": "Ankunft wieder pünktlich um {arr}.",
        "nodata_msg": "⚠️ Keine Live-Daten für Fahrt mit {trip} – wird gerade nicht überwacht.",
        "nodata_speech": "Achtung. Für deine Fahrt mit {trip} kommen gerade keine Live-Daten.",
        "data_ok_msg": "✅ Live-Daten für Fahrt mit {trip} wieder da.",
        "data_ok_speech": "Die Live-Daten für deine Fahrt mit {trip} sind wieder da.",
        "soon_msg": "🚶 Losgehen in {n} min ({leave}): {name} ab {stop} um {dep}",
        "soon_speech": "Losgehen in {mins}. {kind} {line} ab {stop} um {dep}.",
        "now_msg": "🏃 Jetzt losgehen! {name} ab {stop} um {dep}",
        "now_speech": "Jetzt losgehen! {kind} {line} ab {stop} um {dep}.",
        "test_title": "🔔 DB Info Plus – Test",
        "test_msg": "Test: Die Erinnerungen von DB Info Plus kommen an.",
        "test_speech": "Test. Die Erinnerungen von DB Info Plus funktionieren.",
    },
    "en": {
        "kind": {"bus": "Bus", "tram": "Tram", "train": "Train", "subway": "Subway"},
        "minutes": lambda n: "one minute" if n == 1 else f"{n} minutes",
        "minutes_in": lambda n: "one minute" if n == 1 else f"{n} minutes",
        "delay_msg": "{icon} {name} ({planned}, {stop}) {delay} · departs {real}",
        "delay_plus": "+{n} min",
        "on_time": "on time",
        "delay_speech": "{kind} {line} is now {mins} late. New departure at {real}.",
        "ontime_speech": "{kind} {line} is on time again. Departs at {real}.",
        "at": "at",
        "cancel_msg": "❌ Trip with {trip} cancelled!",
        "cancel_speech": "Attention. Your trip with {trip} is cancelled.",
        "cancel_leg_msg": "❌ {leg} cancelled! (trip with {trip})",
        "cancel_leg_speech": "Attention. On your trip with {trip}, {leg} is cancelled.",
        "missing_msg": "❓ Trip with {trip} is no longer in the timetable – it may be cancelled.",
        "missing_speech": "Attention. Your trip with {trip} is no longer in the timetable.",
        "conn_msg": "⚠️ Connection at risk: {leg} from {stop}!",
        "conn_speech": "Attention. You may miss your connection to {leg} at {stop}.",
        "conn_trip_msg": "⚠️ Connection at risk (trip with {trip})!",
        "conn_trip_speech": "Attention. On your trip with {trip} you may miss your connection.",
        "ok_msg": "✅ Trip with {trip} works again.",
        "ok_speech": "Your trip with {trip} is fine again.",
        "change_msg": "🔁 Connection {name} leaves in {n} min from {stop} ({dep}{platform})",
        "change_speech": "Connection: {kind} {line} leaves in {mins} from {stop}, at {dep}.",
        "change_late_msg": "⚠️ {prev} only arrives at {arr} – connection probably missed!",
        "change_late_speech": "{prev_kind} {prev_line} only arrives at {arr}. You will probably miss the connection.",
        "platform": " · platform {p}",
        "arr_msg": "🏁 Arrival now {arr} (planned {planned})",
        "arr_speech": "Arrival now at {arr} instead of {planned}.",
        "arr_ok_msg": "🏁 Arrival on time again at {arr}",
        "arr_ok_speech": "Arrival on time again at {arr}.",
        "nodata_msg": "⚠️ No live data for trip with {trip} – not monitored right now.",
        "nodata_speech": "Attention. There is no live data for your trip with {trip} right now.",
        "data_ok_msg": "✅ Live data for trip with {trip} is back.",
        "data_ok_speech": "Live data for your trip with {trip} is back.",
        "soon_msg": "🚶 Leave in {n} min ({leave}): {name} from {stop} at {dep}",
        "soon_speech": "Leave in {mins}. {kind} {line} from {stop} at {dep}.",
        "now_msg": "🏃 Leave now! {name} from {stop} at {dep}",
        "now_speech": "Leave now! {kind} {line} from {stop} at {dep}.",
        "test_title": "🔔 DB Info Plus – Test",
        "test_msg": "Test: DB Info Plus alerts arrive.",
        "test_speech": "Test. DB Info Plus alerts are working.",
    },
}


def texts(language: str) -> dict:
    return TEXTS.get(str(language or "de")[:2].lower(), TEXTS["de"])


def kind_key(name: str) -> str:
    text = str(name or "")
    if re.search(r"\b(STR|Tram)\b|Straßenbahn|Stadtbahn", text, re.I):
        return "tram"
    if re.search(r"^\s*Bus\b|\bBus\b|\bSB\s*\d|\bNE\s*\d", text, re.I):
        return "bus"
    if re.search(r"\bU\s*\d|U-Bahn", text):
        return "subway"
    if re.search(r"\b(ICE|IC|EC|RE|RB|S|IRE|MEX)\s*\d|S-Bahn|Regionalzug|Zug", text):
        return "train"
    return "bus"


def speak_stop(name: str, language: str) -> str:
    text = str(name or "")
    if str(language or "de")[:2].lower() != "de":
        return text
    text = re.sub(r"[Ss]tr\.", "straße", text)
    text = re.sub(r"\bHbf\b\.?", "Hauptbahnhof", text)
    text = re.sub(r"\bBf\b\.?", "Bahnhof", text)
    return text
