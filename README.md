# DB Info Plus

Journey planner for Home Assistant: search any trip in Germany, pin it with a bell 🔔, and get **live alerts as push message and voice announcement** about delays, cancellations, missed connections and when to leave, every week on the same day.

DB Info Plus is a fork of [DB Info](https://github.com/EiS94/db_info) by EiS94 (MIT). Everything DB Info does still works (fixed routes with 5 connection sensors). DB Info Plus adds the journey planner on top.

> 🇩🇪 Deutsch: [siehe unten](#deutsch)

![Dashboard cards (DB Info Plus Card): search, results with bell and alert settings](https://raw.githubusercontent.com/mazencamper/db-info-plus-card/main/images/screenshot_search_settings.png)

![Saved trips with live status and alerts per trip](https://raw.githubusercontent.com/mazencamper/db-info-plus-card/main/images/screenshot_saved_trips.png)

## Features

- **Free search**: start and destination can be a stop, an address, a zone, a person or `📍 Aktueller Standort` (your phone's GPS). Departure or arrival time.
- **Same data as the DB app**: DB Navigator first; EFA (VRR, efa.de) and transitous.org as fallback.
- **Pin trips with a bell 🔔**: a pinned trip repeats every week on its weekday and time. Pin the same trip on another day to add that day. Connections of a **route** can be pinned the same way (bell on the route card, or service `pin` with `entity_id`).
- **Where is my bus?** Shortly before you leave, a pinned trip shows where its first vehicle is right now and how many stops it still has to your stop (attribute `approach`, live data of DB Navigator only).
- **One device per pinned trip**, with:
  - `sensor` – next departure (live), all connection details as attributes
  - `switch` – alerts of this trip on / off
  - `number` – lead time (leave … minutes before the first departure)
- **Live monitoring** from 90 min before departure until arrival (every 2 min, every minute shortly before you leave).
- **Alerts**: leave soon, leave now, delay (with the new departure time), back on time, cancelled (names the trip and the cancelled leg), connection at risk (names the connection and the stop), trip no longer in the timetable, back to normal, **arrival moved** by 2+ min (and back on time), **no live data** after 3 failed checks in a row (and when it is back), and **connection** – one minute before the connecting vehicle leaves (line, stop, time, platform; plus a warning if your current vehicle arrives too late), so you know on the first bus whether you still make it.
  - *Delay alert from* (default 1 min) is the minimum delay **and** the minimum change for a new alert: every later change of the departure time by at least this much (compared with the last alert) is announced with the new time.
  - Push to one or more notify services – every alert is its own notification, sent with high priority, on its own Android channel **"DB Info Plus"** (set sound / Do-not-disturb for it on the phone) and *time-sensitive* on iOS
  - Voice through your own script (gets the text as `message`) **or** directly via any TTS service to any speakers
  - German or English
  - Event `db_info_plus_alert` for your own automations
- **Save resources**: master switch *Data fetching* pauses all automatic downloads (routes and monitoring); each route also has its own *Automatisch aktualisieren* switch. Refresh button and search keep working while paused.
- **Cards** for the dashboard (separate repository [DB Info Plus Card](https://github.com/mazencamper/db-info-plus-card)): search, results with bell, pinned trips (choose which trips each card shows, grouped), alert settings.

## Installation

### HACS (custom repository)

1. HACS › ⋮ › *Custom repositories* › add `https://github.com/mazencamper/db_info_plus`, category **Integration**.
2. Install **DB Info Plus**, restart Home Assistant.
3. Also install the card: custom repository `https://github.com/mazencamper/db-info-plus-card`, category **Dashboard**.

### Manual

Copy `custom_components/db_info_plus` into your `config/custom_components/` folder and restart Home Assistant.

## Setup

*Settings › Devices & services › Add integration › DB Info Plus*

- **Journey planner** (once): the search, pinned trips and alerts.
- **Route**: like DB Info – fixed start and destination with 5 connection sensors (as many as you like).

All alert settings can be changed later in the options of the journey planner, with the alert settings card, or with the service `db_info_plus.set_settings`.

## Entities of the journey planner

| Entity | What it does |
|---|---|
| `text` Start / Destination | Places for the search |
| `select` Choose start / destination | Pick a zone, a person or the current location |
| `switch` Use arrival time | Time is the arrival time |
| `datetime` Travel time | Time of the search |
| `button` Search / Now / Swap | Search, time = now, swap start and destination |
| `sensor` Results | Results (attribute `connections`) |
| `sensor` Settings | All alert settings as attributes |
| `switch` Data fetching | Master switch: off = no automatic downloads, no monitoring, no alerts |
| `switch` Push notification / Voice announcement | Alerts on / off for all trips |
| `number` Default lead time, Leave-soon reminder, Delay alert from, Check interval, Watch from | Times of the alerts |

Pinned trip *n* (device "Trip n"): `sensor`, `switch … Alerts`, `number … Lead time`.

Every route (start → destination entry): 5 connection sensors, `button … Refresh`, `switch … Automatisch aktualisieren` (automatic updates of this route), and the custom-time switches / datetime. While a route or the master switch is off, its sensors keep the last data and get the attribute `paused: true`; the cards show a "paused" banner.

## Services

| Service | Fields |
|---|---|
| `db_info_plus.search` | `start`, `destination`, `time`, `arrival` – returns the results |
| `db_info_plus.pin` | `index` (result number) **or** `entity_id` (connection sensor of a route), `category` (card), `group`, `lead`, `alerts` |
| `db_info_plus.update_trip` | `trip` (number, id, `all`, card or group name) + `category`, `group`, `lead`, `alerts`, `days` (`Mo,Mi`), `time` (`11:42`) |
| `db_info_plus.set_alerts` | `trip`, `alerts`: `on` / `off` / `toggle` |
| `db_info_plus.unpin` | `trip` |
| `db_info_plus.set_fetching` | `fetching`: `on` / `off` / `toggle`, optional `route` (route title(s) or entry id(s)); without `route` it switches the master switch |
| `db_info_plus.set_settings` | `fetching`, `push_on`, `notify_service`, `voice_on`, `voice_mode` (`script` / `tts`), `voice_script`, `tts_entity`, `tts_targets`, `tts_voice`, `language`, `me`, `default_lead`, `leave_soon`, `delay_threshold`, `check_interval`, `window` |
| `db_info_plus.test_alert` | – |
| `db_info_plus.refresh_all` | refreshes all routes (also while paused) |

### Example: alerts only on work days

```yaml
automation:
  - alias: Alerts for the way to work
    triggers:
      - trigger: time
        at: "06:00:00"
    conditions:
      - condition: time
        weekday: [mon, wed, thu, fri]
    actions:
      - action: db_info_plus.set_alerts
        data:
          trip: Hinweg   # card name, group name, trip number or all
          alerts: "on"
```

### Example: fetch data only during the day

```yaml
automation:
  - alias: DB Info Plus on at 6:00, off at 22:00
    triggers:
      - trigger: time
        at: "06:00:00"
        id: "on"
      - trigger: time
        at: "22:00:00"
        id: "off"
    actions:
      - action: db_info_plus.set_fetching
        data:
          fetching: "{{ trigger.id }}"
```

### Event

`db_info_plus_alert` with `trip_no`, `trip_name`, `category`, `group`, `kinds` (`leave_soon`, `leave_now`, `delay`, `arrival`, `cancelled`, `connection`, `missing`, `ok_again`, `change`, `no_data`, `data_ok`, `test`), `entity_id` (sensor of the trip), `status`, `title`, `message`, `speech`, `alerts`.

## Logbook, diagnostics, reconfigure

- Every alert shows up in the **logbook** on the trip's sensor (also when the trip's alerts are off – marked "not sent").
- **Download diagnostics** on each entry (planner: trips and monitoring state, routes: last update, sources) – locations are redacted.
- **Reconfigure** a route (⋮ › Reconfigure) to change start / destination without losing its entities, cards and automations.
- The monitoring state is saved, so a restart during a trip does not repeat alerts.

## Data sources and limits

The integration uses public, unofficial interfaces (DB Navigator, EFA, transitous.org). They can change or limit requests at any time. Live data is only as fast as the transport company publishes it. Pinned trips are only queried while they are watched.

## Credits

Based on [DB Info](https://github.com/EiS94/db_info) and [DB Info Card](https://github.com/EiS94/db-info-card) by EiS94 (MIT).

---

## Deutsch

Fahrtplaner für Home Assistant: beliebige Fahrten suchen, mit 🔔 merken und **live per Push und Sprachansage** über Verspätungen, Ausfälle, gefährdete Anschlüsse und die Zeit zum Losgehen erinnert werden – jede Woche am selben Tag.

- Start / Ziel: Haltestelle, Adresse, Zone, Person oder `📍 Aktueller Standort`; Abfahrt oder Ankunft.
- Ressourcen sparen: Hauptschalter *Datenabruf* stoppt alle automatischen Abrufe (Routen und Überwachung), jede Route hat zusätzlich *Automatisch aktualisieren*. Aktualisieren-Knopf und Suche funktionieren weiter. Dienst `db_info_plus.set_fetching`.
- Fahrten auch direkt aus einer **Route** merken (🔔 auf der Routen-Karte).
- Kurz vor dem Losgehen zeigt eine gemerkte Fahrt, **wo der erste Bus gerade ist** und wie viele Halte er noch bis zu deiner Haltestelle hat (nur mit Live-Daten).
- Gemerkte Fahrt = eigenes Gerät mit Sensor, Schalter „Erinnerungen“ und Zahl „Vorlauf“ – steuerbar per Automation.
- Erinnerungen: Push an beliebige Notify-Dienste, Ansage über eigenes Skript oder direkt per TTS auf beliebige Lautsprecher, Deutsch oder Englisch.
- Einrichtung: *Einstellungen › Geräte & Dienste › Integration hinzufügen › DB Info Plus › Fahrtplaner*.
- Karten: [DB Info Plus Card](https://github.com/mazencamper/db-info-plus-card).
